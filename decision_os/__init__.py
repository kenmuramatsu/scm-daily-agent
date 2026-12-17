"""Proposal workflow only. No ERP credentials, side effects or implicit approvals."""
from agent.iohub import *
def decide(dest,action,actor,role,note,when=None):
    from agent.pipeline import verify
    verify(dest)
    r=read(dest/'report.json')
    history=dest.parent.parent/'decisions'/dest.name
    history.mkdir(exist_ok=True,parents=True)
    trail=sorted(history.glob("*.json"))
    prev='';state=r['state'];n=0
    for p in trail:
        j=read(p);signature=j.pop('hash')
        check(signature==digest(j) and j['before']==state and j['prev']==prev and j['run_id']==r['run_id'],'承認履歴の不整合')
        prev=signature;state=j['after'];n+=1
    trans={'PENDING':{'approve':'APPROVED','reject':'REJECTED','hold':'ON_HOLD'},'ON_HOLD':{'reject':'REJECTED','approve':'APPROVED'},'APPROVED':{'record':'RECORDED','withdraw':'WITHDRAWN'},'RECORDED':{'review':'REVIEWED'},'ESCALATE':{'hold':'ESCALATED'}}
    check(action in trans.get(state,{}),'状態遷移が不正 '+state)
    check(actor.strip() and note.strip(),'記録者・理由が必要')
    stamp=when or today()
    if action=='approve':
        check(r['day']==stamp and r['selected'] and r['selected']['eligible'],'提案の期限切れ・条件未達')
        check(role==r['approver'],'必要な承認区分 '+r['approver'])
    if action=='record':check(role=='実行担当','実行担当が外部での実行証跡を登録してください')
    row=dict(run_id=r['run_id'],time=datetime.now(JST).isoformat(),actor=actor,role=role,action=action,before=state,after=trans[state][action],note=note,prev=prev)
    row['hash']=digest(row)
    with (history/f'{n+1:06}.json').open('x',encoding='utf8') as f:f.write(enc(row))
    return row

