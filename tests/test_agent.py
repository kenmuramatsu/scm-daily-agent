import unittest
from unittest.mock import patch
from agent.pipeline import *
from agent.external import parsefeed,host,public_search
from decision_os import decide
DAY='2026-12-17'
class Daily(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.org=Path(cls.tmp.name)/'demo'
        shutil.copytree(company('demo'),cls.org,ignore=shutil.ignore_patterns('results','collections','decisions'))
        cls.dest=run(cls.org,DAY);cls.report=read(cls.dest/'report.json')
    @classmethod
    def tearDownClass(cls):cls.tmp.cleanup()
    def test_candidate(self):
        r=self.report
        self.assertEqual(len(r['scenarios']),8)
        self.assertEqual(r['selected']['id'],'ALT+EXT')
        self.assertAlmostEqual(r['selected']['gain'],7400000,2)
        self.assertAlmostEqual(r['selected']['service'],.84)
        self.assertAlmostEqual(r['normal']['service'],.5)
        self.assertEqual(r['selected']['audit'],'PASS')
        self.assertTrue(verify(self.dest)['verified'])
        self.assertTrue(all(i.get('checks',0)>0 for i in r['scenarios']))
    def test_daily_consumption(self):
        by_customer={r["customer_id"]:r for r in self.report["forecast_consumption"]["rows"]}
        a,b=by_customer["CA"],by_customer["CB"]
        self.assertEqual([a[k] for k in ("silver_forecast_qty","forecast_qty","consumed_qty","unconsumed_forecast_qty")],[40,48,40,8])
        self.assertEqual([a[k] for k in ("stat_forecast_qty","stat_unconsumed_qty")],[50,10])
        self.assertEqual((b["remaining_demand_qty"],b["excess_order_qty"]),(60,10))
        self.assertEqual(len(records(self.dest/"f_forecast_consumption_detail.csv")),2)
        extra=[r for r in self.report["service_by_order"] if r["sales_order_line_id"].startswith("FORECAST:")]
        self.assertEqual([r["demand"] for r in extra],[8])
        self.assertEqual(self.report["normal"]["firm_demand"],100)
        self.assertIn("顧客別の予測消込",(self.dest/"brief.md").read_text(encoding="utf8"))
        self.assertEqual(verify(self.dest)["forecast_buckets"],2)
    def test_gold(self):
        g=read(self.dest/'gold.json')
        self.assertEqual(len(g['g_event']),8);self.assertEqual(len(g['g_action']),2)
        for term in ['month','year']:
            d=self.report['periods'][term]
            self.assertAlmostEqual(d['vs_standard']['profit'],7400000,2)
            for side in ['baseline','previous']:
                self.assertAlmostEqual(d['vs_'+side]['profit'],d['explained']+d['residual_vs_'+side],2)
            self.assertAlmostEqual(sum(float(r['vs_plan']) for r in records(self.dest/'sales_by_customer_item.csv') if r['period']==term),d['vs_baseline']['revenue'],2)
        self.assertEqual(sum(row['impact_amount'] for row in g['g_plan_daily'] if row.get('action_id')),7400000)
        self.assertFalse(any('impact' in ev for ev in self.report['events'] if ev.get('watch_id')=='W4'))
    def test_idempotence(self):self.assertEqual(run(self.org,DAY),self.dest)
    def test_notices(self):
        self.assertEqual(sum(r['state']=='重複' for r in read(self.dest/'evidence.json')['evidence']),1)
        data=b'<rss><channel><item><title>a</title><description>production</description><link>https://example.invalid/x</link><pubDate>Wed, 16 Dec 2026 21:10:11 GMT</pubDate></item></channel></rss>'
        self.assertEqual(parsefeed(data)[0]['published'],DAY)
        self.assertEqual(parsefeed(b'<feed xmlns="xyz"><entry><title>x</title><published>2026-12-17</published><link href="https://example.invalid"/></entry></feed>')[0]['url'],'https://example.invalid')
        with self.assertRaises(ValueError):host('http://example.invalid/x',['example.invalid'])
        with self.assertRaises(ValueError):host('https://example.invalid.other.org/x',['example.invalid'])
    def test_approval(self):
        with self.assertRaises(ValueError):decide(self.dest,'approve','A','A','権限外',DAY)
        with self.assertRaises(ValueError):decide(self.dest,'approve','A','経営会議','期限切れ',plus(DAY,1))
        self.assertEqual(decide(self.dest,'approve','A','経営会議','仮想テスト',DAY)['after'],'APPROVED')
        self.assertEqual(decide(self.dest,'record','B','実行担当','仮想伝票 123',DAY)['after'],'RECORDED')
        self.assertEqual(decide(self.dest,'review','C','経営企画','仮想照合',DAY)['after'],'REVIEWED')
    def test_constraints(self):
        policy=read(self.org/'policy.json');cfg=read(self.org/'company.json')
        t=load_silver(self.org/'inputs'/DAY,DAY,cfg)
        policy['options'][1]['increment']=100
        with self.assertRaises(ValueError):prepare(t,cfg,policy,DAY,['EXT'])
        with self.assertRaises(ValueError):prepare(t,cfg,policy,DAY,['ALT','EXT'])
        s=read(self.dest/'solution.json');s['production'][0]['batches']+=.5
        self.assertFalse(validate_plan(Tables.from_directory(self.dest/'audit_input'),s,as_of=DAY,horizon_days=10)['passed'])
    def test_mapping_and_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            other=Path(folder)/'tenant2';init(other)
            cfg=read(self.org/'company.json');cfg.update(company_id='tenant2',sample=False,external_mode='inbox')
            save(other/'company.json',cfg)
            src=other/'inbox'/DAY
            shutil.copytree(self.org/'inputs'/DAY/'silver',src)
            srcfile=src/'f_sales_order.csv'
            srcfile.write_text(srcfile.read_text().replace('order_qty','数量'),encoding='utf8')
            save(other/'mapping.json',{'f_sales_order':{'rename':{'数量':'order_qty'}}})
            shutil.copyfile(self.org/'inputs'/DAY/'outlook.csv',src/'outlook.csv')
            ingest(other,DAY);seal(other,DAY)
            ready(other/'inputs'/DAY,DAY,cfg)
            save(other/'inputs'/DAY/'signals.json',[{'title':'改変'}])
            with self.assertRaises(ValueError):ready(other/'inputs'/DAY,DAY,cfg)
            with self.assertRaises(ValueError):company('../bad')
    def test_search_contract(self):
        def fake(cmd,**kw):
            self.assertIn('--search',cmd);self.assertNotIn('PRIVATE',kw['input'])
            save(kw['cwd']/'answer.json',{'articles':[]})
            return type('Result',(),{'returncode':0})()
        with patch('agent.external.subprocess.run',fake):
            self.assertEqual(public_search([{'release_query':True,'public_query':'EXTERNAL','domains':['example.invalid'],'exposure':'PRIVATE'}],DAY),[])
    def test_overlap(self):
        cfg=read(self.org/'company.json');t=load_silver(self.org/'inputs'/DAY,DAY,cfg)
        w,a=assess(self.org,DAY,cfg)[0]['W1']
        _,note=external_event(t,DAY,10,w,a,[dict(table='f_resource_capacity',identity={'resource_id':'SUP1'},fields=['available_capacity'])],set())
        self.assertIn('二重計上',note)
    def test_boundary_no_clearance(self):
        p=read(self.org/'policy.json');cfg=read(self.org/'company.json')
        t=load_silver(self.org/'inputs'/DAY,DAY,cfg);p.update(min_service=1,options=[])
        context=(DAY,cfg,p,{})
        normal=solve(t,context)
        self.assertIsNone(portfolio(t,context,normal)[0])
    def test_previous_day(self):
        x=run(self.org,'2026-12-16')
        self.assertTrue(verify(x)['verified'])
        self.assertEqual(read(x/'report.json')['change_count'],1)

