"""Optional adapter to run inside a Spark notebook with local/shared writable storage.
Source views are prepared by the data owner. Keys are company_id and snapshot_date.
The caller supplies only the 26 scoped Silver views and the daily outlook view.
"""
from pathlib import Path
import re, os, tempfile, json
def export_snapshot(spark,package_root,company_id,day,views,signals=None,*,row_limit=100000,fixed=None,resolved=None):
    import datetime
    from pyspark.sql import functions as F
    assert_day=datetime.date.fromisoformat(day)
    if assert_day.isoformat()!=day or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}',company_id):raise ValueError('企業又は日付')
    package_root=Path(package_root)
    block=package_root/'companies'/company_id
    cfg=json.loads((block/'company.json').read_text(encoding='utf8'))
    if cfg['company_id']!=company_id or cfg.get('sample',True):raise ValueError('本番企業を指定')
    if cfg['external_mode']=='inbox' and signals is None:raise ValueError('外部データ未確認')
    names={p.stem for p in (package_root/'templates'/'silver').glob('*.csv')}
    if set(views)!=names|{'outlook'} or len(names)!=26:raise ValueError('26テーブルとoutlookが必要')
    target=block/'inputs'/day
    if target.exists():raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as td:
        staging=Path(td);(staging/'silver').mkdir()
        for name,view in sorted(views.items()):
            if not re.fullmatch(r'[A-Za-z0-9_]+(\.[A-Za-z0-9_]+){1,2}',view):raise ValueError('view name')
            frame=(spark.table(view).where((F.col('company_id')==company_id)&(F.col('snapshot_date')==day))
                   .drop('company_id','snapshot_date').limit(row_limit+1).toPandas())
            if len(frame)>row_limit:raise ValueError('1ビューの上限超過。対象範囲と共有制約を再検討 '+name)
            output=staging/'outlook.csv' if name=='outlook' else staging/'silver'/(name+'.csv')
            frame.to_csv(output,index=False,encoding='utf8')
        for name,obj in [('signals',signals or []),('fixed',fixed),('resolved',resolved)]:
            if obj is not None:(staging/(name+'.json')).write_text(json.dumps(obj,ensure_ascii=False),encoding='utf8')
        (staging/'_SUCCESS').touch()
        staging.rename(target)
    return target

