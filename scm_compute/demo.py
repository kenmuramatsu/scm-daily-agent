"""Synthetic multi-stage, co-product and shared-resource example (not real customer data)."""
import pandas as pd
from .schema import SCHEMA,Tables

def sample_tables(as_of="2026-12-17", horizon_days=14):
    d={k:[] for k in SCHEMA}; start=pd.Timestamp(as_of)
    def add(k,**r):d[k].append(r)
    for it,typ in [("R","RAW"),("R2","RAW"),("I","INTERMEDIATE"),("W","COPRODUCT"),("A","PRODUCT"),("B","PRODUCT")]:
        add("m_item",item_id=it,item_name=it,item_type=typ,item_group=typ,base_uom="t")
        add("m_item_location",item_id=it,location_id="P1",max_stock_qty=500,safety_stock_qty=0)
    for it in ("A","B"):add("m_item_location",item_id=it,location_id="CWH",max_stock_qty=300,safety_stock_qty=0)
    for loc,typ in [("P1","PLANT"),("CWH","CUSTOMER"),("S1LOC","SUPPLIER"),("S2LOC","SUPPLIER")]:add("m_location",location_id=loc,location_name=loc,location_type=typ)
    for p,role in [("S1","SUPPLIER"),("S2","SUPPLIER"),("CA","CUSTOMER"),("CB","CUSTOMER")]:add("m_party",party_id=p,party_name=p,party_role=role)
    for r,typ,cap in [("SUP1","SUPPLY",30),("SUP2","SUPPLY",20),("REACTOR","MACHINE",16),("STEAM","UTILITY",35),("TRUCK","TRANSPORT",60)]:
        add("m_resource",resource_id=r,resource_name=r,resource_type=typ,location_id="P1",capacity_uom="h" if r=="REACTOR" else "t")
        for n in range(horizon_days):
            day=start+pd.Timedelta(days=n)
            add("f_resource_capacity",resource_id=r,period_start=day.isoformat(),period_end=(day+pd.Timedelta(days=1)).isoformat(),available_capacity=cap,maintenance_capacity_loss=0,capacity_status="OPEN")
    for sid,item,supplier,site,rs,price in [("SRC1","R","S1","S1LOC","SUP1",4),("SRC2","R2","S2","S2LOC","SUP2",6)]:
        add("m_sourcing_option",sourcing_id=sid,supplier_id=supplier,item_id=item,source_location_id=site,destination_location_id="P1",procurement_lead_time=1,min_order_qty=5,capacity_resource_id=rs,unit_price=price,currency="JPY",approval_status="APPROVED")
    add("m_transport_lane",lane_id="L1",origin_location_id="P1",destination_location_id="CWH",transit_lead_time=1,capacity_resource_id="TRUCK",unit_transport_cost=1,currency="JPY",allowed_item_group="PRODUCT")
    for route,item,target in [("RA","A",8),("RB","B",10)]:
        add("m_process_route",route_id=route,route_name=route,location_id="P1",target_item_id=item,min_batch_qty=target,max_batch_qty=target,approval_status="APPROVED")
    for op,route in [("A1","RA"),("A2","RA"),("B1","RB")]:
        add("m_process_operation",operation_id=op,route_id=route,operation_name=op,reference_batch_qty=10,processing_time=8,waiting_time=0,setup_time=0,release_time=0)
        add("m_operation_resource",operation_id=op,resource_id="REACTOR",required_qty_per_batch=8,fixed_usage_qty=0,usage_duration=8)
        add("m_operation_resource",operation_id=op,resource_id="STEAM",required_qty_per_batch=10 if op!="A2" else 5,fixed_usage_qty=0,usage_duration=8)
        add("m_cost_rate",cost_rate_id="cost_"+op,cost_target_type="OPERATION",cost_target_id=op,cost_type="PROCESSING",cost_behavior="VARIABLE",cost_basis="BATCH",unit_cost=5,currency="JPY")
    add("m_operation_dependency",predecessor_operation_id="A1",successor_operation_id="A2",dependency_type="FS",min_time_lag=0,overlap_allowed=False)
    for op,it,typ,qty in [("A1","R","INPUT",10),("A1","I","OUTPUT",10),("A2","I","INPUT",10),("A2","A","OUTPUT",8),("A2","W","OUTPUT",2),("B1","R","INPUT",10),("B1","B","OUTPUT",10)]:
        add("m_operation_material",operation_id=op,item_id=it,location_id="P1",flow_type=typ,quantity_per_batch=qty)
    add("m_material_substitution",substitution_id="SUB1",original_item_id="R",substitute_item_id="R2",operation_id="A1",substitution_ratio=1,approval_status="APPROVED")
    add("m_material_substitution",substitution_id="SUB2",original_item_id="R",substitute_item_id="R2",operation_id="B1",substitution_ratio=1,approval_status="APPROVED")
    for cust,it,rid,qty,price in [("CA","A","RA",40,30),("CB","B","RB",50,24)]:
        add("m_customer_qualification",qualification_id="Q"+it,customer_id=cust,item_id=it,ship_to_location_id="CWH",approved_location_id="P1",approved_route_id=rid,approval_status="APPROVED")
        add("m_sales_contract",contract_id="K"+it,customer_id=cust,item_id=it,sales_channel_id="DIRECT",contract_price=price,currency="JPY",min_supply_qty=0)
        add("f_sales_order",consumes_forecast=True,sales_order_line_id="SO"+it,customer_id=cust,item_id=it,contract_id="K"+it,sales_channel_id="DIRECT",ship_to_location_id="CWH",order_qty=qty,delivered_qty=0,order_date=start.isoformat(),requested_delivery_date=(start+pd.Timedelta(days=5)).isoformat(),promised_delivery_date=(start+pd.Timedelta(days=5)).isoformat(),unit_price=price,currency="JPY",status="OPEN")
        for j in range(20):
            day=start-pd.Timedelta(days=(20-j)*7)
            vol=qty+(j%4-1)*5
            add("f_sales_order",consumes_forecast=True,sales_order_line_id=f"H{it}{j}",customer_id=cust,item_id=it,sales_channel_id="DIRECT",ship_to_location_id="CWH",order_qty=vol,delivered_qty=vol,order_date=day.isoformat(),requested_delivery_date=(day+pd.Timedelta(days=2)).isoformat(),promised_delivery_date=(day+pd.Timedelta(days=2)).isoformat(),unit_price=price,currency="JPY",status="CLOSED")
    add("f_inventory",snapshot_at=start.isoformat(),item_id="R",location_id="P1",lot_id="L-R",on_hand_qty=20,reserved_qty=0,inventory_status="AVAILABLE")
    # Completed history only, no remaining commitments.
    for j in range(6):
        od=start-pd.Timedelta(days=60-j*5);ed=od+pd.Timedelta(days=2+j%3)
        add("f_purchase_order",purchase_order_line_id=f"POH{j}",sourcing_id="SRC1",item_id="R",order_qty=10,received_qty=10,order_date=od.isoformat(),expected_arrival_date=ed.isoformat(),unit_price=4,currency="JPY",status="RECEIVED")
        add("f_execution_event",event_id=f"RE{j}",event_type="PURCHASE_RECEIPT",event_at=ed.isoformat(),order_id=f"POH{j}",item_id="R",location_id="P1",quantity=10)
        add("f_production_operation",production_order_id=f"MOH{j}",operation_instance_id=f"OPH{j}",operation_id="B1",actual_start_at=od.isoformat(),actual_end_at=(od+pd.Timedelta(hours=8+j%2)).isoformat(),remaining_qty=0,status="COMPLETE")
        for typ,it,q in [("CONSUME","R",10),("PRODUCE","B",9.5+j%2*.5),("OPERATION_COMPLETE","B",0)]:
            add("f_execution_event",event_id=f"Y{j}{typ}",event_type=typ,event_at=ed.isoformat(),order_id=f"MOH{j}",operation_id="B1",item_id=it,location_id="P1",quantity=q)
    for a,b,h,c in [("A","B",1,10),("B","A",3,30),("A","C",3,30),("C","A",2,20),("B","C",1,10),("C","B",3,30)]:
        add("m_changeover",resource_id="REACTOR",from_item_id=a,to_item_id=b,changeover_time=h,changeover_cost=c)
    # Preserve all documented columns even when tables are empty.
    return Tables({k:pd.DataFrame(rows,columns=list(dict.fromkeys([*SCHEMA[k],*(c for r in rows for c in r)]))) for k,rows in d.items()})
