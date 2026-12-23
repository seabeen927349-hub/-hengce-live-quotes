"""Audit the two frozen raw inputs. This does not issue a canonical release."""
import csv
from decimal import Decimal
import hashlib
import io
import json
import re

# Approved on 2026-12-23 for HBA historical gross totals only. The original
# status, four receipts and 27 CSVs must match the audited publication.
RECEIPT_PINS = {
    '2026-12-07': 'daae15e7648b3bf7e65da5116afb269be31c5e4fd4bc04c0f9e17875d3862147',
    '2026-12-08': '39c31da7a71354337fbde630e8e46ecf86c5821f687eec6492ad6a9bf44d1581',
}
PINS = {
    '2026-12-07': 'a0e8422038169a61737f1f61be8f0d9f87ef4bed8282238dba1b8f12a750e50c',
    '2026-12-08': '25cdf71e290628e1cc6fa3a1aff3491c7b8ead40c3fdf56313b08a5ce84a102c',
}
LEGS = ('price', 'institutional', 'margin')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def fingerprint(files):
    digest = hashlib.sha256()
    for name, raw in sorted(files.items()):
        digest.update(name.encode() + b'\0' + hashlib.sha256(raw).digest())
    return digest.hexdigest()


def precheck(folder, day):
    """Read metadata only. Reject any unreviewed status or receipt before parsing CSVs."""
    names = ['status.json', 'receipts/mother.json'] + [f'receipts/{leg}.json' for leg in LEGS]
    files = {name: (folder / name).read_bytes() for name in names}
    require(fingerprint(files) == RECEIPT_PINS[day], 'receipt version')
    return files


def audit(folder, day, metadata):
    """Consume only the bytes that passed verification, including the prechecked metadata."""
    files = metadata.copy()
    for leg in LEGS:
        shards = [f'{leg}_{i}.csv' for i in range(1, 10)]
        require(sorted(p.name for p in folder.glob(leg + '_*.csv')) == shards, 'shards')
        files.update({name: (folder / name).read_bytes() for name in shards})
    digest = fingerprint(files)
    require(digest == PINS[day], 'source version')
    status = json.loads(files['status.json'])
    mother = json.loads(files['receipts/mother.json'])
    require(status['target_date'] == day == mother['target_date'] == mother['mother_latest_date']
            and status['formal_complete_day'] is True and status['three_leg_complete'] is True
            and status['mother_status'] == status['status'] == 'COMPLETE'
            and mother['status'] == mother['independent_recheck_status'] == 'PASS'
            and mother['original_gate_status'] == 'NOT_RUN'
            and mother['formal_release_pending_reason'] == 'ORIGINAL_GATE_EXECUTABLE_NOT_LOCATED'
            and mother.get('full_gate_errors', []) == [] and mother['three_leg_complete'] is True
            and mother['full_gate_status'] == 'PENDING_ORIGINAL_EXECUTABLE'
            and mother['formal_daily_close_ready'] is False
            and mother['verified_library_readback'] is True and mother['second_mother'] is False
            and mother['missing_evidence_is_null'] is True
            and mother['trade_authority_created'] is False and mother['model_authority_created'] is False
            and mother['prior_rows_preserved_byte_for_byte'] is True
            and mother['mother_sha256'] == status['mother_sha256']
            and mother['pending_legs'] == [] and set(mother['promoted_legs']) == set(LEGS),
            'receipt')
    records = {}
    for leg in LEGS:
        receipt = json.loads(files['receipts/' + leg + '.json'])
        require(receipt['leg'] == leg and receipt['target_date'] == status[leg+'_date'] == day
                and receipt['status'] == status[leg+'_status'] == 'COMPLETE'
                and receipt['files'] == [f'{leg}_{i}.csv' for i in range(1, 10)], 'leg')
        h = hashlib.sha256()
        data = records[leg] = {}
        for name in receipt['files']:
            raw = files[name]
            h.update(name.encode() + b'\0' + raw + b'\0')
            reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
            require(reader.fieldnames and len(reader.fieldnames) == len(set(reader.fieldnames)), 'header')
            for row in reader:
                key = row['Ticker']
                require(None not in row and None not in row.values() and row['Date'] == day
                        and re.fullmatch('[1-9][0-9]{3}', key) and key not in data
                        and row['Source'] == receipt['source'], 'row')
                data[key] = row
        require(h.hexdigest() == receipt['sha256'] == status[leg+'_sha256']
                == mother['promoted_leg_sha256'][leg]
                and len(data) == receipt['rows'] == status[leg+'_rows'] > 0, 'digest/count')
    price, inst, margin = (records[k] for k in LEGS)
    require(len(price) == mother['target_mother_rows'] and not inst.keys()-price.keys()
            and len(price.keys()-inst.keys()) == mother['missing_institutional_rows']
            and len(price.keys()-margin.keys()) == mother['missing_margin_rows']
            and len(price.keys() & margin.keys()) == mother['target_margin_matched_rows']
            and sorted(margin.keys()-price.keys()) == mother['unmatched_margin_tickers'], 'universe')
    missing = []
    for ticker, row in price.items():
        vals = [row[k] for k in ('Open', 'High', 'Low', 'Close')]
        require(int(row['VolumeShares']) >= 0 and int(row['TurnoverTWD']) >= 0, 'volume')
        if vals == ['--'] * 4:
            missing.append(ticker)
        else:
            op, hi, lo, close = map(Decimal, vals)
            require(0 < lo <= op <= hi and lo <= close <= hi, 'OHLC')
    require(len(missing) == mother.get('missing_price_ohlc_rows', len(missing))
            and missing == mother.get('missing_price_ohlc_tickers', missing), 'missing OHLC')
    for row in inst.values():
        total = 0
        for k in ('Foreign', 'ForeignDealer', 'Trust', 'DealerProprietary', 'DealerHedge'):
            buy, sell = int(row[k+'Buy']), int(row[k+'Sell'])
            require(min(buy, sell) >= 0 and buy-sell == int(row[k+'Net']), 'buy/sell')
            total += buy-sell
        require(total == int(row['TotalNet']) and int(row['DealerNet']) ==
                int(row['DealerProprietaryNet']) + int(row['DealerHedgeNet']), 'net')
    balances = [('Margin', 'Buy', 'Sell', 'Cash'), ('Short', 'Sell', 'Buy', 'Stock')]
    for row in margin.values():
        for kind, inc, dec, repay in balances:
            require(int(row[kind+'PreviousBalance']) + int(row[kind+inc]) - int(row[kind+dec])
                    - int(row[kind+repay+'Repayment']) == int(row[kind+'Balance']), 'balance')
    evidence = dict(day=day, input_sha256=digest, shards=27,
                    price_rows=len(price), institutional_rows=len(inst), margin_rows=len(margin),
                    missing_ohlc=len(missing), unmatched_margin=len(margin.keys()-price.keys()),
                    missing_institutional=len(price.keys()-inst.keys()), missing_margin=len(price.keys()-margin.keys()),
                    canonical_gate=mother['full_gate_status'], canonical_release=False,
                    original_library_readback_performed=False)
    return price, inst, evidence
