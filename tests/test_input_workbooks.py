import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from market_rates.common import save
from market_rates.input_workbooks import (
    configuration, previous_delivery, save_configuration, validate, REPORT_SHEETS, RAINBOW_SHEETS,
)
from market_rates.table_validation import sha

class InputWorkbookTests(unittest.TestCase):
    def test_bad_selection_keeps_previous_setting(self):
        with TemporaryDirectory() as t:
            path=Path(t)/'selection.json';save_configuration('latest',path=path)
            with self.assertRaisesRegex(ValueError,'存在'):save_configuration('selected','missing.xlsx','also-missing.xlsx',path=path)
            self.assertEqual(configuration(path)['mode'],'latest')

    def test_missing_sheet_has_specific_message(self):
        with TemporaryDirectory() as t:
            a=Path(t)/'新 调研.xlsx';b=Path(t)/'新 彩虹.xlsx';a.touch();b.touch()
            with patch('market_rates.input_workbooks.read_xlsx',return_value={}):
                with self.assertRaisesRegex(ValueError,'缺少工作表'):validate(a,b)

    def test_selected_paths_support_spaces_and_no_original_write(self):
        with TemporaryDirectory() as t:
            a=Path(t)/'新 调研.xlsx';b=Path(t)/'新 彩虹.xlsx';a.write_bytes(b'unchanged-a');b.write_bytes(b'unchanged-b')
            report={n:{} for n in REPORT_SHEETS};rainbow={n:{} for n in RAINBOW_SHEETS}
            for n,bc in [('SGD促销','A'),('USD促销','B'),('CNY促销','A'),('USD挂牌','B'),('CNY挂牌','A')]:report[n][bc+'3']='银行'
            rainbow['USD Rate + Other Currency Rates']['A31']='USD Board Rates'
            with patch('market_rates.input_workbooks.read_xlsx',side_effect=[report,rainbow]):
                result=save_configuration('selected',a,b,path=Path(t)/'selection.json')
            self.assertEqual(result['report'],str(a.resolve()));self.assertEqual(a.read_bytes(),b'unchanged-a')
            self.assertEqual(b.read_bytes(),b'unchanged-b')

    def test_missing_premier_rejected_before_accepting_selected_input(self):
        with TemporaryDirectory() as t:
            a=Path(t)/'report.xlsx';b=Path(t)/'rainbow.xlsx';a.touch();b.touch()
            report={name:{} for name in REPORT_SHEETS if name!='Premier Rates'}
            with patch('market_rates.input_workbooks.read_xlsx',return_value=report):
                with self.assertRaisesRegex(ValueError,'缺少工作表：Premier Rates'):
                    validate(a,b)

    def test_weekly_comparison_uses_an_earlier_verified_four_file_delivery(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()

            def archive(as_of, time='090000', status='complete'):
                name = 'all-'+as_of.replace('-', '')+'-'+time+'-000000'
                output = root/'outputs'/name
                output.mkdir(parents=True)
                files, hashes = {}, {}
                for kind in ('raw_report', 'raw_rainbow', 'formatted_report', 'formatted_rainbow'):
                    book = output/(kind+'.xlsx')
                    book.write_text(kind, encoding='utf8')
                    files[kind], hashes[kind] = str(book), sha(book)
                save(output/'delivery.json', dict(status='complete', as_of=as_of, files=files, hashes=hashes))
                save(root/'runs'/name/'workflow.json', dict(status=status, mode='live', output=str(output),
                     source_dates=dict.fromkeys(('sgd', 'board', 'fx'), as_of)))
                return output

            weekly = archive('2026-12-02')
            monday = archive('2026-12-07')
            archive('2026-12-08', status='failed')
            next_weekly = archive('2026-12-09')
            archive('2026-12-10')

            for day in range(7, 14):
                with self.subTest(as_of=day):
                    selected = previous_delivery(root, date(2026, 12, day))
                    self.assertEqual(selected['delivery'], str(weekly))
                    self.assertEqual(selected['policy'], 'previous_wednesday')
                    self.assertEqual(Path(selected['report']), weekly/'raw_report.xlsx')
                    self.assertEqual(Path(selected['rainbow']), weekly/'raw_rainbow.xlsx')
            self.assertEqual(previous_delivery(root, date(2026, 12, 14))['delivery'], str(next_weekly))
            self.assertIsNone(previous_delivery(root, date(2026, 12, 2)))

            (weekly/'formatted_rainbow.xlsx').write_text('modified', encoding='utf8')
            fallback = previous_delivery(root, date(2026, 12, 9))
            self.assertEqual(fallback['delivery'], str(monday))
            self.assertEqual(fallback['policy'], 'latest_earlier_delivery')
            self.assertEqual(previous_delivery(root, date(2026, 12, 10))['delivery'], str(next_weekly))

            weekly_before_new_year = archive('2026-12-23')
            archive('2026-12-30')
            self.assertEqual(previous_delivery(root, date(2027, 1, 1))['delivery'], str(weekly_before_new_year))
