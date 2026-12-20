"""FinMind Sponsor extension of the original TWSE EOD vessel.
One stock per trade date. Publish only recipient-sealed, lossless branch totals and numeric price levels.
No trading, rank or three-leg release authority.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import threading
import time
from zoneinfo import ZoneInfo

import requests
import zstandard as zstd
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from hengce_9a81_secure_2026_export import PUBLIC_TRANSPORT_KEY_B64
import hengce_eod_incremental_ingest as eod
import hengce_eod_broker_aux as old
from hengce_finmind_priority import BROKER_ONLY_YEAR

ROOT = Path('HENGCE_CANONICAL/BROKER_FIFTH_LEG')
INDEX = ROOT / 'index.json'
PLAN = Path(__file__).with_name('hengce_broker_scope.json')
TZ = ZoneInfo('Asia/Taipei')
PROTOCOL = b'HENGCE/TWSE/broker/v1'
ENDPOINT = 'https://api.finmindtrade.com/api/v4/taiwan_stock_trading_daily_report'
INFO = 'https://api.web.finmindtrade.com/v2/user_info'
DATASET = 'TaiwanStockTradingDailyReport'
START = '2021-06-30'
THREAD = threading.local()
DAILY_LIMIT = 1250
RESUME_LIMIT = 5050
# Freeze the verified history. Only the newest EOD after this cutoff may
# be collected or retried. Set to None to restore the previous queue policy.
DAILY_ONLY_AFTER = '2026-12-18'
# Keep the existing price level catalog for readback only.
PRICE_LEVELS_ENABLED = False
# Retry policy only. Do not alter the price roster or turn a gap into a
# confirmed zero. Limit this exception to the ten identified stock dates.
SKIP_RETRY = {
    '2026-02-02': frozenset(('3006','3037','3044','3443','4958','4967','4989','5269','6415')),
    '2026-09-16': frozenset(('1541',)),
}


def retryable(day, missing):
    excluded = SKIP_RETRY.get(day, ())
    return [ticker for ticker in missing if ticker not in excluded]


def resume_limit():
    # The live account meter can only lower this ceiling.
    return 6000 if BROKER_ONLY_YEAR else RESUME_LIMIT


def digest(b):
    return sha256(b).hexdigest()


def encode(obj):
    return json.dumps(obj, separators=(',', ':'), sort_keys=True, ensure_ascii=False,
                      allow_nan=False).encode()


def write(p, body):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_bytes(body)
    tmp.replace(p)


def read(p):
    return json.loads(p.read_bytes())


def now():
    return datetime.now(TZ)


def check(test, code):
    if not test:
        raise ValueError(code)


def roster():
    plan = read(PLAN)['days']
    ids = set()
    days = {}
    for d, (add, drop, zero) in sorted(plan.items()):
        check(not ids.intersection(add) and ids.issuperset(drop), 'bad price roster delta')
        ids.difference_update(drop)
        ids.update(add)
        check(len(ids) >= 900 and ids.issuperset(zero) and d >= START, 'bad price scope')
        days[d] = (ids.copy(), set(zero))
    check(min(days) == START and len(days) == 1330 and
          sum(len(k) for k, _ in days.values()) == 1346652, 'seed scope truncated')
    for directory in sorted(Path('eod').glob('20??????')):
        if not directory.name.isdigit():
            continue
        day = date.fromisoformat(directory.name).isoformat()
        if day <= max(plan) or not (directory/'status.json').exists():
            continue
        status = read(directory/'status.json')
        if status.get('price_status') != 'COMPLETE':
            continue
        meta = eod._read(directory, 'price', day)
        check(meta and status['price_sha256'] == meta['sha256'], 'EOD price hash mismatch')
        vol = {}
        for name in meta['files']:
            with (directory/name).open(encoding='utf-8-sig', newline='') as stream:
                for r in csv.DictReader(stream):
                    vol[r['Ticker']] = Decimal(r['VolumeShares'].replace(',', ''))
        check(all(v.is_finite() and v >= 0 for v in vol.values()), 'bad price volumes')
        days[day] = (set(vol), {s for s, v in vol.items() if not v})
    return days


def integral(v):
    if isinstance(v, int) and not isinstance(v, bool):
        check(v >= 0, 'bad_shares')
        return v
    n = Decimal(str(v))
    check(n.is_finite() and n >= 0 and n == int(n), 'bad_shares')
    return int(n)


def aggregate(day, ticker, rows, *, with_levels=False):
    # Price-level shares; never average per-price averages or round into lots.
    branches = {}
    names = {}
    seen = set()
    levels = []
    for r in rows:
        check(str(r['stock_id']) == ticker and str(r['date'])[:10] == day, 'wrong_identity')
        b = str(r['securities_trader_id'] or '').strip()
        check(re.fullmatch('[a-zA-Z0-9]{1,12}', b), 'bad_branch')
        name = str(r.get('securities_trader') or '').strip()
        check(names.setdefault(b, name) == name, 'branch_conflict')
        price = Decimal(str(r['price'])) * 100
        check(price.is_finite() and price > 0 and price == int(price), 'bad_price')
        p = int(price)
        check((b, p) not in seen, 'duplicate_level')
        seen.add((b, p))
        buy, sell = integral(r['buy']), integral(r['sell'])
        if not buy and not sell:
            continue
        if with_levels:
            levels.append([b, p, buy, sell])
        a = branches.setdefault(b, [0, 0, 0, 0])
        a[0] += buy
        a[1] += sell
        a[2] += p * buy
        a[3] += p * sell
    check(branches, 'no_published_rows')
    gross = [v[0]+v[1] for v in branches.values()]
    hhi = sum(x*x for x in gross) / sum(gross)**2
    totals = [[b, names[b], *v] for b,v in sorted(branches.items())]
    return (totals, hhi, levels) if with_levels else (totals, hhi)


def seal(day, batch):
    # Numeric columns are lossless integers. VWAP = cents / (100 * shares).
    payload = encode({'date': day, 'rows': batch, 'version': 1})
    ephemeral = x25519.X25519PrivateKey.generate()
    peer = x25519.X25519PublicKey.from_public_bytes(
        base64.urlsafe_b64decode(PUBLIC_TRANSPORT_KEY_B64 + '='))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=PROTOCOL).derive(
        ephemeral.exchange(peer))
    pub = ephemeral.public_key().public_bytes(serialization.Encoding.Raw,
                                             serialization.PublicFormat.Raw)
    nonce = os.urandom(12)
    packed = zstd.ZstdCompressor(level=7).compress(payload)
    return pub + nonce + ChaCha20Poly1305(key).encrypt(nonce, packed, PROTOCOL+day.encode())


def settled_price_day(days, state):
    """Only release the nightly hold for the exact current price universe."""
    latest = max(days)
    rec = state.get(latest, {})
    stocks, zero = days[latest]
    if (rec.get('complete') is True and rec.get('missing') == []
            and rec.get('traded') == len(stocks-zero) and rec.get('rows', 0) > 0
            and rec.get('scope_sha256') == digest(encode([sorted(stocks), sorted(zero)]))):
        return latest
    return None


def reserve_calls(at, urgent, settled_day=None):
    if BROKER_ONLY_YEAR:
        return 0
    # The evening gap between the settlement feeds and the late EOD window.
    # Keep the higher shared-account allowance near other scheduled consumers.
    if (19,30) <= (at.hour,at.minute) < (20,30):
        return 200
    if urgent:
        return 440
    if at.hour in (21,22,23):
        # No need to reserve the same day's entire listed batch twice.
        # Keep the regular shared allowance for 9A81, snapshots and meter lag.
        return 650 if settled_day == at.date().isoformat() else 1600
    return 1600 if at.hour in (17,18) else 650


def finish_tail_budget(at, mode, urgent, remaining, free):
    # The next scheduled evening 9A81 export is 22:30 Taipei. Only close a
    # small, already-started date before 21:30, keeping the off-peak cushion.
    if (mode == 'resume' and not urgent and at.hour == 21 and at.minute < 30
            and 0 < remaining <= 100 and free >= 650 + remaining):
        return remaining
    return 0


def skip_recent(mode, urgent, at, previous, watchdog, cron):
    # Recheck after the shared workflow lock. Only native EOD work may
    # bypass the external timer's cooldown, even if a new date appeared.
    if mode != 'resume' or not (watchdog or cron) or (urgent and not watchdog):
        return False
    if watchdog and previous.get('run_id') and previous['run_id'] == os.getenv('GITHUB_RUN_ID'):
        return True
    try:
        age = (at - datetime.fromisoformat(previous['checked_at'])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return watchdog
    if watchdog:
        return age < (900 if previous.get('result') == 'WAIT_QUOTA' else 1800)
    if previous.get('result') == 'WAIT_QUOTA':
        return 0 <= age < 300
    return 0 <= age < 600


class Client:
    def __init__(self, urgent, cap, seconds, settled_day=None):
        self.end = time.monotonic() + seconds
        self.calls = 0
        self.reason = None
        self.lock = threading.Lock()
        self.next_slot = 0.
        self.stop = threading.Event()
        self.auth = {'Authorization': 'Bearer ' + os.environ['FINMIND_TOKEN']}
        self.cap = cap
        self.urgent = urgent
        self.settled_day = settled_day
        self.free = None
        self.daily_backfill = False
        self.refresh()
        self.opening_free = self.free

    def begin_daily_backfill(self, settled_day):
        # The first meter reading predates ALL requests, including today's.
        # Reuse this client, its counter, pacing, stop flag and deadline.
        if self.opening_free is None:
            self.cap = self.calls
            self.reason = self.reason or 'QUOTA_UNKNOWN'
            return
        self.urgent = False
        self.daily_backfill = True
        self.settled_day = settled_day
        hold = reserve_calls(now(), False, settled_day)
        self.cap = max(self.calls, min(resume_limit(), self.opening_free - hold))
        print('DAILY backfill after', settled_day, 'used', self.calls,
              'total request ceiling', self.cap, flush=True)

    def refresh(self):
        try:
            resp = requests.get(INFO, headers=self.auth, timeout=(6, 15), allow_redirects=False)
            resp.raise_for_status()
            obj = resp.json()
            limit, used = int(obj['api_request_limit']), int(obj['user_count'])
            check(limit > 0 and used >= 0, 'bad_budget')
            self.free = max(0,limit-used)
            reserve = reserve_calls(now(), self.urgent, self.settled_day)
            if self.daily_backfill:
                # A lagging meter or a change of reserve window must not
                # make the opening balance available a second time.
                self.cap = min(self.cap, max(self.calls, self.opening_free - reserve))
            self.cap = min(self.cap, self.calls+max(0, limit-used-reserve))
            print('FinMind limit, used, run budget:', limit, used, self.cap, flush=True)
            print('FinMind reserved calls:', reserve, flush=True)
        except Exception as exc:
            if BROKER_ONLY_YEAR or self.daily_backfill or os.environ.get('HENGCE_WATCHDOG') == '1':
                # No unattended catch-up may spend unconfirmed shared quota.
                self.free = None
                self.cap = self.calls
                status = getattr(getattr(exc, 'response', None), 'status_code', None)
                self.reason = 'api_' + str(status) if status in (401,402,403,429) else 'QUOTA_UNKNOWN'
                print('Catch-up deferred: quota monitor unavailable', flush=True)
                return
            # The stock endpoint is independent of the optional account monitor.
            # Without the monitor, restrict to one day and honor all API stops.
            self.cap = min(self.cap, 1180)
            print('Budget monitor unavailable; conservative single-day cap', flush=True)

    def fetch(self, pair):
        d, ticker = pair
        if not hasattr(THREAD, 'http'):
            THREAD.http = requests.Session()
        for attempt in range(2):
            with self.lock:
                if self.stop.is_set() or time.monotonic() >= self.end or self.calls >= self.cap:
                    return ticker, 'deferred'
                self.calls += 1
                slot = max(time.monotonic(), self.next_slot)
                self.next_slot = slot + .115
            if self.stop.wait(max(0, slot-time.monotonic())):
                return ticker, 'deferred'
            try:
                r = THREAD.http.get(ENDPOINT, params={'data_id': ticker, 'date': d},
                                    headers=self.auth, timeout=(7, 35), allow_redirects=False)
                status = r.status_code
                if status == 200:
                    obj = r.json(parse_float=Decimal)
                    status = int(obj['status'])
                if status in (401, 402, 403, 429):
                    self.reason = 'api_' + str(status)
                    self.stop.set()
                    return ticker, self.reason
                if status != 200:
                    if status < 500 or attempt:
                        return ticker, 'api_' + str(status)
                else:
                    if not isinstance(obj.get('data'), list):
                        return ticker, 'invalid_response'
                    try:
                        return ticker, aggregate(d, ticker, obj['data'], with_levels=PRICE_LEVELS_ENABLED)
                    except Exception as exc:
                        code = str(exc)
                        return ticker, code if code in {
                            'bad_price', 'wrong_identity', 'bad_shares', 'bad_branch',
                            'branch_conflict', 'duplicate_level','no_published_rows'} else 'invalid_row'
            except (requests.RequestException, ValueError, KeyError, TypeError):
                if attempt:
                    return ticker, 'network_or_response'
            self.stop.wait(1.5)
        return ticker, 'deferred'


def save_hhi(d, hh, rec):
    directory = Path('eod')/d.replace('-', '')
    if not (directory/'status.json').is_file() or now().date().isoformat() != d:
        return
    if old.existing_complete(directory,d):
        return
    status = old.load_status(directory,d)
    if not rec['complete'] or len(hh) != rec['traded']:
        return
    same_path = old.same_vessel_path(directory, date.fromisoformat(d))
    rows = [{'Date':d, 'Ticker':t, 'BROKER_GROSS_HHI_1D':format(hh[t],'.17g')} for t in sorted(hh)]
    sha = old.write_derived(directory/old.DERIVED_FILE, rows)
    receipt = dict(schema_version=2, artifact='EOD_ORIGINAL_VESSEL_BROKER_HHI_AUXILIARY_RECEIPT',
                   status='COMPLETE', dataset=DATASET, event_date=d, target_date=d,
                   retrieval_timestamp_taipei=rec['observed_at'], source_plan='Sponsor',
                   source_revision_class='FORWARD_COLLECTED_VENDOR_SNAPSHOT',
                   source_manifest_sha256=digest(encode(rec)), feature_id='BROKER_GROSS_HHI_1D',
                   feature_formula='sum_b ((buy_volume_b+sell_volume_b)/sum_b(buy_volume_b+sell_volume_b))^2',
                   row_count=rec['rows'], derived_hhi_file=old.DERIVED_FILE,
                   derived_hhi_sha256=sha, derived_hhi_row_count=len(rows),
                   same_vessel_path=same_path, data_vessel_governance=old.VESSEL_GOVERNANCE,
                   parallel_eod_tree=False, second_mother=False, parallel_universe=False,
                   immutable_first_observed=True, capital_authority_created=False,
                   model_authority_created=False, trading_authority_created=False,
                   raw_broker_rows_persisted=False, blocks_core_three_leg_or_mother=False,
                   authority='RESEARCH_ONLY', earliest_feature_use='after actual publication')
    write(directory/old.RECEIPT_FILE, encode(receipt))
    status.update(broker_hhi_status='COMPLETE',broker_hhi_rows=len(rows),
                  broker_hhi_receipt=str(old.RECEIPT_FILE),broker_hhi_sha256=sha,
                  broker_hhi_date=d,broker_hhi_source_revision_class=receipt['source_revision_class'],
                  broker_hhi_last_result='SPONSOR_TWSE_RESEARCH_ONLY')
    for name in ['broker_hhi_pending_reason','broker_hhi_error']:
        status.pop(name, None)
    old.save_status(directory,status)


LEVEL_SCHEMA = 'HENGCE_TWSE_PRICE_LEVELS_V1'
# Frozen pilot. No rolling expansion or second pass over earlier history.
PILOT_FIRST, PILOT_LAST = '2026-10-27', '2026-12-18'


def pilot_dates(days):
    return sorted(d for d in days if PILOT_FIRST <= d <= PILOT_LAST)


def pilot_queue(days, state, levels):
    if not PRICE_LEVELS_ENABLED:
        return []
    today = now().date().isoformat()
    todo = []
    for d in reversed(pilot_dates(days)):
        if BROKER_ONLY_YEAR and d[:4] != BROKER_ONLY_YEAR:
            continue
        # An unfinished aggregate remains owned exclusively by the ordinary queue.
        rec = levels.get(d, {})
        if not state.get(d, {}).get('complete') or rec.get('complete'):
            continue
        if rec.get('consecutive_no_progress', 0) >= 3 and rec['observed_at'][:10] >= today:
            continue
        todo.append(d)
    return todo


def level_status(days, levels):
    pilot = pilot_dates(days)
    expected = sum(len(days[d][0] - days[d][1]) for d in pilot)
    def captured(d):
        r = levels.get(d)
        return r['traded'] - len(r['missing']) if r else 0
    return dict(schema=LEVEL_SCHEMA, pilot_days=pilot,
                pilot_expected_stock_days=expected,
                pilot_stock_days=sum(captured(d) for d in pilot),
                pilot_sessions=sum(bool(levels.get(d, {}).get('complete')) for d in pilot),
                stock_days=sum(captured(d) for d in levels),
                rows=sum(r['rows'] for r in levels.values()),
                last_data_added_at=last_data_added_at(levels))


def store_levels(day, batch):
    # One bounded batch, same recipient and transport as the original totals.
    # Never write supplier responses or unsealed prices to the checkout/log.
    packed = seal(day, batch)
    tag = digest(packed)
    write(ROOT / day / 'levels' / (tag+'.bin'), packed)
    return dict(sha256=tag, stocks=len(batch), rows=sum(map(len, batch.values())),
                asof=now().isoformat())


def process(day, scope, state, client, *, levels=None, levels_only=False):
    if not PRICE_LEVELS_ENABLED:
        check(not levels_only, 'price levels paused')
        # Keep client.level_days for publish(), but do not append to it.
        levels = None
    syms, zero = scope
    path = ROOT / day
    eligible = sorted(syms-zero)
    fingerprint = digest(encode([sorted(syms), sorted(zero)]))
    rec = state.get(day) or dict(scope_sha256=fingerprint, missing=eligible, packets=[],
                                 traded=len(eligible), zero=sorted(zero), rows=0, attempts=0)
    check(rec['scope_sha256']==fingerprint and set(rec['missing'])<=set(eligible),
          'immutable price scope mismatch')
    if levels_only:
        check(levels is not None and PILOT_FIRST <= day <= PILOT_LAST
              and rec.get('complete') and not rec['missing'], 'unexpected level replay')
    if levels is not None:
        level = levels.get(day) or dict(scope_sha256=fingerprint, traded=len(eligible),
                                        missing=eligible, rows=0, packets=[])
        remaining = set(level['missing'])
        check(level['scope_sha256']==fingerprint and level['traded']==len(eligible)
              and remaining <= set(eligible) and len(remaining)==len(level['missing'])
              and sum(p['stocks'] for p in level['packets'])+len(remaining)==len(eligible)
              and sum(p['rows'] for p in level['packets'])==level['rows'],
              'level coverage mismatch')
        # Also required for mixed days already partly loaded before this change.
        check(set(rec['missing']) <= remaining, 'levels ahead of original totals')
    todo = level['missing'] if levels_only else retryable(day, rec['missing'])
    if not todo and not levels_only and rec['missing']:
        return False
    captured = 0
    packets = []
    if not levels_only:
        rec['attempts'] += 1
    errors = Counter()
    batch = {}
    hh = {}
    outstanding = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        for offset in range(0,len(todo),100):
            if client.stop.is_set() or client.calls >= client.cap or time.monotonic() >= client.end:
                outstanding.extend(todo[offset:])
                break
            price_batch = {}
            for t,v in pool.map(client.fetch, [(day,t) for t in todo[offset:offset+100]]):
                if isinstance(v,str):
                    errors[v] += 1
                    outstanding.append(t)
                else:
                    if levels is not None:
                        check(len(v)==3 and v[2] and t in remaining, 'invalid level batch')
                        price_batch[t] = v[2]
                        remaining.remove(t)
                    if not levels_only:
                        batch[t], hh[t] = v[:2]
            if price_batch:
                packets.append(store_levels(day, price_batch))
                captured += len(price_batch)
            if offset == 0 or offset % 400 == 0:
                print(day,'level replay' if levels_only else 'validated',captured if levels_only else len(batch),'missing so far',dict(errors),flush=True)
            if offset == 0 and not (batch or captured) and len(todo)>=100:
                # Account for every unrequested ticker, including on a quota stop.
                outstanding.extend(todo[offset+100:])
                if errors.get('no_published_rows',0) < 100:
                    client.stop.set()
                    client.reason = client.reason or 'no_valid_responses'
                break
    if levels is not None and (captured or errors.keys()-{'deferred','api_401','api_402','api_403','api_429'}):
        check(captured + len(outstanding)==len(todo), 'incomplete level accounting')
        level['packets'].extend(packets)
        level.update(complete=not remaining, missing=sorted(remaining),
                     rows=sum(p['rows'] for p in level['packets']),
                     errors=dict(errors), observed_at=now().isoformat(),
                     consecutive_no_progress=0 if captured else level.get('consecutive_no_progress',0)+1)
        levels[day] = level
    if levels_only:
        return bool(captured)
    # Skipped tickers remain missing, even after all eligible requests succeed.
    outstanding.extend(SKIP_RETRY.get(day, frozenset()).intersection(rec['missing']))
    if batch:
        data = seal(day, batch)
        h = digest(data)
        write(path / (h+'.bin'),data)
        n = sum(map(len,batch.values()))
        rec['packets'].append(dict(sha256=h,stocks=len(batch),rows=n,asof=now().isoformat()))
        rec['rows'] += n
    if not batch and not errors.keys()-{'deferred','api_401','api_402','api_403','api_429'}:
        return False
    rec['consecutive_no_progress']=0 if batch else rec.get('consecutive_no_progress',0)+1
    rec.update(missing=sorted(outstanding), errors=dict(errors),
               complete=not outstanding, observed_at=now().isoformat(),
               vintage='DAILY' if now().date().isoformat()==day else 'HISTORICAL_BACKFILL')
    check(sum(p['stocks'] for p in rec['packets'])+len(outstanding)==len(eligible),
          'coverage accounting')
    state[day] = rec
    print(day,'rows',rec['rows'],'missing',len(outstanding),dict(errors),flush=True)
    # Only derived same-day HHI is staged across batches. Never reconstruct
    # a historical partition as a forward-collected feature.
    prior = rec.pop('pending_same_day_hhi', {})
    if rec['vintage']=='DAILY':
        check(not (prior.keys() & hh.keys()), 'duplicate pending HHI')
        hh.update(prior)
        check(hh.keys() <= set(eligible)-set(outstanding), 'invalid HHI range')
        if outstanding and hh:
            rec['pending_same_day_hhi'] = hh
        elif not outstanding and hh.keys()==set(eligible):
            save_hhi(day, hh, rec)
    return bool(batch)


def yearly(days,state):
    out={}
    for y in sorted({d[:4] for d in days},reverse=True):
        group=[d for d in days if d.startswith(y)]
        left=[d for d in group if not state.get(d,{}).get('complete')]
        out[y]=dict(expected=len(group),complete=len(group)-len(left),
                    unstarted=sum(d not in state for d in left),
                    stock_days=sum(len(days[d][0]) for d in group),
                    branch_rows=sum(state.get(d,{}).get('rows',0) for d in group),
                    remaining_traded_stock_days=sum(len(state[d]['missing']) if d in state
                       else len(days[d][0]-days[d][1]) for d in left))
    return out


def pending(days,state,mode):
    # A new EOD always wins. Descend from 2026 before all earlier vintages.
    # Give residual gaps a nightly retry after three consecutive misses.
    queue=[]
    deferred=[]
    for d in sorted(days,reverse=True):
        r=state.get(d)
        if r and r['complete']:
            continue
        if d in SKIP_RETRY and r and r.get('missing') and not retryable(d, r['missing']):
            continue
        if r and r.get('consecutive_no_progress',0)>=3:
            if mode=='daily':
                deferred.append(d)
            continue
        queue.append(d)
    if mode=='daily' and deferred:
        # A previously absent symbol must not wait until all 1,331 days finish.
        # Preserve the current market day and rotate old failures within each year.
        latest=max(days)
        due=sorted(deferred,key=lambda d:state[d].get('observed_at',''))
        return sorted(due+queue,key=lambda d:(d!=latest,-int(d[:4])))
    return queue


def work_queue(days, state, mode):
    # Only restrict selection. The shared catalog and its historical
    # accounting must continue to cover the whole original roster.
    if DAILY_ONLY_AFTER is not None:
        latest = max(days, default='')
        if not DAILY_ONLY_AFTER < latest <= now().date().isoformat():
            return []
        # Both the nightly job and the frequent ticks can finish the latest
        # session. Never fall through to a previous session or a yearly retry.
        return pending([latest], state, mode)
    queue = pending(days, state, mode)
    if not BROKER_ONLY_YEAR:
        return queue
    prefix = BROKER_ONLY_YEAR + '-'
    queue = [d for d in queue if d.startswith(prefix)]
    if queue or mode != 'resume':
        return queue
    # Once only deferred gaps remain, allow one retry per Taipei date,
    # including weekends. Do not request a missing ticker on every tick.
    today = now().date().isoformat()
    return [d for d in pending(days, state, 'daily') if d.startswith(prefix)
            and state[d].get('observed_at', today)[:10] < today]


def last_data_added_at(state):
    # Only a nonempty sealed packet counts. Attempts, including failed
    # retries on an unpublished symbol, can change a day's observed_at.
    return max((p['asof'] for day in state.values() for p in day['packets']
                if p['rows'] > 0 and p['stocks'] > 0), default=None)


def publish(days, state, client):
    check(set(state)<=set(days), 'unexpected day outside scope')
    good = [d for d,v in state.items() if v['complete']]
    totals = dict(expected_sessions=len(days), downloaded_sessions=len(good),
                  expected_stock_days=sum(len(ids) for ids,z in days.values()),
                  expected_traded_stock_days=sum(len(ids-z) for ids,z in days.values()),
                  validated_traded_stock_days=sum(v['traded']-len(v['missing']) for v in state.values()),
                  verified_no_trade_stock_days=sum(len(v['zero']) for v in state.values()),
                  stock_branch_rows=sum(v['rows'] for v in state.values()),
                  first=min(days),through=max(days),complete=len(good)==len(days))
    body = dict(schema='HENGCE_TWSE_BROKER_SEALED_V1',dataset=DATASET,
                price_seed_sha256=digest(PLAN.read_bytes()),scope='TWSE price leg, four digit nonzero leading',
                key=['Date','Ticker','BrokerID'], model_authority=False, second_mother=False,
                observed_at=now().isoformat(), requests_this_run=client.calls,
                priority='current EOD, then 2026 descending, then prior years descending',
                by_year=yearly(days,state), stop_reason=client.reason, totals=totals, days=state)
    if DAILY_ONLY_AFTER is not None:
        body['priority'] = 'Latest TWSE EOD only after ' + DAILY_ONLY_AFTER
    elif BROKER_ONLY_YEAR:
        body['priority'] = 'TWSE branch backfill only: ' + BROKER_ONLY_YEAR
    if getattr(client, 'level_days', None):
        body['price_levels'] = dict(level_status(days, client.level_days), days=client.level_days)
    write(INDEX,encode(body)+b'\n')
    progress={k:v for k,v in body.items() if k!='days'}
    if 'price_levels' in body:
        progress['price_levels'] = {k:v for k,v in body['price_levels'].items() if k!='days'}
    progress['last_data_added_at']=last_data_added_at(state)
    write(ROOT/'progress.json',json.dumps(progress,indent=2,sort_keys=True).encode()+b'\n')
    print('SEALED',json.dumps(totals),flush=True)


def report_attempt(mode, days, state, client, first, first_rows=0):
    # A zero-budget run is a real scheduling observation, not a data refresh.
    # Do not change the signed-off partition dates or the original EOD status.
    path=ROOT/'progress.json'
    if not path.is_file():
        return
    progress=read(path)
    progress['last_data_added_at']=last_data_added_at(state)
    totals=progress.get('totals',{})
    added_days=totals.get('validated_traded_stock_days',0)-first
    added_rows=totals.get('stock_branch_rows',0)-first_rows
    attempt=os.environ.get('GITHUB_RUN_ATTEMPT')
    origin=('rerun' if attempt and attempt!='1' else
            'external' if os.environ.get('HENGCE_WATCHDOG')=='1' else
            os.environ.get('GITHUB_EVENT_NAME','manual'))
    queue=work_queue(days,state,'resume')
    focus_year = max(days)[:4] if DAILY_ONLY_AFTER is not None else BROKER_ONLY_YEAR
    if focus_year:
        year = progress.get('by_year', {}).get(focus_year, {})
        skipped = sum(len(ids.intersection(state.get(day, {}).get('missing', [])))
                      for day, ids in SKIP_RETRY.items() if day.startswith(focus_year+'-'))
        remaining = year.get('remaining_traded_stock_days')
        progress['focus'] = dict(year=focus_year, queued_days=len(queue),
                                 remaining_traded_stock_days=remaining,
                                 excluded_retry_stock_days=skipped,
                                 actionable_stock_days=remaining-skipped if remaining is not None else None)
    else:
        progress.pop('focus', None)
    levels = getattr(client, 'level_days', {})
    replay = pilot_queue(days, state, levels)
    extra = progress.get('price_levels', {}).get('stock_days',0) - getattr(client,'initial_levels',0)
    result=(client.reason or ('WAIT_QUOTA' if client.cap==0 else
            'NO_ELIGIBLE_DATE' if not client.calls else
            'DOWNLOADED' if (added_days>0 and added_rows>0) or extra>0
            else 'NO_NEW_ROWS'))
    d=queue[0] if queue else None
    missing=len(retryable(d,state[d]['missing'])) if d in state else (len(retryable(d,days[d][0]-days[d][1])) if d else 0)
    if DAILY_ONLY_AFTER is not None:
        progress['focus'].update(latest_trade_date=max(days), actionable_stock_days=missing)
    if not queue and replay:
        d=replay[0]
        missing=len(levels[d]['missing']) if d in levels else len(days[d][0]-days[d][1])
    progress['last_attempt']=dict(added_level_stock_days=extra,
                                  history_paused=DAILY_ONLY_AFTER is not None,
                                  price_levels_paused=not PRICE_LEVELS_ENABLED,
                                  next_pilot_date=replay[0] if replay else None,
                                  checked_at=now().isoformat(),mode=mode,result=result,
                                  origin=origin,added_traded_stock_days=added_days,
                                  added_branch_rows=added_rows,
                                  requests=client.calls,next_trade_date=d,
                                  next_pending_stocks=missing,
                                  event=os.environ.get('GITHUB_EVENT_NAME','manual'),
                                  cron=os.environ.get('HENGCE_CRON',''),
                                  watchdog=os.environ.get('HENGCE_WATCHDOG')=='1',
                                  run_id=os.environ.get('GITHUB_RUN_ID'),
                                  attempt=attempt)
    write(path,json.dumps(progress,indent=2,sort_keys=True).encode()+b'\n')
    print('ATTEMPT',result,client.calls,'requests, next',d,'pending',missing,flush=True)


def run(mode):
    days=roster()
    state={}
    levels={}
    if INDEX.exists():
        saved=read(INDEX)
        check(saved['schema']=='HENGCE_TWSE_BROKER_SEALED_V1' and
              saved['price_seed_sha256']==digest(PLAN.read_bytes()),'scope version changed')
        state=saved['days']
        if 'price_levels' in saved:
            side = saved['price_levels']
            levels = side['days']
            check(levels.keys() <= state.keys() and
                  dict(level_status(days, levels),days=levels)==side, 'level catalog mismatch')
    order=work_queue(days,state,mode)
    replay=pilot_queue(days,state,levels)
    if not order and not replay:
        print('No outstanding eligible work for this tick')
        return
    first=sum(r['traded']-len(r['missing']) for r in state.values())
    first_rows=sum(r['rows'] for r in state.values())
    latest=max(days)
    urgent=bool(order and order[0]==latest)
    path=ROOT/'progress.json'
    previous=read(path).get('last_attempt',{}) if path.exists() else {}
    cron=os.environ.get('HENGCE_CRON','')
    watchdog=os.environ.get('HENGCE_WATCHDOG')=='1'
    # A historical-only daily tick uses the normal resume guard. A fresh
    # market date still takes priority over a recent background attempt.
    guard_mode = 'resume' if mode == 'daily' and not urgent else mode
    if skip_recent(guard_mode,urgent,now(),previous,watchdog,cron):
        print('SKIP recent broker attempt already recorded on main')
        return
    print('NEXT',(order or replay)[0],'mode',mode,'pending dates',len(order),'pilot',len(replay),flush=True)
    client=Client(urgent, DAILY_LIMIT if mode=='daily' else resume_limit(), 890 if mode=='daily' else 1740,
                  settled_day=settled_price_day(days,state))
    client.level_days = levels
    client.initial_levels = level_status(days, levels)['stock_days']
    if order and not BROKER_ONLY_YEAR and client.cap==0 and client.free is not None:
        remaining=len(retryable(order[0],state.get(order[0],{}).get('missing',[])))
        tail=finish_tail_budget(now(),mode,urgent,remaining,client.free)
        if tail:
            print('TICK finishing a single partial date, capped requests',tail,flush=True)
            client.cap=tail
            order=order[:1]
            replay=[]
    backfill_started = False
    # Always settle fresh EOD first. Interleave at most one pilot date ahead
    # of ordinary history, then spend only the same client's remaining budget.
    jobs = [(d, False) for d in order]
    insert_at = 1 if urgent else 0
    jobs[insert_at:insert_at] = [(d, True) for d in replay[:1]]
    jobs.extend((d,True) for d in replay[1:])
    for d, levels_only in jobs:
        if not levels_only and state.get(d,{}).get('complete'):
            continue
        if levels_only and (client.reason or client.free is None
                            or settled_price_day(days,state) != latest):
            continue
        if client.stop.is_set() or time.monotonic() >= client.end:
            break
        if mode == 'daily' and (d != latest or levels_only) and not backfill_started:
            # Preserve the daily queue (including retries of old gaps).
            # Both a pre-existing and a freshly sealed day must match the
            # price roster. An incomplete latest day always ends this tick.
            settled = settled_price_day(days, state)
            if settled != latest or client.reason:
                break
            client.begin_daily_backfill(settled)
            backfill_started = True
        if client.calls>=client.cap:
            break
        if d==now().date().isoformat() and (now().hour,now().minute)<(18,30):
            continue
        if not BROKER_ONLY_YEAR and client.calls and client.cap-client.calls<100:
            break
        if client.calls:
            client.refresh()
            if client.calls>=client.cap:
                break
        print('START',d,'available budget',client.cap-client.calls,flush=True)
        if levels_only and (client.reason or client.free is None):
            break
        process(d,days[d],state,client,levels=levels,levels_only=levels_only)
        publish(days,state,client)
    report_attempt(mode,days,state,client,first,first_rows)
    if not client.calls:
        print('No available quota or eligible date, retry on next tick')
    if client.reason in {'api_401','api_402','api_403','no_valid_responses'}:
        raise RuntimeError('Broker download blocked: '+client.reason)
    if client.reason:
        print('::warning::Deferred by provider or validation, cursor saved:',client.reason)


def check_source(day, block):
    """Re-read a bounded 16-stock block with a separate computation; no write."""
    if BROKER_ONLY_YEAR and not day.startswith(BROKER_ONLY_YEAR+'-'):
        raise ValueError('Audit date outside the active branch year')
    check(PRICE_LEVELS_ENABLED, 'price levels paused')
    from collections import defaultdict
    stocks, zero = roster()[day]
    names = sorted(stocks-zero)[block*16:(block+1)*16]
    check(block>=0 and len(names)==16,'invalid check block')
    client = Client(day==now().date().isoformat(),len(names),180)
    check(client.cap>=len(names),'not enough quota for check')
    amounts = defaultdict(lambda:[0,0,Decimal(0),Decimal(0)])
    levels = 0
    with requests.Session() as http:
        for t in names:
            r = http.get(ENDPOINT,params={'data_id':t,'date':day},headers=client.auth,
                         allow_redirects=False,timeout=(7,35))
            check(r.status_code==200,'audit HTTP error')
            body = r.json(parse_float=Decimal)
            check(int(body['status'])==200 and body['data'],'audit unavailable')
            for row in body['data']:
                check(str(row['date'])[:10]==day and str(row['stock_id'])==t,'audit identity')
                buy,sell = int(row['buy']),int(row['sell'])
                if not (buy or sell):
                    continue
                levels += 1
                rate = Decimal(str(row['price']))
                a = amounts[t,str(row['securities_trader_id']).strip()]
                a[0] += buy
                a[1] += sell
                a[2] += rate*buy
                a[3] += rate*sell
            time.sleep(.15)
    rows = []
    sides = defaultdict(lambda:[0,0])
    for (t,b),(buy,sell,ba,sa) in sorted(amounts.items()):
        check(ba*100==int(ba*100) and sa*100==int(sa*100),'sub-cent amount')
        rows.append([t,b,buy,sell,int(ba*100),int(sa*100)])
        sides[t][0] += buy
        sides[t][1] += sell
    check(len(sides)==16,'missing audit stock')
    print('RAW_CHECK',day,'block',block,'price_rows',levels,'stocks',len(sides),
          'unequal',sum(b!=s for b,s in sides.values()),'rows',len(rows),'sha256',digest(encode(rows)))


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--mode',choices=['daily','resume'],required=True)
    parser.add_argument('--check-block',type=int)
    parser.add_argument('--check-day')
    opt=parser.parse_args()
    if opt.check_block is not None:
        check_source(opt.check_day,opt.check_block)
    else:
        run(opt.mode)
