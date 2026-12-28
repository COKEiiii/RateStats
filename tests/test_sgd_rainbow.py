"""The direct writer preserves workbook parts and stores usable formula caches."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

from market_rates.report_xml import Book
from market_rates.sgd_rainbow import write_sgd_rainbow


class SgdRainbowTests(unittest.TestCase):
    def test_writes_cached_links_and_preserves_unrelated_worksheet(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            template, input_path, target = (root/name for name in ('template.xlsx', 'inputs.xlsx', 'rainbow.xlsx'))
            book = Workbook()
            sheet = book.active
            sheet.title = 'SGD Promotional Rate'
            sheet.append(['Old heading'])
            sheet.append(['1M', 'Promo Rate', 'Condition'])
            sheet.append(['Legacy', 0.04, 'Historical note'])
            sheet['B3'].fill = PatternFill('solid', fgColor='DDEBF7')
            book.create_sheet('Preserved')['A1'] = '=1+2'
            book.save(template)
            book = Workbook()
            book.active.title = '明细_20261209'
            book.active['H4'] = 0
            book.active['H5'] = 0.0325
            book.save(input_path)
            details = [{'input_row': 4, 'rate_pct': '0', 'bank': 'Bank'},
                       {'input_row': 5, 'rate_pct': '3.25', 'bank': 'Bank'}]
            group = {'id': 'bank', 'details': details}
            labels = [{'bank': 'Bank', 'start': 3, 'end': 4}]
            plan = {'as_of': '2026-12-09', 'collection_label': 'Replay', 'input_sheet': '明细_20261209',
                    'groups': [group], 'rainbow_template': str(template), 'rainbow_output': str(target),
                    'rainbow_groups': [{'col': 1, 'tenor': '1M', 'last_row': 5,
                      'blocks': [{'bank': 'Bank', 'target_start': 3, 'group': 'bank'},
                                 {'bank': 'Legacy', 'target_start': 5, 'source_start': 3,
                                  'rows': [['Legacy', 0.04, 'Historical note']]}],
                      'bank_labels': labels + [{'bank': 'Legacy', 'start': 5, 'end': 5}]},
                     {'col': 22, 'tenor': '2M', 'last_row': 4,
                      'blocks': [{'bank': 'Bank', 'target_start': 3, 'group': group}], 'bank_labels': labels}]}
            write_sgd_rainbow(plan, input_path)
            saved = load_workbook(target)
            sheet = saved['SGD Promotional Rate']
            self.assertEqual(sheet['B3'].value, "='明细_20261209'!H4")
            self.assertEqual(sheet['W4'].value, "='明细_20261209'!H5")
            self.assertEqual(sheet['B4'].fill.fgColor.rgb[-6:], 'DDEBF7')
            self.assertEqual(sheet['W4'].number_format, '0.00%')
            self.assertEqual({str(item) for item in sheet.merged_cells.ranges}, {'A3:A4', 'V3:V4'})
            self.assertEqual([sheet[c].value for c in ('A5', 'B5', 'C5')], ['Legacy', 0.04, 'Historical note'])
            self.assertEqual(Book(target).sheets[sheet.title].value(3, 2), Decimal('0'))
            self.assertEqual(Book(target).sheets[sheet.title].value(4, 23), Decimal('0.0325'))
            self.assertEqual(saved.calculation.calcMode, 'auto')
            saved.close()
            with ZipFile(template) as old, ZipFile(target) as new:
                self.assertEqual(old.read('xl/worksheets/sheet2.xml'), new.read('xl/worksheets/sheet2.xml'))
            with self.assertRaises(FileExistsError):
                write_sgd_rainbow(plan, input_path)
