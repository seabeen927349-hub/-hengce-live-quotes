"""Fugle transport-only publication: disjoint file ownership and checked fast-forward.
No network quote calls, no changes to model, scope, rates, clocks or credentials.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

FROZEN='hengce/frozen/live_symbols.json'
ELECTRONICS='hengce/legacy/live_universe.json'
ROLE='QUOTE_TRANSPORT_ONLY_NO_RANKING_SIGNAL_CAPITAL_AUTHORITY'
OWN_CODE='scripts/hengce_fugle_publication.py'
WORKFLOWS={
 'frozen':'.github/workflows/hengce-frozen-single-name-live-quotes.yml',
 'electronics':'.github/workflows/hengce-legacy-live-quotes.yml'}
E_OUTPUTS={'legacy_latest.json','legacy_live/active.json','legacy_live/status.json'}
F_OUTPUTS={'legacy_live/frozen_single_name_status.json'}

def require(ok, message):
    if not ok: raise RuntimeError(message)
def load(root, path):
    return json.loads((Path(root)/path).read_text(encoding='utf-8'))
def frozen_codes(root):
    cfg=load(root,FROZEN)
    codes=[str(x['Ticker']) for x in cfg['symbols']]
    require(cfg['policy']=='EXPLICIT_FROZEN_SINGLE_NAME_TRANSPORT' and cfg['authority']==ROLE,'FROZEN_OWNERSHIP_POLICY')
    require(codes and len(set(codes))==len(codes) and all(len(c)==4 and c.isdigit() for c in codes),'FROZEN_OWNERSHIP_CODES')
    return set(codes)
def ownership(root,lane):
    f=frozen_codes(root)
    cfg=load(root,ELECTRONICS)
    e=set(map(str,cfg['symbols']))
    require(len(cfg['symbols'])==len(e)==100 and cfg['policy']=='TWSE_LISTED_ELECTRONICS_100_HARD_BIND','ELECTRONICS_OWNERSHIP_SCOPE')
    require(lane in WORKFLOWS,'UNKNOWN_LANE')
    symbols=f if lane=='frozen' else e-f
    return (F_OUTPUTS if lane=='frozen' else E_OUTPUTS)|{f'legacy_live/quotes/{c}.json' for c in symbols}
def previous_electronic(root,symbol):
    # Reserved codes have their own frozen files; never borrow them as electronics fallback.
    try:
        p=load(root,'legacy_live/active.json')
        rows=[r for r in p['data'] if r.get('symbol')==symbol]
        return rows[0] if len(rows)==1 and p.get('universe_policy')=='TWSE_LISTED_ELECTRONICS_100_HARD_BIND' else None
    except (OSError,ValueError,KeyError,TypeError):return None
def git(root,*args,env=None,check=True):
    p=subprocess.run(['git','-C',str(root),*args],env=env,capture_output=True,text=True,timeout=90)
    if check:require(p.returncode==0,'GIT_'+args[0]+':'+p.stderr.strip())
    return p
def result(root,*args,env=None):
    return git(root,*args,env=env).stdout.strip()
def changes(root,a,b):
    return set(git(root,'diff','--name-only','-z',a,b).stdout.split('\0'))-{''}
def tree_entry(root,ref,path):
    return result(root,'ls-tree',ref,'--',path)
def publish(root,lane):
    root=Path(root).resolve();owned=ownership(root,lane)
    # Stage only paths owned by this lane and existing on disk; no broad directory add.
    paths=[p for p in sorted(owned) if (root/p).is_file()]
    require(paths,'NO_OWNED_FILES')
    git(root,'add','--',*paths)
    staged=set(git(root,'diff','--cached','--name-only','-z').stdout.split('\0'))-{''}
    require(staged<=owned,'UNAUTHORIZED_WRITE_SET')
    if not staged:
        print(json.dumps({'status':'NO_CHANGES','lane':lane}));return
    base=result(root,'rev-parse','HEAD')
    git(root,'commit','-m','HENGCE Fugle '+lane+' exact owned snapshot')
    proposed=result(root,'rev-parse','HEAD')
    require(changes(root,base,proposed)==staged,'UNEXPECTED_GENERATED_CHANGE')
    protected=owned|{FROZEN,ELECTRONICS,OWN_CODE,*WORKFLOWS.values()}
    # Known read/write set: own quote cache, both scope configs, both producer definitions and this publisher.
    # Other transport/research commits can advance, never overwrite a changed owned path or altered source.
    for attempt in range(4):
        git(root,'fetch','origin','main')
        remote=result(root,'rev-parse','FETCH_HEAD')
        require(git(root,'merge-base','--is-ancestor',base,remote,check=False).returncode==0,'REMOTE_NOT_DESCENDANT')
        conflicts=changes(root,base,remote)&protected
        require(not conflicts,'READ_OR_WRITE_DEPENDENCY_CHANGED:'+','.join(sorted(conflicts)))
        with tempfile.TemporaryDirectory(prefix='fugle-publish-') as td:
            env={**os.environ,'GIT_INDEX_FILE':str(Path(td)/'index')}
            git(root,'read-tree',remote,env=env)
            for p in sorted(staged):
                entry=tree_entry(root,proposed,p)
                require(entry,'NO_DELETIONS_ALLOWED:'+p)
                meta,name=entry.split('\t',1);mode,typ,blob=meta.split()
                require(typ=='blob' and name==p,'INVALID_TREE_ENTRY')
                git(root,'update-index','--add','--cacheinfo',mode+','+blob+','+p,env=env)
            tree=result(root,'write-tree',env=env)
        candidate=result(root,'commit-tree',tree,'-p',remote,'-m','HENGCE Fugle '+lane+' checked snapshot publication')
        require(changes(root,remote,candidate)==staged,'PUBLICATION_WRITE_SET_MISMATCH')
        pushed=git(root,'push','origin',candidate+':refs/heads/main',check=False)
        if pushed.returncode==0:
            git(root,'fetch','origin','main')
            head=result(root,'rev-parse','FETCH_HEAD')
            require(git(root,'merge-base','--is-ancestor',candidate,head,check=False).returncode==0,'PUBLISHED_COMMIT_NOT_ON_MAIN')
            print(json.dumps({'status':'FUGLE_PUBLICATION_PASS','lane':lane,'base':base,'published':candidate,'attempt':attempt+1,'write_count':len(staged),'changed_paths':sorted(staged),'scope_unchanged':True,'trade_authority':False}))
            return
        print('PUSH_RETRY',attempt+1,pushed.stderr.strip(),flush=True)
        time.sleep(attempt+1)
    raise RuntimeError('FUGLE_PUBLICATION_RETRY_EXHAUSTED')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--lane',required=True,choices=WORKFLOWS);p.add_argument('--root',default='.');a=p.parse_args();publish(a.root,a.lane)
