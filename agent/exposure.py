"""Measured sales-order and purchasing concentration. Local data for watch-list design."""
from collections import defaultdict
from .iohub import *
from scm_compute.schema import approved,active,value
def exposure(t,day,window=90):
    rows=[];start=plus(day,-window)
    parties={r['party_id']:r.get('party_name') for r in t.rows('m_party')}
    approved_ids=defaultdict(set)
    src={r['sourcing_id']:r['supplier_id'] for r in t.rows('m_sourcing_option')}
    for r in t.rows('m_sourcing_option'):
        if approved(r):approved_ids[r['item_id']].add(r['supplier_id'])
    for name,side,done in [('f_sales_order','CUSTOMER','delivered_qty'),('f_purchase_order','SUPPLIER','received_qty')]:
        grouped=defaultdict(lambda:[0.,0.]);totals=defaultdict(float)
        for r in t.rows(name):
            if str(r['status']).upper() in ('CANCELLED','CANCELED','FORECAST'):continue
            pid=r['customer_id'] if side=='CUSTOMER' else src.get(r['sourcing_id'],'未突合')
            it=r['item_id'];date=str(value(r,'order_date',''))[:10]
            q=float(r['order_qty']);price=value(r,'unit_price')
            if start<=date<day and price is not None:
                amount=q*float(price);grouped[(pid,it)][0]+=amount;totals[it]+=amount
            if active(r):grouped[(pid,it)][1]+=max(0,q-float(r[done]))
        for (pid,it),(amt,back) in grouped.items():
            rows.append(dict(side=side,party_id=pid,party_name=parties.get(pid,pid),item_id=it,period_from=start,period_to=plus(day,-1),
                        observed_order_amount_jpy=round(amt,2),share_within_item=round(amt/totals[it],5) if totals[it] else None,
                        open_quantity=round(back,6),approved_supplier_count=len(approved_ids[it]) if side=='SUPPLIER' else None))
    return sorted(rows,key=lambda r:-r['observed_order_amount_jpy'])

