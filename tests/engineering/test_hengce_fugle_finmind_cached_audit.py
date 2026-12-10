import json, tempfile, unittest, sys
from pathlib import Path
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
from hengce_fugle_finmind_cached_audit import audit, ROLE
TW=ZoneInfo('Asia/Taipei'); now=datetime(2026,12,10,12,20,tzinfo=TW)
class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.cfg={'authority':ROLE,'version':'v3','symbols':[{'Ticker':'3042'},{'Ticker':'6257'}]}
        self.status={'authority':ROLE,'healthy':True,'market_phase':'open','version':'v3','symbols':['3042','6257'],'success_count':2,'requested_count':2,'failure_count':0,'snapshot_id':'s','generated_at_taipei':(now-timedelta(seconds=2)).isoformat(),'cache_expires_at_taipei':(now+timedelta(seconds=598)).isoformat()}
        self.q={'symbol':'3042','snapshot_id':'s','source':'Fugle MarketData','transport_role':ROLE,'transport_scope':'FROZEN_SINGLE_NAME','universe_version':'v3','quote_date':'2026-12-10','fetch_ok':True,'stale_at_publish':False,'is_trial':False,'is_halted':False,'market_phase':'open','fetched_at_taipei':self.status['generated_at_taipei'],'cache_expires_at_taipei':self.status['cache_expires_at_taipei'],'last_trade_time':(now-timedelta(seconds=3)).isoformat(),'source_last_updated':(now-timedelta(seconds=2)).isoformat(),'price':124,'source_last_price':124}
        self.v={'3042':{'date':'2026-12-10 12:19:57','close':124}}
    def put(self,p,v):
        f=self.root/p;f.parent.mkdir(parents=True,exist_ok=True);f.write_text(json.dumps(v))
    def run_case(self):
        self.put('hengce/frozen/live_symbols.json',self.cfg);self.put('legacy_live/frozen_single_name_status.json',self.status);self.put('legacy_live/quotes/3042.json',self.q)
        a=audit({'3042','2330'},self.v,'2026-12-10',now,now+timedelta(seconds=1),self.root)
        self.assertFalse(a['trading_authority']);self.assertEqual(a['fully_independently_verified_count'],0);self.assertEqual(a['new_vendor_requests'],0);self.assertNotIn('3042',json.dumps(a));return a
    def test_match(self): self.assertEqual(self.run_case()['reason_counts']['SAME_TRADE_TIME_PRICE_CANDIDATE'],1)
    def test_diff_price(self):
        self.v['3042']['close']=125;self.assertEqual(self.run_case()['reason_counts']['SAME_TRADE_TIME_DIFFERENT_PRICE_CANDIDATE'],1)
    def test_stale_cache(self):
        self.status['generated_at_taipei']=(now-timedelta(seconds=91)).isoformat();self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_future_cache(self):
        self.status['generated_at_taipei']=(now+timedelta(seconds=2)).isoformat();self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_wrong_snapshot(self):
        self.q['snapshot_id']='wrong';self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_trial(self):
        self.q['is_trial']=True;self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_time_difference(self):
        self.v['3042']['date']='2026-12-10 12:19:50';self.assertEqual(self.run_case()['reason_counts']['TRADE_TIMESTAMPS_DIFFER'],1)
    def test_future_finmind(self):
        self.v['3042']['date']='2026-12-10 12:20:01';self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_invalid_price(self):
        self.q['source_last_price']=None;self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_expired(self):
        self.status['cache_expires_at_taipei']=(now-timedelta(seconds=1)).isoformat();self.assertEqual(self.run_case()['cross_source_candidate_count'],0)
    def test_no_comparable(self):
        self.v={};self.assertEqual(self.run_case()['reason_counts']['FINMIND_MISSING'],1)
    def test_outside(self): self.assertEqual(self.run_case()['outside_active_scope_count'],1)
if __name__=='__main__': unittest.main()
