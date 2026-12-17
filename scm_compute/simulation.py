"""Network dependency reach, inventory projection and reproducible Monte Carlo risk."""
from collections import defaultdict, deque
import numpy as np
import pandas as pd
from .schema import Tables, DataError, timestamp, number, value, latest_inventory, active
from .routes import compile_routes

def trace_impact(tables, *, item_id=None, resource_id=None, direction="downstream", max_depth=12):
    """Structural reachability, not a confirmed shortage or causal probability."""
    if (item_id is None)==(resource_id is None): raise DataError("Exactly one item_id or resource_id")
    if direction not in {"downstream","upstream"}: raise DataError("direction must be downstream/upstream")
    t=Tables(tables); graph=defaultdict(set)
    def edge(a,b):
        if direction=="downstream":graph[a].add(b)
        else:graph[b].add(a)
    op=t.rows("m_operation_material",["operation_id","item_id","flow_type"])
    for r in op:
        i=("item",r["item_id"]); p=("operation",r["operation_id"])
        edge(i,p) if str(r["flow_type"]).upper()=="INPUT" else edge(p,i)
    for r in t.rows("m_operation_dependency",["predecessor_operation_id","successor_operation_id"]):
        edge(("operation",r["predecessor_operation_id"]),("operation",r["successor_operation_id"]))
    for r in t.rows("m_operation_resource",["resource_id","operation_id"]):
        edge(("resource",r["resource_id"]),("operation",r["operation_id"]))
    for r in t.rows("f_sales_order",["item_id","customer_id","status"]):
        if active(r):edge(("item",r["item_id"]),("customer",r["customer_id"]))
    root=("item",item_id) if item_id is not None else ("resource",resource_id)
    q=deque([(root,0,[root])]);seen={root};out=[]
    while q:
        node,depth,path=q.popleft()
        if depth>=max_depth: continue
        for n in sorted(graph[node],key=str):
            if n in seen:continue
            seen.add(n);p=path+[n];q.append((n,depth+1,p))
            out.append({"node_type":n[0],"node_id":n[1],"depth":depth+1,"path":" -> ".join(f"{a}:{b}" for a,b in p)})
    return {"impact":pd.DataFrame(out),"notes":["Item-level structural reach, not site/date-specific shortage; use network scenario comparison for quantities."]}

def inventory_projection(tables, *, as_of, horizon_days, flows, include_safety_stock=True):
    """Explicit signed dated flow ledger; projected negative stock represents shortage/backlog, no imaginary actual inventory."""
    t=Tables(tables); snap=latest_inventory(t,as_of)
    flows=pd.DataFrame(flows)
    required={"date","item_id","location_id","quantity"}
    if not flows.empty and not required<=set(flows):raise DataError(f"flows require {required}")
    start=timestamp(as_of).normalize(); dates=pd.date_range(start,periods=horizon_days)
    flow=defaultdict(float); keys=set()
    for r in flows.to_dict("records"):
        dt=timestamp(r["date"]).normalize()
        if dt<start: raise DataError("Flow before as_of")
        k=(r["item_id"],r["location_id"]);keys.add(k);flow[k,dt]+=number(r,"quantity",nonnegative=False)
    inventory=defaultdict(float); expiry={}
    for r in snap.to_dict("records"):
        if str(value(r,"inventory_status","AVAILABLE")).upper() not in {"AVAILABLE","RELEASED","FREE"}:continue
        k=r["item_id"],r["location_id"];keys.add(k)
        if value(r,"expiry_date") is not None: expiry[k]=True
        inventory[k]+=number(r,"on_hand_qty")-number(r,"reserved_qty",0)
    if expiry:raise DataError("Simple projection is aggregate; expire lot-level quantities in explicit flows or use a lot-level simulator")
    safety={(r["item_id"],r["location_id"]):number(r,"safety_stock_qty",0) for r in t.rows("m_item_location",optional=True)}
    rows=[]
    for k in sorted(keys,key=str):
        q=inventory[k]
        for dt in dates:
            q+=flow[k,dt];s=safety.get(k,0) if include_safety_stock else 0
            rows.append({"item_id":k[0],"location_id":k[1],"date":dt,"net_flow":flow[k,dt],"projected_balance":q,"shortage":max(0,-q),"below_safety":q<s})
    return {"projection":pd.DataFrame(rows)}

def monte_carlo_inventory(*, initial_stock, daily_demand_mean, daily_demand_std, purchase_receipts, horizon_days=30, trials=2000, seed=42):
    """Single item/location risk, independent nonnegative Normal demand, discrete empirical receipt delays.
    purchase_receipts: list of {day, quantity, delay_samples:[0,1,...], failure_probability}.
    No reoptimization; shortages are backordered, delayed receipts may arrive beyond horizon.
    """
    if not 1<=horizon_days<=366 or not 1<=trials<=100000 or trials*horizon_days>10000000 or initial_stock<0:raise DataError("Invalid simulation size or stock")
    rng=np.random.default_rng(seed);mean=np.broadcast_to(np.asarray(daily_demand_mean,float),(horizon_days,));std=np.broadcast_to(np.asarray(daily_demand_std,float),(horizon_days,))
    if not np.isfinite(mean).all() or not np.isfinite(std).all() or (mean<0).any() or (std<0).any():raise DataError("Invalid demand distribution")
    demand=np.maximum(0,rng.normal(mean,std,size=(trials,horizon_days))); receipts=np.zeros_like(demand)
    for r in purchase_receipts:
        d=number(r,"day");q=number(r,"quantity");p=number(r,"failure_probability",0)
        delay=np.asarray(r["delay_samples"],float)
        if d!=int(d) or p>1 or not len(delay) or not np.isfinite(delay).all() or (delay<0).any() or (delay!=np.floor(delay)).any():raise DataError("Invalid receipt risk parameters")
        days=int(d)+rng.choice(delay.astype(int),size=trials);idx=np.flatnonzero((days<horizon_days)&(rng.random(trials)>=p))
        np.add.at(receipts,(idx,days[idx]),q)
    b=initial_stock+np.cumsum(receipts-demand,axis=1); shortage=np.maximum(-b,0); max_short=shortage.max(axis=1)
    return {"summary":{"trials":trials,"seed":seed,"stockout_probability":float(np.mean(max_short>0)),"mean_peak_backorder":float(max_short.mean()),"p95_peak_backorder":float(np.quantile(max_short,.95))},
            "daily":pd.DataFrame({"day":np.arange(horizon_days),"p05_balance":np.quantile(b,.05,axis=0),"p50_balance":np.quantile(b,.5,axis=0),"p95_balance":np.quantile(b,.95,axis=0),"stockout_probability":np.mean(b<0,axis=0)}),
            "notes":["Independent draws, not a calibrated joint supplier/customer risk model. Demand is clipped Normal; use empirical distributions for intermittent demand."]}

def compare_scenarios(tables, *, scenarios, as_of, horizon_days=14, **options):
    """Run independent baseline and shock MILPs using explicit table patches, never mutates input."""
    from .optimization import optimize_network
    out={};summary=[]
    for s in [{"name":"baseline","patches":[]}]+list(scenarios):
        t=Tables(tables)
        if s["name"] in out:raise DataError("Duplicate scenario name")
        for p in s["patches"]:
            d=t.frame(p["table"]).copy();mask=pd.Series(True,index=d.index)
            if not p["where"]:raise DataError("Scenario patch requires explicit where")
            for k,v in p["where"].items():mask &= d[k].eq(v)
            if not mask.any():raise DataError(f"Patch matched no rows: {p}")
            for k,v in p["set"].items():
                if k not in d:raise DataError(f"Patch references unknown column {k}")
                d.loc[mask,k]=v
            t.data[p["table"]]=d
        result=optimize_network(t,as_of=as_of,horizon_days=horizon_days,**options)
        out[s["name"]]=result;summary.append({"scenario":s["name"],"status":result["status"],**result.get("summary",{})})
    return {"summary":pd.DataFrame(summary),"scenarios":out}
