"""SCM Daily Agent. Run from the extracted package with Python 3.11+."""
import argparse,sys
from agent.iohub import *
from agent.pipeline import run,verify
from agent.external import collect
from agent.consumption import customer_preview
from decision_os import decide
def main():
    parser=argparse.ArgumentParser(description="SCM 日次試算")
    parser.add_argument("command",choices=['demo','init','inspect','ingest','seal','forecast','collect','run','daily','verify','decision'])
    parser.add_argument('--company');parser.add_argument('--date',default=today())
    parser.add_argument('--customer',help='forecast の顧客ID')
    parser.add_argument('--action',choices=['approve','reject','hold','record','review','withdraw'])
    for k in ['actor','role','note']:parser.add_argument('--'+k,default='')
    opt=parser.parse_args();cmd=opt.command
    org=company('demo' if cmd=='demo' else opt.company or '')
    day='2026-12-17' if cmd=='demo' else opt.date
    check(dt(day).isoformat()==day,'日付はYYYY-MM-DD')
    dest=org/'results'/day
    if cmd=='init':init(org);return str(org)
    if cmd=='inspect':return inspect(org)
    if cmd=='ingest':ingest(org,day);return '取込済み。確認後 seal'
    if cmd=='seal':seal(org,day);return '入力確定 '+day
    if cmd=='forecast':return customer_preview(org,day,opt.customer)
    if cmd=='collect':
        cfg=read(org/'company.json')
        check(cfg['external_mode']!='inbox' and day==today(),'外部取得設定・日付を確認')
        return collect(org,day,cfg['external_mode'] in ('web','combined'))['sources']
    if cmd=='verify':return verify(dest)
    if cmd=='decision':return decide(dest,opt.action,opt.actor,opt.role,opt.note)
    if cmd=='daily':
        check(day==today() and org.name!='demo','本日かつ実企業の指定が必要')
        check(not read(org/'company.json').get('sample',True),'サンプル設定を検出')
    if cmd=='demo' and dest.exists():
        # Rerun computation locally, without overwriting the packaged review.
        with tempfile.TemporaryDirectory() as tmp:
            copy=Path(tmp)/'demo'
            shutil.copytree(org,copy,ignore=shutil.ignore_patterns('results','collections','decisions'))
            new=run(copy,day);verify(new)
            old=read(dest/'report.json');now=read(new/'report.json')
            for k in ('profit','gain','service'):
                check(abs(old['selected'][k]-now['selected'][k])<.01,'再計算差異 '+k)
            verify(dest)
    else:
        run(org,day);verify(dest)
    r=read(dest/'report.json')
    if cmd=='daily':save(org/'latest.json',{'date':day,'run_id':r['run_id'],'status':r['state'],'dashboard':str(dest.relative_to(org)/'dashboard.html')})
    print((dest/'brief.md').read_text(encoding='utf8')[:850])
    print(str(dest/'dashboard.html'))
    if r['state']=='ESCALATE':sys.exit(3)
    return 'OK'
if __name__=='__main__':
    try:
        res=main();print(res if isinstance(res,str) else enc(res))
    except Exception as exc:
        print('停止 | '+type(exc).__name__+': '+str(exc),file=sys.stderr);sys.exit(2)

