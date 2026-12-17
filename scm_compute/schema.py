"""Logical input contract. Required columns are per use case; optional columns are validated where used."""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np
import pandas as pd

# Primary logical keys and the minimum columns for an identifiable record.
SCHEMA = {
    "m_item": ("item_id", "item_name", "item_type", "item_group", "grade", "base_uom", "shelf_life_days"),
    "m_location": ("location_id", "location_name", "location_type", "parent_location_id", "owner_party_id", "country"),
    "m_party": ("party_id", "party_name", "party_role", "industry", "parent_party_id"),
    "m_item_location": ("item_id", "location_id", "safety_stock_qty", "max_stock_qty", "storage_resource_id", "lot_size", "storage_condition"),
    "m_sourcing_option": ("sourcing_id", "supplier_id", "item_id", "source_location_id", "destination_location_id", "procurement_lead_time", "transport_lane_id", "min_order_qty", "capacity_resource_id", "unit_price", "currency", "approval_status"),
    "m_transport_lane": ("lane_id", "origin_location_id", "destination_location_id", "transport_mode", "transit_lead_time", "capacity_resource_id", "unit_transport_cost", "allowed_item_group"),
    "m_process_route": ("route_id", "route_name", "location_id", "target_item_id", "route_version", "min_batch_qty", "max_batch_qty", "approval_status"),
    "m_process_operation": ("operation_id", "route_id", "operation_name", "reference_batch_qty", "setup_time", "processing_time", "waiting_time", "release_time"),
    "m_operation_dependency": ("predecessor_operation_id", "successor_operation_id", "dependency_type", "min_time_lag", "max_time_lag", "overlap_allowed"),
    "m_operation_material": ("operation_id", "item_id", "location_id", "flow_type", "quantity_per_batch", "yield_rate", "flow_time_offset", "alternative_group_id"),
    "m_resource": ("resource_id", "resource_name", "resource_type", "location_id", "capacity_uom", "constraint_type"),
    "m_operation_resource": ("operation_id", "resource_id", "required_qty_per_batch", "fixed_usage_qty", "usage_start_offset", "usage_duration", "alternative_group_id"),
    "f_resource_capacity": ("resource_id", "period_start", "period_end", "available_capacity", "maintenance_capacity_loss", "capacity_status"),
    "m_customer_qualification": ("qualification_id", "customer_id", "ship_to_location_id", "item_id", "application", "approved_location_id", "approved_route_id", "approved_material_id", "approved_supplier_id", "quality_spec_id", "approval_status"),
    "m_sales_contract": ("contract_id", "customer_id", "item_id", "sales_channel_id", "contract_price", "currency", "min_supply_qty", "contract_period", "delivery_lead_time", "price_revision_condition", "penalty_condition"),
    "f_demand_forecast": ("forecast_version", "customer_id", "item_id", "sales_channel_id", "ship_to_location_id", "period_start", "forecast_qty", "forecast_lower_qty", "forecast_upper_qty", "forecast_created_at", "forecast_basis"),
    "f_inventory": ("snapshot_at", "item_id", "location_id", "lot_id", "on_hand_qty", "reserved_qty", "inventory_status", "expiry_date", "route_id", "origin_location_id"),
    "f_sales_order": ("sales_order_line_id", "customer_id", "item_id", "contract_id", "sales_channel_id", "ship_to_location_id", "order_qty", "delivered_qty", "requested_delivery_date", "promised_delivery_date", "unit_price", "currency", "status", "consumes_forecast"),
    "f_purchase_order": ("purchase_order_line_id", "sourcing_id", "item_id", "order_qty", "received_qty", "order_date", "expected_arrival_date", "unit_price", "currency", "status"),
    "f_production_order": ("production_order_id", "route_id", "item_id", "location_id", "planned_qty", "completed_qty", "planned_start_at", "planned_end_at", "status"),
    "f_production_operation": ("production_order_id", "operation_instance_id", "operation_id", "planned_start_at", "planned_end_at", "actual_start_at", "actual_end_at", "remaining_qty", "status"),
    "f_transfer_order": ("transfer_order_line_id", "item_id", "lane_id", "origin_location_id", "destination_location_id", "transfer_qty", "received_qty", "planned_departure_at", "planned_arrival_at", "status"),
    "m_cost_rate": ("cost_rate_id", "cost_target_type", "cost_target_id", "cost_type", "cost_behavior", "cost_basis", "unit_cost", "currency"),
    "f_execution_event": ("event_id", "event_type", "event_at", "order_id", "operation_id", "item_id", "lot_id", "location_id", "quantity", "actual_cost"),
    "m_material_substitution": ("substitution_id", "original_item_id", "substitute_item_id", "operation_id", "substitution_ratio", "approval_status"),
    "m_changeover": ("resource_id", "from_item_id", "to_item_id", "changeover_time", "changeover_cost"),
}
KEYS = {
    "m_item": ["item_id"], "m_location": ["location_id"], "m_party": ["party_id"],
    "m_item_location": ["item_id","location_id"], "m_sourcing_option": ["sourcing_id"],
    "m_transport_lane": ["lane_id"], "m_process_route": ["route_id"],
    "m_process_operation": ["operation_id"], "m_resource": ["resource_id"],
    "m_customer_qualification": ["qualification_id"], "m_sales_contract": ["contract_id"],
    "f_sales_order": ["sales_order_line_id"], "f_purchase_order": ["purchase_order_line_id"],
    "f_production_order": ["production_order_id"], "f_production_operation": ["operation_instance_id"],
    "f_transfer_order": ["transfer_order_line_id"], "m_cost_rate": ["cost_rate_id"],
    "f_execution_event": ["event_id"], "m_material_substitution": ["substitution_id"],
    "m_changeover": ["resource_id","from_item_id","to_item_id"],
    "f_resource_capacity": ["resource_id","period_start"],
    "m_operation_dependency": ["predecessor_operation_id","successor_operation_id"],
}
class DataError(ValueError): pass

def value(r, k, default=None):
    v = r.get(k, default)
    missing = pd.isna(v)
    return default if v is None or (isinstance(missing,(bool,np.bool_)) and missing) else v

def number(r,k,default=None, *, nonnegative=True):
    v=value(r,k,default)
    if v is None: raise DataError(f"Missing numeric field {k}: {r}")
    try: x=float(v)
    except (TypeError,ValueError) as e: raise DataError(f"Invalid {k}: {v}") from e
    if not np.isfinite(x) or (nonnegative and x<0): raise DataError(f"Invalid {k}: {v}")
    return x

def approved(r):
    return str(value(r,"approval_status","")).upper() in {"APPROVED","認定済","承認済"}

def active(r):
    return str(value(r,"status","OPEN")).upper() not in {"CANCELLED","CANCELED","CLOSED","COMPLETE","COMPLETED","DELIVERED","RECEIVED"}

def timestamp(v): return pd.Timestamp(v).tz_localize(None) if pd.Timestamp(v).tzinfo else pd.Timestamp(v)

class Tables:
    def __init__(self, data):
        if isinstance(data,Tables): self.data={k:v.copy() for k,v in data.data.items()}; return
        self.data={k: (v.copy() if isinstance(v,pd.DataFrame) else pd.DataFrame(v)) for k,v in data.items()}
    @classmethod
    def from_directory(cls,path):
        return cls({p.stem:pd.read_csv(p, dtype={c:"string" for c in pd.read_csv(p,nrows=0).columns if c.endswith("_id") or c in ("lot_id", "forecast_version")}, keep_default_na=False, na_values=[""]) for p in Path(path).glob("*.csv")})
    def frame(self,name,required=()):
        if name not in self.data: raise DataError(f"Missing table: {name}")
        d=self.data[name]
        if d.empty and not len(d.columns): return pd.DataFrame(columns=list(required))
        missing=set(required)-set(d.columns)
        if missing: raise DataError(f"{name}: missing columns {sorted(missing)}")
        return d
    def rows(self,name,required=(),optional=False):
        if optional and name not in self.data: return []
        return self.frame(name,required).to_dict("records")
    def as_of(self,date):
        out={}
        at=timestamp(date)
        for name,df in self.data.items():
            d=df.copy()
            for col,op in [("valid_from","from"),("valid_to","to"),("recorded_at","from")]:
                if col in d:
                    x=pd.to_datetime(d[col],errors="raise")
                    d=d[x.isna()|((x<=at) if op=="from" else (x>at))]
            out[name]=d
        return Tables(out)
    def validate(self, *, strict=False):
        errors=[]; warnings=[]
        for name in SCHEMA:
            if name not in self.data:
                (errors if strict else warnings).append(f"Missing table: {name}"); continue
            d=self.data[name]
            if d.empty: continue
            keys=KEYS.get(name,[])
            if not set(keys)<=set(d.columns): errors.append(f"{name}: missing key {set(keys)-set(d.columns)}")
            elif keys and (d[keys].isna().any().any() or d.duplicated(keys).any()):
                errors.append(f"{name}: null or duplicate key {keys}; select one effective version")
        refs=[("m_process_operation","route_id","m_process_route","route_id"),
              ("m_operation_material","operation_id","m_process_operation","operation_id"),
              ("m_operation_material","item_id","m_item","item_id"),
              ("m_operation_resource","operation_id","m_process_operation","operation_id"),
              ("m_operation_resource","resource_id","m_resource","resource_id"),
              ("f_resource_capacity","resource_id","m_resource","resource_id"),
              ("m_sourcing_option","item_id","m_item","item_id"),
              ("f_sales_order","item_id","m_item","item_id"),
              ("m_customer_qualification","item_id","m_item","item_id"),
              ("m_operation_dependency","predecessor_operation_id","m_process_operation","operation_id"),
              ("m_operation_dependency","successor_operation_id","m_process_operation","operation_id")]
        for a,c,b,k in refs:
            x,y=self.data.get(a),self.data.get(b)
            if x is not None and y is not None and c in x and k in y:
                bad=set(x[c].dropna())-set(y[k].dropna())
                if bad: errors.append(f"{a}.{c}: orphan IDs {sorted(map(str,bad))[:10]}")
        return {"ok":not errors,"errors":errors,"warnings":warnings}
    def to_directory(self,path):
        p=Path(path); p.mkdir(parents=True,exist_ok=True)
        for name,d in self.data.items(): d.to_csv(p/f"{name}.csv",index=False)

def latest_inventory(tables,as_of):
    d=tables.frame("f_inventory",["snapshot_at","item_id","location_id","on_hand_qty"])
    if d.empty: return d
    dates=pd.to_datetime(d.snapshot_at)
    d=d[dates<=timestamp(as_of)]
    if d.empty: raise DataError("No inventory snapshot at or before as_of")
    # Contract: each snapshot is a complete population.
    return d[pd.to_datetime(d.snapshot_at)==pd.to_datetime(d.snapshot_at).max()].copy()

def jsonable(x):
    if isinstance(x,pd.DataFrame): return json.loads(x.to_json(orient="records",date_format="iso"))
    if isinstance(x,dict): return {str(k):jsonable(v) for k,v in x.items()}
    if isinstance(x,(list,tuple)): return [jsonable(v) for v in x]
    if isinstance(x,np.generic): return jsonable(x.item())
    if isinstance(x,pd.Timestamp): return x.isoformat()
    if isinstance(x,float) and not np.isfinite(x): return None
    return x
