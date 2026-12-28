from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from market_rates.board_wave import validate_wave, wave_source_hash
from market_rates.common import digest, load, save
from market_rates.scb_fx_recovery import reuse_same_day_scb


class ScbFxRecoveryTests(TestCase):
    def test_reuse_requires_same_day_verified_pages_and_a_403_for_the_same_source(self):
        with TemporaryDirectory() as directory:
            project = Path(directory).resolve()
            day = date(2026, 12, 10)
            earlier = project/'runs'/'all-20261210-090000-000000'
            current = project/'runs'/'all-20261210-100000-000000'
            source = earlier/'fx-capture'/'SCB'
            target = current/'fx-capture'/'SCB'
            url = 'https://www.sc.com/sg/save/time-deposits/foreign-currency-time-deposits/'
            failure = {'bank': 'SCB', 'error': f'Source unavailable: {url} (HTTP 403)'}
            save(target/'capture-error.json', failure)
            (source/'evidence').mkdir(parents=True)
            tasks = [{'id': 'table', 'image_hashes': {}}]
            page = {'bank': 'SCB', 'url': url, 'ok': True, 'complete': True}
            save(earlier/'workflow.json', {'status': 'complete', 'mode': 'live',
                 'source_dates': {'fx': str(day)}, 'results': {'fx_source': str(earlier/'fx-combined')}})
            save(earlier/'fx-combined'/'run.json', {'fx_sources': [str(source)]})

            def write_wave(captured_at, passed=True):
                pages = [dict(page, captured_at=captured_at)]
                run = {'as_of': str(day), 'bank_dates': {'SCB': str(day)}, 'pages': pages,
                       'tasks': tasks, 'sections': [{}], 'errors': [], 'evidence_hash': digest(pages)}
                save(source/'run.json', run)
                save(source/'wave-checks.json', {'extraction_mode': 'llm_only',
                     'source_hash': wave_source_hash(run), 'task_hash': digest(tasks), 'passed': passed,
                     'checks': [{'task': 'table', 'lane': 'llm', 'passed': True, 'task_hash': digest(tasks[0])}]})
                return run

            active_offer = dict(bank='SCB', currency='USD', valid_from='2026-12-01',
                                valid_to='2026-12-16', availability='available', rate_pct='4.3')
            with (patch('market_rates.scb_fx_recovery.rate_url', return_value=url),
                  patch('market_rates.scb_fx_recovery.normalize_fx', return_value=[active_offer])):
                write_wave('2026-12-09T02:00:00+00:00')
                self.assertIsNone(reuse_same_day_scb(project, current, day))
                write_wave('2026-12-10T02:00:00+00:00', passed=False)
                self.assertIsNone(reuse_same_day_scb(project, current, day))
                original = write_wave('2026-12-10T02:00:00+00:00')
                save(target/'capture-error.json', dict(failure, error=f'Source unavailable: {url} (HTTP 404)'))
                self.assertIsNone(reuse_same_day_scb(project, current, day))
                failure = dict(bank='SCB', error='Official page unavailable after browser recovery',
                               source_url=url, http_status=403)
                save(target/'capture-error.json', dict(failure, source_url=url+'other'))
                self.assertIsNone(reuse_same_day_scb(project, current, day))
                save(target/'capture-error.json', failure)
                receipt = reuse_same_day_scb(project, current, day)

            self.assertEqual(receipt['captured_at'], ['2026-12-10T10:00:00+08:00'])
            self.assertEqual(load(source/'run.json'), original)
            self.assertEqual(validate_wave(target), dict(original, same_day_reuse=receipt))
            self.assertEqual(load(receipt['archived_error']), failure)
