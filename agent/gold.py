"""Six Gold tables. Compare same fiscal periods and retain unassigned variance."""
from .plan import *
COLS={
'g_plan':'plan_id,as_of_at,plan_type,plan_status,baseline_plan_id,horizon_start,horizon_end,solver_status,validation_status',
'g_plan_daily':'plan_id,plan_date,record_type,item_id,item_name,customer_id,customer_name,quantity,quantity_uom,revenue_amount,incremental_cost_amount,reference_id,event_id,action_id,impact_amount',
'g_event':'event_id,detected_at,event_scope,event_type,target_id,description,source_ref,before_value,after_value,status,published,evidence,assumption,watch_id,paths,note',
'g_action':'action_id,action_version,created_at,description,owner_id,planned_execution_at,status',
'g_event_action':'event_id,action_id,action_version',
'g_plan_context':'plan_id,context_type,context_id,context_version'}
def ledger(path,cfg,day):
    start,end=fiscal(day);seen=defaultdict(set);rows=records(path)
    for r in rows:
        d=r['plan_date'];k=r['record_type']
        check(start<=d<=end and dt(d).isoformat()==d and k in ['PRODUCTION','SALES','INVENTORY','PROCUREMENT','LOGISTICS','COST'],'対象期間・区分エラー '+str(path))
        seen[d].add(k)
        if k in ['PRODUCTION','PROCUREMENT','INVENTORY']:check(r['quantity_uom']==cfg['uom'] and r.get('quantity')!='','数量・単位エラー')
        if k=='SALES':check(r.get('revenue_amount') not in ('',None),'売上未入力')
        for x in ['quantity','incremental_cost_amount','revenue_amount']:
            r[x]=float(r.get(x) or 0)
            check(math.isfinite(r[x]),'台帳数値エラー')
        if k=='SALES' and r['revenue_amount']!=0:check(r.get('customer_id') and r.get('item_id'),'売上の顧客・品目ID不足')
        if k!='SALES':check(r['revenue_amount']==0,'売上はSALESのみに計上')
        if any(c in r for c in ('plan_id','event_id','action_id','impact_amount')):raise ValueError('台帳にGold管理IDを含めないでください')
    required={'SALES','INVENTORY','PROCUREMENT','PRODUCTION'}
    check(all(seen[d]>=required for d in days(start,(dt(end)-dt(start)).days+1)),'年度の日別台帳が不完全です。欠測日は補完せず確認してください '+str(path))
    return rows
def kpis(rows,d1,d2):
    metric=dict(revenue=0.,cost=0.,production=0.,procurement=0.,inventory=0.)
    for r in rows:
        d=r['plan_date'];k=r['record_type']
        if not d1<=d<=d2:continue
        metric['revenue']+=r.get('revenue_amount',0);metric['cost']+=r.get('incremental_cost_amount',0)
        if k in ('PRODUCTION','PROCUREMENT') or (k=='INVENTORY' and d==d2):metric[k.lower()]+=r['quantity']
    metric['profit']=metric['revenue']-metric['cost']
    return {k:round(v,5) for k,v in metric.items()}
def make_gold(org,ctx,events,regular,winner,report):
    day,cfg,policy,_=ctx;yesterday=plus(day,-1)
    start,end=fiscal(day);mstart=day[:7]+'-01';mend=plus((dt(mstart)+timedelta(days=32)).replace(day=1).isoformat(),-1)
    bid='BASE-'+start[:4];pid='PROPOSAL-'+day
    g={k:[] for k in COLS};g['meta']=dict(company_id=org.name,sample=cfg['sample'],currency='JPY',basis='as_of_start',note='通常運用と対策後はいずれも試算')
    def newplan(i,t,kind,status,rows,calc=False):
        g['g_plan'].append(dict(plan_id=i,as_of_at=t,plan_type=kind,plan_status=status,baseline_plan_id=bid,horizon_start=start,horizon_end=end,solver_status='optimal' if calc else '',validation_status='PASS' if calc else ''))
        g['g_plan_daily'].extend(dict(r,plan_id=i) for r in rows)
    base=ledger(org/'baseline'/(start[:4]+'.csv'),cfg,day)
    bday=cfg['baseline_date'] if isinstance(cfg['baseline_date'],str) else cfg['baseline_date'][start[:4]]
    check(dt(bday)<=dt(day),'計画策定日が未来です')
    newplan(bid,bday,'BASELINE','FROZEN',base)
    versions={'baseline':base}
    if fiscal(yesterday)==(start,end) and yesterday>=bday:
        previous=ledger(org/'inputs'/yesterday/'outlook.csv',cfg,day)
        versions['previous']=previous
        newplan('PRIOR-'+yesterday,yesterday,'PRIOR','REFERENCE',previous)
    current=ledger(org/'inputs'/day/'outlook.csv',cfg,day)
    dates=set(calendar(day,cfg))
    outside=[r for r in current if r['plan_date'] not in dates]
    def blend(r):return outside+[x for x in r['rows'] if start<=x['plan_date']<=end]
    normal=blend(regular);proposal=blend(winner)
    versions.update(current_outlook=current,standard=normal,proposal=proposal)
    newplan('STANDARD-'+day,day,'NO_ACTION','SIMULATION',normal,True)
    newplan(pid,day,'WITH_ACTION','PROPOSED',proposal,True)
    s=winner['summary'];chosen=[x for x in policy['options'] if x['id'] in s['actions']]
    action_id='ACT-'+day
    label=' ＋ '.join(a['label'] for a in chosen) or '通常運用を継続'
    owner='・'.join(dict.fromkeys(a['owner'] for a in chosen)) or '生産管理'
    def link(eid,aid):g['g_event_action'].append(dict(event_id=eid,action_id=aid,action_version=1))
    def act(aid,label,owner,status,reflected):
        g['g_action'].append(dict(action_id=aid,action_version=1,description=label,created_at=day,owner_id=owner,planned_execution_at=day,status=status))
        if reflected:g['g_plan_context'].append(dict(plan_id=pid,context_type='ACTION',context_id=aid,context_version=1))
    if chosen:
        act(action_id,label,owner,'PENDING',True)
        events.append(dict(event_type='対応案の効果',event_scope='INTERNAL',description='複数の変化に対する一括対応',target_id='全体',paths=[],source_ref='portfolio.csv',impact=delta(winner['daily'],regular['daily']),bundle=True))
    for i,e in enumerate(events):
        eid='EV-'+day+'-'+str(i+1).zfill(3);e['event_id']=eid
        impacted=e.get('impact') is not None
        ev={x:e[x] for x in COLS['g_event'].split(',') if x in e}
        ev.update(detected_at=day,status='試算済' if impacted else '要確認')
        g['g_event'].append(ev)
        if impacted:
            g['g_plan_context'].append(dict(plan_id=pid,context_type='EVENT',context_id=eid,context_version=1))
            if chosen:link(eid,action_id)
            for d,v in e['impact'].items():
                if d>end:continue
                g['g_plan_daily'].append(dict(plan_id=pid,plan_date=d,record_type='IMPACT',event_id=eid,action_id=action_id if e.get('bundle') else '',impact_amount=v))
        else:
            a='REVIEW-'+eid
            act(a,e.get('note','前提を確認'),e.get('review_owner','事業企画'),'要確認',False);link(eid,a)
    report.update(selected_label=label,owner=owner,periods={})
    for key,(a,b) in {'month':(mstart,mend),'year':(start,end)}.items():
        totals={v:kpis(data,a,b) for v,data in versions.items()}
        explained=sum(r['impact_amount'] for r in g['g_plan_daily'] if r['record_type']=='IMPACT' and a<=r['plan_date']<=b)
        for v in ('previous','baseline','standard'):
            if v not in totals:continue
            diffs={k:round(totals['proposal'][k]-amount,5) for k,amount in totals[v].items()}
            totals['vs_'+v]=diffs
            if v!='standard':
                totals['residual_vs_'+v]=round(diffs['profit']-explained,5)
        totals['explained']=round(explained,5);report['periods'][key]=totals
    return g
def export_gold(g,out):
    save(out/'gold.json',g)
    for name,cols in COLS.items():
        rows=[{k:r.get(k,'') for k in cols.split(',')} for r in g[name]]
        export(out/'gold'/(name+'.csv'),rows,cols.split(','))

