from .iohub import *
def render(out,gold,r):
    tpl=(ROOT/'dashboard'/'template.html').read_text(encoding='utf8')
    payload=enc(dict(gold,decision=r)).replace('<',r'\u003c').replace('>',r'\u003e').replace('&',r'\u0026').replace('\u2028',r'\u2028').replace('\u2029',r'\u2029')
    check(tpl.count('/*DATA*/')==1,'テンプレートの不一致')
    tpl=tpl.replace('/*EXTRA*/',(ROOT/'dashboard'/'decision.js').read_text(encoding='utf8')).replace('/*DATA*/',payload)
    (out/'dashboard.html').write_text(tpl,encoding='utf8')
def brief(out,r):
    s=r['selected'] or r['normal'];n=r['normal'];u=r['unit']
    amount=lambda x:f"{x/10000:+,.2f}万円"
    service=lambda a:'対象外' if a['service'] is None else f"{100*a['service']:.1f}%"
    content=[f"# {r['company']}　{r['day']}　日次SCM判断資料",'',
        f"**{r['selected_label']}**　{r['state']}　承認区分 {r['approver']}",
        f"試算対象 {r['day']} ～ {r['end']}。通常運用も各制約の下で再計画します。",'',
        '|指標|通常運用|対応後の試算|','|---|---:|---:|']
    for field,func in [('売上高',lambda a:amount(a['revenue'])),('計画利益',lambda a:amount(a['profit'])),('確定受注の納期内納入率',service),('遅延・未納量',lambda a:fmt(a['late_or_short'])+u),('施策固定費',lambda a:amount(a['fee']))]:
        content.append(f"|{field}|{func(n)}|{func(s)}|")
    content+=['',f"計画利益の改善額 {amount(s['gain'])}。追加固定費を控除済み。サービスペナルティは案の選定にのみ使用。", '',
        '## 会社の計画に対する影響','','|期間|計画利益見通し|計画策定時比|前日公表見通し比|','|---|---:|---:|---:|']
    for k,name in [('month','月末'),('year','年度末')]:
        d=r['periods'][k];previous=amount(d['vs_previous']['profit']) if 'vs_previous' in d else '比較なし'
        content.append(f"|{name}|{amount(d['proposal']['profit'])}|{amount(d['vs_baseline']['profit'])}|{previous}|")
    content+=['','## 変化と試算根拠','']
    for ev in r['events']:
        value=amount(sum(ev['impact'].values())) if 'impact' in ev else '未算定'
        content.append(f"- {ev['description']}　{value}　{ev.get('note','')}　{ev.get('source_ref','')}")
    content+=['','## 判断前の確認','',f"- 対象期間内のモデル制約を {s['checks']:,} 件照合。日中の段取り・品質・現場の稼働承認は別途確認。",
        "- 個別の効果は順次再計算した差額。順序で配分が変わる。外部情報の数値は設定された仮定。対応案の効果は組み合わせで一度だけ計上。",
        "- 計画利益は売上から増分費用を控除。前日比は前日の会社見通しと比較。当日提案は未実行。","- 施策を採用する前に未納・遅延先、追加費用、原料変更に関する顧客認定、外部の原典を確認。"]
    (out/'brief.md').write_text('\n'.join(content)+'\n',encoding='utf8')

