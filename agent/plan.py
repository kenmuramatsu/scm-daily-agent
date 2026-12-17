"""Network solve, independent feasibility, policy gate, and financial reconciliation."""
import itertools
from collections import defaultdict
from .iohub import *
from scm_compute import optimize_network, forecast_demand_orders
from scm_compute.schema import approved, value
from scm_plan_validator import validate_plan
def calendar(day,cfg):
    # Planning can extend beyond year-end, but Gold uses this fiscal year only.
    return days(day,int(cfg['horizon_days']))
def prepare(raw,cfg,policy,day,selected):
    t=Tables(raw)
    enabled=set(selected);fees=[];used=set()
    for a in policy['options']:
        if a['id'] in enabled:
            check(a.get('eligible') is True,'未承認の施策条件')
            check(a['fee_jpy']>=0 and math.isfinite(a['fee_jpy']),'追加費用が不正')
            fees.append(a['fee_jpy'])
        if a['type']=='SUBSTITUTION':
            f=t.data['m_material_substitution']
            m=f.substitution_id.isin(a['ids'])
            check(not set(a['ids'])&used,'代替候補の二重登録');used.update(a['ids'])
            if a['id'] not in enabled:t.data['m_material_substitution']=f.loc[~m].copy()
            else:check(m.sum()==len(a['ids']) and all(approved(r) for r in f[m].to_dict('records')),'代替原料の認定不足')
        elif a['type']=='EXTRA_CAPACITY':
            if a['id'] not in enabled:continue
            f=t.data['f_resource_capacity'];resource=a['resource_id']
            selected_days=days(plus(day,a['offset']),a['days'])
            check(set(selected_days)<=set(calendar(day,cfg)),'能力変更が計画期間外')
            m=(f.resource_id==resource)&f.period_start.astype(str).str[:10].isin(selected_days)
            check(m.sum()==len(selected_days) and f.loc[m,'capacity_status'].str.upper().isin(['OPEN','AVAILABLE']).all(),'休止中又は能力情報なし')
            check(a['increment']>0 and (f.loc[m,'available_capacity']+a['increment']<=a['approved_max']).all(),'承認済み上限超過')
            f.loc[m,'available_capacity']=f.loc[m,'available_capacity']+a['increment']
        else:raise ValueError('未対応の対応手段 '+a['type'])
    if len(t.data['f_demand_forecast']):
        versions=t.data['f_demand_forecast'].forecast_version.dropna().unique()
        check(not t.data['f_demand_forecast'].forecast_version.isna().any() and len(versions)==1,'明示的に1版の需要予測を選択')
        extra=forecast_demand_orders(t,forecast_version=versions[0],as_of=day,freq=cfg['forecast_freq'])['synthetic_orders']
        if not extra.empty:
            if 'consumes_forecast' in t.data['f_sales_order']:
                extra['consumes_forecast']=False
            t.data['f_sales_order']=pd.concat([t.data['f_sales_order'],extra],ignore_index=True)
    return t,sum(fees)
def economic_rows(t,p,day,cfg,fee,fixed):
    items={r['item_id']:r['item_name'] for r in t.rows('m_item')}
    clients={r['party_id']:r['party_name'] for r in t.rows('m_party')}
    orders={r['sales_order_line_id']:r for r in t.rows('f_sales_order')}
    rows=[]
    def push(when,kind,it='',cu='',q=0,cost=0,rev=0,ref=''):
        rows.append(dict(plan_date=when,record_type=kind,item_id=it,item_name=items.get(it,it) or it,
               customer_id=cu,customer_name=clients.get(cu,cu) or cu,quantity=float(q),quantity_uom=cfg['uom'],
               revenue_amount=float(rev),incremental_cost_amount=float(cost),reference_id=ref))
    for k,kind,datefield,ref in [('purchase','PROCUREMENT','arrival_date','sourcing_id'),('production','PRODUCTION','finish_date','variant_id'),('transfer','LOGISTICS','departure_date','lane_id'),('inventory','INVENTORY','date','location_id'),('expiry_disposal','COST','date','location_id')]:
        for r in p[k].to_dict('records'):
            push(r[datefield],kind,r['item_id'],q=r['quantity'],cost=r['incremental_cost_amount'],ref=r[ref])
    for r in p['fixed_receipts'].to_dict('records'):push(r['date'],'PROCUREMENT',r['item_id'],q=r['qty'],ref='発注済')
    for r in fixed.get("fixed_flows") or []:
        if r.get("gold_type")=='PRODUCTION' and r['quantity']>0 and r['date'] in calendar(day,cfg):
            push(r['date'],'PRODUCTION',r['item_id'],q=r['quantity'],ref='確定製造')
    for r in p['delivery'].to_dict('records'):
        o=orders[r['sales_order_line_id']];q=r['quantity']
        push(r['date'],'SALES',r['item_id'],o['customer_id'],q,rev=q*o['unit_price'],ref=r['sales_order_line_id'])
    if fee:push(day,'COST',cost=fee,ref='施策固定費')
    # Explicit zero records avoid confusing zero supply with missing periods.
    for d in calendar(day,cfg):
        for k in ['PROCUREMENT','PRODUCTION','SALES','INVENTORY']:
            if not any(r['record_type']==k and r['plan_date']==d for r in rows):push(d,k,ref='ZERO')
    return rows
def daily(rows):
    out=defaultdict(float)
    for r in rows:out[r['plan_date']]+=float(r.get('revenue_amount') or 0)-float(r.get('incremental_cost_amount') or 0)
    return dict(out)
def delta(after,before):
    return {d:round(after.get(d,0)-before.get(d,0),6) for d in sorted(set(after)|set(before))}
def solve(t0,ctx,selected=()):
    day,cfg,policy,fixed=ctx
    t,fee=prepare(t0,cfg,policy,day,selected)
    check(fee<=policy['fee_budget_jpy'],'追加費用枠超過')
    args=dict(as_of=day,horizon_days=cfg['horizon_days'],**fixed)
    plan=optimize_network(t,**args,shortage_penalty=policy['shortage_penalty'],late_penalty=policy['late_penalty'],
                          time_limit=policy['seconds_per_model'],mip_gap=0)
    check(plan['status']=='optimal','最適性未確認 '+plan['status'])
    check(not any(x.startswith(('Unsupported variable','Contract ')) for x in plan['warnings']),'契約残又は変動費の定義漏れ')
    audit=validate_plan(t,plan,**args)
    check(audit['passed'],'独立検証失敗 '+str(audit['violations'][:2]))
    sm=plan['summary']
    rows=economic_rows(t,plan,day,cfg,fee,fixed)
    y=daily(rows);profit=sm['modeled_contribution_before_penalties']-fee
    check(abs(sum(y.values())-profit)<.01,'原価・利益明細の突合不一致')
    check(abs(profit-sm['service_penalty']-(sm['objective_value']-fee))<.01,'目的関数の不一致')
    orders={r['sales_order_line_id']:r for r in t.rows('f_sales_order')}
    firm=[r for r in plan['order_service'].to_dict('records') if value(orders[r['sales_order_line_id']],'demand_type')!='FORECAST']
    demand=sum(r['demand'] for r in firm);ontime=sum(r['on_time'] for r in firm);lack=sum(r['shortage'] for r in firm)
    customers=defaultdict(float)
    for r in firm:
        customers[orders[r['sales_order_line_id']]['customer_id']]+=r['on_time']
    summary=dict(id='+'.join(selected) or 'STANDARD',actions=list(selected),revenue=sm['sales_revenue'],profit=profit,fee=fee,
        objective=sm['objective_value']-fee,late_or_short=demand-ontime,firm_demand=demand,shortage=lack,
        service=(ontime/demand if demand else None),penalty=sm['service_penalty'],on_time_by_customer=dict(customers),
        audit=audit['status'],checks=audit['summary']['check_count'],mip_gap=sm.get('mip_gap'))
    return dict(summary=summary,plan=plan,audit=audit,rows=rows,daily=y)
def portfolio(t,ctx,regular):
    policy=ctx[2]
    ids=[a['id'] for a in policy['options'] if a.get('eligible')]
    check(len(ids)==len(set(ids)) and all(re.fullmatch('[a-zA-Z0-9_-]+',i) and i!='STANDARD' for i in ids),'対応案IDが不正')
    check(len(ids)<=6,'組合せは最大6手段。承認済み手段に絞ってください')
    solutions=[];table=[];ref=regular['summary']
    for n in range(len(ids)+1):
        for combo in itertools.combinations(ids,n):
            if any(len(set(combo)&set(group))>1 for group in policy.get('exclusive_groups',[])):continue
            try:r=solve(t,ctx,combo) if combo else regular
            except ValueError as e:
                table.append(dict(id='+'.join(combo),eligible=False,reason=str(e),audit='除外'));continue
            sm=r['summary'];reasons=[]
            if sm['service'] is not None and sm['service']+1e-7<policy['min_service']:reasons.append('納期遵守率不足')
            if sm['shortage']>policy['max_shortage']+1e-7:reasons.append('未納上限超過')
            for customer in policy['protected_customers']:
                if sm['on_time_by_customer'].get(customer,0)+1e-7<ref['on_time_by_customer'].get(customer,0):
                    reasons.append(customer+' 納期内数量の低下')
            sm.update(eligible=not reasons,reason=' / '.join(reasons),gain=sm['profit']-ref['profit'],score_gain=sm['objective']-ref['objective'])
            table.append(sm)
            if not reasons:solutions.append(r)
    best=max(solutions,key=lambda r:(round(r['summary']['objective'],4),-r['summary']['fee'],-len(r['summary']['actions']))) if solutions else None
    return best,table
def operational_diff(regular,best):
    out=[]
    for table,keys in [('purchase',['sourcing_id','item_id','order_date','arrival_date']),('production',['route_id','variant_id','item_id','start_date','finish_date']),('transfer',['lane_id','item_id','departure_date','arrival_date']),('delivery',['sales_order_line_id','item_id','date'])]:
        amounts=defaultdict(lambda:[0.,0.])
        for i,run in enumerate([regular,best]):
            for r in run['plan'][table].to_dict('records'):
                amounts[tuple(r[k] for k in keys)][i]+=r['quantity']
        for key,(a,b) in sorted(amounts.items()):
            if abs(a-b)>1e-6:out.append(dict(type=table,**dict(zip(keys,key)),before=a,after=b,change=b-a))
    return out

