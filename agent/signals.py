"""Detect changes to whole snapshots. Apply only bounded scenarios from company rules."""
from collections import defaultdict
from scm_compute import trace_impact
from scm_compute.schema import KEYS, latest_inventory
from .iohub import *
EXTRA={
 'm_operation_material':['operation_id','item_id','location_id','flow_type'],
 'm_operation_resource':['operation_id','resource_id'],
 'f_inventory':['item_id','location_id','lot_id'],
 'f_demand_forecast':['customer_id','item_id','sales_channel_id','ship_to_location_id','period_start']}
TITLES=dict(zip(SCHEMA, ['品目','拠点','取引先','在庫基準','調達条件','輸送条件','製造経路','工程条件','工程の依存関係','原料と産出量','設備','工程の設備負荷','供給・設備能力','顧客認定','販売契約','需要予測','在庫','受注','発注','製造指図','製造進捗','移送','原価','実績','原料代替','段取り']))
LABELS={'available_capacity':'供給・稼働可能量','maintenance_capacity_loss':'保全停止分','unit_price':'単価','consumes_forecast':'予測消込対象','order_qty':'注文量','on_hand_qty':'在庫量','delivered_qty':'納入量','reserved_qty':'引当量','forecast_qty':'需要予測','expected_arrival_date':'入荷予定','promised_delivery_date':'納期','processing_time':'処理時間','transit_lead_time':'輸送日数','procurement_lead_time':'調達日数','status':'状況','approval_status':'認定状態'}
def bucket_dates(frame, name, freq):
    if name == 'f_demand_forecast':
        return pd.to_datetime(frame.period_start, format='mixed').dt.to_period(freq).dt.end_time.dt.strftime('%Y-%m-%d')
    return frame.period_start.astype(str).str[:10]

def rows(t,name,day,n,freq='D'):
    frame=t.data[name]
    keys=KEYS.get(name,EXTRA.get(name))
    ignore={'recorded_at','snapshot_at','updated_at','forecast_created_at','forecast_version'}
    if name=='f_resource_capacity' or name=='f_demand_forecast':
        d=bucket_dates(frame,name,freq)
        frame=frame[(d>=day)&(d<plus(day,n))]
    idx={}
    for r in jsonable(frame):
        key=tuple(str(r.get(k,'')) for k in keys)
        check(key not in idx,f'{name} で一意キーが重複しました {key}。正規化が必要です')
        idx[key]={k:v for k,v in r.items() if k not in ignore and v is not None}
    return idx
def detect(old,new,day,n,freq="D"):
    result=[]
    for table in SCHEMA:
        a,b=[rows(t,table,day,n,freq) for t in (old,new)]
        for key in sorted(set(a)|set(b)):
            if table=='f_resource_capacity' and key not in a and key[1][:10]==plus(day,n-1):continue
            before,after=a.get(key,{}),b.get(key,{})
            if before==after:continue
            fields=sorted(x for x in set(before)|set(after) if before.get(x)!=after.get(x))
            result.append(dict(table=table,key=list(key),fields=fields,before={k:before.get(k) for k in fields},after={k:after.get(k) for k in fields},identity={k:v for k,v in (after or before).items() if k.endswith('_id')}))
    return result
def describe_change(group):
    r=group[0];fields=r['fields'];field=fields[0];before=r['before'];after=r['after']
    if all(v is None for v in before.values()):before_text,after_text='なし','新規'
    elif all(v is None for v in after.values()):before_text,after_text='登録済','削除'
    else:before_text,after_text=fmt(before[field]),fmt(after[field])
    what=LABELS.get(field,field) if before_text!='なし' and after_text!='削除' else TITLES[r['table']]
    target=' / '.join(x.split('T00:00')[0] for x in r['key'] if x!='None')
    title=what if what in LABELS.values() else TITLES[r['table']]
    desc=f'{target} {what} {before_text} → {after_text}'+(f' ほか{len(group)-1}件' if len(group)>1 else '')
    return dict(event_scope='INTERNAL',event_type=title,target_id=target,before_value=before_text,after_value=after_text,description=desc,source_ref=r['table']+'.csv',targets=[x['identity'] for x in group])
def reachable(t,ids):
    paths=set();seen=set()
    for v in ids:
        for k in ['item_id','resource_id']:
            if not v.get(k) or (k,v[k]) in seen:continue
            seen.add((k,v[k]))
            reach=trace_impact(t,**{k:v[k]})['impact']
            for r in reach.to_dict('records'):
                if r['node_type']=='customer':paths.add(r['path'])
        if v.get('customer_id'):paths.add('customer:'+str(v['customer_id']))
    return sorted(paths)
# A public signal may change a trial copy only. No order or qualification writes.
SCENARIO={
 'm_sourcing_option':('sourcing_id',{'unit_price','procurement_lead_time'}),
 'm_transport_lane':('lane_id',{'unit_transport_cost','transit_lead_time'}),
 'f_resource_capacity':('resource_id',{'available_capacity'}),
 'f_demand_forecast':('customer_id',{'forecast_qty'}),
 'm_cost_rate':('cost_rate_id',{'unit_cost'})}
def external_event(t,day,n,w,article,changes,used,freq="D"):
    ev=dict(event_scope='EXTERNAL',event_type=w['topic'],description=article['title'],target_id=w['exposure'],source_ref=article['url'],published=article['published'],evidence=article['evidence'],targets=[w.get('target',{})],watch_id=w['id'],assumption=w.get('assumption',''),review_owner=w.get('owner','事業企画'))
    rule=w.get('trial')
    if not rule or not w.get('allow_trial'):return ev,'影響仮定の承認待ち'
    table=rule['table'];col=rule['column'];pk,allowed=SCENARIO[table]
    check(col in allowed and 0<=float(rule['factor'])<=3,'試算ルールの範囲外')
    df=t.data[table];mask=df[pk].eq(rule['id']).fillna(False)
    if 'period_start' in df:
        s=bucket_dates(df,table,freq)
        mask &= (s>=day)&(s<plus(day,min(n,rule.get('days',n))))
    for key,v in rule.get('where',{}).items():mask &= df[key].eq(v).fillna(False)
    code=(table,rule['id'],col)
    if not mask.any():return ev,'対象データなし'
    if code in used:return ev,'同じ変数の重複を保留'
    if any(r['table']==table and r['identity'].get(pk)==rule['id'] and col in r['fields'] for r in changes):
        return ev,'内部データ反映の可能性・二重計上を保留'
    used.add(code)
    ev['targets']+=jsonable(df.loc[mask,[x for x in ['item_id','resource_id','customer_id','supplier_id'] if x in df]].drop_duplicates())
    val=pd.to_numeric(df.loc[mask,col],errors='raise')
    check(val.notna().all() and w.get('assumption'),'仮定又は対象値がありません')
    new=val.astype(float)*rule['factor']
    ev.update(before_value=fmt(float(val.mean())),after_value=fmt(float(new.mean())),description=article['title']+'（仮定・'+w['assumption']+'）',parameter=rule)
    df[col]=pd.to_numeric(df[col]).astype(float);df.loc[mask,col]=new
    return ev,None

