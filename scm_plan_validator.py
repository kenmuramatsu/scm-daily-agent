"""Independent audit of scm_compute 0.1.0 optimize_network results.

Save this file next to your application, with scm-compute installed.
    from scm_plan_validator import validate_plan
    audit = validate_plan(tables, result, as_of="2026-12-17", horizon_days=10)
    assert audit["passed"], audit["violations"]

Input: same original data/snapshot and parameters as the optimization, plus
the unmodified result dict (DataFrames or JSON records). Does not call a
solver, reuse its constraint matrix, route compiler, or trust its status,
reported resource loads, inventory movements, or material plan. Independently
rebuilds the daily network balance from the master data and plan decisions.
Missing/malformed evidence or unsupported conditions fail closed.

PASS is limited to the explicitly modeled daily network constraints;
it does not certify chemical safety, detailed equipment scheduling/changeover,
lot genealogy/quality tests, real-world execution, or economic optimality.
Optional require_* flags make otherwise soft service goals hard audit gates.

Run 'python scm_plan_validator.py --self-test' to test with the previous
package's sample data, including intentional violations.
"""
from __future__ import annotations

import ast
import math
from collections import defaultdict
from itertools import product
from typing import Any

import pandas as pd
from scm_compute.schema import Tables, DataError, value, number, approved, active, timestamp, latest_inventory


UNVERIFIED = [
    "Exact within-day machine sequencing, changeovers, cleaning, overlap, and tank occupancy",
    "Process/chemical safety, actual physical mass balance outside the configured net recipe, and unmodeled constraints",
    "Lot-level quality measurement, raw-material/supplier genealogy, actual shelf life of new production, and independent verification of ERP source data",
    "Existing work-in-process remaining flows/reservations beyond the explicit fixed_flows and fixed_resource_usage supplied to the audit",
    "Unmodeled master fields such as storage_condition, item-location lot_size, textual contract conditions and multi-period minimum obligations not normalized to the horizon",
    "Objectives, optimality, forecasts, and actual execution results",
]


def _origin(raw):
    """Parse only known provenance tuple forms emitted by scm_compute, never eval."""
    if isinstance(raw, str):
        if len(raw) > 2048:
            raise DataError("Oversized origin_tag")
        raw = ast.literal_eval(raw)
    if not isinstance(raw, (tuple, list)) or len(raw) < 3:
        raise DataError(f"Bad origin_tag: {raw!r}")
    tag = tuple(raw)
    forms = {"ROUTE": 3, "SOURCE": 4, "FIXED": 3, "LOT": 5}
    if tag[0] not in forms or len(tag) != forms[tag[0]]:
        raise DataError(f"Unknown origin_tag form: {raw!r}")
    if any(x is not None and not isinstance(x, (str, int, float)) for x in tag):
        raise DataError(f"Non-scalar origin_tag: {raw!r}")
    return tag


def _compile_independent(t):
    """Independent master expansion using recursive precedence evaluation.

    The variant numbering deliberately matches v0.1.0's documented order
    (operation/material/substitution master row order) for compatibility.
    """
    operation_groups = defaultdict(list)
    material_groups = defaultdict(list)
    resource_groups = defaultdict(list)
    predecessors = defaultdict(list)
    substitutes = defaultdict(list)
    for row in t.rows("m_process_operation"):
        operation_groups[row["route_id"]].append(row)
    for row in t.rows("m_operation_material"):
        material_groups[row["operation_id"]].append(row)
    for row in t.rows("m_operation_resource"):
        resource_groups[row["operation_id"]].append(row)
    for row in t.rows("m_operation_dependency"):
        predecessors[row["successor_operation_id"]].append(row)
    for row in t.rows("m_material_substitution"):
        if approved(row):
            substitutes[row["operation_id"], row["original_item_id"]].append(row)

    result = {}
    for route in t.rows("m_process_route"):
        if not approved(route):
            continue
        rid, site = route["route_id"], route["location_id"]
        ops = {r["operation_id"]: r for r in operation_groups[rid]}
        if not ops:
            raise DataError(f"Route without operation: {rid}")
        timing, visiting = {}, set()

        def timing_of(opid):
            if opid in timing:
                return timing[opid]
            if opid in visiting or opid not in ops:
                raise DataError(f"Cyclic or cross-route precedence: {opid}")
            visiting.add(opid)
            begin = 0.0
            for dep in predecessors[opid]:
                if str(value(dep, "dependency_type", "FS")).upper() not in {"FS", "FINISH_START"} or bool(value(dep, "overlap_allowed", False)):
                    raise DataError(f"Unsupported operation overlap: {opid}")
                if value(dep, "max_time_lag") is not None:
                    raise DataError(f"Unsupported maximum operation lag: {opid}")
                _, previous_end = timing_of(dep["predecessor_operation_id"])
                begin = max(begin, previous_end + number(dep, "min_time_lag", 0))
            op = ops[opid]
            duration = max(24.0, sum(number(op, c, 0) for c in ("setup_time", "processing_time", "waiting_time", "release_time")))
            timing[opid] = (begin, begin + duration)
            visiting.remove(opid)
            return timing[opid]

        inputs, outputs, loads = [], [], []
        for opid, op in ops.items():
            begin, end = timing_of(opid)
            for row in material_groups[opid]:
                typ = str(row["flow_type"]).upper()
                it, lo = row["item_id"], value(row, "location_id", site)
                qty = number(row, "quantity_per_batch")
                if typ not in {"INPUT", "OUTPUT", "WASTE"} or value(row, "alternative_group_id") is not None:
                    raise DataError(f"Unsupported material flow: {row}")
                offset = number(row, "flow_time_offset", 0 if typ == "INPUT" else end - begin)
                if typ != "INPUT" and offset < 24:
                    raise DataError(f"Unsupported same-day output: {opid}")
                if offset > end - begin + 1e-9:
                    raise DataError(f"Material flow beyond operation finish: {opid}")
                day = math.floor((begin + offset) / 24) if typ == "INPUT" else math.ceil((begin + offset) / 24)
                if typ == "INPUT":
                    candidates = [(typ, it, lo, day, qty)]
                    for sub in substitutes[opid, it]:
                        ratio = number(sub, "substitution_ratio")
                        if ratio <= 0:
                            raise DataError("Nonpositive substitution ratio")
                        candidates.append((typ, sub["substitute_item_id"], lo, day, qty * ratio))
                    inputs.append(candidates)
                else:
                    outputs.append((typ, it, lo, day, qty))
            for row in resource_groups[opid]:
                if value(row, "alternative_group_id") is not None:
                    raise DataError("Alternative resource group is not supported")
                usage_start = begin + number(row, "usage_start_offset", 0)
                duration = number(row, "usage_duration", number(op, "processing_time", 24)) or 24
                usage_end = usage_start + duration
                if usage_end > end + 1e-9:
                    raise DataError(f"Resource usage beyond operation finish: {opid}")
                units = number(row, "required_qty_per_batch") + number(row, "fixed_usage_qty", 0)
                for day in range(math.floor(usage_start / 24), math.ceil(usage_end / 24)):
                    hours = max(0, min(usage_end, (day + 1) * 24) - max(usage_start, day * 24))
                    if hours:
                        loads.append((row["resource_id"], day, units * hours / duration))
        if math.prod(map(len, inputs)) > 64:
            raise DataError(f"Variant limit exceeds v0.1.0 specification: {rid}")
        target = sum(q for typ, it, _, _, q in outputs if typ == "OUTPUT" and it == route["target_item_id"])
        if target <= 0 or not number(route, "min_batch_qty", 0) <= target <= number(route, "max_batch_qty", target):
            raise DataError(f"Invalid recipe batch size: {rid}")
        for n, combo in enumerate(product(*inputs)):
            flows = list(combo) + outputs
            tail = max([math.ceil(v[1] / 24) for v in timing.values()] +
                       [f[3] for f in flows] + [r[1] for r in loads])
            result[f"{rid}:{n}"] = dict(route_id=rid, location_id=site, item_id=route["target_item_id"],
                                       target_qty=target, flows=flows, loads=loads, duration_days=tail)
    return result


def validate_plan(tables, plan, *, as_of, horizon_days=14,
                  fixed_flows=None, fixed_resource_usage=None,
                  require_qualification=True, allow_unallocated_reserved=False,
                  require_full_delivery=False, require_on_time=False,
                  require_safety_stock=False, tolerance=1e-5,
                  check_reported=True):
    """Return a JSON-compatible audit report; never modifies inputs.

    status = PASS / FAIL / ERROR. PASS is feasibility only for daily model.
    FAIL: at least one known violation. ERROR: evidence insufficient to finish.
    For limit_reached, the existence and validity of the returned plan are
    checked independently; optimality is not established.
    """
    violations, warnings = [], []
    checked = defaultdict(int)
    stats = {}
    resource_rows, order_rows = [], []
    def fail(code, key, actual, expected, message):
        violations.append(dict(constraint=code, key=str(key), actual=str(actual),
                               expected=str(expected), message=message))
    def test(code, condition, key, actual, expected, message=""):
        checked[code] += 1
        if not condition:
            fail(code, key, actual, expected, message)
    def eq(code, a, b, key, message=""):
        test(code, abs(a-b) <= tolerance, key, float(a), float(b), message)
    def bound(code, a, b, key, message=""):
        test(code, a <= b + tolerance, key, float(a), float(b), message)
    def finish(status):
        return dict(status=status, passed=status=="PASS", scope="SCM v0.1.0 deterministic daily network",
                    summary=dict(check_count=sum(checked.values()), violation_count=len(violations),
                                 checks_by_category=dict(sorted(checked.items())), **stats),
                    violations=violations, warnings=warnings, not_verified=UNVERIFIED.copy(),
                    recomputed_resource_usage=resource_rows, recomputed_order_service=order_rows)
    try:
        if not math.isfinite(tolerance) or not 0<tolerance<=1e-3 or not isinstance(horizon_days,int) or not 2<=horizon_days<=366:
            raise DataError("Invalid horizon/tolerance")
        H = horizon_days
        start = timestamp(as_of).normalize()
        def day(raw):
            dt=timestamp(raw)
            if pd.isna(dt):
                raise DataError("Missing date")
            return (dt.normalize()-start).days
        def dt(d):
            return (start+pd.Timedelta(days=d)).date().isoformat()
        def plan_day(raw):
            d=day(raw)
            if not 0<=d<H:
                raise DataError(f"Plan date outside horizon: {raw}")
            return d
        def rows(name):
            if name not in plan:
                raise DataError(f"Missing plan table: {name}")
            return pd.DataFrame(plan[name]).to_dict("records")
        if plan.get("status") not in {"optimal","limit_reached"}:
            raise DataError("No auditable incumbent plan. Expected optimal or limit_reached and complete plan tables")
        t=Tables(tables).as_of(as_of)
        validation=t.validate(strict=True)
        if not validation["ok"]:
            raise DataError("; ".join(validation["errors"]))
        for name, df in t.data.items():
            if name.startswith("m_") and "valid_to" in df:
                exp=pd.to_datetime(df.valid_to)
                if ((exp>start)&(exp<start+pd.Timedelta(days=H))).any():
                    raise DataError(f"Master validity changes in horizon: {name}")
        items={r["item_id"]:r for r in t.rows("m_item")}
        locs={(r["item_id"],r["location_id"]):r for r in t.rows("m_item_location")}
        sites={r["location_id"] for r in t.rows("m_location")}
        for it,lo in locs:
            if it not in items or lo not in sites:
                raise DataError(f"Invalid item-location: {(it,lo)}")
        resource={r["resource_id"]:r for r in t.rows("m_resource")}
        variants=_compile_independent(t)
        route_sites={r["route_id"]:r["location_id"] for r in variants.values()}
        sources={r["sourcing_id"]:r for r in t.rows("m_sourcing_option") if approved(r)}
        lanes={r["lane_id"]:r for r in t.rows("m_transport_lane")}
        qualifiers=t.rows("m_customer_qualification")
        contracts={r["contract_id"]:r for r in t.rows("m_sales_contract")}
        cap={}
        usage=defaultdict(float)
        stock=defaultdict(float)
        unavailable=defaultdict(float)
        expire={}
        tags=defaultdict(set)
        inflow,outflow,closing,waste=map(lambda _:defaultdict(float),range(4))
        required_input=defaultdict(float)
        sales=defaultdict(float)
        on_time=defaultdict(float)
        contract_supply=defaultdict(float)
        expected_material=defaultdict(float)
        seen=defaultdict(set)
        def uniq(name,key):
            if key in seen[name]:
                fail("duplicate_plan_row",key,name,"unique","Duplicate plan line")
            seen[name].add(key)
        def pool(it,lo,tag):
            if (it,lo) not in locs:
                raise DataError(f"Unknown item/location in plan or master: {(it,lo)}")
            return (it,lo,tag)
        def newtag(it,lo,tag):
            pool(it,lo,tag)
            tags[it].add(tag)
            return pool(it,lo,tag)
        def knownpool(it,lo,tag):
            p=pool(it,lo,tag)
            if tag not in tags[it]:
                fail("unknown_provenance",p,tag,"known source, lot, or route")
            return p
        def use(rid,d,qty):
            if rid not in resource or not 0<=d<H:
                raise DataError(f"Invalid resource/day: {(rid,d)}")
            usage[rid,d]+=qty
        def src_tag(s):
            return ("SOURCE",value(s,"source_location_id"),None,s["sourcing_id"])
        def route_tag(v):
            return ("ROUTE",v["location_id"],v["route_id"])
        def lane_for(s):
            lid=value(s,"transport_lane_id")
            if lid is None: return {}
            if lid not in lanes:
                raise DataError(f"Unknown sourcing transport lane {lid}")
            l=lanes[lid]
            if l["destination_location_id"]!=s["destination_location_id"] or (value(s,"source_location_id") is not None and l["origin_location_id"]!=s["source_location_id"]):
                raise DataError(f"Sourcing lane endpoints inconsistent: {s['sourcing_id']}")
            if value(l,"allowed_item_group") and value(items[s["item_id"]],"item_group")!=l["allowed_item_group"]:
                raise DataError(f"Sourcing lane item group not allowed: {s['sourcing_id']}")
            return l
        for r in t.rows("f_resource_capacity"):
            d=day(r["period_start"])
            if not 0<=d<H: continue
            k=(r["resource_id"],d)
            if k in cap or k[0] not in resource:
                raise DataError(f"Duplicate/unknown daily capacity: {k}")
            if timestamp(r["period_start"]) != timestamp(r["period_start"]).normalize():
                raise DataError(f"Capacity not at day boundary: {k}")
            if value(r,"period_end") and timestamp(r["period_end"])-timestamp(r["period_start"])!=pd.Timedelta(days=1):
                raise DataError(f"Non-daily capacity: {k}")
            q=number(r,"available_capacity")-number(r,"maintenance_capacity_loss",0)
            if q<0: raise DataError(f"Negative net capacity: {k}")
            cap[k]=0.0 if str(value(r,"capacity_status","OPEN")).upper() in {"DOWN","CLOSED","OFFLINE"} else q

        # Opening inventory and origin pools rebuilt from the original snapshot.
        for row in latest_inventory(t,as_of).to_dict("records"):
            it,lo=row["item_id"],row["location_id"]
            q=number(row,"on_hand_qty"); reserved=number(row,"reserved_qty",0)
            bound("reserved_inventory",reserved,q,(it,lo))
            status=str(value(row,"inventory_status","AVAILABLE")).upper()
            available=status in {"AVAILABLE","RELEASED","FREE"}
            if reserved>0 and not allow_unallocated_reserved:
                raise DataError("Reserved inventory requires explicit reconciliation / allow_unallocated_reserved")
            unavailable[it,lo]+=reserved if available else q
            if not available or q-reserved<=0: continue
            tag=("LOT",value(row,"origin_location_id",route_sites.get(value(row,"route_id"))),
                 value(row,"route_id"),str(value(row,"lot_id",f"row{len(stock)}")),it)
            if value(row,"expiry_date") is not None:
                e=day(row["expiry_date"])
                if tag in expire and expire[tag]!=e: raise DataError(f"Inconsistent expiry for lot: {tag}")
                expire[tag]=e
                if e<=0:
                    warnings.append(f"Already expired opening stock excluded by v0.1.0: {tag}; physical removal/space check required")
                    continue
            stock[newtag(it,lo,tag)]+=q-reserved
        for v in variants.values():
            for typ,it,lo,offset,q in v["flows"]:
                if typ in {"OUTPUT","WASTE"}:
                    if number(items[it],"shelf_life_days",H+1)<H:
                        raise DataError(f"New output requires age-cohort planning: {it}")
                    newtag(it,lo,route_tag(v))
        for s in sources.values():
            if number(items[s["item_id"]],"shelf_life_days",H+1)<H:
                raise DataError(f"Purchased stock requires expiry cohorts: {s['item_id']}")
            newtag(s["item_id"],s["destination_location_id"],src_tag(s))

        # Outstanding POs are fixed arrivals. WIP/transfers require explicit remaining commitments.
        for r in t.rows("f_purchase_order"):
            if not active(r): continue
            q=number(r,"order_qty")-number(r,"received_qty")
            if q<0: raise DataError("Over-received PO")
            if q==0: continue
            s=sources.get(r["sourcing_id"])
            if s is None or s["item_id"]!=r["item_id"]:
                raise DataError(f"Unknown/invalid committed purchase order: {r}")
            d=day(r["expected_arrival_date"])
            if d<0: raise DataError("Past-due open PO; update expected arrival")
            if d<H:
                inflow[newtag(r["item_id"],s["destination_location_id"],src_tag(s)),d]+=q
        pending=any(active(r) for n in ("f_production_order","f_production_operation","f_transfer_order") for r in t.rows(n))
        if pending and (fixed_flows is None or fixed_resource_usage is None):
            raise DataError("WIP / transfer reservations need the original fixed_flows and fixed_resource_usage")
        for r in ([] if fixed_flows is None else pd.DataFrame(fixed_flows).to_dict("records")):
            d=day(r["date"]);q=number(r,"quantity",nonnegative=False)
            if d<0: raise DataError("Fixed flow before horizon")
            if d>=H: continue
            it,lo=r["item_id"],r["location_id"]
            if (it,lo) not in locs: raise DataError("Fixed flow references unknown item/location")
            if q<0:required_input[it,lo,d]-=q
            else:inflow[newtag(it,lo,("FIXED",value(r,"origin_location_id",lo),value(r,"route_id"))),d]+=q
        for r in ([] if fixed_resource_usage is None else pd.DataFrame(fixed_resource_usage).to_dict("records")):
            d=day(r["date"])
            if 0<=d<H: use(r["resource_id"],d,number(r,"quantity"))

        # Purchase plan: independently rebuild arrivals and capacity usage.
        for r in rows("purchase"):
            sid=r["sourcing_id"]; s=sources.get(sid)
            if s is None:
                fail("sourcing_approval",sid,"unknown/unapproved","approved sourcing");continue
            a=plan_day(r["order_date"]); b=plan_day(r["arrival_date"])
            uniq("purchase",(sid,a))
            q=number(r,"quantity")
            it,lo=s["item_id"],s["destination_location_id"]
            test("sourcing_item_location",(r["item_id"],r["location_id"])==(it,lo),sid,(r["item_id"],r["location_id"]),(it,lo))
            lead=math.ceil(number(s,"procurement_lead_time")); lane=lane_for(s)
            expected=a+lead+math.ceil(number(lane,"transit_lead_time",0))
            eq("procurement_lead_time",b,expected,sid)
            if q>tolerance:
                bound("minimum_order_qty",number(s,"min_order_qty",0),q,(sid,a))
                if value(s,"max_order_qty") is not None: bound("maximum_order_qty",q,number(s,"max_order_qty"),(sid,a))
            r1=value(s,"capacity_resource_id");r2=value(lane,"capacity_resource_id")
            if not r1 and not r2 and value(s,"max_order_qty") is None: raise DataError(f"No finite supply capacity for {sid}")
            if r1:use(r1,a,q)
            if r2:use(r2,a+lead,q)
            inflow[knownpool(it,lo,src_tag(s)),b]+=q

        # Integer production batches, precedence-derived output/material timing and resource demand.
        for r in rows("production"):
            vid=r["variant_id"]; v=variants.get(vid)
            if v is None:
                fail("route_approval",vid,"unknown/unapproved variant","approved route & substitution");continue
            a=plan_day(r["start_date"]);b=plan_day(r["finish_date"])
            uniq("production",(vid,a))
            qty=number(r,"batches")
            eq("integer_batch",qty,round(qty),(vid,a))
            test("production_identity",r["route_id"]==v["route_id"] and r["item_id"]==v["item_id"],vid,(r["route_id"],r["item_id"]),(v["route_id"],v["item_id"]))
            eq("production_finish",b,a+v["duration_days"],(vid,a))
            eq("production_quantity",number(r,"quantity"),qty*v["target_qty"],(vid,a))
            for typ,it,lo,offset,units in v["flows"]:
                d=a+offset
                if not 0<=d<H: raise DataError(f"Operation flow outside horizon {vid}")
                if typ=="INPUT":
                    if (it,lo) not in locs:raise DataError("Unknown input item/location")
                    required_input[it,lo,d]+=units*qty
                else:inflow[knownpool(it,lo,route_tag(v)),d]+=units*qty
                expected_material[(vid,v["route_id"],a,d,it,lo,typ)]+=units*qty
            for rid,offset,units in v["loads"]: use(rid,a+offset,units*qty)

        # Explicit network transfers do not create stock or change origin.
        for r in rows("transfer"):
            lid=r["lane_id"];lane=lanes.get(lid)
            if lane is None:
                fail("transport_lane",lid,"unknown","registered lane");continue
            a=plan_day(r["departure_date"]);b=plan_day(r["arrival_date"])
            it=r["item_id"];tag=_origin(r["origin_tag"]);q=number(r,"quantity")
            uniq("transfer",(lid,it,a,tag))
            origin,dest=lane["origin_location_id"],lane["destination_location_id"]
            test("transport_lane",origin!=dest,lid,(origin,dest),"distinct locations")
            eq("transport_lead_time",b,a+max(1,math.ceil(number(lane,"transit_lead_time"))),(lid,a))
            group=value(lane,"allowed_item_group")
            test("transport_item_eligibility",not group or value(items[it],"item_group")==group,(lid,it),value(items[it],"item_group"),group or "all")
            if tag in expire:
                test("lot_expiry",b<expire[tag],(lid,tag),dt(b),f"before {dt(expire[tag])}")
            outflow[knownpool(it,origin,tag),a]+=q
            inflow[knownpool(it,dest,tag),b]+=q
            if value(lane,"capacity_resource_id"):use(lane["capacity_resource_id"],a,q)

        # Customer eligibility: unproven supplier/material/application/spec is not silently accepted.
        def qualified(order,tag):
            options=[r for r in qualifiers if r["customer_id"]==order["customer_id"] and r["item_id"]==order["item_id"]
                     and (value(r,"ship_to_location_id") is None or r["ship_to_location_id"]==order["ship_to_location_id"])]
            if not options: return not require_qualification
            matching=[r for r in options if (value(r,"approved_location_id") is None or r["approved_location_id"]==tag[1])
                      and (value(r,"approved_route_id") is None or r["approved_route_id"]==tag[2])]
            if any(str(value(r,"approval_status","")).upper() in {"DENIED","REJECTED","PROHIBITED"} for r in matching):return False
            return any(approved(r) and all(value(r,k) is None for k in ("approved_material_id","approved_supplier_id","quality_spec_id","application")) for r in matching)
        orders={}
        for r in t.rows("f_sales_order"):
            if not active(r):continue
            rem=number(r,"order_qty")-number(r,"delivered_qty")
            if rem<0:raise DataError("Negative open sales order")
            due=day(value(r,"promised_delivery_date",value(r,"requested_delivery_date")))
            if due>=H or rem==0:continue
            orders[r["sales_order_line_id"]]=(r,rem,due)
        for r in rows("delivery"):
            oid=r["sales_order_line_id"]
            if oid not in orders:
                fail("order_eligibility",oid,"not open/in horizon","open order due in horizon");continue
            order,rem,due=orders[oid];d=plan_day(r["date"]);tag=_origin(r["origin_tag"]);q=number(r,"quantity")
            uniq("delivery",(oid,d,tag))
            it,lo=order["item_id"],order["ship_to_location_id"]
            test("delivery_identity",(r["item_id"],r["location_id"])==(it,lo),oid,(r["item_id"],r["location_id"]),(it,lo))
            test("order_earliest_delivery",d>=max(0,day(value(order,"order_date",as_of))),oid,dt(d),"not before order")
            test("customer_qualification",qualified(order,tag),(oid,tag),"origin approval","approved matching qualification")
            if tag in expire:
                test("lot_expiry",d<expire[tag],(oid,tag),dt(d),f"before {dt(expire[tag])}")
            outflow[knownpool(it,lo,tag),d]+=q
            sales[oid]+=q
            if d<=due:on_time[oid]+=q
            cid=value(order,"contract_id")
            if cid:
                if cid not in contracts:raise DataError(f"Unknown contract: {cid}")
                c=contracts[cid]
                test("contract_identity",c["customer_id"]==order["customer_id"] and c["item_id"]==it,oid,(order["customer_id"],it),(c["customer_id"],c["item_id"]))
                if str(value(order,"demand_type","FIRM")).upper()!="FORECAST": contract_supply[cid]+=q
        shortages=defaultdict(float)
        for r in rows("shortage"):
            key=ast.literal_eval(r["key"])
            if not isinstance(key,tuple) or len(key)!=2:raise DataError("Invalid shortage key")
            oid,it=key
            uniq("shortage",key)
            if oid not in orders or orders[oid][0]["item_id"]!=it:raise DataError(f"Unknown shortage order: {key}")
            shortages[oid]+=number(r,"quantity")
        for oid,(order,rem,due) in orders.items():
            bound("order_quantity",sales[oid],rem,oid)
            eq("order_balance",sales[oid]+shortages[oid],rem,oid)
            un=max(0,rem-sales[oid]);late=max(0,sales[oid]-on_time[oid])
            if require_full_delivery:eq("full_delivery_policy",un,0,oid)
            if require_on_time:eq("on_time_policy",on_time[oid],rem,oid)
            if un>tolerance or late>tolerance:
                warnings.append(f"Soft service miss {oid}: unmet={un:.6g}, late={late:.6g}; not a hard modeled violation")
            order_rows.append(dict(sales_order_line_id=oid,demand=rem,delivered=sales[oid],on_time=on_time[oid],shortage=un))
        for cid,c in contracts.items():
            obligation=number(c,"min_supply_qty_remaining_horizon",0)
            if obligation>0:bound("contract_minimum_supply",obligation,contract_supply[cid],cid)
            elif number(c,"min_supply_qty",0)>0 and value(c,"min_supply_qty_remaining_horizon") is None:
                raise DataError(f"Contract {cid}: min_supply_qty not normalized to horizon; supply explicit min_supply_qty_remaining_horizon, even if zero")

        # Inventory snapshots and expiry disposal are optimizer decisions, not trusted balances.
        for r in rows("inventory"):
            it,lo,d,tag=r["item_id"],r["location_id"],plan_day(r["date"]),_origin(r["origin_tag"])
            p=knownpool(it,lo,tag);uniq("inventory",(p,d));q=number(r,"quantity")
            closing[p,d]+=q
            if tag in expire and d>=expire[tag]:
                eq("expired_stock",q,0,(p,d))
        for r in rows("expiry_disposal"):
            key=ast.literal_eval(r["key"])
            if not isinstance(key,tuple) or len(key)!=4:raise DataError("Invalid expiry_disposal key")
            it,lo,raw_day,raw_tag=key;d=plan_day(raw_day);tag=_origin(raw_tag);p=knownpool(it,lo,tag)
            uniq("expiry_disposal",(p,d))
            q=number(r,"quantity")
            test("expiry_disposal_eligibility",tag in expire and d>=expire[tag],(p,d),dt(d),"expired lot only")
            waste[p,d]+=q

        # Recover the unreported pool-specific consumption from independent mass balance.
        # A positive residual is consumption; aggregated residual must exactly equal recipe inputs.
        pools=set(stock)
        for ledger in (inflow,outflow,closing,waste):
            pools.update(p for p,d in ledger)
        implied_consumption=defaultdict(float);total_stock=defaultdict(float)
        for p in sorted(pools,key=str):
            it,lo,tag=p;prev=stock[p]
            for d in range(H):
                residual=prev+inflow[p,d]-outflow[p,d]-waste[p,d]-closing[p,d]
                test("pool_inventory_balance",residual>=-tolerance,(p,dt(d)),residual,"nonnegative implied consumption","Unfunded stock, shipment or disposal")
                if tag in expire and d>=expire[tag]:
                    eq("expired_consumption",residual,0,(p,dt(d)))
                implied_consumption[it,lo,d]+=residual
                total_stock[it,lo,d]+=closing[p,d]
                prev=closing[p,d]
        for k in set(implied_consumption)|set(required_input):
            eq("recipe_input_balance",implied_consumption[k],required_input[k],k,"Stock draw must equal independently calculated recipe and fixed consumption")
        safety=defaultdict(float)
        for r in rows("safety_shortfall"):
            key=ast.literal_eval(r["key"])
            if not isinstance(key,tuple) or len(key)!=3:raise DataError("Invalid safety_shortfall key")
            it,lo,raw_day=key;d=plan_day(raw_day)
            if (it,lo) not in locs:raise DataError("Unknown safety stock item/location")
            uniq("safety_shortfall",(it,lo,d))
            safety[it,lo,d]+=number(r,"quantity")
        for (it,lo),master in locs.items():
            for d in range(H):
                k=(it,lo,d);q=total_stock[k];physical=q+unavailable[it,lo]
                if value(master,"max_stock_qty") is not None:
                    bound("storage_stock_limit",physical,number(master,"max_stock_qty"),k)
                rid=value(master,"storage_resource_id")
                if rid:use(rid,d,physical*number(master,"storage_capacity_per_unit",1))
                target=number(master,"safety_stock_qty",0)
                if require_safety_stock:bound("safety_stock_policy",target,q,k)
                elif target>0 and value(master,"safety_stock_penalty") is not None:
                    bound("soft_safety_stock_balance",target,q+safety[k],k)
                if target-q>tolerance:
                    warnings.append(f"Safety stock target missed: {k} ({q:.6g}/{target:.6g}); soft policy unless requested hard")
        # Capacity across ALL products, variants, purchase, transport, fixed and storage.
        for k in sorted(set(cap)|set(usage),key=str):
            u=usage[k]
            if k not in cap:
                fail("missing_capacity",k,u,"explicit capacity");continue
            bound("shared_resource_capacity",u,cap[k],(k[0],dt(k[1])))
            resource_rows.append(dict(resource_id=k[0],date=dt(k[1]),capacity=cap[k],used=u,slack=cap[k]-u))
        stats.update(order_count=len(orders), total_shortage=sum(r["shortage"] for r in order_rows),
                     total_on_time=sum(r["on_time"] for r in order_rows), pool_count=len(pools))
        if check_reported:
            # Cross-check derived reports; an alleged resource report cannot hide overload.
            actual_material=defaultdict(float)
            for r in rows("production_material_plan"):
                k=(r["variant_id"],r["route_id"],plan_day(r["start_date"]),plan_day(r["date"]),r["item_id"],r["location_id"],str(r["flow_type"]).upper())
                actual_material[k]+=number(r,"quantity")
            for k in set(actual_material)|set(expected_material):
                eq("reported_material_reconciliation",actual_material[k],expected_material[k],k)
            expected_resource={(r["resource_id"],r["date"]):r for r in resource_rows}
            for r in rows("resource_usage"):
                k=r["resource_id"],dt(plan_day(r["date"]))
                uniq("resource_usage",k)
                if k not in expected_resource:raise DataError(f"Unexpected resource report key {k}")
                e=expected_resource.pop(k)
                for col in ("capacity","used","slack"):
                    eq("reported_resource_reconciliation",number(r,col,nonnegative=False),e[col],(k,col))
            for k in expected_resource:fail("reported_resource_reconciliation",k,"missing","recomputed capacity row")
            expected_order={r["sales_order_line_id"]:r for r in order_rows}
            for r in rows("order_service"):
                oid=r["sales_order_line_id"];uniq("order_service",oid)
                if oid not in expected_order:raise DataError(f"Unexpected order report key {oid}")
                e=expected_order.pop(oid)
                for col in ("demand","delivered","on_time","shortage"):
                    eq("reported_order_reconciliation",number(r,col),e[col],(oid,col))
            for k in expected_order:fail("reported_order_reconciliation",k,"missing","recomputed order row")
        return finish("FAIL" if violations else "PASS")
    except (DataError, KeyError, TypeError, ValueError, SyntaxError, OverflowError, AttributeError) as e:
        fail("audit_input_or_unsupported", "audit", type(e).__name__, "complete valid evidence", str(e))
        return finish("ERROR")


def _self_test():
    """Self-contained integration and adversarial tests (optimizer used only for fixtures)."""
    import copy
    import json
    from scm_compute import sample_tables, optimize_network
    from scm_compute.schema import jsonable
    tables=sample_tables()
    params=dict(as_of="2026-12-17",horizon_days=10)
    plan=optimize_network(tables,**params,shortage_penalty=100,late_penalty=5)
    baseline=validate_plan(tables,plan,**params)
    assert baseline["passed"], baseline["violations"][:10]
    print("PASS baseline",baseline["summary"]["check_count"])
    assert validate_plan(tables,jsonable(plan),**params)["passed"]
    print("PASS JSON roundtrip")
    scenarios=[]
    def mutate(name,table,col,fn,expected):
        p=copy.deepcopy(plan)
        pos=p[table].index[0]
        p[table].loc[pos,col]=fn(p[table].loc[pos,col])
        scenarios.append((name,tables,p,expected))
    mutate("excess_purchase","purchase","quantity",lambda x:x+100,"shared_resource_capacity")
    mutate("wrong_arrival_date","purchase","arrival_date",lambda x:str((pd.Timestamp(x)+pd.Timedelta(days=1)).date()),"procurement_lead_time")
    mutate("fractional_batch","production","batches",lambda x:x+0.5,"integer_batch")
    mutate("wrong_finish","production","finish_date",lambda x:str((pd.Timestamp(x)-pd.Timedelta(days=1)).date()),"production_finish")
    mutate("falsified_inventory","inventory","quantity",lambda x:x+9,"recipe_input_balance")
    mutate("unapproved_origin","delivery","origin_tag",lambda x:"('ROUTE', 'P1', 'UNKNOWN')","customer_qualification")
    mutate("hidden_material","production_material_plan","quantity",lambda x:x+10,"reported_material_reconciliation")
    mutate("fake_resource_report","resource_usage","used",lambda x:x+8,"reported_resource_reconciliation")
    mutate("double_delivery","delivery","quantity",lambda x:x+100,"order_quantity")
    mutate("transport_delay","transfer","arrival_date",lambda x:str((pd.Timestamp(x)+pd.Timedelta(days=1)).date()),"transport_lead_time")
    t=Tables(tables);t.data["f_resource_capacity"].loc[t.data["f_resource_capacity"].resource_id=="REACTOR","available_capacity"]=0
    scenarios.append(("reduced_resource_capacity",t,plan,"shared_resource_capacity"))
    t=Tables(tables);t.data["m_sales_contract"]["min_supply_qty_remaining_horizon"]=999
    scenarios.append(("contract_minimum",t,plan,"contract_minimum_supply"))
    t=Tables(tables);t.data["m_customer_qualification"]["approval_status"]="DENIED"
    scenarios.append(("revoked_qualification",t,plan,"customer_qualification"))
    t=Tables(tables);t.data["m_item_location"]["max_stock_qty"]=0
    scenarios.append(("storage_limit",t,plan,"storage_stock_limit"))
    t=Tables(tables);t.data["m_sourcing_option"]["min_order_qty"]=999
    scenarios.append(("MOQ",t,plan,"minimum_order_qty"))
    t=Tables(tables);t.data["m_process_operation"].loc[t.data["m_process_operation"].operation_id=="A2","processing_time"]=48
    scenarios.append(("changed_precedence_duration",t,plan,"production_finish"))
    for name,t,p,expected in scenarios:
        audit=validate_plan(t,p,**params)
        codes={r["constraint"] for r in audit["violations"]}
        assert not audit["passed"] and expected in codes, (name,expected,codes,audit["violations"][:4])
        print(f"PASS injected {name}: {expected}")
    p=copy.deepcopy(plan);del p["inventory"]
    assert validate_plan(tables,p,**params)["status"]=="ERROR"
    print("PASS missing evidence fails closed")
    assert not validate_plan(tables,plan,**params,require_on_time=True)["passed"]
    print("PASS stricter on-time policy")
    # Alternate sourcing variant and a feasible all-shortage plan after equipment shutdown.
    for rid in ("SUP1","REACTOR"):
        t=Tables(tables);t.data["f_resource_capacity"].loc[t.data["f_resource_capacity"].resource_id==rid,"available_capacity"]=0
        p=optimize_network(t,**params,shortage_penalty=100,late_penalty=5)
        audit=validate_plan(t,p,**params)
        assert audit["passed"],audit["violations"][:10]
        print(f"PASS independent scenario {rid}")
    print(f"ALL {len(scenarios)+6} validation tests passed")
    print(json.dumps(baseline["summary"],ensure_ascii=False,indent=2))

if __name__=="__main__":
    import sys
    if sys.argv[1:]==["--self-test"]:
        _self_test()
    else:
        print(__doc__)
