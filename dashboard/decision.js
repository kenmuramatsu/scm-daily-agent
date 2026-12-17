const report=()=>db.raw.decision;
function choices(){
 const a=report();if(!a)return '<p class="empty">このファイルには比較結果がありません。</p>';
 const s=a.selected||a.normal,units=safe(a.unit),money=x=>x==null?'—':fmt(x/1e6,2),pct=x=>x==null?'—':fmt(x*100,1)+'%';
 const label=row=>row.id==='STANDARD'?'通常運用':row.id.split('+').map(id=>safe(a.labels[id]||id)).join(' ＋ ');
 const box=(k,v,u,m)=>`<div class="kpi"><span class="muted">${k}</span><div class="num" style="font-size:1.65rem;font-weight:600;margin:7px 0">${v}<small> ${u}</small></div><small>${m}</small></div>`;
 let alt=a.scenarios.slice().sort((x,y)=>Number(y.eligible)-Number(x.eligible)||(y.objective??-Infinity)-(x.objective??-Infinity));
 return `<div class="sectionTitle"><div class="row wrap"><h1>対応案の比較</h1><small>${safe(a.day)} 〜 ${safe(a.end)}　百万円</small></div>
 <span class="chip ${a.state==='PENDING'?'wait':''}">${({ESCALATE:'条件再検討',PENDING:'承認待ち',MONITOR:'通常運用'})[a.state]}</span></div>
 <div class="cards">${box('計画利益',money(s.profit),'百万円','通常運用　'+money(a.normal.profit))}${box('通常運用からの改善額',s.gain>0?'+'+money(s.gain):money(s.gain),'百万円','施策固定費　'+money(s.fee)+' を控除済み')}${box('納期内納入率',pct(s.service),'','通常運用　'+pct(a.normal.service))}${box('遅延・未納量',float(s.late_or_short),units,'うち未納　'+float(s.shortage)+' '+units)}</div>
 <section class="panel"><div class="tableHead"><h2>${safe(a.selected_label)}</h2><p class="muted" style="margin:6px 0 0">担当　${safe(a.owner)}　　承認　${safe(a.approver)}　　判定期限　${safe(a.day)}</p></div></section>
 <section class="panel"><div class="tableHead spread wrap"><h2>試算結果　<small>${alt.length}案</small></h2><small>納期内納入率 ${pct(a.limits.min_service)} 以上　未納 ${float(a.limits.max_shortage)} ${units} 以下　固定費枠 ${money(a.limits.fee_budget_jpy)}</small></div>
 <div class="tablewrap"><table><thead><tr><th>対応案</th><th class="r">計画利益</th><th class="r">改善額</th><th class="r">納期内納入率</th><th class="r">未納量</th><th class="r">ペナルティ控除後</th><th>判定</th></tr></thead>
 <tbody>${alt.map(row=>`<tr class="${row.id===a.selected?.id?'selected':''}"><td class="txt">${label(row)}</td><td class="num r">${money(row.profit)}</td><td class="num r ${deltaColor(row.gain)}">${row.gain>0?'+':''}${money(row.gain)}</td><td class="num r">${pct(row.service)}</td><td class="num r">${float(row.shortage)}</td><td class="num r">${money(row.objective)}</td><td class="txt">${row.id===a.selected?.id?'<span class="chip done">推奨</span>':row.eligible?'条件内':safe(row.reason)}</td></tr>`).join('')}</tbody></table></div></section>
 <section class="panel"><div class="tableHead"><h2>確定受注と予測の充足状況　<small>${units}</small></h2></div>
 <div class="tablewrap"><table><thead><tr><th>明細</th><th>顧客</th><th>品目</th><th class="r">需要</th><th class="r">納期内</th><th class="r">遅延</th><th class="r">未納</th></tr></thead>
 <tbody>${a.service_by_order.map(row=>`<tr><td>${safe(row.sales_order_line_id)}</td><td>${safe(row.customer)}</td><td>${safe(row.product)}</td><td class="r">${float(row.demand)}</td><td class="r">${float(row.on_time)}</td><td class="r">${float(row.delivered-row.on_time)}</td><td class="r">${float(row.shortage)}</td></tr>`).join('')}</tbody></table></div></section>
 <section class="panel"><div class="tableHead"><h2>通常運用からの変更　<small>${units}</small></h2></div>
 <div class="tablewrap"><table><thead><tr><th>区分</th><th>日付</th><th>対象</th><th>品目</th><th class="r">通常</th><th class="r">対応後</th><th class="r">増減</th></tr></thead>
 <tbody>${a.operations.map(o=>`<tr><td>${({purchase:'調達',production:'生産',transfer:'移送',delivery:'納入'})[o.type]}</td><td>${safe(o.order_date||o.start_date||o.departure_date||o.date)}</td><td>${safe(o.sourcing_id||o.variant_id||o.lane_id||o.sales_order_line_id)}</td><td>${safe(o.item_id)}</td><td class="r">${float(o.before)}</td><td class="r">${float(o.after)}</td><td class="num r ${deltaColor(o.change)}">${sign(o.change)}</td></tr>`).join('')}</tbody></table></div></section>`
}

function consumptionPanel(){
 const a=report(), info=a?.forecast_consumption;
 if(!info?.count)return '';
 const rows=info.rows.filter(r=>(!S.selection.it||S.selection.it===r.item_id)&&(!S.selection.cu||S.selection.cu===r.customer_id));
 const qty=v=>'<td class="num r">'+float(v)+'</td>';
 const head=info.rows.length<info.count?'残需要上位 '+info.rows.length+' 件 / 全 '+info.count+' 件':'全 '+info.count+' 件';
 return `<section class="panel lower" id="consumption"><div class="tableHead spread wrap">
 <div class="row wrap"><h2>顧客別の予測消込</h2><small>${safe(a.unit)}　${safe(a.day)} ～ ${safe(a.end)}</small></div>
 <small>${head}　納入希望日基準</small></div>
 <div class="tablewrap"><table><thead><tr><th>顧客・品目</th><th>期間末</th><th class="r">元の予測</th><th class="r">補正後</th><th class="r">消込量</th><th class="r">消込率</th><th class="r">予測超過</th><th class="r">受注残</th><th class="r">未消込予測</th><th class="r">残需要</th></tr></thead>
 <tbody>${rows.map(r=>`<tr><td class="txt">${safe(r.customer)}　${safe(r.product)}<br><small>${safe(r.sales_channel_id)} / ${safe(r.ship_to_location_id)}</small></td><td>${safe(r.period_end)}</td>
 ${qty(r.silver_forecast_qty)}${qty(r.forecast_qty)}${qty(r.has_forecast?r.consumed_qty:null)}
 <td class="num r">${r.consumption_rate==null?'—':fmt(100*r.consumption_rate,1)+'%'}</td>
 <td class="num r ${r.excess_order_qty>0?'down':''}">${float(r.excess_order_qty)}</td>
 ${qty(r.open_order_qty)}${qty(r.has_forecast?r.unconsumed_forecast_qty:null)}<td class="num r"><b>${float(r.remaining_demand_qty)}</b></td></tr>`).join('')}</tbody></table></div>
 ${rows.length?'':'<p class="empty">表示対象に該当する明細がありません。</p>'}
 <div class="tableHead"><small>残需要 ＝ 受注残 ＋ 未消込予測　　消込量には納入済みの対象数量を含みます。補正後は外部情報を反映した試算です。</small></div></section>`;
}
