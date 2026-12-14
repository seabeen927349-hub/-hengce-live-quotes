import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
import os, unittest
from datetime import datetime,timedelta
from unittest.mock import patch
import hengce_sealed_quote as q
from cryptography.exceptions import InvalidTag

class Test(unittest.TestCase):
    now=datetime(2026,12,14,10,30,tzinfo=q.TW)
    codes=list(map(str,range(1111,1116)))
    def row(self,age=1):
        return dict(stock_id=self.codes[0],total_volume=11,open=17,close=18,low=16,high=19,
                    date=(self.now-timedelta(seconds=age)).isoformat(),change_price=1,unrelated="never")
    def test_eligibility(self):
        env=dict(GITHUB_REPOSITORY_OWNER="owner",GITHUB_ACTOR="owner",GITHUB_EVENT_NAME="push",
                 GITHUB_RUN_ATTEMPT="1",GITHUB_REF="refs/heads/main")
        req=dict(schema="HENGCE_SCAN_REQUEST_V1",mode="RESEARCH_ONLY_NO_ORDERS",
                 requested_at_taipei=self.now.isoformat(),request_id="A",
                 sealed_top5=dict(id="A",schema=q.SCHEMA,recipient=q.public(q.new_key())))
        self.assertTrue(q.eligible(req,self.now,env))
        for key,value in (("GITHUB_ACTOR","guest"),("GITHUB_REF","refs/heads/test"),("GITHUB_RUN_ATTEMPT","2"),
                          ("GITHUB_EVENT_NAME","schedule"),("GITHUB_EVENT_NAME","pull_request")):
            self.assertFalse(q.eligible(req,self.now,{**env,key:value}))
        self.assertFalse(q.eligible(req,self.now+timedelta(minutes=9),env))
        self.assertFalse(q.eligible({**req,"request_id":"B"},self.now,env))
    def test_quotes(self):
        run=lambda r:q.quote(self.codes[0],r,self.now)
        for t,s in ((1,"CURRENT"),(600,"CURRENT"),(601,"LAST_TRADE_IDLE"),(86400,"OUTSIDE_SESSION"),
                    (-9,"OUTSIDE_SESSION"),(6000,"OUTSIDE_SESSION")):
            self.assertEqual(run(self.row(t))["state"],s)
        for d in ({"total_volume":0},{"total_volume":-1},{"is_simulated":True},
                  {"close":float('nan')},{"high":10},{"stock_id":"9999"}):
            self.assertNotIn("last_price_twd",run({**self.row(),**d}))
        self.assertEqual(run(self.row())["reference_twd"],17)
    def test_scope(self):
        for x in (self.codes[:4], self.codes+["1234"],self.codes[:4]+[self.codes[0]],self.codes[:4]+["ABC"]):
            self.assertRaises(ValueError,q.validate_codes,x)
    def test_transport(self):
        sender=q.new_key(); client=q.new_key()
        h={"sender":q.public(sender),"recipient":q.public(client),"salt":q.b64(os.urandom(32))}
        k=q.shared(sender,h["recipient"],h); c=q.shared(client,h["sender"],h)
        packet=q.seal(c,h,"ask",{"codes":self.codes})
        self.assertEqual(q.unseal(k,h,"ask",packet)["codes"],self.codes)
        self.assertRaises(InvalidTag,q.unseal,os.urandom(64),h,"ask",packet)
        self.assertRaises(ValueError,q.unseal,k,{**h,"run":"other"},"ask",packet)
        tamper=bytearray(q.raw(packet['box']));tamper[15]^=1
        self.assertRaises(InvalidTag,q.unseal,k,h,"ask",{**packet,"box":q.b64(tamper)})
        stat=dict(active_universe_transport_full_coverage=True,unexpected_missing_count=0,source="FinMind",
                  trading_authority=False,active_required_count=1000,finmind_metric_observation_count=1000,
                  context_payload_sha256="a"*64)
        with patch.object(q,"send") as send:
            q.complete((k,h,self.codes,"sha"),{self.codes[0]:self.row()},set(self.codes),self.now,stat)
            box=send.call_args.args[0]
            self.assertEqual(set(box),{"stage","hello","box"})
            res=q.unseal(c,h,"answer",box)
            self.assertNotIn("never",str(res))
            self.assertEqual(len(res["quotes"]),5)
            self.assertEqual(res["quotes"][1]["state"],"MISSING")
            self.assertFalse(res["model_authority"])
            self.assertRaises(ValueError,q.complete,(k,h,self.codes,"sha"),{},set(),self.now,dict(stat,unexpected_missing_count=1))
