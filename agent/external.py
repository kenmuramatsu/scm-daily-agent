"""Public evidence only. No article text, tool output or LLM can write solver parameters."""
import re, subprocess, tempfile, shutil, html, ipaddress, urllib.request, socket, xml.etree.ElementTree as ET
from urllib.parse import urlparse
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone
from .iohub import *
def host(url,allowed):
    p=urlparse(url)
    check(p.scheme=='https' and not p.username and not p.password and p.port in (None,443) and p.hostname in allowed,'許可先以外のURL')
    return p.hostname
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a,**kw):return None
def getfeed(source):
    h=host(source['url'],source['domains'])
    check(all(ipaddress.ip_address(x[4][0]).is_global for x in socket.getaddrinfo(h,443,0,socket.SOCK_STREAM)),'公開サイトのみ')
    with urllib.request.build_opener(NoRedirect).open(source['url'],timeout=15) as response:
        return response.read(2000001)
def parsefeed(body):
    check(len(body)<=2000000 and b'<!DOCTYPE' not in body.upper() and b'<!ENTITY' not in body.upper(),'配信形式・サイズを確認')
    root=ET.fromstring(body)
    for el in root.iter():el.tag=el.tag.split('}')[-1]
    def text(e,k):return ' '.join(''.join(e.find(k).itertext()).split()) if e.find(k) is not None else ''
    out=[]
    for item in [x for x in root.iter() if x.tag in ('entry','item')][:300]:
        link=item.find("link");url=(link.get("href") or text(item,'link')) if link is not None else ''
        raw=text(item,'published') or text(item,'pubDate') or text(item,'updated') or text(item,'date')
        try:
            try:ts=datetime.fromisoformat(raw.replace('Z','+00:00'))
            except ValueError:ts=parsedate_to_datetime(raw)
            pub=ts.astimezone(JST).date().isoformat() if ts.tzinfo else ts.date().isoformat()
        except Exception:pub=''
        out.append(dict(title=text(item,'title')[:220],url=url,published=pub,evidence=re.sub('<[^>]+>','',html.unescape(text(item,'description') or text(item,'summary')))[:400]))
    return out
def public_search(watches,day):
    # Only public, individually released search terms leave the local workflow.
    public=[{k:w[k] for k in ['public_query','domains']} for w in watches if w.get('release_query') is True]
    check(public,'検索が許可された公開語句なし')
    prompt=(ROOT/'agent'/'public_search.md').read_text(encoding='utf8')+'\n'+enc(dict(start=plus(day,-7),end=day,topics=public))
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp);shutil.copyfile(ROOT/'agent'/'search.schema.json',tmp/'schema.json')
        command=['codex','--search','exec','--ephemeral','--skip-git-repo-check','--ignore-user-config','--sandbox','read-only','--output-schema','schema.json','--output-last-message','answer.json','-']
        res=subprocess.run(command,input=prompt,cwd=tmp,capture_output=True,text=True,encoding='utf8',timeout=300)
        check(res.returncode==0,'公開情報AI検索失敗。CLI・ログイン・利用環境を確認')
        return read(tmp/'answer.json')['articles']
def collect(org,day,ai=False):
    cfg=read(org/'watch.json');path=org/'collections'/(day+'.json')
    if path.exists():
        x=read(path);check(x['ai']==ai,'同日の収集モードが違います');return x
    rows=[];errors=[];sources=[]
    for feed in cfg['feeds']:
        try:
            news=parsefeed(getfeed(feed))
            for i in news:
                try:host(i['url'],feed['domains'])
                except ValueError:continue
                rows.append(dict(i,source=feed['name']))
            sources.append({'name':feed['name'],'entries':len(news)})
        except Exception as ex:errors.append(feed['name']+' '+type(ex).__name__)
    if ai:
        try:
            results=public_search(cfg['watches'],day)
            check(isinstance(results,list),'AI出力の形式')
            for r in results[:60]:
                check(all(isinstance(r.get(k),str) for k in ['title','url','published','evidence']),'AI出力に必須列不足')
                rows.append({k:r[k][:500] for k in ['title','url','published','evidence']}|{'source':'AI_WEB'})
            sources.append({'name':'AI_WEB','entries':len(results)})
        except Exception as ex:errors.append('AI_WEB '+type(ex).__name__)
    obj=dict(ai=ai,articles=rows,errors=errors,sources=sources,collected_at=datetime.now(JST).isoformat())
    save(path if not errors else path.with_suffix('.partial.json'),obj)
    check(not errors,'外部取得失敗 '+str(errors))
    return obj
def assess(org,day,cfg):
    wcfg=read(org/'watch.json');watches=wcfg['watches']
    check(len({w['id'] for w in watches})==len(watches),'監視ID重複')
    lookback=max([int(w['span_days']) for w in watches]+[1])
    check(1<=lookback<=90,"監視期間は1～90日")
    bywatch={};log=[];seen=set();collectors=[]
    suppressed=read(org/'inputs'/day/'resolved.json',[])
    check(isinstance(suppressed,list),'resolved.json は監視IDの配列')
    for w in watches:
        check(w['domains'] and w['all_groups'] and all(group and all(x.strip() for x in group) for group in w['all_groups']),'監視条件が空欄')
    mode=cfg['external_mode']
    check(mode in ('inbox','feeds','web','combined'),'external_mode が不正')
    if mode!='inbox':
        check(day==today() or (org/'collections'/(day+'.json')).exists(),'過去日は保存済みの外部証拠を使用してください')
        if mode in ('feeds','combined'):check(wcfg['feeds'],'配信先の指定が必要')
        current=collect(org,day,mode in ('web','combined'))
        check(not current['errors'] and current['sources'],'取得元の不足')
        collectors=current['sources']
    for t in reversed(days(plus(day,1-lookback),lookback)):
        folder=org/'inputs'/t
        if (folder/'_READY.json').exists():ready(folder,t,cfg)
        batch=read(folder/'signals.json',[]) if (folder/'_READY.json').exists() else []
        if t==day and mode=='inbox':
            check(isinstance(batch,list),'signals.json は配列')
            collectors=[{'name':'手動・AI受領ファイル','entries':len(batch)}]
        bundle=read(org/'collections'/(t+'.json'),{}) if mode!='inbox' else {}
        for a in list(batch)+bundle.get('articles',[]):
            logrow={k:str(a.get(k,''))[:500] for k in ['title','url','published','source','evidence']}
            def record(state,**rest):log.append(dict(logrow,state=state,**rest))
            if not all(logrow[k] for k in ['title','url','published','evidence']):record("証拠不足");continue
            try:age=(dt(day)-dt(a['published'])).days
            except (ValueError,TypeError):record("公表日不明");continue
            if age<0 or a['published']>t:record('将来日');continue
            token=re.split('[?#]',a['url'])[0],a['title'].strip()
            if token in seen:record('重複');continue
            seen.add(token)
            msg=(a['title']+' '+a['evidence']).casefold()
            hit=False
            for w in watches:
                try:host(a['url'],w['domains'])
                except ValueError:continue
                if not all(any(x.casefold() in msg for x in group) for group in w['all_groups']):continue
                hit=True
                if w['id'] in suppressed:record('織込済み・解除済み',watch=w['id']);continue
                if age>=w['span_days']:record('期限切れ',watch=w['id']);continue
                if any(x.casefold() in msg for x in w.get('exclude',[])):record('除外語・要確認',watch=w['id']);continue
                # No numerical value or approval token is accepted from news.
                if w['id'] in bywatch and bywatch[w['id']][1]['published']>=a['published']:
                    record('同一対象の重複',watch=w['id']);continue
                bywatch[w['id']]=(w,logrow)
                record('対象候補',watch=w['id'])
            if not hit:record('対象外')
    return bywatch,dict(sources=collectors,evidence=log)

