"""Reconcile one gross delivery forecast with a complete order snapshot.

The allocation is an explanation, never an additional demand or a shipment
priority. Each invocation starts from gross quantities, even on a rerun.
"""
import numpy as np
import pandas as pd

from .schema import DataError, timestamp

KEY = ("item_id", "customer_id", "sales_channel_id", "ship_to_location_id")
CLOSED = {"CANCELLED", "CANCELED", "CLOSED", "COMPLETE", "COMPLETED", "DELIVERED", "RECEIVED"}
METRICS = ["open_order_qty", "delivered_qty", "eligible_qty", "excluded_qty",
           "consumed_qty", "consumption_rate", "unconsumed_forecast_qty",
           "excess_order_qty", "remaining_demand_qty"]
DETAIL = ["sales_order_line_id", "requested_delivery_date", "open_order_qty",
          "delivered_qty", "eligible_qty", "excluded_qty", "consumed_qty"]


def _required(frame, cols, name):
    for col in cols:
        if col not in frame or frame[col].isna().any() or frame[col].astype(str).str.strip().eq("").any():
            raise DataError(f"{name}: missing {col}")


def _amount(frame, col):
    values = pd.to_numeric(frame[col], errors="raise").astype(float)
    if not np.isfinite(values).all() or (values < 0).any():
        raise DataError(f"Invalid {col}")
    return values


def synthetic(orders):
    mask = orders.status.astype(str).str.upper().eq("FORECAST")
    if "demand_type" in orders:
        mask |= orders.demand_type.astype(str).str.upper().eq("FORECAST")
    return mask


def eligible(orders):
    if "consumes_forecast" not in orders:
        return pd.Series(True, index=orders.index)
    flags = orders.consumes_forecast.astype("string").str.lower().str.strip()
    if not flags.isin(["true", "false", "1", "0"]).all():
        raise DataError("consumes_forecast must be true/false or 1/0 for every line")
    return flags.isin(["true", "1"])


def firm_orders(orders, as_of=None):
    """Keep fulfilled quantities when an order is closed or its balance cancelled."""
    o = orders.copy()
    if as_of is not None:
        for col in ("recorded_at", "order_date"):
            if col in o:
                when = pd.to_datetime(o[col], format="mixed")
                o = o[when.isna() | (when <= timestamp(as_of))].copy()
    _required(o, ["status", "order_qty", "delivered_qty"], "f_sales_order")
    o = o.loc[~synthetic(o)].copy()
    if "sales_order_line_id" in o:
        _required(o, ["sales_order_line_id"], "f_sales_order")
        if o.sales_order_line_id.duplicated().any():
            raise DataError("Duplicate sales_order_line_id")
    ordered = _amount(o, "order_qty")
    delivered = _amount(o, "delivered_qty")
    if (delivered > ordered).any():
        raise DataError("Delivered quantity exceeds order")
    o["delivered_qty"] = delivered
    o["open_order_qty"] = (ordered - delivered).where(~o.status.astype(str).str.upper().isin(CLOSED), 0.)
    total = delivered + o.open_order_qty
    o["eligible_qty"] = total.where(eligible(o), 0.)
    o["excluded_qty"] = total - o.eligible_qty
    return o.loc[total > 0].copy()


def reconcile(forecast, orders, *, group_cols=KEY, freq="W-MON",
              order_date_col="requested_delivery_date", as_of=None,
              through=None, with_detail=False):
    """Match by delivery period. Setting through also includes order-only buckets."""
    f = pd.DataFrame(forecast).copy().reset_index(drop=True)
    o = pd.DataFrame(orders).copy()
    keys = list(group_cols)
    join = keys + ["period_start"]
    if not set(KEY).issubset(keys):
        raise DataError("Do not pool customers, items, channels or ship-to locations")
    if through is not None and as_of is None:
        raise DataError("Missing as_of for consumption window")
    if f.empty:
        f = pd.DataFrame(columns=[*join, "forecast_version", "forecast_qty"])
    _required(f, [*join, "forecast_qty"], "f_demand_forecast")
    if "forecast_version" in f and not f.empty:
        _required(f, ["forecast_version"], "f_demand_forecast")
        if f.forecast_version.nunique() != 1:
            raise DataError("Select one forecast version")
    if "forecast_basis" in f and not f.forecast_basis.fillna("").eq("DELIVERY").all():
        raise DataError("Use DELIVERY forecasts only")
    if "forecast_created_at" in f and as_of is not None:
        _required(f, ["forecast_created_at"], "f_demand_forecast")
        if (pd.to_datetime(f.forecast_created_at, format="mixed") > timestamp(as_of)).any():
            raise DataError("Forecast not available as of decision time")
    f["forecast_qty"] = _amount(f, "forecast_qty")
    f = f.drop(columns=METRICS + ["has_forecast"], errors="ignore")
    f["period_start"] = pd.to_datetime(f.period_start, format="mixed").dt.to_period(freq)
    if f.period_start.isna().any():
        raise DataError("Invalid period_start")
    if f.duplicated(join).any():
        raise DataError("Duplicate forecast key in the same period")
    f["has_forecast"] = True
    quantities = ["open_order_qty", "delivered_qty", "eligible_qty", "excluded_qty"]
    if not o.empty:
        o = firm_orders(o, as_of)
        _required(o, [*keys, order_date_col], "f_sales_order")
        o["period_start"] = pd.to_datetime(o[order_date_col], format="mixed").dt.to_period(freq)
        if o.period_start.isna().any():
            raise DataError("Invalid order period")
    if through is not None:
        lo, hi = timestamp(as_of).to_period(freq), timestamp(through).to_period(freq)
        f = f[f.period_start.between(lo, hi)]
        if not o.empty:
            o = o[o.period_start.between(lo, hi)].copy()
    if o.empty:
        f[quantities] = 0.
    else:
        totals = o.groupby(join, sort=False, observed=True)[quantities].sum().reset_index()
        f = f.merge(totals, on=join, how="outer" if through is not None else "left",
                    validate="one_to_one", sort=False)
        f[quantities] = f[quantities].fillna(0.)
    f["has_forecast"] = f.forecast_qty.notna()
    gross = f.forecast_qty.fillna(0.)
    f["consumed_qty"] = np.minimum(gross, f.eligible_qty)
    f["consumption_rate"] = f.consumed_qty / gross.where(gross > 0)
    f["unconsumed_forecast_qty"] = gross - f.consumed_qty
    f["excess_order_qty"] = (f.eligible_qty - f.consumed_qty).where(f.has_forecast)
    f["remaining_demand_qty"] = f.open_order_qty + f.unconsumed_forecast_qty
    for bound in ("lower", "upper"):
        col = "forecast_" + bound + "_qty"
        if col in f:
            f["unconsumed_" + bound + "_qty"] = (f[col] - f.eligible_qty).clip(lower=0)
    if "forecast_version" not in f:
        f["forecast_version"] = None
    detail = pd.DataFrame(columns=[*join, "forecast_version", *DETAIL])
    if with_detail and not o.empty:
        _required(o, ["sales_order_line_id"], "f_sales_order")
        line = o.merge(f[[*join, "forecast_version", "forecast_qty"]], on=join, validate="many_to_one")
        # Deterministic attribution only. The optimizer chooses service independently.
        line["_booked"] = pd.to_datetime(line["order_date"], format="mixed") if "order_date" in line else pd.NaT
        line = line.sort_values(["_booked", "sales_order_line_id"])
        prior = line.groupby(join, sort=False, observed=True).eligible_qty.cumsum() - line.eligible_qty
        line["consumed_qty"] = np.minimum(line.eligible_qty, (line.forecast_qty.fillna(0.) - prior).clip(lower=0))
        line["requested_delivery_date"] = pd.to_datetime(line[order_date_col], format="mixed").dt.strftime("%Y-%m-%d")
        detail = line[detail.columns].copy()
        detail["period_start"] = detail.period_start.dt.start_time.dt.strftime("%Y-%m-%d")
    f["period_end"] = f.period_start.dt.end_time.dt.strftime("%Y-%m-%d")
    f["period_start"] = f.period_start.dt.start_time.dt.strftime("%Y-%m-%d")
    return f.reset_index(drop=True), detail.reset_index(drop=True)
