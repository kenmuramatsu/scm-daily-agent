"""Invoke after upstream daily completion. Input and output paths are company-local."""
from pathlib import Path
import sys, subprocess, argparse
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agent.iohub import ROOT,read,save,company,today,check,ready,ingest,seal,datetime,JST
def job(name,mode):
    org=company(name);day=today()
    cfg=read(org/'company.json')
    check(not cfg.get('sample',True) and org.name!='demo','デモの本番実行は禁止')
    lock=org/'.running';lock.mkdir()
    try:
        folder=org/'inputs'/day
        if mode=='inbox' and not folder.exists():
            source=org/'inbox'/day
            check((source/'_SUCCESS').is_file(),'上流の完了印なし')
            if cfg['external_mode']=='inbox':check((source/'signals.json').is_file(),'収集済みファイルなし')
            ingest(org,day)
            seal(org,day)
        if mode=='silver' and not (folder/'_READY.json').exists():
            check((folder/'_SUCCESS').is_file(),'上流の完了印なし')
            seal(org,day)
        ready(folder,day,cfg)
        result=subprocess.run([sys.executable,str(ROOT/'run.py'),'daily','--company',name,'--date',day],cwd=ROOT)
        state='FAILED' if result.returncode not in (0,3) else read(org/'latest.json')['status']
        save(org/'job_state.json',dict(day=day,state=state,exit_code=result.returncode,at=datetime.now(JST).isoformat()))
        return result.returncode
    except Exception as exc:
        save(org/'job_state.json',dict(day=day,state='FAILED',reason=str(exc),exit_code=2,at=datetime.now(JST).isoformat()))
        raise
    finally:lock.rmdir()
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--company',required=True);ap.add_argument('--mode',choices=['inbox','silver','sealed'],default='sealed')
    args=ap.parse_args()
    try:sys.exit(job(args.company,args.mode))
    except Exception as e:print('停止',str(e),file=sys.stderr);sys.exit(2)

