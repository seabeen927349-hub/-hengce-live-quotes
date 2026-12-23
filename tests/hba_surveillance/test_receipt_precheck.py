"""A later unverified day must prevent all partial historical materialization."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import hengce_hba_context_bridge_v1 as bridge


class PrecheckTests(unittest.TestCase):
    def run_fold(self, fault):
        def load(path):
            folder = path.parent if path.name == 'status.json' else path.parent.parent
            day = '2026-12-' + folder.name[-2:]
            legs = ('price', 'institutional', 'margin')
            hashes = {leg: leg for leg in legs}
            if path.name == 'status.json':
                return dict(formal_complete_day=True, mother_status='COMPLETE',
                            downstream_ready=not (day.endswith('07') and fault == 'pending'),
                            **{leg+'_date': day for leg in legs},
                            **{leg+'_sha256': leg for leg in legs})
            if day.endswith('07') and fault == 'mismatch':
                hashes['price'] = 'changed'
            flags = {}
            if day.endswith('07') and fault == 'closed':
                flags['formal_daily_close_ready'] = False
            if day.endswith('07') and fault == 'gate':
                flags['full_gate_status'] = 'PENDING_ORIGINAL_EXECUTABLE'
            return dict(status='PASS', second_mother=False, target_date=day, **flags,
                        mother_latest_date=day, promoted_legs=list(legs), promoted_leg_sha256=hashes)
        base = {'status':'STALE_RESEARCH_SUMMARY', 'asof':'2026-12-03'}
        stocks = {'1000':{'last_date':'2026-12-03'}}
        with patch.object(bridge, 'load', load), patch.object(Path, 'glob') as glob:
            result, original = bridge.fold_verified_original_eod(Path('.'), '2026-12-07', base, stocks)
            glob.assert_not_called()
        self.assertIs(stocks, original)
        self.assertEqual(result['asof'], '2026-12-03')
        self.assertEqual(result['status'], 'STALE_RESEARCH_SUMMARY')
        self.assertEqual(bridge.receipt_block(result)['day'], '2026-12-07')
        return result['reason']

    def test_pass_without_release_is_not_ready(self):
        self.assertEqual(self.run_fold('pending'), 'GAP_OR_UNVERIFIED_CANONICAL_DAY:2026-12-07')

    def test_corrupt_receipt_never_yields_a_partial_fold(self):
        self.assertEqual(self.run_fold('mismatch'), 'ORIGINAL_EOD_LEG_HASH_MISMATCH:2026-12-07')

    def test_new_ingest_does_not_override_closed_receipt(self):
        self.assertEqual(self.run_fold('closed'), 'FORMAL_RELEASE_NOT_CONFIRMED:2026-12-07')

    def test_pending_gate_blocks_even_without_close_flag(self):
        self.assertEqual(self.run_fold('gate'), 'FORMAL_RELEASE_NOT_CONFIRMED:2026-12-07')

    def test_only_receipt_diagnostics_are_logged(self):
        self.assertIsNone(bridge.receipt_block({'reason':'READ_FAILED:private data'}))
        self.assertIsNone(bridge.receipt_block({'reason':'GAP_OR_UNVERIFIED_CANONICAL_DAY:oops'}))
