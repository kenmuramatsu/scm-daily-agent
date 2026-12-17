"""Daily network MILP, provenance-aware route/site qualification, exact small changeover sequencing."""
from collections import defaultdict
from itertools import permutations
import math
import pandas as pd
from .schema import Tables, DataError, value, number, approved, active, timestamp, latest_inventory
from .routes import compile_routes
from .model import Model

def add(row,i,q): row[i]+=q

def optimize_network(tables, *, as_of, horizon_days=14, shortage_penalty=1000.0, late_penalty=0.0,
                     require_qualification=True, time_limit=60, mip_gap=0.0, fixed_flows=None, fixed_resource_usage=None,
                     max_variables=300000, allow_unallocated_reserved=False):
    """Minimize controllable costs - sales revenue + unmet and late penalties. Currency/base UOM must be normalized.
    New batches/sourcing/shipments; daily bucket, no stochasticity, no exact intra-day sequencing.
    """
    if not 2<=horizon_days<=366: raise DataError("horizon_days must be 2..366")
    if shortage_penalty<0 or late_penalty<0: raise DataError("Penalties must be nonnegative")
    t=Tables(tables).as_of(as_of); start=timestamp(as_of).normalize(); H=horizon_days
    for name,df in t.data.items():
        if name.startswith("m_") and "valid_to" in df:
            exp=pd.to_datetime(df.valid_to)
            if ((exp>start)&(exp<start+pd.Timedelta(days=H))).any():
                raise DataError(f"{name}: master validity changes within horizon; split horizon or time-expand the master")
    check=t.validate()
    if not check["ok"]: raise DataError("; ".join(check["errors"]))
    day=lambda v: (timestamp(v).normalize()-start).days
    date=lambda d: (start+pd.Timedelta(days=d)).date().isoformat()
    items={r["item_id"]:r for r in t.rows("m_item",["item_id"])}
    locs={(r["item_id"],r["location_id"]):r for r in t.rows("m_item_location",["item_id","location_id"])}
    routes=compile_routes(t); route_byid={r["route_id"]:r for r in routes}
    suppliers=[r for r in t.rows("m_sourcing_option",["sourcing_id","item_id","destination_location_id","procurement_lead_time","unit_price","approval_status"]) if approved(r)]
    lanes={r["lane_id"]:r for r in t.rows("m_transport_lane",["lane_id","origin_location_id","destination_location_id","transit_lead_time"])}
    source_byid={r["sourcing_id"]:r for r in suppliers}
    resource={r["resource_id"]:r for r in t.rows("m_resource",["resource_id"])}
    capacity={}; usage=defaultdict(lambda:defaultdict(float)); fixed_use=defaultdict(float)
    for r in t.rows("f_resource_capacity",["resource_id","period_start","available_capacity"]):
        d=day(r["period_start"])
        if 0<=d<H:
            if value(r,"period_end") and timestamp(r["period_end"])-timestamp(r["period_start"])!=pd.Timedelta(days=1):
                raise DataError("Capacity must be one day per row, interval [start,end)")
            k=(r["resource_id"],d)
            if k in capacity: raise DataError(f"Duplicate daily capacity {k}")
            # available_capacity is gross; subtract separately reported maintenance.
            cap=number(r,"available_capacity")-number(r,"maintenance_capacity_loss",0)
            if cap<0: raise DataError(f"Negative net capacity {k}")
            if str(value(r,"capacity_status","OPEN")).upper() in {"DOWN","CLOSED","OFFLINE"}: cap=0
            capacity[k]=cap
    def use(rid,d,i,amount):
        if rid not in resource: raise DataError(f"Unknown resource {rid}")
        if (rid,d) not in capacity: raise DataError(f"Missing capacity {rid} on {date(d)}")
        usage[rid,d][i]+=amount
    qualifiers=t.rows("m_customer_qualification",["customer_id","item_id","approval_status"])
    costs=t.rows("m_cost_rate",["cost_target_type","cost_target_id","cost_type","cost_behavior","cost_basis","unit_cost"])
    currencies=set()
    for name in ["m_sourcing_option","m_transport_lane","m_cost_rate","f_sales_order","f_purchase_order","m_sales_contract"]:
        for r in t.rows(name,optional=True):
            if value(r,"currency"): currencies.add(r["currency"])
    if len(currencies)>1: raise DataError("Convert currencies to one reporting currency before optimization")
    def cost(typ,key,basis):
        return sum(number(r,"unit_cost") for r in costs if str(r["cost_target_type"]).upper()==typ and r["cost_target_id"]==key and str(r["cost_behavior"]).upper()=="VARIABLE" and str(r["cost_basis"]).upper()==basis)
    def capacity_use_source(r,i,d):
        rid=value(r,"capacity_resource_id")
        if rid: use(rid,d,i,1)
        if value(r,"transport_lane_id"):
            lane=lanes[r["transport_lane_id"]]
            rid=value(lane,"capacity_resource_id")
            if rid: use(rid,d+math.ceil(number(r,"procurement_lead_time")),i,1)
    def lead(r):
        return math.ceil(number(r,"procurement_lead_time"))+(math.ceil(number(lanes[r["transport_lane_id"]],"transit_lead_time")) if value(r,"transport_lane_id") else 0)
    # Pool tags = origin manufacturing site + approved route + initial lot identifier.
    # A known route is preserved across transfers. Input sourcing genealogy is intentionally not inferred.
    tags=defaultdict(set); tag_expiry={}; initial=defaultdict(float); fixed=defaultdict(float)
    audit=[]; warnings=[]; unavailable=defaultdict(float)
    recognized={("ROUTE","BATCH"),("OPERATION","BATCH"),("RESOURCE","UNIT"),("ITEM","UNIT_DAY"),("ITEM","DISPOSAL_UNIT")}
    for r in costs:
        if str(r["cost_behavior"]).upper()=="VARIABLE" and (str(r["cost_target_type"]).upper(),str(r["cost_basis"]).upper()) not in recognized:
            warnings.append(f"Unsupported variable cost basis excluded: {r.get('cost_rate_id')}")
    model=Model(); balance=defaultdict(lambda:defaultdict(float)); inputs=defaultdict(lambda:defaultdict(float))
    index={}
    def pool(item,loc,tag):
        if (item,loc) not in locs: raise DataError(f"Missing m_item_location {(item,loc)}")
        if item not in items: raise DataError(f"Unknown item {item}")
        tags[item].add(tag);return (item,loc,tag)
    def tag_route(rid,loc): return ("ROUTE",loc,rid)
    for r in latest_inventory(t,as_of).to_dict("records"):
        status=str(value(r,"inventory_status","AVAILABLE")).upper()
        reserved=number(r,"reserved_qty",0); onhand=number(r,"on_hand_qty")
        if reserved>onhand: raise DataError("Reserved stock exceeds on-hand")
        if reserved>0 and not allow_unallocated_reserved:
            raise DataError("Reserved inventory: reconcile order-level allocations before planning, or explicitly set allow_unallocated_reserved=True")
        unavailable[r["item_id"],r["location_id"]]+=onhand if status not in {"AVAILABLE","RELEASED","FREE"} else reserved
        if status not in {"AVAILABLE","RELEASED","FREE"}: continue
        qty=onhand-reserved
        if qty<0: raise DataError("Reserved stock exceeds on-hand")
        if qty==0: continue
        expiry=value(r,"expiry_date"); tag=("LOT",value(r,"origin_location_id",route_byid.get(value(r,"route_id"),{}).get("location_id")),value(r,"route_id"),str(value(r,"lot_id",f"row{len(initial)}")),r["item_id"])
        if expiry is not None:
            tag_expiry[tag]=day(expiry)
            if day(expiry)<=0: continue
        initial[pool(r["item_id"],r["location_id"],tag)]+=qty
    for r in routes:
        for typ,it,lo,d,q in r["flows"]:
            if typ in {"OUTPUT","WASTE"}:
                if number(items[it],"shelf_life_days",H+1)<H:
                    raise DataError(f"Item {it}: new output shelf life shorter than horizon; lot cohort planner required")
                pool(it,lo,tag_route(r["route_id"],r["location_id"]))
    for r in suppliers:
        it=r["item_id"]
        if number(items[it],"shelf_life_days",H+1)<H: raise DataError(f"Item {it}: procurement shelf life requires cohort model")
        pool(it,r["destination_location_id"],("SOURCE",value(r,"source_location_id"),None,r["sourcing_id"]))
    # Fixed outstanding receipts: no duplicate charge for sunk PO costs.
    for r in t.rows("f_purchase_order",["sourcing_id","item_id","order_qty","received_qty","expected_arrival_date"],optional=True):
        if not active(r): continue
        q=number(r,"order_qty")-number(r,"received_qty")
        if q<0: raise DataError("PO received quantity exceeds order")
        if q==0: continue
        if r["sourcing_id"] not in source_byid: raise DataError("Open PO references unapproved/unknown sourcing option")
        sr=source_byid[r["sourcing_id"]]; d=day(r["expected_arrival_date"])
        if d<0: raise DataError("Overdue open PO: refresh arrival date")
        if d<H:
            p=pool(r["item_id"],sr["destination_location_id"],("SOURCE",value(sr,"source_location_id"),None,sr["sourcing_id"]))
            fixed[p,d]+=q; audit.append({"type":"existing_purchase_receipt","date":date(d),"item_id":r["item_id"],"qty":q})
    # Existing transfers and WIP need explicit remaining flows and reserved capacity, with provenance.
    pending=[r for n in ("f_production_order","f_production_operation","f_transfer_order") for r in t.rows(n,optional=True) if active(r)]
    if pending and (fixed_flows is None or fixed_resource_usage is None):
        raise DataError("Open production/transfer commitments: supply explicit fixed_flows AND fixed_resource_usage; no silent cancellation")
    for r in ([] if fixed_flows is None else pd.DataFrame(fixed_flows).to_dict("records")):
        d=day(r["date"]); q=number(r,"quantity",nonnegative=False)
        if d<0: raise DataError("Fixed flow before planning date; reflect it in initial inventory")
        if d>=H: continue
        tag=("FIXED",value(r,"origin_location_id",r["location_id"]),value(r,"route_id"))
        # Negative commitment consumes any eligible pool at the specified item/location.
        if q<0: inputs[r["item_id"],r["location_id"],d]["fixed"]+=-q
        else: fixed[pool(r["item_id"],r["location_id"],tag),d]+=q
    for r in ([] if fixed_resource_usage is None else pd.DataFrame(fixed_resource_usage).to_dict("records")):
        d=day(r["date"])
        if 0<=d<H:
            k=r["resource_id"],d
            if k not in capacity: raise DataError(f"Missing fixed resource capacity {k}")
            fixed_use[k]+=number(r,"quantity")
    # Procurement variables: integer lot via activation binary when MOQ specified.
    for r in suppliers:
        it=r["item_id"]; lo=r["destination_location_id"]; l=lead(r); p=pool(it,lo,("SOURCE",value(r,"source_location_id"),None,r["sourcing_id"]))
        for d in range(max(0,H-l)):
            if d+l>=H: continue
            lane=lanes.get(value(r,"transport_lane_id"),{})
            c=number(r,"unit_price")+number(lane,"unit_transport_cost",0)
            rid=value(r,"capacity_resource_id"); lr=value(lane,"capacity_resource_id")
            caps=[]
            if rid:
                if (rid,d) not in capacity: raise DataError(f"Missing supply capacity {rid} {date(d)}")
                caps.append(capacity[rid,d])
            if lr:
                k=lr,d+math.ceil(number(r,"procurement_lead_time"))
                if k not in capacity: raise DataError(f"Missing transport capacity {k}")
                caps.append(capacity[k])
            if value(r,"max_order_qty") is not None: caps.append(number(r,"max_order_qty"))
            if not caps: raise DataError(f"Sourcing {r['sourcing_id']} needs finite capacity or max_order_qty")
            upper=min(caps); moq=number(r,"min_order_qty",0)
            if upper<moq or upper<=0: continue
            i=model.var(("purchase",r["sourcing_id"],date(d),date(d+l),it,lo),cost=c,ub=upper)
            if moq>0:
                z=model.var(("activation",r["sourcing_id"],date(d)),ub=1,integer=True)
                model.constraint({i:1,z:-upper},hi=0);model.constraint({i:1,z:-moq},lo=0)
            balance[p,d+l][i]-=1; capacity_use_source(r,i,d)
    # New production, one integer batch per route variant; capacities shared across all routes.
    for r in routes:
        for d in range(max(0,H-r["last_day"])):
            cost_batch=cost("ROUTE",r["route_id"],"BATCH")+sum(cost("OPERATION",op,"BATCH") for op in r["operation_ids"])
            cost_batch+=sum(cost("RESOURCE",rid,"UNIT")*q for rid,off,q in r["usage"])
            i=model.var(("production",r["route_id"],r["variant_id"],date(d),date(d+r["last_day"]),r["target_item_id"],r["target_qty"]),cost=cost_batch,integer=True)
            for typ,it,lo,off,q in r["flows"]:
                if typ=="INPUT": inputs[it,lo,d+off][i]+=q
                else: balance[pool(it,lo,tag_route(r["route_id"],r["location_id"])),d+off][i]-=q
            for rid,off,q in r["usage"]: use(rid,d+off,i,q)
    # All pools may move between authorized item-location pairs on allowed lanes.
    # Global tags permit transfers across multiple legs while preserving source route.
    for lane in lanes.values():
        origin=lane["origin_location_id"]; dest=lane["destination_location_id"]
        if origin==dest: continue
        ld=max(1,math.ceil(number(lane,"transit_lead_time")))
        for it in sorted(items,key=str):
            if (it,origin) not in locs or (it,dest) not in locs: continue
            if value(lane,"allowed_item_group") and value(items[it],"item_group")!=lane["allowed_item_group"]: continue
            for tag in sorted(tags[it],key=str):
                a=(it,origin,tag);b=(it,dest,tag)
                for d in range(H-ld):
                    if tag in tag_expiry and d+ld>=tag_expiry[tag]: continue
                    i=model.var(("transfer",lane["lane_id"],date(d),date(d+ld),it,tag),cost=number(lane,"unit_transport_cost",0))
                    balance[a,d][i]+=1;balance[b,d+ld][i]-=1
                    if value(lane,"capacity_resource_id"): use(lane["capacity_resource_id"],d,i,1)
    def qualified(o,tag,d):
        matched=[q for q in qualifiers if q["customer_id"]==o["customer_id"] and q["item_id"]==o["item_id"] and (value(q,"ship_to_location_id") is None or q["ship_to_location_id"]==o["ship_to_location_id"])]
        if not matched: return not require_qualification
        def match(q):
            if not approved(q): return False
            # No inference of untracked raw supplier/material genealogy or lot test.
            if any(value(q,k) is not None for k in ("approved_material_id","approved_supplier_id","quality_spec_id","application")): return False
            return (value(q,"approved_location_id") is None or q["approved_location_id"]==tag[1]) and (value(q,"approved_route_id") is None or q["approved_route_id"]==tag[2])
        # A matching explicit negation wins; unknown predicates on a deny are conservatively blocked.
        if any(str(value(q,"approval_status","")).upper() in {"DENIED","REJECTED","PROHIBITED"}
               and (value(q,"approved_location_id") is None or q["approved_location_id"]==tag[1])
               and (value(q,"approved_route_id") is None or q["approved_route_id"]==tag[2]) for q in matched): return False
        return any(match(q) for q in matched)
    contract={r["contract_id"]:r for r in t.rows("m_sales_contract",["contract_id"],optional=True)}
    orders=[]; contract_ship=defaultdict(dict)
    for o in t.rows("f_sales_order",["sales_order_line_id","customer_id","item_id","ship_to_location_id","order_qty","delivered_qty","promised_delivery_date","unit_price"]):
        if not active(o): continue
        cid=value(o,"contract_id"); due=day(value(o,"promised_delivery_date",value(o,"requested_delivery_date")))
        if due>=H: continue # only orders due within horizon
        rem=number(o,"order_qty")-number(o,"delivered_qty")
        if rem<0: raise DataError("Delivered quantity exceeds order")
        if rem==0: continue
        it=o["item_id"];dest=o["ship_to_location_id"]; price=number(o,"unit_price")
        if (it,dest) not in locs: raise DataError(f"Missing delivery item-location {(it,dest)}")
        oid=o["sales_order_line_id"]; row={}; ship=[]; earliest=max(0,day(value(o,"order_date",as_of)))
        if earliest>=H: raise DataError(f"Order {oid} not yet known in horizon")
        for tag in sorted(tags[it],key=str):
            for d in range(earliest,H):
                if not qualified(o,tag,d) or (tag in tag_expiry and d>=tag_expiry[tag]): continue
                i=model.var(("delivery",oid,date(d),it,dest,tag),cost=-price+late_penalty*max(0,d-due),ub=rem)
                balance[(it,dest,tag),d][i]+=1;row[i]=1;ship.append(i)
                if cid and str(value(o,"demand_type","FIRM")).upper()!="FORECAST": contract_ship[cid][i]=1
        un=model.var(("shortage",oid,it),cost=number(o,"shortage_penalty_per_unit",shortage_penalty),ub=rem)
        row[un]=1; model.constraint(row,lo=rem,hi=rem)
        orders.append((o,rem,ship,un,due))
    for cid,r in contract.items():
        # Explicit horizon-specific residual hard commitment; contract_period text is not executable.
        obligation=number(r,"min_supply_qty_remaining_horizon",0)
        if obligation>0: model.constraint(contract_ship[cid],lo=obligation)
        elif number(r,"min_supply_qty",0)>0: warnings.append(f"Contract {cid}: set min_supply_qty_remaining_horizon to enforce time-scoped obligation")
    # Pool-specific consumption; avoid using reserved/expired inventory.
    for (it,lo,d),row in inputs.items():
        if (it,lo) not in locs: raise DataError(f"Unknown input location {(it,lo)}")
        cons={}
        for tag in sorted(tags[it],key=str):
            if tag in tag_expiry and d>=tag_expiry[tag]: continue
            i=model.var(("consume",it,lo,date(d),tag))
            balance[(it,lo,tag),d][i]+=1;cons[i]=1
        rhs=row.get("fixed",0)
        for i,q in row.items():
            if i!="fixed": cons[i]=-q
        model.constraint(cons,lo=rhs,hi=rhs)
    # Inventory balances and common storage constraints.
    aggregate=defaultdict(dict)
    for it,lo in locs:
        for tag in sorted(tags[it],key=str):
            p=(it,lo,tag);prev=None
            for d in range(H):
                expired=tag in tag_expiry and d>=tag_expiry[tag]
                hold=cost("ITEM",it,"UNIT_DAY")
                i=model.var(("inventory",it,lo,date(d),tag),cost=hold,ub=0 if expired else math.inf)
                row=balance[p,d];row[i]+=1
                if prev is not None: row[prev]-=1
                if expired:
                    waste=model.var(("expiry_disposal",it,lo,date(d),tag),cost=cost("ITEM",it,"DISPOSAL_UNIT"))
                    row[waste]+=1
                rhs=fixed[p,d]+(initial[p] if d==0 else 0)
                model.constraint(row,lo=rhs,hi=rhs);prev=i;aggregate[it,lo,d][i]=1
    for (it,lo,d),row in aggregate.items():
        r=locs[it,lo]
        if value(r,"max_stock_qty") is not None: model.constraint(row,hi=number(r,"max_stock_qty")-unavailable[it,lo])
        if value(r,"storage_resource_id"):
            factor=number(r,"storage_capacity_per_unit",1)
            for i in row: use(r["storage_resource_id"],d,i,factor)
            fixed_use[r["storage_resource_id"],d]+=unavailable[it,lo]*factor
        if number(r,"safety_stock_qty",0)>0 and value(r,"safety_stock_penalty") is not None:
            v=model.var(("safety_shortfall",it,lo,date(d)),cost=number(r,"safety_stock_penalty"))
            model.constraint({**row,v:1},lo=number(r,"safety_stock_qty"))
    for k in sorted(set(usage) | set(fixed_use)):
        model.constraint(usage[k],hi=capacity[k]-fixed_use[k])
    if len(model.names)>max_variables: raise DataError(f"Model {len(model.names)} variables exceeds limit; scope plants/items/horizon")
    if not model.names: return {"status":"empty","warnings":warnings,"summary":{"variables":0}}
    result=model.solve(time_limit,mip_gap)
    states={0:"optimal",1:"limit_reached",2:"infeasible",3:"unbounded",4:"solver_error"}
    meta={"status":states.get(result.status,"unknown"),"solver_message":result.message,"warnings":warnings+[
        "Daily bucket model: validate detailed production/sequence/quality before execution.",
        "Customer material/supplier/application/quality-specific qualifications are blocked unless another approved unrestricted matching record exists.",
        "Reserved inventory excluded; pre-existing order allocation needs explicit preprocessing; contract deadlines and capacity units must be normalized.",
        "m_changeover not embedded in network MILP; use sequence_changeovers for detailed sequencing."],
        "summary":{"variables":len(model.names),"constraints":len(model.rows),"mip_gap":getattr(result,"mip_gap",None)}}
    if result.x is None: return meta
    x=result.x
    # Never return a plan as usable if a solver limit yielded a numerically invalid incumbent.
    violation=max([0.0]+[max(lo-sum(x[i]*v for i,v in row.items()),sum(x[i]*v for i,v in row.items())-hi) for row,lo,hi in zip(model.rows,model.lo,model.hi)])
    int_error=max([0.0]+[abs(x[i]-round(x[i])) for i,z in enumerate(model.integer) if z])
    bound_error=max([0.0]+[max(lo-a,a-hi) for a,lo,hi in zip(x,model.lb,model.ub)])
    meta["summary"].update(max_constraint_violation=violation,max_integrality_error=int_error,max_bound_violation=bound_error)
    if max(violation,int_error,bound_error)>1e-5:
        meta["status"]="invalid_incumbent"; return meta
    # HiGHS can return e.g. -3e-13 on a nonnegative shipment. Keep the raw
    # feasibility tests above, remove only negative floating-point noise.
    x = [0.0 if lo == 0 and -1e-9 < v < 0 else v for v, lo in zip(x, model.lb)]
    meta["summary"]["objective_value"]=-float(result.fun)
    meta["summary"]["objective_definition"]="sales revenue minus controllable modeled costs and shortage/late/safety penalties"
    table=defaultdict(list)
    for i,k in enumerate(model.names):
        q=float(x[i])
        if q<=1e-7: continue
        typ=k[0]
        if typ=="purchase": _,sid,order,arr,it,lo=k; r={"sourcing_id":sid,"order_date":order,"arrival_date":arr,"item_id":it,"location_id":lo,"quantity":q}
        elif typ=="production": _,rid,vid,sd,ed,it,eq=k;r={"route_id":rid,"variant_id":vid,"start_date":sd,"finish_date":ed,"item_id":it,"batches":q,"quantity":q*eq}
        elif typ=="delivery": _,oid,dt,it,lo,tag=k;r={"sales_order_line_id":oid,"date":dt,"item_id":it,"location_id":lo,"origin_tag":str(tag),"quantity":q}
        elif typ=="inventory": _,it,lo,dt,tag=k;r={"item_id":it,"location_id":lo,"date":dt,"origin_tag":str(tag),"quantity":q}
        elif typ=="transfer": _,lid,sd,ed,it,tag=k;r={"lane_id":lid,"departure_date":sd,"arrival_date":ed,"item_id":it,"origin_tag":str(tag),"quantity":q}
        else: r={"key":str(k[1:]),"quantity":q}
        # Report only economic coefficients, separately from service penalties.
        if typ in {"purchase","production","transfer","inventory","expiry_disposal"}:
            r["incremental_cost_amount"]=float(model.c[i]*q)
        if typ=="expiry_disposal":r.update(item_id=k[1],location_id=k[2],date=k[3])
        table[typ].append(r)
    for typ in ("purchase","production","delivery","transfer","inventory","shortage","expiry_disposal","safety_shortfall"):
        meta[typ]=pd.DataFrame(table[typ])
    res=[]
    for k,cap in sorted(capacity.items(),key=lambda z:(str(z[0][0]),z[0][1])):
        used=sum(x[i]*v for i,v in usage[k].items())+fixed_use[k]
        res.append({"resource_id":k[0],"date":date(k[1]),"capacity":cap,"used":used,"slack":cap-used})
    meta["resource_usage"]=pd.DataFrame(res)
    variants={r["variant_id"]:r for r in routes}
    material_plan=[]
    for p in table["production"]:
        for typ,it,lo,off,qty in variants[p["variant_id"]]["flows"]:
            material_plan.append({"variant_id":p["variant_id"],"route_id":p["route_id"],"start_date":p["start_date"],"date":date(day(p["start_date"])+off),"item_id":it,"location_id":lo,"flow_type":typ,"quantity":qty*p["batches"]})
    meta["production_material_plan"]=pd.DataFrame(material_plan)
    meta["route_variants"]=routes
    status=[]
    for o,qty,ship,un,due in orders:
        total=sum(x[i] for i in ship); on_time=sum(x[i] for i in ship if day(model.names[i][2])<=due)
        status.append({"sales_order_line_id":o["sales_order_line_id"],"demand":qty,"delivered":total,"on_time":on_time,"shortage":x[un]})
    meta["order_service"]=pd.DataFrame(status);meta["fixed_receipts"]=pd.DataFrame(audit)
    meta["summary"]["sales_revenue"]=sum(number(o,"unit_price")*sum(x[i] for i in ship) for o,_,ship,_,_ in orders)
    meta["summary"]["total_shortage"]=sum(x[un] for _,_,_,un,_ in orders)
    meta["summary"]["total_on_time"]=sum(z["on_time"] for z in status)
    meta["summary"]["manufacturing_procurement_transport_cost"]=sum(model.c[i]*x[i] for i,k in enumerate(model.names) if k[0] in {"purchase","production","transfer"})
    meta["summary"]["modeled_contribution_before_penalties"]=meta["summary"]["sales_revenue"]-sum(model.c[i]*x[i] for i,k in enumerate(model.names) if k[0] in {"purchase","production","transfer","inventory","expiry_disposal"})
    meta["summary"]["service_penalty"]=sum(model.c[i]*x[i] for i,k in enumerate(model.names) if k[0] in {"shortage","safety_shortfall"})+sum(late_penalty*max(0,day(model.names[i][2])-due)*x[i] for _,_,ship,_,due in orders for i in ship)
    return meta

def sequence_changeovers(tables, *, resource_id, jobs, initial_item_id, objective="weighted_tardiness", max_jobs=9):
    """Exact enumeration for small single-machine jobs, nonpreemptive, release times & due times in hours."""
    if objective not in {"weighted_tardiness","makespan","changeover_cost"}: raise DataError("Unsupported objective")
    t=Tables(tables); jj=pd.DataFrame(jobs).to_dict("records")
    if not 1<=len(jj)<=max_jobs or max_jobs>10: raise DataError("Exact sequencer supports 1..9 jobs by default (hard maximum 10)")
    matrix={(r["from_item_id"],r["to_item_id"]):(number(r,"changeover_time"),number(r,"changeover_cost",0)) for r in t.rows("m_changeover",["resource_id","from_item_id","to_item_id","changeover_time"]) if r["resource_id"]==resource_id}
    if len({j["job_id"] for j in jj})!=len(jj): raise DataError("Duplicate job_id")
    best=None
    for seq in permutations(jj):
        clock=0; prev=initial_item_id; sched=[]; total_setup=total_cost=tardiness=0; feasible=True
        for j in seq:
            item=j["item_id"]; setup=matrix.get((prev,item),(0,0) if prev==item else None)
            if setup is None: feasible=False;break
            s,c=setup; release=number(j,"release_time",0); a=max(clock,release); b=a+s; e=b+number(j,"processing_time")
            late=max(0,e-number(j,"due_time",1e12)); total_setup+=s; total_cost+=c; tardiness+=late*number(j,"weight",1)
            sched.append({"job_id":j["job_id"],"item_id":item,"setup_start":a,"start":b,"end":e,"setup_hours":s,"late_hours":late,"setup_cost":c})
            clock=e;prev=item
        if not feasible: continue
        score={"weighted_tardiness":(tardiness,total_cost,clock),"makespan":(clock,total_setup,total_cost),"changeover_cost":(total_cost,clock,tardiness)}[objective]
        if best is None or score<best[0]: best=(score,sched,clock,total_setup,total_cost,tardiness)
    if best is None: return {"status":"infeasible","reason":"Missing or prohibited changeover paths"}
    return {"status":"optimal","schedule":pd.DataFrame(best[1]),"summary":{"makespan_hours":best[2],"setup_hours":best[3],"changeover_cost":best[4],"weighted_tardiness":best[5]}}
