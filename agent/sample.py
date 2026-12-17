"""All company names, publications and amounts in this example are fictitious."""
from .iohub import *
from scm_compute import sample_tables
def create():
    org=company('demo');(org/'baseline').mkdir(parents=True,exist_ok=True)
    cfg=dict(company_id='demo',name='東浜素材（架空）',sample=True,uom='t',horizon_days=10,external_mode='inbox',forecast_freq='D',max_explain=8,baseline_date='2026-04-01',allow_empty_inventory=False,yield_items=['B'],risk=dict(initial_stock=20,daily_demand_mean=10,daily_demand_std=2,purchase_receipts=[dict(day=2,quantity=60,delay_samples=[0,1,2])],horizon_days=7,seed=42))
    policy=dict(shortage_penalty=600000,late_penalty=45000,fee_budget_jpy=2000000,seconds_per_model=20,min_service=.80,max_shortage=10,protected_customers=['CA'],approval_over_jpy=400000,options=[
        dict(id='ALT',short='代替原料',label='認定済み代替原料R2の使用を許可',owner='調達・品質保証',type='SUBSTITUTION',ids=['SUB1','SUB2'],fee_jpy=120000,eligible=True),
        dict(id='EXT',short='追加稼働',label='反応設備の稼働枠を初日から4日間、毎日8時間追加',owner='生産管理',type='EXTRA_CAPACITY',resource_id='REACTOR',days=4,offset=0,increment=8,approved_max=24,fee_jpy=460000,eligible=True),
        dict(id='SHIP',short='臨時輸送',label='製品の臨時輸送枠を4日間確保',owner='物流',type='EXTRA_CAPACITY',resource_id='TRUCK',days=4,offset=3,increment=20,approved_max=80,fee_jpy=150000,eligible=True)],exclusive_groups=[])
    def watch(id,topic,term,condition,exp,target,assume,trial,owner):
        return dict(id=id,topic=topic,domains=['example.invalid'],public_query=term+' '+condition,release_query=False,all_groups=[[term],[condition]],exclude=['解除','否定','見送り'],exposure=exp,target=target,assumption=assume,span_days=4,allow_trial=bool(trial),trial=trial,owner=owner)
    monitoring={'feeds':[],'watches':[
        watch('W1','原料供給制限','北湾原料','出荷制限','原料Rの供給元S1',{'item_id':'R'},'SUP1の供給能力を7日間80%減',dict(table='f_resource_capacity',id='SUP1',column='available_capacity',factor=.2,days=7),'調達'),
        watch('W2','原料価格改定','北湾原料','値上げ','原料Rの変動単価',{'item_id':'R'},'当期間の新規買付価格を20%引上げ',dict(table='m_sourcing_option',id='SRC1',column='unit_price',factor=1.2),'調達'),
        watch('W3','販売先の増産','東都電子','増産','顧客CAの製品A',{'customer_id':'CA','item_id':'A'},'出荷見込みを20%増、受注と相殺',dict(table='f_demand_forecast',id='CA',column='forecast_qty',factor=1.2,where={'item_id':'A'}),'営業'),
        watch('W4','事業再編','西部工材','事業再編','顧客CB・製品Bの契約継続性',{'customer_id':'CB','item_id':'B'},'',None,'事業企画')]}
    for name,v in [('company',cfg),('policy',policy),('watch',monitoring),('mapping',{})]:
        (org/(name+'.json')).write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
    tm=ROOT/'templates'
    for name,v in [('company',dict(cfg,company_id='',sample=False,name='',yield_items=[],risk=None,baseline_date='',horizon_days=14)),('policy',dict(policy,protected_customers=[],options=[],min_service=1.,max_shortage=0,fee_budget_jpy=0)),('watch',{'feeds':[],'watches':[]}),('mapping',{})]:
        (tm/(name+'.json')).write_text(json.dumps(v,ensure_ascii=False,indent=2),encoding='utf8')
    save(tm/'signals.json',[])
    save(tm/'mapping.example.json',{'f_sales_order':{'file':'受注明細.csv','rename':{'受注明細番号':'sales_order_line_id','注文数量kg':'order_qty','単価円毎kg':'unit_price'},'scale':{'order_qty':.001,'unit_price':1000},'constants':{'currency':'JPY'}}})
    save(tm/'watch.example.json',monitoring)
    export(tm/'evidence.csv',[],['table','column','source_file','sheet_or_page','source_field','rule','unit','confirmed_by','open_question'])
    its={'A':'耐熱樹脂 A','B':'光学樹脂 B','R':'基材 R','R2':'代替基材 R2','I':'中間品 I','W':'副産物 W'}
    names={'CA':'東都電子','CB':'西部工材','S1':'北湾原料','S2':'南港化成'}
    plan=[]
    begin,end=fiscal('2026-12-17')
    for i,d in enumerate(days(begin,(dt(end)-dt(begin)).days+1)):
        scale=1+(i%17-8)*.012
        def add(k,it,v,cost,rev=0,cu=''):
            plan.append(dict(plan_date=d,record_type=k,item_id=it,item_name=its[it],customer_id=cu,customer_name=names.get(cu,''),quantity=round(v,3),quantity_uom='t',revenue_amount=round(rev),incremental_cost_amount=round(cost)))
        for it,qty,price,cu in [('A',4,300000,'CA'),('B',5,240000,'CB')]:
            add('PRODUCTION',it,qty*scale,scale*95000)
            add('SALES',it,qty*scale,0,price*qty*scale,cu)
        add('PROCUREMENT','R',10*scale,400000*scale)
        add('INVENTORY','R',20+(i%7),0)
    export(tm/'outlook.csv',[],plan[0].keys());export(org/'baseline'/'2026.csv',plan)
    for i,day in enumerate(['2026-12-15','2026-12-16','2026-12-17']):
        folder=org/'inputs'/day;t=sample_tables('2026-12-15',16)
        f=t.data
        f['m_item']['item_name']=f['m_item'].item_id.map(its);f['m_party']['party_name']=f['m_party'].party_id.map(names)
        for tab,col in [('m_cost_rate','unit_cost'),('m_sales_contract','contract_price'),('m_sourcing_option','unit_price'),('m_transport_lane','unit_transport_cost'),('f_sales_order','unit_price'),('f_purchase_order','unit_price'),('m_changeover','changeover_cost')]:
            f[tab][col]*=10000
        f['f_inventory']['snapshot_at']=day+'T00:00:00'
        sales=f['f_sales_order'];sales.loc[sales.status=='OPEN',['requested_delivery_date','promised_delivery_date']]='2026-12-24T00:00:00'
        forecast=pd.DataFrame([dict(forecast_version='FC1',customer_id='CA',item_id='A',sales_channel_id='DIRECT',ship_to_location_id='CWH',period_start='2026-12-24',forecast_qty=40,forecast_created_at='2026-12-14',forecast_basis='DELIVERY')])
        forecast.loc[1]=dict(forecast.iloc[0],customer_id='CB',item_id='B',forecast_qty=50)
        sales['consumes_forecast']=True
        f['f_demand_forecast']=forecast
        if i==1:f['f_inventory']['on_hand_qty']=25
        if i==2:
            sales.loc[sales.sales_order_line_id=='SOB','order_qty']=60
            cap=f['f_resource_capacity'];cap.loc[(cap.resource_id=='REACTOR')&cap.period_start.str[:10].isin(['2026-12-18','2026-12-19']),'maintenance_capacity_loss']=8
        t.to_directory(folder/'silver')
        signals=[]
        if i==2:
            for j,title in enumerate(['北湾原料が出荷制限を発表','北湾原料が値上げを公表','東都電子が増産計画を公表','西部工材が事業再編を検討']):
                signals.append(dict(title=title,published=day,source='架空の発表',url='https://example.invalid/notice/'+str(j),evidence='架空のシナリオ。'+title))
            signals.append(signals[0])
        save(folder/'signals.json',signals)
        new=[]
        for r in plan:
            x=r.copy()
            if x['plan_date']<day and x['record_type']=='SALES':
                x['revenue_amount']=round(x['revenue_amount']*1.006)
            new.append(x)
        export(folder/'outlook.csv',new)
        seal(org,day)

