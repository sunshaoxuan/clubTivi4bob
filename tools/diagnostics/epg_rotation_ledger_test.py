"""No network or production fixtures. Exercise durable offline bookkeeping."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from epg_rotation_ledger import demo, ingest


class RotationLedgerTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.result = demo(self.root)
        self.inventory = json.loads((self.root / 'inventory.json').read_text())
        self.batches = [json.loads((self.root / f'batch{i}.jsonl').read_text()) for i in (1, 2)]

    def tearDown(self):
        self.temporary.cleanup()

    def test_restart_duplicate_and_group_counts(self):
        self.assertEqual(self.result, ingest(self.root / 'state.sqlite3', self.inventory, self.batches))
        self.assertEqual(self.result['batchCount'], 2)
        self.assertEqual(self.result['groups']['mainland_official']['attemptEvents'], 2)
        self.assertEqual(self.result['elapsedSeconds'], 700)
        for group in self.result['groups'].values():
            self.assertEqual(group['uniqueAttempted'], 1)
            self.assertEqual(group['unaccountedIds'], [])
        self.assertEqual(sum(g['verifiedPublicCount'] for g in self.result['groups'].values()), 1)
        self.assertEqual(sum(len(g['deferred']) for g in self.result['groups'].values()), 3)
        first = json.loads((self.root / 'after-batch1.json').read_text())
        self.assertNotIn('finishedAtUtc', first)
        self.assertNotIn('elapsedSeconds', first)

    def test_inventory_catalogue_drift_rejected(self):
        changed = copy.deepcopy(self.inventory)
        changed['catalogVersion'] = 'fixture-v2'
        with self.assertRaisesRegex(ValueError, 'Frozen inventory'):
            ingest(self.root / 'state.sqlite3', changed, [])
        self.assertEqual(self.result, ingest(self.root / 'state.sqlite3', self.inventory, []))

    def test_changed_receipt_id_rejected(self):
        changed = copy.deepcopy(self.batches[0])
        changed['finishedAtUtc'] += 1
        with self.assertRaisesRegex(ValueError, 'different content'):
            ingest(self.root / 'state.sqlite3', self.inventory, [changed])

    def test_receipt_version_change_rolls_back_whole_import(self):
        changed = copy.deepcopy(self.batches[1])
        changed['catalogVersion'] = 'fixture-v2'
        state = self.root / 'rollback.sqlite3'
        with self.assertRaisesRegex(ValueError, 'catalogue drift'):
            ingest(state, self.inventory, [self.batches[0], changed])
        result = ingest(state, self.inventory, [])
        self.assertEqual(result['batchCount'], 0)

    def test_attempt_without_disposition_keeps_rotation_open(self):
        batches = copy.deepcopy(self.batches)
        batches[1]['rotationObservations'][-1]['outcome'] = 'attempted'
        result = ingest(self.root / 'open.sqlite3', self.inventory, batches)
        self.assertEqual(result['groups']['country_unknown']['uniqueAttempted'], 1)
        self.assertEqual(result['groups']['country_unknown']['unaccountedIds'], ['sample-3'])
        self.assertNotIn('finishedAtUtc', result)

    def test_deferral_needs_retry_and_never_becomes_verified(self):
        batch = copy.deepcopy(self.batches[0])
        del batch['rotationObservations'][0]['nextRetryAtUtc']
        with self.assertRaisesRegex(ValueError, 'future retry'):
            ingest(self.root / 'invalid.sqlite3', self.inventory, [batch])

    def test_public_success_needs_snapshot_evidence(self):
        batches = copy.deepcopy(self.batches)
        batches[1]['publishedSnapshotVerified'] = False
        with self.assertRaisesRegex(ValueError, 'verified snapshot'):
            ingest(self.root / 'public.sqlite3', self.inventory, batches)


if __name__ == '__main__':
    unittest.main()
