from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from scripts.capture_ocbc_board import reveal_interest_section, wait_for_fx_rates


class OcbcTermsRetryTests(TestCase):
    def test_reloads_incomplete_terms_page_before_clicking_interest(self):
        page=Mock()
        title=page.locator.return_value
        title.wait_for.side_effect=[PlaywrightTimeoutError('missing'),None]
        page.reload.return_value.status=200
        with TemporaryDirectory() as folder:
            reveal_interest_section(page,Path(folder))
        page.reload.assert_called_once()
        title.click.assert_called_once()

    def test_preserves_last_html_when_interest_never_appears(self):
        page=Mock()
        page.locator.return_value.wait_for.side_effect=PlaywrightTimeoutError('missing')
        page.reload.return_value.status=200
        page.content.return_value='<html>source unavailable</html>'
        with TemporaryDirectory() as folder:
            with self.assertRaises(PlaywrightTimeoutError):
                reveal_interest_section(page,Path(folder))
            self.assertEqual((Path(folder)/'ocbc-terms-failed.html').read_text(),
                             '<html>source unavailable</html>')
        self.assertEqual(page.reload.call_count,2)


class OcbcFxRetryTests(TestCase):
    def setUp(self):
        self.page = Mock(url='https://www.ocbc.com/personal-banking/deposits/interest-rates')
        self.page.reload.return_value.status = 200
        self.page.content.return_value = '<div id="foreign-listing">Sorry!</div>'

    def test_reloads_failed_widget_then_accepts_ready_tables(self):
        self.page.wait_for_function.return_value.json_value.side_effect = ['unavailable', 'ready']
        with TemporaryDirectory() as folder:
            wait_for_fx_rates(self.page, Path(folder))
            self.assertFalse((Path(folder) / 'ocbc-fx-failed.html').exists())
        self.page.reload.assert_called_once()

    def test_persistent_unavailability_archives_html_without_quote_result(self):
        self.page.wait_for_function.return_value.json_value.return_value = 'unavailable'
        with TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, '官网报价组件显示暂时无法加载利率'):
                wait_for_fx_rates(self.page, Path(folder))
            self.assertEqual((Path(folder) / 'ocbc-fx-failed.html').read_text(),
                             self.page.content.return_value)
        self.assertEqual(self.page.reload.call_count, 2)

    def test_we_do_not_retry_a_denied_page_navigation(self):
        self.page.wait_for_function.side_effect = PlaywrightTimeoutError('missing')
        self.page.reload.return_value.status = 403
        with TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, 'HTTP 403'):
                wait_for_fx_rates(self.page, Path(folder))
            self.assertTrue((Path(folder) / 'ocbc-fx-failed.html').is_file())
        self.page.reload.assert_called_once()
