"""Import functions individually, or call run(method, tables, **parameters)."""
from .schema import Tables, SCHEMA, DataError, jsonable
from .optimization import optimize_network, sequence_changeovers
from .analytics import lead_time_profile, yield_profile, robust_anomalies, safety_stock_bootstrap
from .forecast import demand_forecast, net_forecast, forecast_demand_orders
from .simulation import trace_impact, inventory_projection, monte_carlo_inventory, compare_scenarios
from .routes import compile_routes
from .demo import sample_tables

REGISTRY = {
    "optimize_network": ("数理最適化",optimize_network,["m_item","m_item_location","m_process_route","m_process_operation","m_operation_material","m_operation_dependency","m_resource","m_operation_resource","f_resource_capacity","m_sourcing_option","m_transport_lane","m_customer_qualification","f_sales_order","f_inventory","m_cost_rate","m_material_substitution","m_sales_contract","f_purchase_order","f_production_order","f_production_operation","f_transfer_order"]),
    "sequence_changeovers": ("数理最適化",sequence_changeovers,["m_changeover"]),
    "lead_time_profile": ("統計処理",lead_time_profile,["f_purchase_order","f_execution_event","f_production_operation"]),
    "yield_profile": ("統計処理",yield_profile,["f_execution_event"]),
    "robust_anomalies": ("統計処理",robust_anomalies,[]),
    "safety_stock_bootstrap": ("統計処理",safety_stock_bootstrap,[]),
    "forecast_demand_orders": ("需要予測",forecast_demand_orders,["f_demand_forecast","f_sales_order","m_sales_contract"]),
    "demand_forecast": ("需要予測",demand_forecast,["f_sales_order"]),
    "net_forecast": ("需要予測",net_forecast,["f_demand_forecast","f_sales_order"]),
    "trace_impact": ("シミュレーション",trace_impact,["m_operation_material","m_operation_dependency","m_operation_resource","f_sales_order"]),
    "inventory_projection": ("シミュレーション",inventory_projection,["f_inventory","m_item_location"]),
    "monte_carlo_inventory": ("シミュレーション",monte_carlo_inventory,[]),
    "compare_scenarios": ("シミュレーション",compare_scenarios,["optimize_network と同一"]),
}
def describe():
    import inspect
    return [{"method":k,"category":v[0],"tables":v[2],"signature":str(inspect.signature(v[1])),"description":v[1].__doc__} for k,v in REGISTRY.items()]
def run(method,tables=None,*,as_json=False,**kwargs):
    if method not in REGISTRY:raise DataError(f"Unknown method {method}")
    f=REGISTRY[method][1]
    if method in {"robust_anomalies","monte_carlo_inventory","safety_stock_bootstrap"}:out=f(**kwargs)
    elif method=="net_forecast":
        t=Tables(tables);out=f(t.frame("f_demand_forecast"),t.frame("f_sales_order"),**kwargs)
    else:out=f(tables,**kwargs)
    return jsonable(out) if as_json else out
