import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from agent.consumption import customer_preview, consumption_ledger, verify_consumption, write_ledger
from agent.iohub import company, load_silver, read
from agent.pipeline import diagnostic
from agent.plan import prepare
from agent.signals import detect, external_event
from scm_compute import DataError, Tables, demand_forecast, net_forecast
from scm_compute.consumption import KEY, reconcile

DAY = "2026-12-17"
DUE = "2026-12-24"
IDS = dict(customer_id="CA", item_id="A", ship_to_location_id="CWH", sales_channel_id="DIRECT")


def forecast(**values):
    return dict(dict(IDS, forecast_version="FC1", period_start=DUE, forecast_qty=100,
                     forecast_basis="DELIVERY", forecast_created_at="2026-12-14"), **values)


def order(line="01", q=60, **values):
    return dict(dict(IDS, sales_order_line_id=line, requested_delivery_date=DUE,
                     order_date="2026-12-15", order_qty=q, delivered_qty=0, status="OPEN"), **values)


def net(*orders):
    return net_forecast([forecast()], list(orders), freq="D", as_of=DAY).iloc[0]


class Consumption(unittest.TestCase):
    def test_partial_delivery_does_not_reopen_forecast(self):
        a, b = net(order()), net(order(delivered_qty=25))
        self.assertEqual(a.unconsumed_forecast_qty, b.unconsumed_forecast_qty)
        self.assertEqual((b.consumed_qty, b.open_order_qty, b.remaining_demand_qty), (60, 35, 75))
        self.assertAlmostEqual(b.consumption_rate, .6)
        full = net(order(status="DELIVERED", delivered_qty=60))
        self.assertEqual((full.consumed_qty, full.remaining_demand_qty), (60, 40))

    def test_cancellation_retains_only_deliveries(self):
        self.assertEqual(net(order(status="CANCELED")).remaining_demand_qty, 100)
        partial = net(order(status="CANCELLED", delivered_qty=25))
        self.assertEqual((partial.open_order_qty, partial.unconsumed_forecast_qty), (0, 75))

    def test_keys_and_dates_isolated(self):
        for field in (*KEY, "requested_delivery_date"):
            with self.subTest(field=field):
                other = order(**{field: "2026-12-25" if field=="requested_delivery_date" else "other"})
                self.assertEqual(net(other).consumed_qty, 0)

    def test_excluded_orders_are_additive_and_synthetics_are_ignored(self):
        r = net(order(consumes_forecast=True), order("02", 20, consumes_forecast=False),
                order("03", 20, status="FORECAST"), order("04", 20, demand_type="FORECAST"))
        self.assertEqual((r.consumed_qty, r.excluded_qty, r.open_order_qty, r.remaining_demand_qty), (60,20,80,120))

    def test_past_decision_only(self):
        self.assertEqual(net(order(order_date="2026-12-18"), order("2", recorded_at="2026-12-18")).consumed_qty, 0)
        with self.assertRaises(DataError):
            net_forecast([forecast(forecast_created_at="2026-12-18")], [], as_of=DAY)

    def test_overrun_and_no_forecast(self):
        data = [order("2", 70),order("1", 40),order("3", 8, customer_id="CB")]
        s, d = reconcile([forecast()],data,freq="D",as_of=DAY,through=DUE,with_detail=True)
        a,b = s.set_index("customer_id").loc[["CA","CB"]].to_dict("records")
        self.assertEqual((a["excess_order_qty"], a["remaining_demand_qty"], a["consumption_rate"]), (10, 110, 1))
        self.assertFalse(b["has_forecast"])
        self.assertTrue(pd.isna(b["forecast_qty"]))
        self.assertEqual(b["remaining_demand_qty"],8)
        self.assertEqual(d.set_index("sales_order_line_id").consumed_qty.to_dict(),{"1":40,"2":60,"3":0})
        self.assertEqual(net().remaining_demand_qty, 100)
        zero = net_forecast([forecast(forecast_qty=0)],data,freq="D").iloc[0]
        self.assertTrue(pd.isna(zero.consumption_rate))
        self.assertEqual(zero.excess_order_qty,110)

    def test_bad_input(self):
        for f,o in [([forecast(),forecast(period_start="2026-12-25")],[]),
                    ([forecast(),forecast(item_id="B",forecast_version="FC2")],[]),
                    ([forecast(forecast_basis="ORDER_INTAKE")],[]),([forecast(forecast_qty=-1)],[]),
                    ([forecast()],[order(),order()]),([forecast()],[order(delivered_qty=61)]),
                    ([forecast()],[order(consumes_forecast="unknown")]),([forecast()],[order(customer_id=None)])]:
            with self.subTest(f=f,o=o),self.assertRaises(DataError):
                net_forecast(f,o,freq="W-MON",as_of=DAY)

    def test_week_and_idempotence(self):
        rows = [order(requested_delivery_date="2026-12-28"),order("2",requested_delivery_date="2026-12-29")]
        one = net_forecast([forecast()],rows)
        two = net_forecast(one,rows)
        self.assertEqual((one.period_start[0],one.period_end[0]),("2026-12-22","2026-12-28"))
        self.assertEqual(two.unconsumed_forecast_qty[0],40)

    def test_customer_model_uses_gross_history_and_consumes_bookings(self):
        data = [order("h",100,status="CLOSED",delivered_qty=100,requested_delivery_date="2026-12-16"),
                order("x",900,requested_delivery_date="2026-12-16",consumes_forecast=False),
                order("y",400,requested_delivery_date="2026-12-16",demand_type="FORECAST"),order("a",40,requested_delivery_date=DAY),
                order("b",80,customer_id="CB",requested_delivery_date=DAY)]
        result = demand_forecast({"f_sales_order":pd.DataFrame([{"consumes_forecast":True, **r} for r in data])},
                                 as_of=DAY, horizon=1, freq="D", order_date_col="requested_delivery_date")
        r = result["forecast"].iloc[0]
        self.assertEqual((r.forecast_qty,r.consumed_qty,r.unconsumed_forecast_qty,r.remaining_demand_qty),(100,40,60,100))


class AgentConsumption(unittest.TestCase):
    def setUp(self):
        org = company("demo")
        self.cfg, self.policy = read(org/"company.json"),read(org/"policy.json")
        self.t = load_silver(org/"inputs"/DAY,DAY,self.cfg)

    def test_customer_preview(self):
        result = customer_preview(company("demo"), DAY, "CA")
        self.assertEqual(set(result["silver_before_external"].customer_id), {"CA"})
        self.assertEqual(result["silver_before_external"].unconsumed_forecast_qty.iloc[0], 0)
        stat = result["statistical_comparison"]["forecast"]
        self.assertEqual(set(stat.customer_id), {"CA"})
        self.assertEqual(stat.loc[stat.period_start==DUE, "unconsumed_forecast_qty"].iloc[0], 10)
        with self.assertRaises(ValueError):
            customer_preview(company("demo"), DAY, "UNKNOWN")

    def test_no_forecast_is_firm_only(self):
        t = self.t
        t.data["f_demand_forecast"] = t.frame("f_demand_forecast").iloc[:0]
        prepared,_ = prepare(t,self.cfg,self.policy,DAY,[])
        self.assertFalse(prepared.frame("f_sales_order").status.eq("FORECAST").any())
        s,d = consumption_ledger(t,t,t,DAY,self.cfg,diagnostic(t,DAY,self.cfg))
        self.assertEqual((len(s),len(d),s.remaining_demand_qty.sum()),(2,2,100))
        self.assertTrue(s.forecast_qty.isna().all())
        self.assertEqual(s.unconsumed_forecast_qty.sum(),0)

    def test_version_change_and_verifier(self):
        t, prior = self.t, Tables(self.t)
        f = t.frame("f_demand_forecast")
        f.loc[f.customer_id=="CA","forecast_qty"]=55
        prior.data["f_demand_forecast"]["forecast_version"]="OLD"
        net,lines = consumption_ledger(prior,t,t,DAY,self.cfg,{})
        self.assertTrue(net.prior_consumed_qty.isna().all())
        prepared,_ = prepare(t,self.cfg,self.policy,DAY,[])
        sales=prepared.frame("f_sales_order")
        self.assertEqual(sales.loc[sales.status=="FORECAST","order_qty"].tolist(), [15])
        with TemporaryDirectory() as folder:
            write_ledger(Path(folder),net,lines)
            self.assertEqual(verify_consumption(Path(folder),prepared,DAY,self.cfg),2)
            sales.loc[sales.status=="FORECAST","order_qty"]=55
            with self.assertRaisesRegex(ValueError,"追加予測"):
                verify_consumption(Path(folder),prepared,DAY,self.cfg)

    def test_open_week_detected_and_shocked(self):
        t = self.t
        f = t.frame("f_demand_forecast")
        f["period_start"]="2026-12-15"
        old=Tables(t)
        f.loc[f.customer_id=="CA","forecast_qty"]=45
        self.assertTrue(any(x["table"]=="f_demand_forecast" for x in detect(old,t,DAY,10,"W-MON")))
        watch=next(x for x in read(company("demo")/"watch.json")["watches"] if x["id"]=="W3")
        article=dict(title="試算",url="https://example.invalid",published=DAY,evidence="試算")
        _,note=external_event(t,DAY,10,watch,article,[],set(),"W-MON")
        self.assertIsNone(note)
        self.assertEqual(f.loc[f.customer_id=="CA","forecast_qty"].iloc[0],54)
