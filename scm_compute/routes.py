"""Route compilation: finish-start precedence, gross material flows, approved substitutions."""
from collections import defaultdict
from itertools import product
import math
from .schema import DataError, value, number, approved

def compile_routes(t,max_variants=64):
    ops=defaultdict(list); mats=defaultdict(list); resources=defaultdict(list); deps=defaultdict(list); subs=defaultdict(list)
    for r in t.rows("m_process_operation",["operation_id","route_id","processing_time"]): ops[r["route_id"]].append(r)
    for r in t.rows("m_operation_material",["operation_id","item_id","flow_type","quantity_per_batch"]): mats[r["operation_id"]].append(r)
    for r in t.rows("m_operation_resource",["operation_id","resource_id","required_qty_per_batch"]): resources[r["operation_id"]].append(r)
    for r in t.rows("m_operation_dependency",["predecessor_operation_id","successor_operation_id"]): deps[r["successor_operation_id"]].append(r)
    for r in t.rows("m_material_substitution",["original_item_id","substitute_item_id","operation_id","substitution_ratio","approval_status"],optional=True):
        if approved(r): subs[r["operation_id"],r["original_item_id"]].append(r)
    output=[]
    for route in t.rows("m_process_route",["route_id","location_id","approval_status","target_item_id"]):
        if not approved(route): continue
        rid=route["route_id"]; loc=route["location_id"]; byid={r["operation_id"]:r for r in ops[rid]}
        if not byid: raise DataError(f"No operations for route {rid}")
        start={}; end={}; todo=set(byid)
        while todo:
            ready=sorted([k for k in todo if all(p["predecessor_operation_id"] in start for p in deps[k])],key=str)
            if not ready: raise DataError(f"Cycle or external predecessor in route {rid}: {todo}")
            for k in ready:
                op=byid[k]; duration=sum(number(op,c,0) for c in ["setup_time","processing_time","waiting_time","release_time"])
                duration=max(24.0,duration) # no same-day production availability
                start[k]=0
                for p in deps[k]:
                    if str(value(p,"dependency_type","FS")).upper() not in {"FS","FINISH_START"} or bool(value(p,"overlap_allowed",False)):
                        raise DataError("Network planner supports finish-start only; use detailed scheduler for overlap")
                    if value(p,"max_time_lag") is not None: raise DataError("Maximum time lag requires detailed scheduler")
                    start[k]=max(start[k],end[p["predecessor_operation_id"]]+number(p,"min_time_lag",0))
                end[k]=start[k]+duration;todo.remove(k)
        slots=[]; fixed=[]; use=[]; processing_cost=0.0
        for k,op in byid.items():
            for r in mats[k]:
                qty=number(r,"quantity_per_batch")
                typ=str(r["flow_type"]).upper()
                if typ not in {"INPUT","OUTPUT","WASTE"}: raise DataError(f"Unsupported flow type {typ}")
                if value(r,"alternative_group_id") is not None: raise DataError("Use m_material_substitution, not ambiguous material groups")
                # quantity_per_batch is NET output / gross input, do not apply yield twice.
                d=number(r,"flow_time_offset",0 if typ=="INPUT" else end[k]-start[k])
                if typ!="INPUT" and d<24: raise DataError("Daily planner requires output available no earlier than next day")
                offset=math.ceil((start[k]+d)/24) if typ!="INPUT" else math.floor((start[k]+d)/24)
                place=value(r,"location_id",loc)
                f=(typ,r["item_id"],place,offset,qty)
                if typ=="INPUT":
                    choices=[f]
                    for s in subs[k,r["item_id"]]:
                        ratio=number(s,"substitution_ratio")
                        if ratio<=0: raise DataError("Substitution ratio must be positive")
                        choices.append((typ,s["substitute_item_id"],place,offset,qty*ratio))
                    slots.append(choices)
                else: fixed.append(f)
            for r in resources[k]:
                if value(r,"alternative_group_id") is not None: raise DataError("Compile alternative equipment to separate approved routes")
                amount=number(r,"required_qty_per_batch")+number(r,"fixed_usage_qty",0)
                begin=start[k]+number(r,"usage_start_offset",0); dur=number(r,"usage_duration",number(op,"processing_time",24))
                if dur<=0: dur=24
                finish=begin+dur
                for d in range(math.floor(begin/24),math.ceil(finish/24)):
                    share=max(0,min(finish,24*(d+1))-max(begin,24*d))/dur
                    if share: use.append((r["resource_id"],d,amount*share))
        n=math.prod(len(s) for s in slots)
        if n>max_variants: raise DataError(f"Route {rid}: {n} substitution variants exceed limit {max_variants}")
        for j,combo in enumerate(product(*slots)):
            flows=list(combo)+fixed
            target=sum(q for typ,it,lo,d,q in flows if typ=="OUTPUT" and it==route["target_item_id"])
            if target<=0: raise DataError(f"Route {rid} does not output target")
            if target<number(route,"min_batch_qty",0) or target>number(route,"max_batch_qty",target): raise DataError(f"Fixed target batch outside limits: {rid}")
            output.append({"route_id":rid,"variant_id":f"{rid}:{j}","location_id":loc,"target_item_id":route["target_item_id"],
                           "target_qty":target,"flows":flows,"usage":use,"operation_ids":list(byid),"operation_start":start,"operation_end":end,
                           "last_day":max([math.ceil(max(end.values())/24)]+[d for _,_,_,d,_ in flows]+[d for _,d,_ in use])})
    return output
