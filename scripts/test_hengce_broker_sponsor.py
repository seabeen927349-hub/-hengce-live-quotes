"""No network; use a temporary recipient key, never the real private key."""
import json
import unittest
from unittest.mock import patch
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import hengce_broker_sponsor as m

D='2021-06-30'


def sample(s='1101'):
    return [dict(date=D,stock_id=s,securities_trader_id=b,securities_trader='分點',
                 price=p,buy=i,sell=o) for b,p,i,o in [
                     ('9A9v','21.25',1000,0),('9A9v','22.50',500,4),
                     ('9A9V',23,0,1200)]]


class Test(unittest.TestCase):
    def setUp(self):
        # The existing multi-year, shared-quota contract remains reversible.
        self.enterContext(patch.object(m,'DAILY_ONLY_AFTER',None))
        self.enterContext(patch.object(m,'BROKER_ONLY_YEAR',None))

    def test_original_vessel_binding(self):
        with TemporaryDirectory() as tmp,patch.object(m.old.core,'ROOT',Path(tmp)):
            root=Path(tmp)/'eod'/'20210630'
            self.assertEqual(m.old.same_vessel_path(root,m.date.fromisoformat(D)),'eod/20210630')
            for other in (root.parent/'20210701',Path(tmp)/'alternate'/'20210630'):
                with self.assertRaisesRegex(RuntimeError,'BROKER_EOD_PATH_MISMATCH'):
                    m.old.capture(other,m.date.fromisoformat(D))

    def test_shared_quota(self):
        for clock, hold in [('09:05',650),('18:31',1600),('19:29',650),('19:30',200),
                            ('20:29',200),('20:30',650),('21:00',1600),('23:00',1600)]:
            self.assertEqual(m.reserve_calls(m.datetime.fromisoformat('2026-12-17T'+clock),False),hold)
        self.assertEqual(m.reserve_calls(m.datetime.fromisoformat('2026-12-17T23:00'),True),440)

    def test_evening_hold_requires_a_complete_matching_roster(self):
        stocks={'1101','2330','2409'}
        zero={'2409'}
        days={D:(stocks,zero)}
        rec=dict(complete=True,missing=[],traded=2,rows=100,
                 scope_sha256=m.digest(m.encode([sorted(stocks),sorted(zero)])))
        self.assertEqual(m.settled_price_day(days,{D:rec}),D)
        for diff in (dict(complete=False),dict(missing=['1101']),dict(traded=1),
                     dict(rows=0),dict(scope_sha256='changed')):
            self.assertIsNone(m.settled_price_day(days,{D:dict(rec,**diff)}))
        self.assertIsNone(m.settled_price_day(days,{}))
        at=m.datetime.fromisoformat(D+'T21:23:58+08:00')
        for hour in [21,22,23]:
            clock=at.replace(hour=hour)
            self.assertEqual(m.reserve_calls(clock,False,D),650)
            self.assertEqual(m.reserve_calls(clock,False,None),1600)
            self.assertEqual(m.reserve_calls(clock,False,'2021-06-29'),1600)
            self.assertEqual(m.reserve_calls(clock,True,D),440)
        for hour in [17,18]:
            self.assertEqual(m.reserve_calls(at.replace(hour=hour),False,D),1600)

    def test_evening_shared_budget_and_limits(self):
        at=m.datetime.fromisoformat(D+'T21:23:58+08:00')
        with patch.dict(os.environ,{'FINMIND_TOKEN':'offline-only'}), \
                patch.object(m.requests,'get') as monitor,patch.object(m,'now',return_value=at):
            for used, expected in [(5050,300),(5350,0),(6000,0),(6100,0),(0,5050)]:
                monitor.return_value.json.return_value=dict(api_request_limit=6000,user_count=used)
                self.assertEqual(m.Client(False,5050,100,settled_day=D).cap,expected)
            self.assertEqual(m.Client(False,1250,100,settled_day=D).cap,1250)
            monitor.return_value.json.return_value=dict(api_request_limit=6000,user_count=5050)
            self.assertEqual(m.Client(False,5050,100).cap,0)
            c=m.Client(False,5050,100,settled_day=D)
            c.calls=250
            c.refresh()
            self.assertEqual(c.cap,300)  # a lagging meter cannot replenish this run
            monitor.return_value.json.return_value=dict(api_request_limit=6000,user_count=5340)
            c.refresh()
            self.assertEqual(c.cap,260)

    def test_close_small_date_only(self):
        dt=m.datetime.fromisoformat
        t=dt('2026-12-17T21:10:00+08:00')
        self.assertEqual(m.finish_tail_budget(t,'resume',False,64,957),64)
        for at, mode, urgent, n, free in [
                (t,'resume',False,64,713),(t,'resume',False,101,957),
                (t,'daily',False,64,957),(t,'resume',True,64,957),
                (t,'resume',False,0,957),(t.replace(minute=30),'resume',False,64,957),
                (t.replace(hour=22),'resume',False,64,957)]:
            self.assertEqual(m.finish_tail_budget(at,mode,urgent,n,free),0)

    def test_delayed_tick_and_watchdog_race(self):
        prev={'result':'DOWNLOADED','checked_at':'2026-12-17T21:01:00+08:00'}
        at=m.datetime.fromisoformat('2026-12-17T21:04:00+08:00')
        self.assertTrue(m.skip_recent('resume',False,at,prev,False,'21 * * * *'))
        self.assertTrue(m.skip_recent('resume',False,at,prev,True,''))
        self.assertFalse(m.skip_recent('resume',False,at,prev,False,''))
        self.assertFalse(m.skip_recent('daily',False,at,prev,True,''))
        self.assertTrue(m.skip_recent('resume',True,at,prev,True,''))
        self.assertFalse(m.skip_recent('resume',True,at,prev,False,'21 * * * *'))
        self.assertFalse(m.skip_recent('resume',False,at.replace(minute=31),prev,True,''))
        self.assertTrue(m.skip_recent('resume',False,at,{},True,''))
        wait=dict(prev,result='WAIT_QUOTA')
        self.assertTrue(m.skip_recent('resume',False,at,wait,True,''))
        self.assertTrue(m.skip_recent('resume',False,at.replace(minute=7),wait,True,''))
        self.assertFalse(m.skip_recent('resume',False,at.replace(minute=16),wait,True,''))
        self.assertFalse(m.skip_recent('resume',False,at.replace(minute=7),wait,False,'51 * * * *'))

    def test_external_rereads_after_lock_before_requesting_quota(self):
        at=m.datetime.fromisoformat('2026-12-18T21:08:00+08:00')
        env={'HENGCE_WATCHDOG':'1','GITHUB_RUN_ID':'222'}
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)), \
                patch.object(m,'INDEX',Path(tmp)/'index.json'),patch.dict(os.environ,env), \
                patch.object(m,'roster',return_value={D:({'1101'},set())}), \
                patch.object(m,'now',return_value=at),patch.object(m,'Client') as client:
            for rid,when in [('111','20:53:17'),('222','19:02:00'),('111','21:10:30')]:
                receipt=dict(run_id=rid,checked_at='2026-12-18T'+when+'+08:00',result='DOWNLOADED')
                (Path(tmp)/'progress.json').write_text(json.dumps(dict(last_attempt=receipt)))
                m.run('resume')
                client.assert_not_called()

    def test_external_quota_monitor_failure_and_recovery(self):
        env={'HENGCE_WATCHDOG':'1','FINMIND_TOKEN':'offline-only'}
        with patch.dict(os.environ,env),patch.object(m.requests,'get') as monitor, \
                patch.object(m,'reserve_calls',return_value=1600):
            monitor.side_effect=TimeoutError()
            c=m.Client(False,5050,100)
            self.assertEqual((c.reason,c.cap,c.free),('QUOTA_UNKNOWN',0,None))
            monitor.side_effect=None
            monitor.return_value.json.return_value=dict(api_request_limit=6000,user_count=4700)
            c=m.Client(False,5050,100)
            self.assertEqual((c.cap,c.free),(0,1300))
            monitor.return_value.json.return_value=dict(api_request_limit=6000,user_count=100)
            c=m.Client(False,5050,100)
            self.assertEqual(c.cap,4300)
            c.calls=500
            monitor.side_effect=TimeoutError()
            c.refresh()
            self.assertEqual((c.reason,c.cap,c.free),('QUOTA_UNKNOWN',500,None))
            for status in (401,402,403,429):
                monitor.side_effect=m.requests.HTTPError(response=SimpleNamespace(status_code=status))
                c=m.Client(False,5050,100)
                self.assertEqual((c.reason,c.cap,c.free),('api_'+str(status),0,None))
            os.environ['HENGCE_WATCHDOG']='0'
            self.assertEqual(m.Client(False,5050,100).cap,1180)

    def test_external_resume_and_nonempty_packet_clock(self):
        scope={D:({'1101','2330','2409'},{'2409'})}
        called=[]
        def fetch(pair):
            c.calls+=1
            called.append(pair)
            return pair[1],m.aggregate(D,pair[1],sample(pair[1]),with_levels=True)
        c=SimpleNamespace(fetch=fetch,stop=m.threading.Event(),end=float('inf'),
                          calls=1,cap=5050,reason=None,free=6000)
        env={'HENGCE_WATCHDOG':'1','GITHUB_EVENT_NAME':'push','GITHUB_RUN_ID':'222',
             'GITHUB_RUN_ATTEMPT':'1'}
        dt=m.datetime.fromisoformat
        at=dt('2026-12-18T21:30:00+08:00')
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)), \
                patch.object(m,'INDEX',Path(tmp)/'index.json'),patch.dict(os.environ,env), \
                patch.object(m,'roster',return_value=scope),patch.object(m,'Client',return_value=c), \
                patch.object(m,'now',return_value=at) as clock,patch.object(m,'seal',return_value=b'offline'):
            path=Path(tmp)/'progress.json'
            state={D:dict(complete=False,scope_sha256=m.digest(m.encode([sorted(scope[D][0]),['2409']])),
                          traded=2,zero=['2409'],attempts=1,rows=3,missing=['2330'],
                          packets=[dict(asof='2026-12-18T19:00:00+08:00',rows=3,stocks=1)])}
            m.publish(scope,state,c)
            m.report_attempt('resume',scope,state,c,1,3)
            self.assertEqual(m.read(path)['last_attempt']['result'],'NO_NEW_ROWS')
            self.assertEqual(m.read(path)['last_data_added_at'],'2026-12-18T19:00:00+08:00')
            clock.return_value=at.replace(hour=22)
            os.environ['GITHUB_RUN_ID']='333'
            c.calls=0
            m.run('resume')
            p=m.read(path)
            self.assertEqual(called,[(D,'2330')])
            self.assertTrue(p['totals']['complete'])
            self.assertEqual(p['last_data_added_at'],clock.return_value.isoformat())
            a=p['last_attempt']
            self.assertEqual((a['origin'],a['result'],a['added_traded_stock_days'],a['added_branch_rows']),
                             ('external','DOWNLOADED',1,2))
            m.run('resume')
            self.assertEqual(called,[(D,'2330')])
            clock.return_value=at.replace(hour=23)
            os.environ['GITHUB_RUN_ATTEMPT']='2'
            c.calls=c.cap=0
            m.report_attempt('resume',scope,m.read(m.INDEX)['days'],c,2,5)
            p2=m.read(path)
            self.assertEqual(p2['last_data_added_at'],p['last_data_added_at'])
            self.assertEqual(p2['last_attempt']['origin'],'rerun')
            self.assertEqual(p2['last_attempt']['added_branch_rows'],0)

    def test_zero_budget_receipt(self):
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)):
            f=Path(tmp)/'progress.json'
            f.write_text('{"observed_at":"previous"}')
            c=SimpleNamespace(reason=None,cap=0,calls=0)
            m.report_attempt('resume',{D:({'1101','2330'},set())},{},c,0)
            result=json.loads(f.read_bytes())
            self.assertEqual(result['observed_at'],'previous')
            self.assertEqual(result['last_attempt']['result'],'WAIT_QUOTA')
            self.assertEqual(result['last_attempt']['next_pending_stocks'],2)
            self.assertFalse((Path(tmp)/'index.json').exists())

    def test_priority(self):
        days=m.roster()
        state={'2026-12-16':{'complete':False,'missing':['2330']},
               '2026-12-15':{'complete':True},'2021-06-30':{'complete':False,'missing':['1101']}}
        days={d:v for d,v in days.items() if d<='2026-12-16'}
        q=m.pending(days,state,'resume')
        self.assertEqual(q[:2],['2026-12-16','2026-12-14'])
        self.assertTrue(all(x.startswith('2026') for x in q[:230]))
        self.assertEqual(q[230],'2025-12-31')
        self.assertEqual(q[-1],'2021-06-30')
        self.assertEqual(m.yearly(days,state)['2026']['complete'],1)

    def test_volumes(self):
        a,v=m.aggregate(D,'1101',sample())
        self.assertEqual(a,[['9A9V','分點',0,1200,0,2760000],
                            ['9A9v','分點',1500,4,3250000,9000]])
        self.assertAlmostEqual(v,(1200**2+1504**2)/2704**2)
        for rows in [[],sample()*2,[dict(sample()[0],date='2026-01-02')],
                     [dict(sample()[0],buy=-1)],[dict(sample()[0],stock_id='2330')]]:
            with self.assertRaises(ValueError):
                m.aggregate(D,'1101',rows)

    def test_scope(self):
        days=m.roster()
        self.assertEqual(len(days[D][0]),955)
        self.assertEqual(len(days['2026-12-16'][0]),1090)
        self.assertNotIn('0050',days[D][0])

    def test_empty_first_batch_and_quota_stop(self):
        ids={str(i) for i in range(1100,1321)}
        for reason in ('no_published_rows','api_429','network_or_response'):
            state={}
            client=SimpleNamespace(fetch=lambda p:(p[1],reason),stop=m.threading.Event(),
               reason='api_429' if reason=='api_429' else None,end=float('inf'),calls=0,cap=1000)
            self.assertFalse(m.process(D,(ids,set()),state,client))
            if reason=='api_429':
                self.assertEqual(client.reason,'api_429')
                self.assertNotIn(D,state)
            else:
                self.assertFalse(state[D]['complete'])
                self.assertEqual(state[D]['missing'],sorted(ids))
                self.assertEqual(state[D]['rows'],0)
                self.assertEqual(state[D]['errors'],{reason:100})

    def test_split_hhi(self):
        calls=[]
        state={}
        def fetch(pair):
            d,s=pair
            calls.append(s)
            return s,('deferred' if s=='2330' and calls.count(s)==1 else m.aggregate(d,s,sample(s)))
        client=SimpleNamespace(fetch=fetch,stop=m.threading.Event(),end=float('inf'),calls=0,cap=15)
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)),patch.object(m,'now',return_value=m.datetime.fromisoformat(D+'T19:10:00+08:00')),patch.object(m,'save_hhi') as save:
            scope=({'1101','2330','2409'},{'2409'})
            m.process(D,scope,state,client)
            save.assert_not_called()
            self.assertEqual(state[D]['missing'],['2330'])
            state=json.loads(m.encode(state))
            m.process(D,scope,state,client)
            save.assert_called_once()
            self.assertEqual(set(save.call_args.args[1]),{'1101','2330'})
            self.assertNotIn('pending_same_day_hhi',state[D])
            self.assertEqual(state[D]['rows'],4)

    def test_retry_order(self):
        dates=['2026-12-17','2026-12-16','2026-12-15','2025-12-31','2021-06-30']
        state={d:{'complete':False,'consecutive_no_progress':3} for d in (dates[2],dates[-1])}
        self.assertEqual(m.pending(dates,state,'resume'),[dates[0],dates[1],dates[3]])
        self.assertEqual(m.pending(dates,state,'daily'),[dates[0],dates[2],dates[1],dates[3],dates[-1]])

    def daily_replay(self, *, settled=False, bad_scope=False, incomplete=False,
                     meter=(2,2,2,2), recent=False):
        # Exercise the real queue, accounting, receipt and quota checks offline.
        newest, gap, older = '2026-06-12','2026-06-10','2026-06-11'
        scope={newest:({'1101','2330','2409'},{'2409'}),
               gap:({'1101'},set()),older:({'2330'},set())}
        def record(day, complete):
            ids,zero=scope[day]
            count=len(ids-zero)
            return dict(scope_sha256=m.digest(m.encode([sorted(ids),sorted(zero)])),
                        missing=[] if complete else sorted(ids-zero), traded=count,
                        zero=sorted(zero), complete=complete, attempts=1,
                        rows=count if complete else 0, packets=[])
        state={gap:dict(record(gap,False),consecutive_no_progress=3)}
        if settled:
            state[newest]=record(newest,True)
            if bad_scope:
                state[newest]['scope_sha256']='changed'
        at=m.datetime.fromisoformat(newest+'T23:30:00+08:00')
        env={'FINMIND_TOKEN':'offline-only','HENGCE_WATCHDOG':'0',
             'HENGCE_CRON':'0 15 * * 1-5','GITHUB_EVENT_NAME':'schedule'}
        seen=[]
        readings=iter(meter)
        def monitor(*args,**kwargs):
            used=next(readings)
            if used is None:
                raise TimeoutError()
            return SimpleNamespace(raise_for_status=lambda:None,
                                   json=lambda:dict(api_request_limit=6000,user_count=used))
        def fetch(client,pair):
            with client.lock:
                seen.append((pair[0],client.calls,client.cap,client.urgent))
                client.calls+=1
            if pair[0]==gap or (incomplete and pair[1]=='2330'):
                return pair[1],'no_published_rows'
            return pair[1],([['offline','test',1,0,1,0]],1.0,[['offline',1,1,0]])
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)), \
                patch.object(m,'INDEX',Path(tmp)/'index.json'),patch.dict(os.environ,env), \
                patch.object(m,'now',return_value=at),patch.object(m,'roster',return_value=scope), \
                patch.object(m.requests,'get',side_effect=monitor) as info, \
                patch.object(m.Client,'fetch',fetch),patch.object(m,'seal',return_value=b'offline'), \
                patch.object(m,'save_hhi'):
            m.publish(scope,state,SimpleNamespace(calls=0,reason=None))
            path=Path(tmp)/'progress.json'
            if recent:
                p=m.read(path)
                p['last_attempt']=dict(checked_at=at.isoformat(),result='DOWNLOADED')
                m.write(path,m.encode(p))
            m.run('daily')
            return seen,m.read(path)['last_attempt'],info.call_count

    def test_daily_settled_keeps_nightly_retry_and_shared_cap(self):
        seen,a,_=self.daily_replay(settled=True)
        self.assertEqual(seen,[('2026-06-10',0,5050,False),('2026-06-11',1,5050,False)])
        self.assertEqual((a['requests'],a['added_traded_stock_days']),(2,1))
        self.assertEqual(self.daily_replay(settled=True,bad_scope=True)[0],[])
        self.assertEqual(self.daily_replay(settled=True,recent=True)[2],0)

    def test_daily_first_then_history_without_replenishing(self):
        seen,a,_=self.daily_replay(meter=(4000,4000,4200))
        self.assertEqual([s[2:] for s in seen[:2]],[(1250,True)]*2)
        self.assertEqual(seen[2:],[('2026-06-10',2,1350,False),('2026-06-11',3,1153,False)])
        self.assertEqual((a['requests'],a['added_traded_stock_days'],a['added_branch_rows']),(4,3,3))
        self.assertEqual(len(self.daily_replay(incomplete=True)[0]),2)
        self.assertEqual(len(self.daily_replay(meter=(5300,5300))[0]),2)

    def test_daily_backfill_needs_a_fresh_budget(self):
        seen,a,_=self.daily_replay(meter=(2,None))
        self.assertEqual((len(seen),a['result'],a['added_traded_stock_days']),(2,'QUOTA_UNKNOWN',2))
        seen,a,_=self.daily_replay(settled=True,meter=(None,))
        self.assertEqual((seen,a['result']),([],'QUOTA_UNKNOWN'))
        seen,a,_=self.daily_replay(settled=True,meter=(5350,))
        self.assertEqual((seen,a['result']),([],'WAIT_QUOTA'))
        seen,a,_=self.daily_replay(meter=(2,5500))
        self.assertEqual((len(seen),a['requests']),(2,2))

    def test_envelope_and_resume(self):
        key=m.x25519.X25519PrivateKey.generate()
        target=m.base64.urlsafe_b64encode(key.public_key().public_bytes(
           m.serialization.Encoding.Raw,m.serialization.PublicFormat.Raw)).decode().strip('=')
        def fetch(pair):
            d,s=pair
            called.append(s)
            return s,('no_published_rows' if s=='2330' and first else m.aggregate(d,s,sample(s)))
        called=[]
        client=SimpleNamespace(fetch=fetch,stop=m.threading.Event(),end=float('inf'),calls=0,cap=15)
        state={}
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)),patch.object(m,'PUBLIC_TRANSPORT_KEY_B64',target):
            for first in (True,False):
                m.process(D,({'1101','2330','2409'},{'2409'}),state,client)
                self.assertEqual(state[D]['complete'],not first)
            self.assertEqual(called,['1101','2330','2330'])
            self.assertEqual(state[D]['rows'],4)
            for p in (Path(tmp)/D).glob('*.bin'):
                data=p.read_bytes()
                peer=m.x25519.X25519PublicKey.from_public_bytes(data[:32])
                k=m.HKDF(algorithm=m.hashes.SHA256(),length=32,salt=None,
                    info=m.PROTOCOL).derive(key.exchange(peer))
                z=m.ChaCha20Poly1305(k).decrypt(data[32:44],data[44:],m.PROTOCOL+D.encode())
                self.assertEqual(json.loads(m.zstd.ZstdDecompressor().decompress(z))['date'],D)
                self.assertEqual(m.digest(data),p.stem)


class Only2026(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(m,'DAILY_ONLY_AFTER',None))
        self.enterContext(patch.object(m,'BROKER_ONLY_YEAR','2026'))

    def test_known_gaps_never_trigger_automatic_retries(self):
        excluded={'2026-02-02':'3006 3037 3044 3443 4958 4967 4989 5269 6415'.split(),
                  '2026-09-16':['1541']}
        scope={d:(set(ids),set()) for d,ids in excluded.items()}
        state={d:dict(complete=False,missing=ids,traded=len(ids),packets=[],rows=0,
                      attempts=3,consecutive_no_progress=5,observed_at=d,
                      scope_sha256=m.digest(m.encode([sorted(ids),[]]))) for d,ids in excluded.items()}
        before=m.encode(state)
        for mode in ('daily','resume'):
            self.assertEqual(m.work_queue(scope,state,mode),[])
        for d in scope:
            self.assertFalse(m.process(d,scope[d],state,None))
        self.assertEqual(m.encode(state),before)
        self.assertEqual(m.yearly(scope,state)['2026']['remaining_traded_stock_days'],10)
        self.assertEqual(m.work_queue(dict(scope,**{'2026-01-21':({'1541','3006'},set())}),
                                      state,'resume'),['2026-01-21'])
        self.assertEqual(m.retryable('2026-01-21',['1541','3006']),['1541','3006'])

    def test_other_tickers_proceed_without_faking_complete(self):
        day='2026-02-02'
        scope={day:({'3006','1101'},set())}
        state={}
        calls=[]
        def fetch(pair):
            calls.append(pair)
            return pair[1],m.aggregate(day,pair[1],[dict(row,date=day) for row in sample(pair[1])])
        c=SimpleNamespace(fetch=fetch,stop=m.threading.Event(),end=float('inf'),
                          calls=1,cap=9,reason=None)
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)), \
                patch.object(m,'INDEX',Path(tmp)/'index.json'),patch.object(m,'seal',return_value=b'test'):
            self.assertTrue(m.process(day,scope[day],state,c))
            self.assertEqual(calls,[(day,'1101')])
            self.assertEqual(state[day]['missing'],['3006'])
            self.assertFalse(state[day]['complete'])
            self.assertEqual(state[day]['zero'],[])
            m.publish(scope,state,c)
            m.report_attempt('resume',scope,state,c,0)
            p=m.read(Path(tmp)/'progress.json')
            self.assertEqual(p['focus']['actionable_stock_days'],0)
            self.assertEqual(p['focus']['excluded_retry_stock_days'],1)
            self.assertEqual(p['totals']['downloaded_sessions'],0)
            self.assertEqual(p['totals']['validated_traded_stock_days'],1)
            self.assertIsNone(p['last_attempt']['next_trade_date'])

    def test_selection_and_terminal_receipt_exclude_other_years(self):
        scope={d:({'1101'},set()) for d in (D,'2025-12-31','2026-01-02','2027-01-04')}
        state={}
        for mode in ('daily','resume'):
            self.assertEqual(m.work_queue(scope,state,mode),['2026-01-02'])
        state['2026-01-02']=dict(complete=True,missing=[],packets=[])
        with TemporaryDirectory() as tmp,patch.object(m,'ROOT',Path(tmp)):
            path=Path(tmp)/'progress.json'
            path.write_text('{"totals": {"complete": false}}')
            m.report_attempt('resume',scope,state,SimpleNamespace(reason=None,cap=1,calls=1),0)
            receipt=m.read(path)
            self.assertIsNone(receipt['last_attempt']['next_trade_date'])
            self.assertFalse(receipt['totals']['complete'])
            self.assertEqual(receipt['focus']['queued_days'],0)
            with patch.object(m,'roster',return_value={D:scope[D]}),patch.object(m,'Client') as c, \
                    patch.object(m,'INDEX',Path(tmp)/'index.json'):
                m.run('resume')
                c.assert_not_called()
                with self.assertRaises(ValueError):
                    m.check_source(D,0)

    def test_unpublished_is_missing_and_retried_only_after_date_changes(self):
        day='2026-01-02'
        scope={D:({'1101'},set()),day:({'1101'},set())}
        state={day:dict(complete=False,consecutive_no_progress=3,missing=['1101'],
                        observed_at='2026-12-18T23:58:00+08:00')}
        with patch.object(m,'now',return_value=m.datetime.fromisoformat('2026-12-18T23:59:00+08:00')):
            self.assertEqual(m.work_queue(scope,state,'resume'),[])
        with patch.object(m,'now',return_value=m.datetime.fromisoformat('2026-12-19T00:05:00+08:00')):
            self.assertEqual(m.work_queue(scope,state,'resume'),[day])
            scope['2026-01-05']=({'1101'},set())
            self.assertEqual(m.work_queue(scope,state,'resume'),['2026-01-05'])
            self.assertEqual(state[day]['missing'],['1101'])

    def test_only_confirmed_balance_no_hold_no_refill(self):
        with patch.dict(os.environ,{'FINMIND_TOKEN':'offline-only','HENGCE_WATCHDOG':'0'}), \
                patch.object(m.requests,'get') as info:
            for limit,used,cap in [(6000,0,6000),(6000,4098,1902),(6000,5350,650),
                                   (6000,6000,0),(6000,6001,0),(300,209,91)]:
                info.return_value.json.return_value=dict(api_request_limit=limit,user_count=used)
                self.assertEqual(m.Client(False,m.resume_limit(),100).cap,cap)
            info.return_value.json.return_value=dict(api_request_limit=6000,user_count=4098)
            c=m.Client(True,m.DAILY_LIMIT,100)
            c.calls=1100
            c.begin_daily_backfill('2026-12-18')
            c.refresh()
            self.assertEqual(c.cap,1902)
            info.return_value.json.return_value=dict(api_request_limit=6000,user_count=5800)
            c.refresh()
            self.assertEqual(c.cap,1300)
            info.side_effect=TimeoutError()
            c.refresh()
            self.assertEqual((c.reason,c.cap),('QUOTA_UNKNOWN',1100))
            self.assertEqual(m.Client(False,m.resume_limit(),100).cap,0)



class PriceLevels(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(m,'DAILY_ONLY_AFTER',None))
        self.enterContext(patch.object(m,'PRICE_LEVELS_ENABLED',True))
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(m,'ROOT',self.root))
        self.enterContext(patch.object(m,'INDEX',self.root/'index.json'))
        self.enterContext(patch.object(m,'BROKER_ONLY_YEAR','2026'))
        self.enterContext(patch.object(m,'now',return_value=m.datetime.fromisoformat(
            '2026-12-20T14:00:00+08:00')))
        self.enterContext(patch.dict(os.environ,{'HENGCE_WATCHDOG':'0','HENGCE_CRON':''}))
        self.day='2026-12-18'
        self.scope=({'1101','2330','2409'},{'2409'})
        self.fingerprint=m.digest(m.encode([sorted(self.scope[0]),sorted(self.scope[1])]))
        self.done=dict(complete=True, missing=[], rows=4, attempts=1, scope_sha256=self.fingerprint,
                       traded=2, zero=['2409'], packets=[dict(sha256='a'*64, stocks=2, rows=4,
                       asof='2026-12-18T20:00:00+08:00')])
        self.asked=[]

    def client(self,cap):
        c=SimpleNamespace(stop=m.threading.Event(),end=float('inf'),calls=0,cap=cap,
                          free=cap,reason=None,refresh=lambda:None,lock=m.threading.Lock())
        def fetch(pair):
            d,t=pair
            with c.lock:
                if c.calls>=cap:
                    return t,'deferred'
                c.calls+=1
                self.asked.append(pair)
            return t,m.aggregate(d,t,[dict(r,date=d) for r in sample(t)],with_levels=True)
        c.fetch=fetch
        return c

    def test_exact_levels_and_legacy_totals(self):
        a,h,rows=m.aggregate(D,'1101',sample(),with_levels=True)
        self.assertEqual((a,h),m.aggregate(D,'1101',sample()))
        self.assertEqual(rows,[['9A9v',2125,1000,0],['9A9v',2250,500,4],['9A9V',2300,0,1200]])
        with self.assertRaisesRegex(ValueError,'duplicate_level'):
            m.aggregate(D,'1101',sample()+sample(),with_levels=True)

    def test_new_fetch_once_and_no_plaintext(self):
        state={}; levels={}
        m.process(self.day,self.scope,state,self.client(9),levels=levels)
        self.assertEqual(len(self.asked),2)
        self.assertEqual(state[self.day]['rows'],4)
        self.assertEqual(levels[self.day]['rows'],6)
        self.assertTrue(levels[self.day]['complete'])
        self.assertEqual(m.pilot_queue({self.day:self.scope},state,levels),[])
        files=list(self.root.rglob('*.bin'))
        self.assertEqual(len(files),2)
        for f in files:
            self.assertEqual(m.digest(f.read_bytes()),f.stem)
            self.assertNotIn(b'"9A9v"',f.read_bytes())

    def test_price_only_retry_is_incremental(self):
        days={self.day:self.scope}
        state={self.day:self.done}
        saved=m.encode(state)
        m.publish(days,state,self.client(0))
        with patch.object(m,'roster',return_value=days),patch.object(
                m,'Client',side_effect=[self.client(1),self.client(1)]) as clients:
            for expected in (1,2):
                m.run('resume')
                catalog=m.read(m.INDEX)
                self.assertEqual(m.encode(catalog['days']),saved)
                data=catalog['price_levels']
                self.assertEqual(data['stock_days'],expected)
                self.assertEqual(data['rows'],3*expected)
                self.assertEqual(data['pilot_sessions'],expected-1)
                p=m.read(self.root/'progress.json')
                self.assertEqual(p['totals']['stock_branch_rows'],4)
                self.assertEqual(p['last_attempt']['added_level_stock_days'],1)
                self.assertEqual(p['last_attempt']['added_branch_rows'],0)
                self.assertEqual(p['last_attempt']['result'],'DOWNLOADED')
            m.run('resume')
            self.assertEqual(clients.call_count,2)
        self.assertEqual(sorted(t for _,t in self.asked),['1101','2330'])
        self.assertEqual(len(list((self.root/self.day/'levels').glob('*.bin'))),2)

    def test_no_expansion_and_new_day_priority(self):
        days={d:self.scope for d in ['2026-10-22',m.PILOT_FIRST,self.day,'2026-12-21']}
        state={d:self.done for d in list(days)[:-1]}
        self.assertEqual(m.pilot_queue(days,state,{}),[self.day,m.PILOT_FIRST])
        m.publish(days,state,self.client(0))
        with patch.object(m,'roster',return_value=days),patch.object(m,'Client',return_value=self.client(3)):
            m.run('resume')
        self.assertEqual([d for d,t in self.asked],['2026-12-21','2026-12-21',self.day])
        levels=m.read(m.INDEX)['price_levels']
        self.assertEqual((levels['stock_days'],levels['pilot_stock_days']),(3,1))
        self.assertEqual(levels['pilot_expected_stock_days'],4)
        with self.assertRaisesRegex(ValueError,'unexpected level replay'):
            m.process('2026-10-22',self.scope,state,self.client(9),levels={},levels_only=True)

    def test_wait_and_no_unmetered_replay(self):
        days={self.day:self.scope}
        state={self.day:self.done}
        m.publish(days,state,self.client(0))
        client=self.client(9)
        client.free=None
        with patch.object(m,'roster',return_value=days),patch.object(m,'Client',return_value=client):
            m.run('resume')
        self.assertEqual(self.asked,[])
        self.assertNotIn('price_levels',m.read(m.INDEX))


class DailyOnly(unittest.TestCase):
    def test_pause_keeps_catalog_and_downloads_only_ordinary_gaps(self):
        self.enterContext(patch.object(m,'DAILY_ONLY_AFTER',None))
        self.enterContext(patch.object(m,'PRICE_LEVELS_ENABLED',False))
        self.enterContext(patch.object(m,'BROKER_ONLY_YEAR','2026'))
        root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(m,'ROOT',root))
        self.enterContext(patch.object(m,'INDEX',root/'index.json'))
        self.enterContext(patch.dict(os.environ,{'HENGCE_CRON':'','HENGCE_WATCHDOG':'0'}))
        latest='2026-12-18'
        gap='2026-01-21'
        days={d:({'1101','2330'},set()) for d in (D,gap,latest)}
        sig=m.digest(m.encode([['1101','2330'],[]]))
        old=dict(complete=True,scope_sha256=sig,missing=[],traded=2,zero=[],rows=4,
                 attempts=1,packets=[dict(sha256='a'*64,stocks=2,rows=4,asof=latest+'T21:00:00+08:00')])
        levels={latest:dict(complete=False,scope_sha256=sig,missing=['2330'],traded=2,rows=3,
                           packets=[dict(sha256='b'*64,stocks=1,rows=3,asof=latest+'T21:15:00+08:00')])}
        seen=[]
        def fetch(pair):
            d,t=pair
            seen.append(pair)
            client.calls+=1
            return t,m.aggregate(d,t,[dict(row,date=d) for row in sample(t)])
        client=SimpleNamespace(fetch=fetch,stop=m.threading.Event(),end=float('inf'),calls=0,
                               cap=9,free=9,reason=None,level_days=levels)
        m.publish(days,{latest:old},client)
        before=m.read(m.INDEX)['price_levels']
        with patch.object(m,'roster',return_value=days),patch.object(m,'Client',return_value=client) as init, \
                patch.object(m,'store_levels',side_effect=AssertionError('unexpected level capture')):
            m.run('resume')
            m.run('daily')
            m.run('resume')
            self.assertEqual(init.call_count,1)
            with self.assertRaisesRegex(ValueError,'price levels paused'):
                m.process(latest,days[latest],{latest:old},client,levels=levels,levels_only=True)
            with self.assertRaisesRegex(ValueError,'price levels paused'):
                m.check_source(latest,0)
        self.assertEqual(sorted(seen),[(gap,'1101'),(gap,'2330')])
        after=m.read(m.INDEX)
        self.assertEqual(before,after['price_levels'])
        self.assertEqual(after['days'][latest],old)
        self.assertTrue(after['days'][gap]['complete'])
        self.assertNotIn(D,after['days'])
        last=m.read(root/'progress.json')['last_attempt']
        self.assertTrue(last['price_levels_paused'])
        self.assertEqual(last['added_level_stock_days'],0)
        self.assertIsNone(last['next_pilot_date'])


class LatestSessionOnly(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(m,'DAILY_ONLY_AFTER','2026-12-18'))
        self.enterContext(patch.object(m,'PRICE_LEVELS_ENABLED',False))
        self.enterContext(patch.object(m,'BROKER_ONLY_YEAR','2026'))
        self.enterContext(patch.object(m,'now',return_value=m.datetime.fromisoformat(
            '2027-01-04T20:00:00+08:00')))
        self.enterContext(patch.dict(os.environ,{'HENGCE_WATCHDOG':'0','HENGCE_CRON':''}))
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(m,'ROOT',self.root))
        self.enterContext(patch.object(m,'INDEX',self.root/'index.json'))
        self.days={d:({'1101'},set()) for d in (D,'2026-01-21','2026-12-18')}

    def test_frozen_history_never_opens_a_client(self):
        with patch.object(m,'roster',return_value=self.days),patch.object(m,'Client') as init:
            for mode in ('resume','daily'):
                m.run(mode)
            init.assert_not_called()
        self.assertFalse(m.INDEX.exists())

    def test_late_retries_stay_on_the_latest_date(self):
        d='2026-12-21'
        self.days[d]=({'1101','2330'},set())
        state={d:dict(complete=False,missing=['2330'])}
        for mode in ('resume','daily'):
            self.assertEqual(m.work_queue(self.days,state,mode),[d])
        self.days['2026-12-22']=({'2330'},set())
        state['2026-12-22']=dict(complete=True,missing=[])
        for mode in ('resume','daily'):
            self.assertEqual(m.work_queue(self.days,state,mode),[])

    def test_new_year_downloads_latest_once_and_keeps_history_untouched(self):
        day='2027-01-04'
        self.days[day]=({'1101'},set())
        calls=[]
        def fetch(pair):
            calls.append(pair)
            d,t=pair
            client.calls+=1
            return t,m.aggregate(d,t,[dict(row,date=d) for row in sample(t)])
        client=SimpleNamespace(fetch=fetch,stop=m.threading.Event(),end=float('inf'),calls=0,
                               cap=5000,free=5000,reason=None)
        with patch.object(m,'roster',return_value=self.days),patch.object(m,'Client',return_value=client) as init, \
                patch.object(m,'store_levels',side_effect=AssertionError('price level capture')):
            m.run('daily')
            m.run('resume')
            m.run('daily')
            self.assertEqual(init.call_count,1)
        self.assertEqual(calls,[(day,'1101')])
        self.assertEqual(list(m.read(m.INDEX)['days']),[day])
        p=m.read(self.root/'progress.json')
        self.assertTrue(p['last_attempt']['history_paused'])
        self.assertTrue(p['last_attempt']['price_levels_paused'])
        self.assertIsNone(p['last_attempt']['next_trade_date'])
        self.assertEqual(p['focus']['actionable_stock_days'],0)
        self.assertEqual(p['by_year']['2026']['remaining_traded_stock_days'],2)


if __name__=='__main__':
    unittest.main()
