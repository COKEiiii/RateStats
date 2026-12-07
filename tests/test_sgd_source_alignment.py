import unittest
from market_rates.sgd_source_alignment import align_tables
from market_rates.source_inventory import verify_source_inventory

class AlignmentTests(unittest.TestCase):
    def test_icbc_own_grid_recovers_year_and_missing_tiers(self):
        row=dict(bank='ICBC',product_id='icbc-sgd-promo',tenor_value=36,tenor_unit='M',channel='branch_or_instruction',amount_min='20000',rate_pct='9.99',evidence=[dict(page_id='p')])
        terms=[dict(page_id='p',product_id='icbc-sgd-promo',locator='own.png',text='SGD Counter Promotion Rates Tenor SGD20K (inclusive) to SGD200K SGD200K (inclusive) & Above 1 month 1.10% 1.10% 1 year 1.70% 1.75%')]
        rows=[row];align_tables(rows,terms,[],'llm')
        self.assertEqual(len(rows),4)
        self.assertEqual([(r['tenor_value'],r['rate_pct']) for r in rows],[(1,'1.1'),(1,'1.1'),(12,'1.7'),(12,'1.75')])
        self.assertTrue(all(r['channel']=='branch' for r in rows))
        self.assertEqual(rows[0]['amount_max'],'200000');self.assertFalse(rows[0]['max_inclusive']);self.assertIsNone(rows[-1]['amount_max'])

    def test_printed_thousands_amount(self):
        from market_rates.multi_bank_extractor import parse_money
        self.assertEqual(parse_money('20K'),'20000')
        self.assertEqual(parse_money('S$2.5k'),'2500.0')
        with self.assertRaises(ValueError):parse_money('20KB')

    def cimb_unit(self, text):
        return [dict(id='p', bank='CIMB',
                     units=[dict(kind='rates', product_ids=['cimb-sgd-online'], text=text)])]

    def cimb_model_rows(self, audiences):
        return [
            dict(bank='CIMB', product_id='cimb-sgd-online', tenor_value=3, tenor_unit='M',
                 audience=audience, rate_pct='1', evidence=[])
            for audience in audiences
        ]

    def test_cimb_recovers_misplaced_or_omitted_cells_using_the_own_table(self):
        pages = self.cimb_unit(
            'PERSONAL BANKING\nPREFERRED BANKING\n3 Months\t1.35\t1.40\n6 Months\n1.75\n1.80')
        rows = self.cimb_model_rows(['personal', 'preferred'])
        self.assertEqual(len(align_tables(rows, [], pages, 'llm')), 1)
        self.assertEqual(
            {(r['tenor_value'], r['audience']): r['rate_pct'] for r in rows},
            {(3, 'personal'): '1.35', (3, 'preferred'): '1.4',
             (6, 'personal'): '1.75', (6, 'preferred'): '1.8'},
        )
        for incomplete in (self.cimb_model_rows(['personal']), []):
            with self.assertRaisesRegex(ValueError, 'audience extraction is incomplete'):
                align_tables(incomplete, [], pages, 'llm')
        with self.assertRaises(ValueError):
            align_tables(rows, [], pages, 'vlm')

    def test_cimb_reordered_customer_columns_use_printed_headings(self):
        rows = self.cimb_model_rows(['personal', 'preferred'])
        pages = self.cimb_unit('PREFERRED BANKING\nPERSONAL BANKING\n6 Months\t1.80\t1.75')
        align_tables(rows, [], pages, 'llm')
        self.assertEqual({r['audience']: r['rate_pct'] for r in rows},
                         {'personal': '1.75', 'preferred': '1.8'})

    def test_cimb_private_wealth_is_checked_as_a_separate_customer_column(self):
        text = ('PERSONAL BANKING\nPREFERRED BANKING\nPRIVATE WEALTH BANKING\n'
                '3 Months\t1.35\t1.40\t1.45\n6 Months\n2.20\n2.25\t2.30')
        pages = self.cimb_unit(text)
        rows = self.cimb_model_rows(['personal', 'preferred', 'private'])
        align_tables(rows, [], pages, 'llm')
        self.assertEqual([(r['tenor_value'], r['rate_pct']) for r in rows if r['audience'] == 'private'],
                         [(3, '1.45'), (6, '2.3')])
        self.assertEqual(verify_source_inventory(rows, pages)[0]['verified'], 6)
        rows[1]['audience'], rows[2]['audience'] = rows[2]['audience'], rows[1]['audience']
        with self.assertRaisesRegex(ValueError, 'tenor/audience/rate association mismatch'):
            verify_source_inventory(rows, pages)
        with self.assertRaisesRegex(ValueError, 'does not match printed customer columns'):
            align_tables(rows, [], self.cimb_unit(text.replace('PRIVATE WEALTH', 'PREMIER')), 'llm')

    def test_hlf_bound_comes_from_own_text_transcript(self):
        row=dict(bank='HLF',product_id='hlf-branch-promo',tenor_value=9,amount_min='20000',amount_max=None,max_inclusive=False,rate_pct='1.55',evidence=[dict(page_id='p')])
        terms=[dict(page_id='p',product_id='hlf-branch-promo',locator='own.png',text='Deposit Amount\nS$20,000 to < S$100,000\t1.45%\t1.55%\t1.65%\nPublished rates')]
        align_tables([row],terms,[],'llm');self.assertEqual(row['amount_max'],'100000');self.assertFalse(row['max_inclusive'])
        row['rate_pct']='1.99'
        with self.assertRaisesRegex(ValueError,'rate does not match'):align_tables([row],terms,[],'llm')
