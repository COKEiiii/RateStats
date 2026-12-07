from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from playwright.sync_api import Browser

from market_rates.common import load, save
from market_rates.pipeline import check_evidence
from market_rates.failure_summary import StepFailure
from scripts import capture_ocbc_board as capture, ocbc_chrome as chrome, run_board_bulk


def official_pages():
    return {
        name: 'https://www.ocbc.com' + path + ('.page' if name == 'sgd' else '')
        for name, path in chrome.PAGES.items()
    }


class NativeHostTests(TestCase):
    def test_accepts_only_a_started_job_and_the_requested_official_page(self):
        urls = official_pages()
        with TemporaryDirectory() as directory, patch.object(chrome, 'SPOOL', Path(directory)):
            token = 'f' * 32
            job = chrome.SPOOL / token
            request = {'name': 'fx', 'url': urls['fx']}
            save(job / 'request.json', request)
            get = {'action': 'get', 'token': token}
            response = {
                'action': 'complete', 'token': token,
                'url': urls['sgd'], 'captured_at': '2026-12-03T01:00:00Z',
                'html': '<html></html>', 'text': 'rate',
            }
            with self.assertRaisesRegex(ValueError, '无效的 OCBC 补采响应'):
                chrome.handle_message(response)
            with self.assertRaisesRegex(ValueError, '无效的 OCBC 补采请求'):
                chrome.handle_message(dict(get, token='../other'))
            self.assertEqual(chrome.handle_message(get), request)
            with self.assertRaisesRegex(ValueError, '官方地址不符'):
                chrome.handle_message(response)
            self.assertFalse((job / 'result.json').exists())
            self.assertEqual(chrome.handle_message(dict(response, url=urls['fx'])), {'ok': True})
            self.assertEqual(load(job / 'result.json')['url'], urls['fx'])


class AutomaticCaptureTests(TestCase):
    def test_http_403_and_failed_widget_use_chrome_then_preserve_verified_source_inputs(self):
        urls = official_pages()
        now = datetime.now(capture.SGT)
        source = {
            urls['product']: '<a href="#document-apply-online">Apply</a>'
                             '<div id="document-apply-online"><div class="item-list">'
                             '<b>Minimum placement:</b><p>$50,000 in HKD currency</p></div></div>',
            urls['terms']: '<div id="interest"><button class="accordion__item__title">Interest</button>'
                           '<p>5.1 Where applicable interest uses a 365-day or a 360-day basis.</p></div>',
            urls['sgd']: '<table><tr><th>Tenure</th><th>S$5,000 - S$20,000</th></tr>'
                         '<tr><td>6</td><td>0.05%</td></tr></table>'
                         '<p>*Please note that new placements apply.</p>',
        }
        rows = '<tr><td>0.05</td></tr>' * 6
        tables = ''.join(f'<div class="foreign-currency"><h5>{cur} - quote</h5>'
                         f'<table>{rows}</table></div>'
                         for cur in sorted((capture.REQUIRED - {'SGD'}) | {'JPY'}))
        date = now.strftime('%d %b %Y')
        markup = (
            f'<div id="foreign-listing"><p>Daily prices as at {date}</p>'
            '<p>Rates quoted are on per annum basis</p>'
            '<p>Rates are only available from Mondays to Fridays for online placements only</p>'
            f'{tables}</div>'
        )
        text = (
            f'Daily prices as at {date}\nRates quoted are on per annum basis\n'
            'Rates are only available from Mondays to Fridays for online placements only\n'
            + '\n'.join(f'{cur} - quote\n' + '0.05\n' * 6
                        for cur in sorted((capture.REQUIRED - {'SGD'}) | {'JPY'}))
        )
        original_context = Browser.new_context

        def screenshot(page, locator, path):
            path.write_bytes(b'screenshot fixture')

        for status in (403, 200):
            with self.subTest(status=status), TemporaryDirectory() as directory:
                def new_context(browser, **options):
                    ctx = original_context(browser, **options)
                    if options.get('java_script_enabled', True):
                        def respond(route):
                            url = route.request.url.split('#')[0]
                            if url == urls['fx']:
                                route.fulfill(status=status, content_type='text/html',
                                              body='<div id="foreign-listing">We can\'t seem to load the rates</div>')
                            else:
                                route.fulfill(status=200, content_type='text/html', body=source[url])
                        ctx.route('**/*', respond)
                    return ctx

                out = Path(directory) / 'ocbc'
                with (
                    patch.object(Browser, 'new_context', new_context),
                    patch.object(capture, 'PAGE_SETTLE_MS', 0),
                    patch.object(capture, 'shot', side_effect=screenshot),
                    patch.object(capture, 'bank_link', side_effect=lambda _, __, currency, ___:
                                 {'url': urls['sgd'] if currency == 'SGD' else urls['fx']}),
                    patch.object(capture, 'named_url', side_effect=lambda key, _: urls[key[5:]]),
                    patch.object(chrome, 'request_page', return_value=(now, urls['fx'], markup, text)) as request,
                ):
                    capture.capture(out, 'fixture')
                request.assert_called_once_with('fx', urls['fx'])
                run = load(out / 'run.json')
                self.assertEqual({section['currency'] for section in run['sections']}, capture.REQUIRED)
                self.assertEqual(run['pages'][-1]['capture_origin'], 'chrome_extension')
                self.assertEqual(run['pages'][-1]['observed_url'], urls['fx'])
                check_evidence(run, out / 'evidence')
                self.assertTrue((out / 'evidence/ocbc-fx-failed.html').is_file())

    def test_bulk_keeps_chrome_capture_checkpoint_when_verification_fails(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            paths = {key: str(folder / key) for key in ('discovery', 'pilot', 'expansion', 'legacy',
                     'wave', 'extra', 'ocbc', 'ocbc-qualified')}
            completed = ['来源清单', 'HLB/SBI采集', 'HLB/SBI核验', 'BOC/HLB采集', 'BOC/HLB核验',
                         '基础合并', '新增银行采集', '附件弹窗采集', 'OCBC全币种挂牌',
                         'wave核验', 'wave已核实范围', 'extra核验', 'extra已核实范围']
            save(folder / 'workflow.json', {'status': 'failed', 'completed': completed, 'paths': paths})
            save(folder / 'ocbc/run.json', {'pages': [{'capture_origin': 'chrome_extension'}]})
            failure = StepFailure('ocbc核验', 1, [])
            with (
                patch('sys.argv', ['run_board_bulk', '--resume', directory]),
                patch.object(run_board_bulk.os, 'chdir'),
                patch.object(run_board_bulk, 'start_local_model'),
                patch.object(run_board_bulk, 'run_step', side_effect=failure) as step,
                self.assertRaises(StepFailure),
            ):
                run_board_bulk.main()
            self.assertEqual(step.call_args.kwargs['allowed'], (0,))
            self.assertEqual(step.call_args.kwargs['bank'], 'OCBC')
            state = load(folder / 'workflow.json')
            self.assertEqual(state['stage'], 'ocbc核验')
            self.assertEqual(state['completed'], completed)
