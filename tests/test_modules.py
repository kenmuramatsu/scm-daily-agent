import unittest, json, tempfile
import pandas as pd
import numpy as np
from scm_compute import *

class SCMTests(unittest.TestCase):
    def setUp(self):self.t=sample_tables()
    def solve(self,t=None,**kw):
        return optimize_network(t or self.t,as_of="2026-12-17",horizon_days=10,shortage_penalty=100,late_penalty=5,**kw)
    def test_schema(self):
        self.assertEqual(len(SCHEMA),26);self.assertTrue(self.t.validate(strict=True)["ok"])
    def test_baseline(self):
        r=self.solve();self.assertEqual(r["status"],"optimal")
        self.assertAlmostEqual(r["summary"]["total_shortage"],0)
        self.assertTrue((r["resource_usage"].used<=r["resource_usage"].capacity+1e-6).all())
        self.assertTrue((r["inventory"].quantity>=0).all());self.assertLess(r["summary"]["max_constraint_violation"],1e-6)
    def test_source_shock_uses_substitute(self):
        t=Tables(self.t); c=t.data["f_resource_capacity"];c.loc[c.resource_id=="SUP1","available_capacity"]=0
        r=self.solve(t);self.assertEqual(r["status"],"optimal");self.assertIn("SRC2",set(r["purchase"].sourcing_id))
        self.assertTrue(r["production"].variant_id.str.endswith(":1").any())
        self.assertEqual(self.t.data["f_resource_capacity"].query("resource_id=='SUP1'").available_capacity.iloc[0],30)
    def test_reactor_outage(self):
        t=Tables(self.t); c=t.data["f_resource_capacity"];c.loc[c.resource_id=="REACTOR","available_capacity"]=0
        r=self.solve(t);self.assertAlmostEqual(r["summary"]["total_shortage"],90);self.assertTrue(r["production"].empty)
    def test_qualification_blocks(self):
        t=Tables(self.t);t.data["m_customer_qualification"].loc[:,"approved_route_id"]="NO_ROUTE"
        r=self.solve(t);self.assertEqual(r["summary"]["total_shortage"],90)
    def test_material_qualification_not_inferred(self):
        t=Tables(self.t);t.data["m_customer_qualification"]["approved_supplier_id"]=t.data["m_customer_qualification"]["approved_supplier_id"].astype(object);t.data["m_customer_qualification"].loc[t.data["m_customer_qualification"].item_id=="A","approved_supplier_id"]="S1"
        r=self.solve(t);self.assertAlmostEqual(r["order_service"].set_index("sales_order_line_id").loc["SOA","shortage"],40)
    def test_contract_hard_infeasible(self):
        t=Tables(self.t);t.data["m_sales_contract"]["min_supply_qty_remaining_horizon"]=1000
        r=self.solve(t);self.assertEqual(r["status"],"infeasible")
    def test_missing_capacity_fails(self):
        t=Tables(self.t);t.data["f_resource_capacity"]=t.data["f_resource_capacity"].query("resource_id!='REACTOR'")
        with self.assertRaises(DataError):self.solve(t)
    def test_wip_requires_flows(self):
        t=Tables(self.t);t.data["f_production_order"]=pd.DataFrame([{"production_order_id":"X","status":"STARTED"}])
        with self.assertRaises(DataError): self.solve(t)
    def test_reserved_fail_closed(self):
        t=Tables(self.t);t.data["f_inventory"]["reserved_qty"]=1
        with self.assertRaises(DataError):self.solve(t)
    def test_sequence(self):
        r=sequence_changeovers(self.t,resource_id="REACTOR",initial_item_id="A",objective="makespan",jobs=[{"job_id":i,"item_id":i,"processing_time":3} for i in ["A","B","C"]])
        self.assertEqual(r["summary"]["makespan_hours"],11);self.assertEqual(list(r["schedule"].item_id),["A","B","C"])
    def test_forecast(self):
        r=demand_forecast(self.t,as_of="2026-12-17",horizon=3)
        self.assertEqual(len(r["forecast"]),6);self.assertTrue((r["forecast"].forecast_qty>=0).all())
        self.assertTrue((pd.to_datetime(r["forecast"].period_start)>=pd.Timestamp("2026-12-17")).all())
        self.assertTrue((r["backtest"].folds>0).all())
    def test_forecast_order_conversion(self):
        t=Tables(self.t)
        f=demand_forecast(t,as_of="2026-12-17",order_date_col="requested_delivery_date",horizon=3)["forecast"]
        t.data["f_demand_forecast"]=f
        r=forecast_demand_orders(t,forecast_version=f.forecast_version.iloc[0],as_of="2026-12-17")
        self.assertFalse(r["synthetic_orders"].empty);self.assertTrue(r["synthetic_orders"].status.eq("FORECAST").all())
    def test_forecast_netting(self):
        f=pd.DataFrame([{"item_id":"A","customer_id":"CA","sales_channel_id":"DIRECT","ship_to_location_id":"CWH","period_start":"2026-12-22","forecast_qty":50}])
        r=net_forecast(f,self.t.data["f_sales_order"])
        self.assertAlmostEqual(r.unconsumed_forecast_qty.iloc[0],10)
    def test_statistics(self):
        r=lead_time_profile(self.t,as_of="2026-12-17")
        self.assertAlmostEqual(r["profile"].query("kind=='PROCUREMENT'")["mean"].iloc[0],3)
        y=yield_profile(self.t,target_item_id="B")
        self.assertAlmostEqual(y["profile"]["mean"].iloc[0],.975)
        a=robust_anomalies(pd.DataFrame({"d":pd.date_range("2025-01-01",periods=7),"v":[1,1,1,1,1,1,99]}),time_col="d",value_col="v",min_history=5)
        self.assertTrue(a["results"].is_anomaly.iloc[-1])
    def test_impact(self):
        r=trace_impact(self.t,item_id="R")["impact"]
        self.assertIn("CA",set(r.node_id));self.assertIn("CB",set(r.node_id))
    def test_inventory(self):
        r=inventory_projection(self.t,as_of="2026-12-17",horizon_days=3,flows=[{"date":"2026-12-18","item_id":"R","location_id":"P1","quantity":-25}])
        self.assertEqual(r["projection"].iloc[-1].shortage,5)
    def test_monte_carlo_and_safety_stock(self):
        r=monte_carlo_inventory(initial_stock=10,daily_demand_mean=6,daily_demand_std=0,purchase_receipts=[],horizon_days=2,trials=10)
        self.assertEqual(r["summary"]["stockout_probability"],1)
        r=safety_stock_bootstrap(historical_daily_demand=[10,10],lead_time_samples=[3],trials=100)
        self.assertEqual(r["summary"]["reorder_point"],30)
    def test_json_and_csv(self):
        obj=run("optimize_network",self.t,as_json=True,as_of="2026-12-17",horizon_days=6)
        json.dumps(obj,allow_nan=False)
        with tempfile.TemporaryDirectory() as path:
            self.t.to_directory(path); t=Tables.from_directory(path)
            self.assertTrue(t.validate(strict=True)["ok"])
            self.assertEqual(self.solve(t)["status"],"optimal")
if __name__=="__main__":unittest.main()
