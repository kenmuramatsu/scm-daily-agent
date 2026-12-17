import os, tempfile, platform
import numpy, scipy
from .external import assess
from .consumption import consumption_ledger, highlights, write_ledger, verify_consumption, statistical_forecast
from .exposure import exposure
from .signals import detect,describe_change,external_event,reachable
from .gold import *
from .display import render,brief
from scm_compute import lead_time_profile,yield_profile,monte_carlo_inventory
def explain(old,new,ctx,changes):
    """Sequential replacement of changed input tables at constant as-of date."""
    day,cfg,policy,_=ctx
    grouped=defaultdict(list)
    for c in changes:grouped[c['table']].append(c)
    events=[dict(describe_change(g),tables=[k]) for k,g in grouped.items()]
    if not events:return []
    names=list(grouped)
    limit=int(cfg['max_explain']);check(1<=limit<=26,'max_explain は1～26')
    if len(events)>limit:
        events=events[:limit-1]+[dict(event_type='その他の内部変化',event_scope='INTERNAL',description='複数表の同時更新',source_ref='internal_changes.json',tables=names[limit-1:],targets=[])]
    tmp=Tables(new)
    for name in names:
        tmp.data[name]=old.data[name].copy()
        if name=='f_resource_capacity':
            f=tmp.data[name];today_cap=new.data[name]
            # New calendar days beyond the previous extract are not a capacity improvement.
            end=f.period_start.astype(str).str[:10].max()
            if not pd.isna(end):
                tmp.data[name]=pd.concat([f,today_cap[today_cap.period_start.astype(str).str[:10]>end]],ignore_index=True)
    def attempt():
        try:return solve(tmp,ctx)['daily']
        except (ValueError,KeyError) as ex:return str(ex)
    previous=attempt()
    for ev in events:
        for name in ev['tables']:tmp.data[name]=new.data[name].copy()
        after=attempt()
        if isinstance(previous,dict) and isinstance(after,dict):ev['impact']=delta(after,previous)
        else:
            ev['note']='比較計画が成立しないため前提を確認'
            ev['failure']=previous if isinstance(previous,str) else after
        previous=after
    for e in events:
        if set(e['tables'])<={'m_changeover','f_execution_event','m_location','m_party'}:
            e.pop('impact',None)
            e['note']='日次モデル外の条件。現場影響を別途確認'
    return events
def diagnostic(t,day,cfg):
    res={}
    for k,fn in [('lead_time',lambda:lead_time_profile(t,as_of=day)['profile']),
                 ('forecast',lambda:statistical_forecast(t,day,cfg))]:
        try:res[k]=jsonable(fn())
        except (ValueError,KeyError,TypeError) as e:res[k]={'unavailable':str(e)}
    for it in cfg.get('yield_items',[]):
        res['yield_'+it]=jsonable(yield_profile(t,target_item_id=it,as_of=day)['profile'])
    if cfg.get('risk'):res['risk']=jsonable(monte_carlo_inventory(**cfg['risk']))
    return res
def versions():
    files=[p for folder in ['agent','dashboard','scm_compute','decision_os'] for p in (ROOT/folder).rglob('*') if p.is_file() and p.suffix in ('.py','.js','.html','.md','.json')]
    files+=[ROOT/'scm_plan_validator.py',ROOT/'run.py']
    return digest({str(p.relative_to(ROOT)):hashlib.sha256(p.read_bytes()).hexdigest() for p in files})
def run(org,day):
    cfg=read(org/'company.json');policy=read(org/'policy.json')
    check(cfg['company_id']==org.name and cfg['name'],'企業識別子・社名を確認')
    check(2<=cfg['horizon_days']<=366 and cfg['forecast_freq'] in ('D','W-MON'),'期間設定を確認')
    check(0<=policy['min_service']<=1 and policy['max_shortage']>=0,'サービス水準を確認')
    prev=plus(day,-1);paths=[org/'inputs'/d for d in [prev,day]]
    stamps=[ready(folder,d,cfg) for folder,d in zip(paths,[prev,day])]
    today_dir=paths[-1]
    fixed=read(today_dir/'fixed.json',{})
    check(set(fixed)<={'fixed_flows','fixed_resource_usage'},'固定指示の形式が不正')
    results=org/'results';results.mkdir(exist_ok=True);dest=results/day
    t0,t=[load_silver(f,d,cfg) for f,d in zip(paths,[prev,day])]
    ctx=day,cfg,policy,fixed
    signals,evidence=assess(org,day,cfg)
    settings=dict(cfg=cfg,policy=policy,watch=read(org/'watch.json'),mapping=read(org/'mapping.json',{}))
    manifest=dict(inputs=stamps,evidence=digest(evidence),settings_hash=digest(settings),baseline_hash=hashlib.sha256((org/'baseline'/(fiscal(day)[0][:4]+'.csv')).read_bytes()).hexdigest(),code_hash=versions(),python=platform.python_version(),numpy=numpy.__version__,pandas=pd.__version__,scipy=scipy.__version__)
    run_id=digest(manifest)
    if dest.exists():
        old=read(dest/'manifest.json')
        check(old['run_id']==run_id,'同日版が存在し入力又はコードが異なります。別検証環境で比較してください')
        check(old['outputs']=={k:v for k,v in hashes(dest).items() if k!='manifest.json'},'出力ファイル変更を検出')
        return dest
    silver=t  # external trials operate on copies
    diff=detect(t0,t,day,cfg['horizon_days'],cfg['forecast_freq'])
    events=explain(t0,t,ctx,diff)
    concentration=exposure(t,day)
    regular=solve(t,ctx);before_external=regular['summary'].copy()
    used=set()
    for key,(w,a) in sorted(signals.items()):
        temp=Tables(t)
        ev,note=external_event(temp,day,cfg['horizon_days'],w,a,diff,used,cfg['forecast_freq'])
        if note:ev['note']=note
        else:
            # An infeasible external trial is escalated, never interpreted as zero impact.
            after=solve(temp,ctx)
            ev.update(impact=delta(after['daily'],regular['daily']))
            regular,t=after,temp
        events.append(ev)
    for e in events:
        e['paths']=reachable(t,e.get('targets',[]))
        if 'impact' in e:e['profit_effect']=round(sum(e['impact'].values()),4)
    best,table=portfolio(t,ctx,regular)
    chosen=best or regular
    s=chosen['summary'];base=regular['summary']
    state='ESCALATE' if not best else ('PENDING' if s['actions'] else 'MONITOR')
    approver='経営会議' if state=='ESCALATE' or s['fee']>=policy['approval_over_jpy'] else 'SCM責任者'
    if state=='ESCALATE':approver='経営会議／条件再検討'
    report=dict(run_id=run_id,company=cfg['name'],sample=cfg['sample'],day=day,end=calendar(day,cfg)[-1],unit=cfg['uom'],
        state=state,approver=approver,prior_day=prev,reference=before_external,normal=base,selected=s if best else None,scenarios=table,
        recommended=[r for r in policy['options'] if best and r['id'] in s['actions']],
        external_mode=cfg['external_mode'],sources=evidence['sources'],events=events,change_count=len(diff),
        service_by_order=jsonable(chosen['plan']['order_service']),operations=operational_diff(regular,chosen),fixed=fixed,limits={k:policy[k] for k in ['fee_budget_jpy','min_service','max_shortage','protected_customers']})
    report['labels']={a['id']:a.get('short',a['label']) for a in policy['options']}
    ords={r['sales_order_line_id']:r for r in prepare(t,cfg,policy,day,s['actions'])[0].rows('f_sales_order')}
    parties={r['party_id']:r['party_name'] for r in t.rows('m_party')}
    products={r['item_id']:r['item_name'] for r in t.rows('m_item')}
    diagnostics=diagnostic(silver,day,cfg)
    net,lines=consumption_ledger(t0,silver,t,day,cfg,diagnostics)
    report['forecast_consumption']=highlights(net,parties,products)
    for service in report['service_by_order']:
        order=ords[service['sales_order_line_id']]
        service.update(customer=parties.get(order['customer_id'],order['customer_id']),product=products.get(order['item_id'],order['item_id']))
    report['service_by_order']=sorted(report['service_by_order'],key=lambda x:x['sales_order_line_id'])
    gold=make_gold(org,ctx,events,regular,chosen,report)
    if not best:report['selected_label']='該当案なし。通常運用の試算のみ'
    report['expiring']=plus(day,1)
    with tempfile.TemporaryDirectory(dir=results,prefix='.work-') as temp:
        out=Path(temp)
        export(out/'exposure.csv',concentration,['side','party_id','party_name','item_id','period_from','period_to','observed_order_amount_jpy','share_within_item','open_quantity','approved_supplier_count'])
        save(out/'config.json',settings);save(out/'evidence.json',evidence)
        save(out/'internal_changes.json',diff);save(out/'report.json',report)
        save(out/'diagnostics.json',diagnostics)
        write_ledger(out,net,lines)
        save(out/'validation.json',chosen['audit']);save(out/'solution.json',chosen['plan'])
        save(out/'standard_solution.json',regular['plan'])
        export(out/'portfolio.csv',table)
        export(out/'operations.csv',report['operations'],['type','sourcing_id','item_id','order_date','arrival_date','route_id','variant_id','start_date','finish_date','lane_id','departure_date','sales_order_line_id','date','before','after','change'])
        segment_rows=[]
        for period,metrics in report['periods'].items():
            lo,hi=fiscal(day) if period=='year' else (day[:7]+'-01',plus((dt(day[:7]+'-01')+timedelta(days=32)).replace(day=1).isoformat(),-1))
            amounts=defaultdict(lambda:defaultdict(float))
            for row in gold['g_plan_daily']:
                if row['record_type']!='SALES' or not lo<=row['plan_date']<=hi or row.get('reference_id')=='ZERO':continue
                key=(row['customer_id'],row['item_id'])
                amounts[key][row['plan_id'].split('-')[0]]+=row['revenue_amount']
            for (cust,it),rev in sorted(amounts.items()):
                segment_rows.append(dict(period=period,customer_id=cust,item_id=it,plan=rev['BASE'],prior=rev['PRIOR'] if 'previous' in metrics else None,standard=rev['STANDARD'],proposed=rev['PROPOSAL'],vs_plan=rev['PROPOSAL']-rev['BASE'],vs_standard=rev['PROPOSAL']-rev['STANDARD']))
        export(out/'sales_by_customer_item.csv',segment_rows,['period','customer_id','item_id','plan','prior','standard','proposed','vs_plan','vs_standard'])
        export_gold(gold,out)
        render(out,gold,report);brief(out,report)
        args=prepare(t,cfg,policy,day,s['actions'])[0]
        args.to_directory(out/'audit_input')
        verify_consumption(out,args,day,cfg)
        check(all(ready(f,d,cfg)==s0 for f,d,s0 in zip(paths,[prev,day],stamps)),'実行中に入力が変更されました')
        save(out/'manifest.json',dict(manifest,outputs=hashes(out),run_id=run_id))
        out.rename(dest)
    return dest
def verify(dest):
    manifest=read(dest/'manifest.json')
    check({k:v for k,v in hashes(dest).items() if k!='manifest.json'}==manifest['outputs'],'納品ファイル不一致')
    report=read(dest/'report.json');cfg=read(dest/'config.json')['cfg']
    t=Tables.from_directory(dest/'audit_input')
    validation=validate_plan(t,read(dest/'solution.json'),as_of=report['day'],horizon_days=cfg['horizon_days'],**report['fixed'])
    check(validation['passed'],'独立再検証失敗 '+str(validation['violations'][:2]))
    result=dict(state=report['state'],checks=validation['summary']['check_count'],verified=True)
    if 'forecast_consumption' in report:
        result['forecast_buckets']=verify_consumption(dest,t,report['day'],cfg)
    return result

