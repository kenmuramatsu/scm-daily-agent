"""Order-based demand forecasts: rolling-origin model selection, seasonal naive, linear trend, intermittent SBA."""
import numpy as np
import pandas as pd
from .schema import Tables, DataError, timestamp

METHODS=("naive","seasonal_naive","linear_trend","croston_sba","mean")
def _predict(x,h,m,season,alpha=.15):
    x=np.asarray(x,float)
    if not len(x): return np.zeros(h)
    if m=="naive": y=np.repeat(x[-1],h)
    elif m=="mean": y=np.repeat(np.mean(x[-min(len(x),season):]),h)
    elif m=="seasonal_naive": y=np.resize(x[-min(season,len(x)):],h)
    elif m=="linear_trend":
        a,b=np.polyfit(np.arange(len(x)),x,1) if len(x)>1 else (0,x[0]); y=a*np.arange(len(x),len(x)+h)+b
    elif m=="croston_sba":
        nz=np.flatnonzero(x>0)
        if len(nz)==0:return np.zeros(h)
        q=x[nz[0]]; interval=float(nz[0]+1); last=nz[0]
        for i in nz[1:]:
            q+=alpha*(x[i]-q);interval+=alpha*(i-last-interval);last=i
        y=np.repeat((1-alpha/2)*q/max(interval,1e-9),h)
    else: raise DataError(f"Unknown model {m}")
    return np.maximum(y,0)

def demand_forecast(tables, *, as_of, horizon=8, freq="W-MON", season=4, group_cols=("item_id","customer_id","sales_channel_id","ship_to_location_id"),
                    order_date_col="order_date", min_train=8, max_folds=6, history_start=None, methods=METHODS):
    """Forecast order intake, not censored shipped volume. Weekly W-MON = week ending Monday; D=daily.
    Only completed historical buckets before as_of; zeros mean observed no orders in those buckets.
    """
    if horizon<1 or season<1 or min_train<2 or max_folds<1 or not methods: raise DataError("Invalid forecast parameters")
    t=Tables(tables);d=t.frame("f_sales_order",[*group_cols,order_date_col,"order_qty","status"]).copy()
    at=timestamp(as_of).normalize()
    d[order_date_col]=pd.to_datetime(d[order_date_col]); d=d[(d[order_date_col]<at)&~d.status.astype(str).str.upper().isin(["CANCELLED","CANCELED","FORECAST"])]
    if "order_date" in d and order_date_col!="order_date": d=d[pd.to_datetime(d.order_date)<at]
    if (d.order_qty<0).any() or not np.isfinite(d.order_qty).all():raise DataError("Nonnegative finite order_qty required")
    preds=[]; scores=[]
    if d.empty:return {"forecast":pd.DataFrame(),"backtest":pd.DataFrame(),"notes":["No usable order history"]}
    # All bucket labels are actual period ends; no partial final period.
    period=at.to_period(freq); last=period.start_time-pd.Timedelta(days=1)
    future_start=period if at==period.start_time else period+1
    future=pd.period_range(future_start,future_start+horizon-1,freq=freq)
    for key,g in d.groupby(list(group_cols),dropna=False):
        key=key if isinstance(key,tuple) else (key,)
        start=timestamp(history_start).to_period(freq) if history_start is not None else g[order_date_col].min().to_period(freq)
        idx=pd.period_range(start,last.to_period(freq),freq=freq)
        if not len(idx):continue
        series=g.groupby(g[order_date_col].dt.to_period(freq)).order_qty.sum().reindex(idx,fill_value=0)
        x=series.to_numpy(float)
        fold_origins=list(range(min_train,len(x),max(1,horizon)))[-max_folds:]
        candidates=[]
        for m in methods:
            errors=[]; signed=[]; actual=[]
            for o in fold_origins:
                n=min(horizon,len(x)-o);yp=_predict(x[:o],n,m,season);a=x[o:o+n]
                errors.extend(abs(a-yp));signed.extend(a-yp);actual.extend(a)
            mae=float(np.mean(errors)) if errors else np.nan
            wape=float(np.sum(errors)/np.sum(actual)) if sum(actual)>0 else np.nan
            candidates.append((m,mae,np.asarray(signed)))
            scores.append({**dict(zip(group_cols,key)),"model":m,"mae":mae,"wape":wape,"folds":len(fold_origins),"n_test":len(errors)})
        tested=[z for z in candidates if np.isfinite(z[1])]
        chosen=min(tested,key=lambda z:z[1]) if tested else ("naive",np.nan,np.array([]))
        m,_,errors=chosen;y=_predict(x,horizon,m,season)
        lo,hi=(np.quantile(errors,[.1,.9]) if len(errors)>=10 else (np.nan,np.nan))
        for p,v in zip(future,y):
            preds.append({**dict(zip(group_cols,key)),"forecast_version":f"{at.date()}_{freq}","period_start":p.start_time.date().isoformat(),
                "period_end":p.end_time.date().isoformat(),"forecast_qty":float(v),"forecast_lower_qty":max(0,float(v+lo)) if np.isfinite(lo) else None,
                "forecast_upper_qty":max(0,float(v+hi)) if np.isfinite(hi) else None,"forecast_created_at":at.isoformat(),"model":m,"history_periods":len(x),"forecast_basis":"DELIVERY" if order_date_col=="requested_delivery_date" else "ORDER_INTAKE"})
    return {"forecast":pd.DataFrame(preds),"backtest":pd.DataFrame(scores),"notes":["Rolling-origin MAE model selection, WAPE for reporting; intervals are empirical residual ranges, not guaranteed coverage.",
            "Order date forecasts order intake; lead time/desired delivery date transformation and order consumption are separate.",
            "Missing historical source periods must not be imputed as zero unless completeness confirmed. Cancellation treatment may bias historical decision-time forecasts."]}

def net_forecast(forecast,orders, *, group_cols=("item_id","customer_id","sales_channel_id","ship_to_location_id"), freq="W-MON", order_date_col="requested_delivery_date"):
    """Consume forecast with open orders by same keys+period. Only apply to delivery-demand forecast, not raw order-intake forecast."""
    f=pd.DataFrame(forecast).copy();o=pd.DataFrame(orders).copy()
    if f.empty:return f
    if f.duplicated(list(group_cols)+["period_start"]).any():raise DataError("Select one forecast version")
    f["_period"]=pd.to_datetime(f.period_start).dt.to_period(freq)
    if o.empty: f["open_order_qty"]=0
    else:
        o=o[~o.status.astype(str).str.upper().isin(["CANCELLED","CANCELED","CLOSED","COMPLETE","COMPLETED","DELIVERED"])]
        o["_period"]=pd.to_datetime(o[order_date_col]).dt.to_period(freq)
        o["open_order_qty"]=(o.order_qty-o.delivered_qty).clip(lower=0)
        f=f.merge(o.groupby(list(group_cols)+["_period"],dropna=False).open_order_qty.sum().reset_index(),on=list(group_cols)+["_period"],how="left",validate="one_to_one")
        f["open_order_qty"]=f.open_order_qty.fillna(0)
    f["unconsumed_forecast_qty"]=(f.forecast_qty-f.open_order_qty).clip(lower=0);return f.drop(columns="_period")

def forecast_demand_orders(tables, *, forecast_version, as_of, freq="W-MON", shortage_penalty_per_unit=0.0, group_cols=("item_id","customer_id","sales_channel_id","ship_to_location_id")):
    """Convert a selected DELIVERY-demand forecast into synthetic incremental order lines, after consuming confirmed demand.
    Does not mutate the source tables. Use only with delivery-period forecast (not order intake)."""
    if shortage_penalty_per_unit<0: raise DataError("Nonnegative forecast shortage penalty required")
    t=Tables(tables).as_of(as_of);f=t.frame("f_demand_forecast",["forecast_version","period_start","forecast_qty",*group_cols])
    f=f[f.forecast_version==forecast_version].copy()
    if f.empty:raise DataError("Unknown/empty forecast_version")
    if "forecast_created_at" in f and (pd.to_datetime(f.forecast_created_at)>timestamp(as_of)).any():raise DataError("Forecast not available as of decision time")
    if "forecast_basis" in f and not f.forecast_basis.eq("DELIVERY").all():raise DataError("Use DELIVERY forecasts only")
    if "forecast_basis" not in f:raise DataError("Explicit forecast_basis=DELIVERY required")
    if any(pd.isna(f[c]).any() for c in group_cols):raise DataError("Delivery forecast needs all customer/item/channel/ship-to IDs")
    orders=t.frame("f_sales_order")
    net=net_forecast(f,orders,group_cols=group_cols,freq=freq)
    contracts=t.rows("m_sales_contract",["contract_id","customer_id","item_id","sales_channel_id","contract_price","currency"])
    rows=[]
    for i,r in net.iterrows():
        q=float(r.unconsumed_forecast_qty)
        if q<=0:continue
        period=pd.Timestamp(r.period_start).to_period(freq)
        end=period.end_time.normalize()
        if end<timestamp(as_of).normalize():continue
        matched=[c for c in contracts if all(c[k]==r[k] for k in ("customer_id","item_id","sales_channel_id"))]
        if len(matched)!=1:raise DataError(f"Need one unambiguous price/contract for forecast row {i}")
        c=matched[0]
        rows.append({**{k:r[k] for k in group_cols},"sales_order_line_id":f"FORECAST:{forecast_version}:{i}","contract_id":c["contract_id"],
                     "order_qty":q,"delivered_qty":0,"order_date":str(timestamp(as_of).date()),"requested_delivery_date":str(end.date()),
                     "promised_delivery_date":str(end.date()),"unit_price":c["contract_price"],"currency":c["currency"],"status":"FORECAST",
                     "demand_type":"FORECAST","shortage_penalty_per_unit":shortage_penalty_per_unit})
    return {"synthetic_orders":pd.DataFrame(rows),"net_forecast":net,"notes":["Scenario demand only: append to a private plan copy, never post to ERP. Do not include forecast orders in actual demand intake history."]}
