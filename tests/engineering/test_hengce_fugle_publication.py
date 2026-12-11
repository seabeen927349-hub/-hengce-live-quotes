"""Exercise the actual publisher against real local git remotes, no API/network."""
import contextlib, io, json, pathlib, subprocess, sys, tempfile, unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[2]/'scripts'))
import hengce_fugle_publication as p
P=pathlib.Path
def g(r,*a):
    return subprocess.check_output(['git','-C',str(r),*a],stderr=subprocess.STDOUT,text=True).strip()
def put(r,path,val):
    q=r/path;q.parent.mkdir(parents=True,exist_ok=True);q.write_text(json.dumps(val))
def commit(r,msg):
    g(r,'add','.');g(r,'commit','-m',msg)
class Publication(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=P(self.tmp.name)
        self.remote=self.root/'remote';self.remote.mkdir();g(self.remote,'init','--bare','-b','main')
        s=self.root/'seed';s.mkdir();g(s,'init','-b','main');self.config(s)
        g(s,'remote','add','origin',str(self.remote))
        self.codes=['3042','6257']+[str(x) for x in range(1000,1098)]
        put(s,p.FROZEN,{'policy':'EXPLICIT_FROZEN_SINGLE_NAME_TRANSPORT','authority':p.ROLE,'symbols':[{'Ticker':x} for x in ['3042','6257','6782']]})
        put(s,p.ELECTRONICS,{'policy':'TWSE_LISTED_ELECTRONICS_100_HARD_BIND','symbols':self.codes})
        for path in [p.OWN_CODE,*p.WORKFLOWS.values()]:put(s,path,{'initial':True})
        for code in self.codes+['6782']:put(s,'legacy_live/quotes/'+code+'.json',{'symbol':code,'version':0})
        for path in p.E_OUTPUTS|p.F_OUTPUTS:put(s,path,{'initial':True})
        commit(s,'initial');g(s,'push','origin','main')
        self.e=self.clone('e');self.f=self.clone('f')
    def tearDown(self):self.tmp.cleanup()
    def config(self,r):g(r,'config','user.name','test');g(r,'config','user.email','test@example.com')
    def clone(self,name):
        r=self.root/name;g(self.root,'clone',str(self.remote),str(r));self.config(r);return r
    def remote_json(self,path):return json.loads(g(self.remote,'show','main:'+path))
    def stage_e(self,r,version):
        rows=[{'symbol':x,'version':version} for x in self.codes]
        for path in p.E_OUTPUTS:put(r,path,{'data':rows,'universe_policy':'TWSE_LISTED_ELECTRONICS_100_HARD_BIND'})
        for x in self.codes:
            if x not in p.frozen_codes(r):put(r,'legacy_live/quotes/'+x+'.json',{'symbol':x,'version':version})
    def stage_f(self,r,version):
        for code in p.frozen_codes(r):put(r,'legacy_live/quotes/'+code+'.json',{'symbol':code,'version':version,'transport_role':p.ROLE})
        put(r,next(iter(p.F_OUTPUTS)),{'version':version})
    def test_disjoint_same_base_both_orders(self):
        self.assertFalse(p.ownership(self.e,'electronics')&p.ownership(self.f,'frozen'))
        self.stage_e(self.e,1);self.stage_f(self.f,2)
        p.publish(self.f,'frozen');p.publish(self.e,'electronics')
        for code in ['3042','6257','6782']:self.assertEqual(self.remote_json('legacy_live/quotes/'+code+'.json')['version'],2)
        self.assertEqual(len(self.remote_json('legacy_live/active.json')['data']),100)
        e=self.clone('e2');f=self.clone('f2');self.stage_e(e,3);self.stage_f(f,4)
        p.publish(e,'electronics');p.publish(f,'frozen')
        self.assertEqual(self.remote_json('legacy_live/quotes/3042.json')['version'],4)
        self.assertEqual(self.remote_json('legacy_live/active.json')['data'][0]['version'],3)
        self.assertEqual(p.previous_electronic(e,'3042')['version'],3)
    def test_stale_same_owner_rejected(self):
        a=self.clone('old');b=self.clone('new');self.stage_f(a,1);self.stage_f(b,2)
        p.publish(b,'frozen')
        with self.assertRaisesRegex(RuntimeError,'READ_OR_WRITE_DEPENDENCY_CHANGED'):p.publish(a,'frozen')
        self.assertEqual(self.remote_json('legacy_live/quotes/3042.json')['version'],2)
    def test_changed_scope_rejected(self):
        self.stage_e(self.e,1);r=self.clone('changed')
        cfg=p.load(r,p.FROZEN);cfg['version']='changed';put(r,p.FROZEN,cfg);commit(r,'scope revision');g(r,'push','origin','main')
        with self.assertRaisesRegex(RuntimeError,'READ_OR_WRITE_DEPENDENCY_CHANGED'):p.publish(self.e,'electronics')
    def test_unrelated_commit_preserved_and_outside_file_not_staged(self):
        self.stage_e(self.e,1);put(self.e,'legacy_live/quotes/3042.json',{'bad':True})
        r=self.clone('other');put(r,'escape_live/intraday_monitor.json',{'marker':17});commit(r,'independent');g(r,'push','origin','main')
        p.publish(self.e,'electronics')
        self.assertEqual(self.remote_json('escape_live/intraday_monitor.json')['marker'],17)
        self.assertEqual(self.remote_json('legacy_live/quotes/3042.json')['version'],0)
    def test_pre_staged_unauthorized_rejected(self):
        self.stage_e(self.e,1);put(self.e,'unowned.json',{'bad':True});g(self.e,'add','unowned.json')
        with self.assertRaisesRegex(RuntimeError,'UNAUTHORIZED_WRITE_SET'):p.publish(self.e,'electronics')
if __name__=='__main__':unittest.main(verbosity=2)
