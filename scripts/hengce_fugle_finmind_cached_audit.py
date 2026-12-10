"""Compare existing frozen Fugle cache with the current FinMind packet, in memory.
No network, no raw FinMind output, no selection or pricing authority.
"""
from collections import Counter
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
import json
from zoneinfo import ZoneInfo

TW = ZoneInfo('Asia/Taipei')
ROLE = 'QUOTE_TRANSPORT_ONLY_NO_RANKING_SIGNAL_CAPITAL_AUTHORITY'
MAX_AGE = 90
MAX_DIFF = 1

def stamp(v, allow_naive=False):
    try:
        d = datetime.fromisoformat(str(v))
        if d.tzinfo is None:
            if not allow_naive: return None
            d = d.replace(tzinfo=TW)
        return d.astimezone(TW)
    except (TypeError, ValueError): return None

def price(v):
    if v is None or isinstance(v,bool): return None
    try:
        d=Decimal(str(v))
        return d if d.is_finite() and d>0 else None
    except (ValueError,InvalidOperation): return None

def fresh(now, t):
    return t is not None and 0 <= (now-t).total_seconds() <= MAX_AGE

def audit(active_codes, finmind, session, received, completed, root):
    """Return counts, never ticker IDs, prices, or raw per-security rows."""
    counts=Counter(); n=0; scope_n=0; outside=0; cache_id=None
    def finish():
        candidate=counts['SAME_TRADE_TIME_PRICE_CANDIDATE']+counts['SAME_TRADE_TIME_DIFFERENT_PRICE_CANDIDATE']
        return {'schema':'HENGCE_FUGLE_FINMIND_CACHED_AUDIT_V1','role':'RESEARCH_DIAGNOSTIC_ONLY',
                'status':'CANDIDATES_ONLY' if candidate else 'NO_COMPARABLE_CANDIDATES',
                'session_date':session,'frozen_scope_count':n,'overlap_count':scope_n,'outside_active_scope_count':outside,
                'finmind_active_scope_count':len(active_codes),'fugle_snapshot_id':cache_id,
                'reason_counts':dict(sorted(counts.items())), 'cross_source_candidate_count':candidate,
                'fully_independently_verified_count':0,'new_vendor_requests':0,'raw_vendor_rows_persisted':False,
                'per_security_rows_persisted':False,'formal_eod_authority':False,'selection_authority':False,
                'model_authority':False,'trading_authority':False}
    def load(p): return json.loads((Path(root)/p).read_text(encoding='utf-8'))
    try:
        cfg=load('hengce/frozen/live_symbols.json'); codes=[str(x['Ticker']) for x in cfg['symbols']]
        if not codes or len(set(codes))!=len(codes) or any(len(c)!=4 or not c.isdigit() for c in codes) or cfg.get('authority')!=ROLE:
            raise ValueError('scope')
        n=len(codes); overlap=set(codes)&set(active_codes); scope_n=len(overlap);outside=n-scope_n
    except (OSError, ValueError, KeyError, TypeError):
        counts['FROZEN_SCOPE_UNAVAILABLE']=1; return finish()
    try:
        s=load('legacy_live/frozen_single_name_status.json'); generated=stamp(s.get('generated_at_taipei')); expires=stamp(s.get('cache_expires_at_taipei'))
        cache_id=s.get('snapshot_id')
        received=stamp(received); completed=stamp(completed)
        valid=(received and completed and completed>=received and received.date().isoformat()==session==completed.date().isoformat()
               and s.get('authority')==ROLE and s.get('healthy') is True and s.get('market_phase')=='open'
               and s.get('version')==cfg.get('version') and set(s.get('symbols',[]))==set(codes)
               and s.get('success_count')==s.get('requested_count')==n and s.get('failure_count')==0 and cache_id
               and generated and expires and generated.date().isoformat()==session and generated<=received<=completed<=expires
               and fresh(received,generated))
        if not valid: raise ValueError('cache')
    except (OSError,ValueError,KeyError,TypeError):
        counts['FUGLE_CACHE_UNAVAILABLE_OR_NOT_SAME_WINDOW']=scope_n; return finish()
    for code in sorted(overlap):
        v=finmind.get(code)
        if not isinstance(v,dict): counts['FINMIND_MISSING']+=1;continue
        t=stamp(v.get('date'),True); p=price(v.get('close'))
        if not t or t.date().isoformat()!=session or not fresh(received,t): counts['FINMIND_TRADE_NOT_CURRENT']+=1;continue
        if p is None: counts['FINMIND_PRICE_NOT_COMPARABLE']+=1;continue
        try: q=load(f'legacy_live/quotes/{code}.json')
        except (OSError,ValueError,TypeError): counts['FUGLE_QUOTE_UNAVAILABLE']+=1;continue
        if (q.get('symbol')!=code or q.get('snapshot_id')!=cache_id or q.get('source')!='Fugle MarketData'
            or q.get('transport_role')!=ROLE or q.get('transport_scope')!='FROZEN_SINGLE_NAME'
            or q.get('universe_version')!=cfg.get('version') or q.get('quote_date')!=session
            or q.get('fetch_ok') is not True or q.get('stale_at_publish') is not False
            or q.get('is_trial') is not False or q.get('is_halted') is not False or q.get('market_phase')!='open'
            or stamp(q.get('fetched_at_taipei'))!=generated or stamp(q.get('cache_expires_at_taipei'))!=expires):
            counts['FUGLE_QUOTE_IDENTITY_OR_STATE_INVALID']+=1;continue
        qt=stamp(q.get('last_trade_time')); updated=stamp(q.get('source_last_updated')); qp=price(q.get('price'))
        if not (qt and updated and qt.date().isoformat()==session==updated.date().isoformat() and qt<=updated<=received and fresh(received,qt) and fresh(received,updated)):
            counts['FUGLE_TRADE_NOT_CURRENT']+=1;continue
        if qp is None or qp!=price(q.get('source_last_price')): counts['FUGLE_PRICE_NOT_COMPARABLE']+=1;continue
        if abs((qt-t).total_seconds())>MAX_DIFF: counts['TRADE_TIMESTAMPS_DIFFER']+=1;continue
        counts['SAME_TRADE_TIME_PRICE_CANDIDATE' if p==qp else 'SAME_TRADE_TIME_DIFFERENT_PRICE_CANDIDATE']+=1
    if sum(counts.values())!=scope_n: raise RuntimeError('audit coverage invariant')
    return finish()
