"""The December review applies to historical gross totals only."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
import hengce_hba_context_bridge_v1 as bridge
import hengce_hba_december_inputs as december
import hengce_hba_decision_report as decision

TARGET = '2026-12-23'
EOD = '2026-12-22'
DAYS = ('2026-12-07', '2026-12-08')


class DecemberEvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in sorted((ROOT / 'eod').glob('202612??')):
            if '20261207' <= folder.name <= '20261222':
                shutil.copytree(folder, self.root / 'eod' / folder.name)
        self.base = {'asof': '2026-12-04', 'status': 'STALE_RESEARCH_SUMMARY'}
        self.stocks = {}

    def fold(self, target=TARGET, day=EOD):
        return bridge.fold_verified_original_eod(
            self.root, day, self.base, self.stocks, research_target=target)

    def blocked(self, date, **kwargs):
        result, stocks = self.fold(**kwargs)
        self.assertIs(stocks, self.stocks)
        self.assertEqual(stocks, {})
        self.assertEqual(result['asof'], self.base['asof'])
        self.assertEqual(result['status'], 'STALE_RESEARCH_SUMMARY')
        self.assertNotIn('research_only_inputs', result)
        self.assertEqual(bridge.receipt_block(result)['day'], date)
        return result['reason'].split(':')[0]

    def test_only_audited_rows_and_only_once(self):
        result, stocks = self.fold()
        self.assertEqual(result['status'], 'AVAILABLE_RESEARCH_PROXY')
        self.assertEqual(result['asof'], EOD)
        self.assertEqual(tuple(result['research_only_inputs']), DAYS)
        self.assertEqual(len(result['incremental_eod_dates']), 12)
        self.assertEqual(result['incremental_valid_stock_days'], 12828)
        for day, count, missing in zip(DAYS, (1067, 1068), (24, 23)):
            evidence = result['research_only_inputs'][day]
            self.assertEqual(evidence['input_sha256'], december.PINS[day])
            self.assertEqual(evidence['institutional_rows'], count)
            self.assertEqual(evidence['missing_institutional'], missing)
            self.assertEqual(evidence['missing_margin'], 28)
            self.assertFalse(evidence['canonical_release'])
            self.assertFalse(evidence['original_library_readback_performed'])
        self.assertEqual(result['incremental_valid_stock_days'],
                         sum(s['observed_stock_days'] for s in stocks.values()))
        self.assertEqual(self.stocks, {})
        self.assertEqual(self.fold(), (result, stocks))

    def test_default_historical_current_and_invalid_targets_remain_strict(self):
        for options in ({'target': None}, {'target': EOD}, {'day': DAYS[0]},
                        {'day': DAYS[1]}, {'target': 'invalid'}):
            with self.subTest(options=options):
                self.blocked(DAYS[0], **options)

    def test_later_pending_day_blocks_before_any_shard(self):
        p = self.root / 'eod/20261222/receipts/mother.json'
        obj = bridge.load(p)
        obj['formal_daily_close_ready'] = False
        p.write_text(json.dumps(obj))
        with patch.object(Path, 'glob', side_effect=AssertionError('early CSV access')):
            self.assertEqual(self.blocked(EOD), 'FORMAL_RELEASE_NOT_CONFIRMED')

    def test_pending_receipt_cannot_be_reused_on_a_third_day(self):
        p = self.root / 'eod/20261209/receipts/mother.json'
        obj = bridge.load(p)
        obj.update(formal_daily_close_ready=False, full_gate_status='PENDING_ORIGINAL_EXECUTABLE')
        p.write_text(json.dumps(obj))
        self.blocked('2026-12-09')

    def test_changed_close_flag_does_not_turn_a_pending_receipt_into_a_release(self):
        p = self.root / 'eod/20261208/receipts/mother.json'
        obj = bridge.load(p)
        obj['formal_daily_close_ready'] = True
        p.write_text(json.dumps(obj))
        self.blocked(DAYS[1])

    def test_regular_release_still_requires_normal_checks(self):
        p = self.root / 'eod/20261208/receipts/mother.json'
        obj = bridge.load(p)
        obj.update(formal_daily_close_ready=True, original_gate_status='PASS', full_gate_status='PASS')
        obj['promoted_leg_sha256']['price'] = 'wrong'
        p.write_text(json.dumps(obj))
        self.assertEqual(self.blocked(DAYS[1]), 'ORIGINAL_EOD_LEG_HASH_MISMATCH')

    def test_research_cards_never_use_the_gross_only_approval(self):
        cutoff = bridge.card_time('2026-12-23T21:00:00+08:00')
        for day in DAYS:
            for leg in december.LEGS:
                rows, proof = bridge.card_eod_leg(self.root, day, leg, cutoff)
                self.assertEqual(rows, {})
                self.assertEqual(proof['reason'], 'FORMAL_RELEASE_NOT_CONFIRMED')

    def test_formal_v2_card_uses_the_later_timestamp(self):
        folder = self.root / 'eod/20261222'
        updated = bridge.card_time(bridge.load(folder/'status.json')['updated_at_taipei'])
        checked = bridge.card_time(bridge.load(folder/'receipts/mother.json')['checked_at_taipei'])
        for leg in december.LEGS:
            rows, proof = bridge.card_eod_leg(self.root, EOD, leg, min(updated, checked))
            self.assertFalse(rows)
            self.assertEqual(proof['reason'], 'EOD_NOT_AVAILABLE_AT_CUTOFF')
            rows, proof = bridge.card_eod_leg(self.root, EOD, leg, max(updated, checked))
            self.assertTrue(rows)
            self.assertEqual(proof['mother_available_at'], max(updated, checked).isoformat())

    def test_a_check_timestamp_alone_cannot_authorize_cards(self):
        path = self.root / 'eod/20261222/receipts/mother.json'
        valid = bridge.load(path)
        cutoff = bridge.card_time('2026-12-23T21:00:00+08:00')
        for key in ('formal_daily_close_ready', 'gate', 'replacement_gate_status',
                    'verified_library_readback', 'checked_at_taipei'):
            with self.subTest(key=key):
                path.write_text(json.dumps({k: v for k, v in valid.items() if k != key}))
                rows, proof = bridge.card_eod_leg(self.root, EOD, 'price', cutoff)
                self.assertFalse(rows)
                self.assertEqual(proof['status'], 'UNVERIFIED')

    def test_metadata_is_pinned_even_if_downstream_ready(self):
        for name in ('status.json', 'receipts/mother.json', 'receipts/institutional.json'):
            p = self.root / 'eod/20261208' / name
            original = p.read_bytes()
            p.write_bytes(original + b' ')
            with self.subTest(name=name), patch.object(december, 'audit') as audit:
                self.assertEqual(self.blocked(DAYS[1]), 'HBA_RESEARCH_RECEIPT_MISMATCH')
                audit.assert_not_called()
            p.write_bytes(original)

    def test_no_partial_fold_if_any_shard_changes(self):
        for leg in december.LEGS:
            p = self.root / 'eod/20261208' / (leg + '_3.csv')
            original = p.read_bytes()
            p.write_bytes(original.replace('上緯投控'.encode(), '上緯控股'.encode()))
            with self.subTest(leg=leg):
                self.assertEqual(self.blocked(DAYS[1]), 'HBA_RESEARCH_INPUT_INVALID')
            p.write_bytes(original)

    def test_missing_or_extra_margin_shard(self):
        p = self.root / 'eod/20261207/margin_2.csv'
        extra = p.with_name('margin_10.csv')
        extra.write_bytes(p.read_bytes())
        self.blocked(DAYS[0])
        extra.rename(p.parent / 'extra.txt')
        p.rename(p.parent / 'missing.txt')
        self.blocked(DAYS[0])

    def test_report_notice_and_no_change_of_authority(self):
        original = dict(target_tw_date=TARGET, latest_verified_eod=EOD,
                        data_gate='EOD_VALID_MACRO_UNKNOWN')
        with patch.object(bridge, 'read_lifelong_summary', return_value=(self.base, self.stocks)):
            integrated = bridge.build(self.root, original)
            blocked = bridge.build(self.root, dict(original, data_gate='BLOCKED'))
        self.assertEqual(integrated['readiness'], 'RESEARCH_READY')
        self.assertFalse(any(integrated['authority'].values()))
        self.assertEqual(blocked['readiness'], 'BLOCKED')
        self.assertNotIn('research_only_inputs', blocked['mother'])
        mother = integrated['mother']
        self.assertIn('正式驗收仍待補', mother['research_input_notice'])
        # No current selection contract in the fixture. Decision checks remain mandatory.
        report = decision.build(self.root, original, integrated, 'a', 'b')
        self.assertEqual(report['status'], 'BLOCKED')
        self.assertFalse(any(report['authority'].values()))
        self.assertEqual(report['research_only_inputs'], mother['research_only_inputs'])
        self.assertIn(mother['research_input_notice'], decision.markdown(report))
        del mother['research_input_notice']
        self.assertIn('限制說明缺失', decision.build(self.root, original, integrated, 'a', 'b')['missing_data'][0])
