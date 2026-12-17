import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import horizon_status as hs


class HorizonStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.health = self.root / 'health.json'
        self.eod = self.root / 'eod'
        self.eod.mkdir()
        self.run_start = '2026-12-16T23:25:01+00:00'
        self.data = {
            'status': 'OK', 'run_started_at': self.run_start,
            'run_finished_at': '2026-12-16T23:40:18+00:00', 'issues': [],
            'db': {'venues': {'NASDAQ': {'last': '2026-12-16'}, 'XETRA': {'last': '2026-12-15'}},
                   'instruments_at_venue_last': 86, 'instruments': 87},
            'nav': {'last_date': '2026-12-16', 'computed': 10, 'portfolios': 10},
            'signals': {'counts': {'OK': 39}, 'not_served': []},
            'clt_inventory': {'state': 'pending', 'photo': '2026-12-15', 'expected_min': '2026-12-16'},
        }
        self.report = self.eod / 'eod_20261216T232501Z.json'
        self.write()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self):
        self.health.write_text(json.dumps(self.data))
        self.report.write_text(json.dumps({'started_at': self.run_start,
                                           'steps': [{'step': 'fetch_bars', 'rc': 0}, {'step': 'nav', 'rc': 0}]}))

    def summary(self, timestamp='2026-12-17T06:00:00+00:00'):
        return hs.summarize(datetime.fromisoformat(timestamp), self.health, self.eod, service_reader=None)

    def test_success_uses_real_receipt_and_source_dates(self):
        x = self.summary()
        self.assertEqual(x['state'], 'ok')
        self.assertEqual((x['market_date'], x['market_latest_date']), ('2026-12-15', '2026-12-16'))
        self.assertEqual(x['nav_date'], '2026-12-16')
        self.assertEqual(len(x['steps']), 2)
        self.assertTrue(x['clt_inventory']['separate_warning'])
        self.assertEqual(x['issues'], [])

    def test_old_success_becomes_late_after_expected_run(self):
        x = self.summary('2026-12-18T06:00:00+00:00')
        self.assertEqual(x['state'], 'late')
        self.assertEqual(x['finished_at'], '2026-12-16T23:40:18+00:00')

    def test_weekend_does_not_invent_a_run(self):
        self.assertEqual(self.summary('2026-12-19T13:00:00+00:00')['state'], 'late')
        self.data['run_started_at'] = '2026-12-18T23:25:01+00:00'
        self.data['run_finished_at'] = '2026-12-18T23:40:18+00:00'
        self.write()
        self.assertEqual(self.summary('2026-12-20T13:00:00+00:00')['state'], 'ok')

    def test_failure_is_never_hidden_by_late_status(self):
        self.data['status'] = 'FAILED'
        self.data['issues'] = [{'step': 'macro', 'code': 'MACRO_SERIES_EN_ECHEC', 'detail': 'secret'}]
        self.write()
        x = self.summary('2026-12-18T06:00:00+00:00')
        self.assertEqual(x['state'], 'failed')
        self.assertEqual(x['issues'], [{'area': 'Taux, devises et macroéconomie', 'code': 'MACRO_SERIES_EN_ECHEC'}])
        self.assertNotIn('secret', json.dumps(x))

    def test_mismatched_detail_cannot_be_accepted(self):
        self.report.write_text(json.dumps({'started_at': '2020-01-01T00:00:00+00:00',
                                           'steps': [{'step': 'fetch_bars', 'rc': 0}]}))
        x = self.summary()
        self.assertFalse(x['details_available'])
        self.assertEqual(x['steps'], [])

    def test_missing_health_never_reports_success(self):
        self.health.unlink()
        self.assertEqual(self.summary()['state'], 'unavailable')

    def test_other_nightly_jobs_are_checked_separately(self):
        fields = {}
        for service, _, _, hour, minute in hs.OTHER_JOBS:
            date = '2026-12-17' if hour < 12 else '2026-12-16'
            fields[service] = {'Result': 'success', 'ExecMainStatus': '0', 'ActiveState': 'inactive',
                               'ExecMainStartTimestamp': f'Thu {date} 00:25:00 UTC',
                               'ExecMainExitTimestamp': f'Thu {date} 00:40:00 UTC'}
        x = hs.summarize(datetime.fromisoformat('2026-12-17T06:00:00+00:00'), self.health, self.eod,
                         service_reader=lambda: fields)
        self.assertEqual(x['state'], 'ok')
        self.assertEqual(len(x['other_jobs']), 5)
        failed = dict(fields)
        failed['fidia-horizon-forward-pe.service'] = dict(fields['fidia-horizon-forward-pe.service'], Result='exit-code', ExecMainStatus='1')
        x = hs.summarize(datetime.fromisoformat('2026-12-17T06:00:00+00:00'), self.health, self.eod,
                         service_reader=lambda: failed)
        self.assertEqual(x['state'], 'attention')
        self.assertIn({'area': 'Valorisation des actions', 'code': 'Échec'}, x['issues'])


if __name__ == '__main__':
    unittest.main()
