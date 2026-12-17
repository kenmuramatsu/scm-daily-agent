"""Daily derived tables. Every scenario consumes exactly one gross forecast."""
from math import isclose

import pandas as pd

from scm_compute.consumption import KEY, DETAIL, METRICS, reconcile, synthetic
from scm_compute.schema import jsonable
from .iohub import check, export, plus, records

GRAIN = ["customer_id", "item_id", "sales_channel_id", "ship_to_location_id", "period_start"]
IDENTITY = ["as_of", "forecast_version", *GRAIN, "period_end"]
SUMMARY = [*IDENTITY, "has_forecast", "silver_forecast_qty", "forecast_qty", *METRICS,
           "silver_unconsumed_qty", "prior_consumed_qty", "prior_unconsumed_qty",
           "stat_forecast_qty", "stat_unconsumed_qty", "in_horizon"]
LINES = [*IDENTITY, *DETAIL]


def snapshot(t, day, end, freq, detail=False):
    return reconcile(t.frame("f_demand_forecast"), t.frame("f_sales_order"), as_of=day,
                     through=end, freq=freq, with_detail=detail)


def consumption_ledger(previous, silver, scenario, day, cfg, diagnostics):
    """Prior and Silver are before external assumptions, scenario is after."""
    freq = cfg["forecast_freq"]
    end = plus(day, cfg["horizon_days"] - 1)
    prior, _ = snapshot(previous, plus(day, -1), end, freq)
    base, _ = snapshot(silver, day, end, freq)
    net, lines = snapshot(scenario, day, end, freq, True)
    net = net.merge(base[GRAIN + ["forecast_qty", "unconsumed_forecast_qty"]].rename(
        columns={"forecast_qty": "silver_forecast_qty", "unconsumed_forecast_qty": "silver_unconsumed_qty"}),
        on=GRAIN, how="left", validate="one_to_one")
    # Never compare consumption across versions or treat an absent forecast as zero.
    prior = prior.loc[prior.has_forecast, GRAIN + ["forecast_version", "consumed_qty", "unconsumed_forecast_qty"]]
    net = net.merge(prior.rename(columns={"consumed_qty": "prior_consumed_qty",
                                         "unconsumed_forecast_qty": "prior_unconsumed_qty"}),
                    on=GRAIN + ["forecast_version"], how="left", validate="one_to_one")
    stats = pd.DataFrame(diagnostics.get("forecast", {}).get("forecast", []))
    if not stats.empty:
        net = net.merge(stats[GRAIN + ["forecast_qty", "unconsumed_forecast_qty"]].rename(
            columns={"forecast_qty": "stat_forecast_qty", "unconsumed_forecast_qty": "stat_unconsumed_qty"}),
            on=GRAIN, how="left", validate="one_to_one")
    else:
        net[["stat_forecast_qty", "stat_unconsumed_qty"]] = None
    net["as_of"] = lines["as_of"] = day
    net["in_horizon"] = net.period_end <= end
    lines = lines.merge(net[GRAIN + ["period_end"]], on=GRAIN, how="left", validate="many_to_one")
    return (net[SUMMARY].sort_values(GRAIN), lines[LINES].sort_values(GRAIN + ["sales_order_line_id"]))


def highlights(net, parties, products, limit=15):
    rows = net[net.in_horizon].sort_values(["remaining_demand_qty", *GRAIN], ascending=[False]+[True]*len(GRAIN))
    top = jsonable(rows.head(limit))
    for r in top:
        r["customer"] = parties.get(r["customer_id"]) or r["customer_id"]
        r["product"] = products.get(r["item_id"]) or r["item_id"]
    return {"rows": top, "count": len(rows), "outside_horizon": len(net) - len(rows)}


def write_ledger(out, net, lines):
    for name, table in [("f_forecast_consumption", net), ("f_forecast_consumption_detail", lines)]:
        export(out / (name + ".csv"), jsonable(table), list(table.columns))


def verify_consumption(dest, t, day, cfg):
    """Rebuild from non-synthetic orders, compare CSV and actual optimizer inputs."""
    end = plus(day, cfg["horizon_days"] - 1)
    expected, details = snapshot(t, day, end, cfg["forecast_freq"], True)

    def compare(name, table, extra_key, numeric):
        def key(r):
            return tuple(str(r.get(k) if r.get(k) is not None else "") for k in GRAIN + extra_key)
        actual = records(dest / (name + ".csv"))
        lookup = {key(r): r for r in actual}
        check(len(actual) == len(lookup) == len(table), name + " 行数不一致")
        for r in jsonable(table):
            row = lookup.get(key(r))
            check(row is not None and row["as_of"] == day and
                  row["forecast_version"] == str(r["forecast_version"] or ""), name + " キー不一致")
            for col in numeric:
                ok = (row[col] == "" if r[col] is None else
                      row[col] != "" and isclose(float(row[col]), r[col], abs_tol=1e-7))
                check(ok, name + " 数量不一致 " + col)
    compare("f_forecast_consumption", expected, [], ["forecast_qty", *METRICS])
    compare("f_forecast_consumption_detail", details, ["sales_order_line_id"], DETAIL[2:])
    # One residual per bucket. Verify that no delivered quantity re-enters the plan.
    residual = {}
    def close(a, b):
        return isclose(a, b, abs_tol=1e-7)
    for r in jsonable(expected):
        check(close((r["forecast_qty"] or 0), r["consumed_qty"] + r["unconsumed_forecast_qty"])
              and close(r["remaining_demand_qty"], r["open_order_qty"] + r["unconsumed_forecast_qty"]),
              "予測消込の数量保存エラー")
        if r["unconsumed_forecast_qty"] > 0 and r["period_end"] <= end:
            residual[tuple(r[k] for k in KEY) + (r["period_end"],)] = r["unconsumed_forecast_qty"]
    orders = t.frame("f_sales_order")
    for r in orders[synthetic(orders)].to_dict("records"):
        due = str(r["promised_delivery_date"])[:10]
        if due > end:
            continue
        key = tuple(r[k] for k in KEY) + (due,)
        check(key in residual and isclose(float(r["order_qty"]), residual.pop(key), abs_tol=1e-7)
              and float(r["delivered_qty"]) == 0, "追加予測の重複又は数量不一致")
    check(not residual, "未消込予測を計画に未反映")
    return len(expected)


def statistical_forecast(t, day, cfg):
    """Full-period gross forecast plus the incremental quantity still unbooked."""
    from scm_compute import demand_forecast
    freq = cfg["forecast_freq"]
    periods = len(pd.period_range(day, plus(day, cfg["horizon_days"]-1), freq=freq))
    return demand_forecast(t, as_of=day, horizon=periods, freq=freq,
                           season=7 if freq == "D" else 4, order_date_col="requested_delivery_date")


def customer_preview(org, day, customer_id):
    """Read an individual customer's sealed Silver snapshot without running the MILP."""
    from .iohub import read, ready, load_silver
    check(customer_id and customer_id.strip(), "顧客IDを --customer で指定してください")
    cfg = read(org / "company.json")
    folder = org / "inputs" / day
    ready(folder, day, cfg)
    t = load_silver(folder, day, cfg)
    for name in ("f_sales_order", "f_demand_forecast"):
        df = t.frame(name)
        t.data[name] = df[df.customer_id.eq(customer_id)].copy()
    check(any(len(t.frame(k)) for k in ("f_sales_order", "f_demand_forecast")), "顧客IDに対応する予測・受注なし")
    end = plus(day, cfg["horizon_days"]-1)
    plan, lines = snapshot(t, day, end, cfg["forecast_freq"], True)
    model = statistical_forecast(t, day, cfg)
    return dict(as_of=day, customer_id=customer_id, unit=cfg["uom"], horizon_end=end,
                silver_before_external=plan, order_detail=lines, statistical_comparison=model,
                note="外部補正前。統計予測は比較用。追加需要は未消込予測のみ。受注残との合計が残需要。")
