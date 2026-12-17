"""Local input/output and per-company isolation."""
from pathlib import Path
import hashlib, json, csv, shutil, re, math, os, tempfile
from datetime import date, datetime, timedelta, timezone
import pandas as pd
from scm_compute import SCHEMA, Tables
from scm_compute.schema import jsonable
from scm_compute.consumption import synthetic, eligible
ROOT=Path(__file__).resolve().parents[1]
JST=timezone(timedelta(hours=9))
def today():return datetime.now(JST).date().isoformat()
def dt(s):return date.fromisoformat(s)
def plus(s,n):return (dt(s)+timedelta(days=n)).isoformat()
def fiscal(s):
    d=dt(s); y=d.year-(d.month<4)
    return f"{y}-04-01",f"{y+1}-03-31"
def days(start,n):return [plus(start,i) for i in range(n)]
def check(cond,msg):
    if not cond:raise ValueError(msg)
def read(p,default=None):
    if not p.exists() and default is not None:return default
    return json.loads(p.read_text(encoding="utf-8-sig"))
def enc(v):return json.dumps(jsonable(v),ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':'))
def save(p,v):
    p.parent.mkdir(exist_ok=True,parents=True)
    temp=p.with_suffix(p.suffix+".new")
    temp.write_text(enc(v),encoding="utf-8")
    temp.replace(p)
def digest(v):return hashlib.sha256(enc(v).encode()).hexdigest()
def hashes(folder):
    return {p.relative_to(folder).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and p.name!="_READY.json"}
def company(name):
    check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}",name),"企業IDは英数・ハイフン・下線のみ")
    return ROOT/'companies'/name
def records(p):
    with p.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        check(reader.fieldnames and len(set(reader.fieldnames))==len(reader.fieldnames),f"列名が不正 {p.name}")
        rows=list(reader)
        check(all(None not in r and None not in r.values() for r in rows),f"列数が不正 {p.name}")
        return rows
def export(p,rows,fields=None):
    p.parent.mkdir(parents=True,exist_ok=True)
    fields=fields or list(dict.fromkeys(k for r in rows for k in r))
    with p.open("w",encoding="utf-8-sig",newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for row in rows:w.writerow({k:enc(v) if isinstance(v,(list,dict)) else v for k,v in row.items()})
def fmt(x):
    if x is None:return "—"
    return f"{x:,.3f}".rstrip("0").rstrip(".") if isinstance(x,(float,int)) else str(x)
def load_silver(folder,day,cfg):
    data={}
    for name in SCHEMA:
        path=folder/'silver'/(name+'.csv')
        check(path.is_file(),f'不足テーブル {name}')
        keys=pd.read_csv(path,nrows=0).columns
        strings={c:'string' for c in keys if c.endswith('_id') or c in ('lot_id','forecast_version')}
        frame=pd.read_csv(path,dtype=strings,keep_default_na=False,na_values=[''])
        if 'overlap_allowed' in frame:
            vals=frame.overlap_allowed.fillna(False).astype(str).str.lower()
            check(vals.isin(['true','false','1','0']).all(),"overlap_allowed は true/false")
            frame['overlap_allowed']=vals.isin(['true','1'])
        if 'currency' in frame and not frame.empty:
            check(frame.currency.dropna().eq('JPY').all(),name+' 円換算が必要')
        data[name]=frame
    t=Tables(data).as_of(day)
    valid=t.validate(strict=True)
    check(valid["ok"],str(valid['errors']))
    check(set(t.data["m_item"].base_uom.dropna())=={cfg['uom']} and not t.data["m_item"].base_uom.isna().any(),"数量を基準単位に換算してください")
    inv=t.data['f_inventory']
    if len(inv):
        check(pd.to_datetime(inv.snapshot_at).max()==pd.Timestamp(day),'当日開始時点の在庫が必要です')
        inv=inv.loc[pd.to_datetime(inv.snapshot_at)==pd.Timestamp(day)].copy()
        check(not inv.duplicated(['item_id','location_id','lot_id']).any(),'在庫ロット重複')
        t.data['f_inventory']=inv
    else:check(cfg.get("allow_empty_inventory") is True,'在庫データなし')
    check(not t.data['f_sales_order'].empty,'受注データなし')
    sales=t.data['f_sales_order']
    check(not synthetic(sales).any(),'Silver受注に仮需要を含めないでください')
    eligible(sales)  # reject missing / ambiguous classification before sealing
    forecast=t.data["f_demand_forecast"]
    if not forecast.empty:
        check(forecast.forecast_version.notna().all() and forecast.forecast_version.nunique()==1,
              "明示的に1版の需要予測を選択")
        check("forecast_basis" in forecast and forecast.forecast_basis.fillna("").eq("DELIVERY").all(),
              "総納入需要の予測を DELIVERY で指定してください")
        check("forecast_created_at" in forecast and pd.to_datetime(forecast.forecast_created_at,format="mixed").le(pd.Timestamp(day)).all(),
              "予測作成日時が未設定又は基準日より後です")
    for n,col in [('f_sales_order','order_date'),('f_execution_event','event_at'),('f_purchase_order','order_date')]:
        if col in t.data[n]:
            check(not (pd.to_datetime(t.data[n][col])>pd.Timestamp(day)).any(),n+' の基準日より後の実績を除外してください')
    return t
def ready(folder,day,cfg):
    info=read(folder/'_READY.json')
    check(info['company_id']==cfg['company_id'] and info['date']==day,'企業又は日付の不一致')
    check(info['sha256']==hashes(folder),'受領後のファイル変更を検知。再確認して seal を実行してください')
    return info
def seal(org,day):
    folder=org/'inputs'/day;cfg=read(org/'company.json')
    check(cfg['company_id']==org.name,'企業IDが一致しません')
    load_silver(folder,day,cfg)
    check((folder/'outlook.csv').exists() and (folder/'signals.json').exists(),'outlook.csv と signals.json が必要')
    save(folder/'_READY.json',dict(company_id=org.name,date=day,sha256=hashes(folder)))
def init(org):
    check(not org.exists(),'新規企業IDを指定してください')
    org.mkdir(parents=True)
    for sub in ['inbox','inputs','results','baseline','collections','decisions']:(org/sub).mkdir()
    for n in ['company','policy','watch','mapping']:
        obj=read(ROOT/'templates'/(n+'.json'))
        if n=='company':obj['company_id']=org.name
        save(org/(n+'.json'),obj)
    shutil.copytree(ROOT/'templates'/'silver',org/'empty_silver')
def local(base,name):
    file=(base/name).resolve()
    check(file.is_relative_to(base.resolve()) and file.is_file(),'入力パスを確認してください '+name)
    return file
def inspect(org):
    info=[]
    for p in sorted((org/'inbox').rglob('*')):
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(org.resolve()):continue
        r=dict(file=str(p.relative_to(org/'inbox')),size=p.stat().st_size)
        if p.suffix.lower()=='.csv':
            try:
                with p.open(encoding='utf-8-sig') as f:r['columns']=next(csv.reader(f))
                r['suggestions']=sorted([(len(set(r['columns'])&set(cols)),n) for n,cols in SCHEMA.items()],reverse=True)[:3]
            except (UnicodeError,StopIteration):r['status']='文字コード・ヘッダーを確認'
        else:r['status']='AIが資料を確認し、根拠箇所を evidence.csv へ登録'
        info.append(r)
    save(org/'intake.json',info)
    return info
def ingest(org,day):
    src=org/'inbox'/day;dst=org/'inputs'/day
    check(not dst.exists(),'同日入力あり。上書きせず内容を確認してください')
    spec=read(org/'mapping.json')
    with tempfile.TemporaryDirectory(dir=org/'inputs') as temp:
        target=Path(temp);(target/'silver').mkdir()
        for name in SCHEMA:
            opt=spec.get(name,{}); f=target/'silver'/(name+'.csv')
            if opt.get('confirmed_empty') is True:
                check(not (src/opt.get('file',f.name)).exists(),'空テーブル指定と実ファイルが競合 '+name)
                shutil.copyfile(ROOT/'templates'/'silver'/f.name,f);continue
            path=local(src,opt.get('file',f.name))
            df=pd.read_csv(path,dtype=str,encoding=opt.get('encoding','utf-8-sig'),keep_default_na=False)
            df=df.rename(columns=opt.get('rename',{}),errors='raise')
            check(not df.columns.duplicated().any(),'列名重複 '+name)
            for k,v in opt.get('constants',{}).items():
                check(k not in df,'既存列の定数置換禁止 '+k);df[k]=v
            for k,v in opt.get('scale',{}).items():
                check(float(v)>0 and math.isfinite(float(v)),'換算倍率が不正')
                df[k]=pd.to_numeric(df[k],errors='raise')*float(v)
            if opt.get('keep'):df=df[opt['keep']]
            df.to_csv(f,index=False)
        for n in ['outlook.csv','signals.json','fixed.json','resolved.json']:
            if (src/n).exists():shutil.copyfile(local(src,n),target/n)
        if not (target/'signals.json').exists():save(target/'signals.json',[])
        load_silver(target,day,read(org/'company.json'))
        target.rename(dst)

