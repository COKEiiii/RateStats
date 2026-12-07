from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from market_rates.common import load, save
from scripts import capture_ocbc_board as capture, recover_ocbc_board as recovery, run_all

FX = 'https://www.ocbc.com/personal-banking/deposits/interest-rates'
SGD = 'https://www.ocbc.com/personal-banking/deposits/fixed-deposit-sgd-interest-rates.page'
AS_OF = date(2026, 12, 2)
STAMP = datetime(2026, 12, 2, 2, tzinfo=timezone.utc)


class SavedChromePageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def saved_html(self, url=FX, marked=True):
        path = self.root/'ocbc.html'
        marker = f'<!-- saved from url=({len(url):04d}){url} -->\n' if marked else ''
        path.write_text(marker+'<html><body>source grid</body></html>', encoding='utf8')
        os.utime(path, (STAMP.timestamp(), STAMP.timestamp()))
        return path

    def test_complete_html_binds_saved_from_url_and_date(self):
        path = self.saved_html()
        page = recovery.read_chrome_page(path, FX, AS_OF)
        self.assertEqual(page.url, FX)
        self.assertEqual(page.captured_at, STAMP)
        self.assertIn('source grid', page.html)
        with self.assertRaisesRegex(ValueError, '与登记的 OCBC 页面不符'):
            recovery.read_chrome_page(self.saved_html('https://example.org/fx'), FX, AS_OF)
        with self.assertRaisesRegex(ValueError, '网页，全部'):
            recovery.read_chrome_page(self.saved_html(marked=False), FX, AS_OF)
        with self.assertRaisesRegex(ValueError, '不是当天'):
            recovery.read_chrome_page(self.saved_html(), FX, date(2026, 12, 3))

    def test_mhtml_uses_only_official_root_part_and_browser_save_date(self):
        message = EmailMessage()
        message['Snapshot-Content-Location'] = FX
        message['Date'] = format_datetime(STAMP)
        message.make_related()
        for url, markup in [('https://example.org/ad', '<h1>unrelated</h1>'),
                            (FX, '<html><body>source grid</body></html>')]:
            part = EmailMessage()
            part.set_content(markup, subtype='html')
            part['Content-Location'] = url
            message.attach(part)
        path = self.root/'ocbc.mhtml'
        path.write_bytes(message.as_bytes())
        result = recovery.read_chrome_page(path, FX, AS_OF)
        self.assertIn('source grid', result.html)
        self.assertNotIn('unrelated', result.html)
        self.assertEqual(result.captured_at, STAMP)

    def test_base_pages_reuse_only_same_day_matching_archive(self):
        board = self.root/'board'
        for attempt, canonical in [('ocbc', 'https://example.org/substituted'),
                                   ('ocbc-failed-previous', SGD.removesuffix('.page'))]:
            evidence = board/attempt/'evidence'
            evidence.mkdir(parents=True)
            files = {
                'ocbc-sgd.html': f'<html><head><link rel="canonical" href="{canonical}"></head></html>',
                'ocbc-sgd.txt': attempt,
                'ocbc-sgd-table-table.png': 'retained archived image',
            }
            for name, body in files.items():
                path = evidence/name
                path.write_text(body)
                os.utime(path, (STAMP.timestamp(), STAMP.timestamp()))
        found = recovery.archived_base_pages(board, {'sgd': SGD}, AS_OF)
        self.assertEqual(found['sgd'].text, 'ocbc-failed-previous')
        self.assertEqual(recovery.archived_base_pages(board, {'sgd': SGD}, date(2026, 12, 3)), {})

    def test_saved_source_rejects_missing_widget_or_previous_quote_date(self):
        today = datetime.now(capture.SGT)
        urls = {'fx': FX, 'sgd': SGD, 'product': FX+'/product', 'terms': FX+'/terms'}
        markup = {
            'product': '<div id="document-apply-online"><div class="item-list"><b>Minimum placement:</b>'
                       '<p>$50,000 in HKD currency</p></div></div>',
            'terms': '<p>5.1 Where applicable interest uses a 365-day or a 360-day basis.</p>',
            'sgd': '<table><tr><th>Tenure</th><th>S$5,000 - S$20,000</th></tr>'
                   '<tr><td>6</td><td>0.05%</td></tr></table><p>*Please note that new placements apply.</p>',
            'fx': '<div id="foreign-listing">Loading...</div>',
        }
        stale_date = (today - timedelta(days=1)).strftime('%d %b %Y')
        old_grid = '<div class="foreign-currency"><table>' + '<tr><td>0.00</td></tr>'*6 + '</table></div>'
        stale_page = f'<div id="foreign-listing"><p>Daily prices as at {stale_date}</p>' + old_grid*8 + '</div>'
        with (
            patch.object(capture, 'bank_link', side_effect=lambda _, __, currency, ___:
                         {'url': SGD if currency == 'SGD' else FX}),
            patch.object(capture, 'named_url', side_effect=lambda key, _: urls[key[5:]]),
        ):
            for name, fx_html, error in [('incomplete', markup['fx'], '未包含完整的报价表'),
                                          ('stale', stale_page, '本批需要')]:
                with self.subTest(name=name):
                    pages = {key: capture.SavedPage(urls[key], today, value)
                             for key, value in dict(markup, fx=fx_html).items()}
                    out = self.root/name/'ocbc'
                    with self.assertRaisesRegex(ValueError, error):
                        capture.capture(out, 'missing-unused.xlsx', saved_pages=pages)
                    self.assertFalse((out/'run.json').exists())


class RecoveryCheckpointTests(unittest.TestCase):
    def test_failed_verification_leaves_pending_capture_and_original_evidence(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            work = root/'runs/all-test'
            board = work/'board'
            target = board/'ocbc'
            target.mkdir(parents=True)
            evidence = target/'original-failure.html'
            evidence.write_text('original evidence')
            today = datetime.now(recovery.SGT)
            top = dict(project=str(root),mode='live',status='failed',stage='全部挂牌',
                       started_at=today.isoformat())
            save(work/'workflow.json',top)
            state = dict(status='failed',stage=recovery.CAPTURE_STEP,completed=['来源清单'],
                         paths={'ocbc':str(target)})
            save(board/'workflow.json',state)
            urls = {'fx': FX}
            wave = {'sections': [{'currency': 'USD'}]}

            def fake_capture(folder, links, **kwargs):
                save(folder/'run.json',wave)

            with (
                patch.object(recovery,'ROOT',root), patch.object(run_all,'ROOT',root),
                patch.object(recovery,'source_urls',return_value=urls),
                patch.object(recovery,'archived_base_pages',return_value={}),
                patch.object(recovery,'read_chrome_page',return_value=object()),
                patch.object(recovery,'capture',side_effect=fake_capture),
                patch.object(recovery,'normalize_section',return_value=[{}]),
                patch.object(recovery,'start_local_model'),
                patch.object(recovery,'load',side_effect=lambda path: {} if path.name=='project.local.json' else load(path)),
                patch.object(recovery,'check',side_effect=ValueError('verification failed')),
            ):
                with self.assertRaisesRegex(ValueError, 'verification failed'):
                    recovery.recover(work,{'fx':root/'unused.html'},'unused')
            self.assertEqual(load(board/'workflow.json'),state)
            self.assertEqual(evidence.read_text(),'original evidence')
            self.assertEqual(list(board.glob('ocbc-failed-*')),[])
