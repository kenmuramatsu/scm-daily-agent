"""Statistical estimation and robust exception detection. No causal claims from correlation."""
import numpy as np
import pandas as pd
from .schema import Tables, DataError, value, timestamp

def lead_time_profile(tables, *, as_of=None, min_samples=5):
    """PO order->receipt, manufacturing actual start->end. Right-censored open orders excluded."""
    t=Tables(tables); rec=[]
    po=t.frame("f_purchase_order",["purchase_order_line_id","sourcing_id","order_date"])
    ev=t.frame("f_execution_event",["order_id","event_type","event_at"])
    if as_of is not None: ev=ev[pd.to_datetime(ev.event_at)<=timestamp(as_of)]
    receipts=ev[ev.event_type.astype(str).str.upper().isin(["RECEIPT","PURCHASE_RECEIPT","GOODS_RECEIPT"])].copy()
    if not receipts.empty:
        receipts["event_at"]=pd.to_datetime(receipts.event_at)
        # Fulfillment completion (last observed receipt), only closed PO.
        dates=receipts.groupby("order_id").event_at.max()
        for r in po.to_dict("records"):
            if str(value(r,"status","OPEN")).upper() not in {"RECEIVED","COMPLETE","COMPLETED","CLOSED"}: continue
            if value(r,"received_qty",0)<value(r,"order_qty",float("inf")): continue
            if r["purchase_order_line_id"] in dates:
                a=timestamp(r["order_date"]); b=dates[r["purchase_order_line_id"]]
                if b>=a: rec.append(("PROCUREMENT",r["sourcing_id"],(b-a).total_seconds()/86400))
    ops=t.frame("f_production_operation",["operation_id","actual_start_at","actual_end_at"])
    for r in ops.to_dict("records"):
        a=value(r,"actual_start_at");b=value(r,"actual_end_at")
        if a is not None and b is not None and timestamp(b)>=timestamp(a) and (as_of is None or timestamp(b)<=timestamp(as_of)):
            rec.append(("OPERATION",r["operation_id"],(timestamp(b)-timestamp(a)).total_seconds()/86400))
    data=pd.DataFrame(rec,columns=["kind","target_id","lead_days"])
    return {"observations":data,"profile":_profile(data,"lead_days",["kind","target_id"],min_samples),
            "notes":["Completed records only: censoring/selection bias possible; do not automatically overwrite lead-time masters.",
                     "Procurement lead time here includes transportation; do not add lane lead time again."]}

def _profile(df,col,groups,min_samples):
    out=[]
    if df.empty:return pd.DataFrame(columns=groups+["n","mean","std","p50","p90","p95","adequate_sample"])
    for key,g in df.groupby(groups,dropna=False):
        x=g[col].to_numpy(float); key=key if isinstance(key,tuple) else (key,)
        out.append({**dict(zip(groups,key)),"n":len(x),"mean":float(x.mean()),"std":float(x.std(ddof=1)) if len(x)>1 else np.nan,
                    "p50":float(np.quantile(x,.5)),"p90":float(np.quantile(x,.9)),"p95":float(np.quantile(x,.95)),"adequate_sample":len(x)>=min_samples})
    return pd.DataFrame(out)

def yield_profile(tables, *, target_item_id, as_of=None,min_samples=5):
    """Measured target-output vs total input mass for completed operations, same normalized mass UOM only."""
    t=Tables(tables); d=t.frame("f_execution_event",["operation_id","order_id","event_type","event_at","item_id","quantity"])
    d=d.copy()
    if as_of is not None:d=d[pd.to_datetime(d.event_at)<=timestamp(as_of)]
    d=d[d.order_id.notna()&d.operation_id.notna()]
    if d.empty:return {"profile":pd.DataFrame(),"observations":pd.DataFrame()}
    d["event_type"]=d.event_type.astype(str).str.upper()
    samples=[]
    for (op,oid),g in d.groupby(["operation_id","order_id"]):
        if "OPERATION_COMPLETE" not in set(g.event_type): continue
        inp=g[g.event_type.isin(["CONSUME","MATERIAL_CONSUMPTION"])].quantity.sum()
        out=g[g.event_type.isin(["PRODUCE","PRODUCTION_OUTPUT"]) & (g.item_id==target_item_id)].quantity.sum()
        if inp>0: samples.append({"operation_id":op,"order_id":oid,"yield_ratio":out/inp})
    df=pd.DataFrame(samples)
    return {"observations":df,"profile":_profile(df,"yield_ratio",["operation_id"],min_samples),"notes":["All input/output quantities must share a mass unit. Target-output fraction, not reaction efficiency or total mass balance."]}

def robust_anomalies(data, *, value_col, time_col, group_cols=(), window=12, threshold=3.5, min_history=5):
    """Rolling causal median/MAD outlier score; prior observations only."""
    if window<min_history or min_history<2 or threshold<=0: raise DataError("Invalid anomaly parameters")
    d=pd.DataFrame(data).copy();d[time_col]=pd.to_datetime(d[time_col]);d=d.sort_values(list(group_cols)+[time_col])
    d[value_col]=pd.to_numeric(d[value_col],errors="raise")
    if not np.isfinite(d[value_col]).all(): raise DataError("Anomaly series contains nonfinite values")
    if d.duplicated(list(group_cols)+[time_col]).any(): raise DataError("Aggregate duplicate group/timestamp before anomaly detection")
    parts=[]
    groups=d.groupby(list(group_cols),dropna=False) if group_cols else [(None,d)]
    for _,g in groups:
        g=g.copy();h=g[value_col].shift(1).rolling(window,min_periods=min_history)
        median=h.median();mad=h.apply(lambda a:np.nanmedian(np.abs(a-np.nanmedian(a))),raw=True)
        diff=g[value_col]-median; score=diff/(1.4826*mad.replace(0,np.nan))
        g["baseline_median"]=median;g["robust_z"]=score
        g["is_anomaly"]=(score.abs()>threshold)|((mad==0)&(diff!=0))
        g["history_sufficient"]=median.notna(); parts.append(g)
    return {"results":pd.concat(parts,ignore_index=True) if parts else d}

def safety_stock_bootstrap(*, historical_daily_demand, lead_time_samples, cycle_service_level=.95, trials=10000, seed=42):
    """Empirical resampling of lead-time demand, independent daily demand and lead time.
    Returns reorder point and safety stock for continuous review (cycle service, not fill rate)."""
    x=np.asarray(historical_daily_demand,float);l=np.asarray(lead_time_samples,float)
    if not len(x) or not len(l) or not np.isfinite(x).all() or not np.isfinite(l).all() or (x<0).any() or (l<0).any() or not 0<cycle_service_level<1 or not 1<=trials<=100000:raise DataError("Invalid bootstrap inputs")
    days=np.ceil(l).astype(int)
    if max(days)*trials>10000000:raise DataError("Simulation exceeds allocation limit")
    rng=np.random.default_rng(seed);duration=rng.choice(days,size=trials)
    draws=rng.choice(x,size=(trials,max(days)))
    total=(draws*(np.arange(max(days))[None,:]<duration[:,None])).sum(axis=1)
    avg=float(total.mean());rop=float(np.quantile(total,cycle_service_level,method="higher"))
    return {"summary":{"cycle_service_level":cycle_service_level,"reorder_point":rop,"safety_stock":max(0,rop-avg),"mean_lead_time_demand":avg,"empirical_service":float(np.mean(total<=rop)),"trials":trials,"seed":seed},"notes":["IID daily demand and independent empirical lead time; continuous review only. Validate on holdout; not fill rate."]}
