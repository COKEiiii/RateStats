from tests.fixtures import text_run
from copy import deepcopy
from pathlib import Path
import unittest
from unittest.mock import patch
from market_rates.demo import offer
from market_rates.extraction_contract import dates_in_quote
from market_rates.multi_bank_extractor import bind_primary_terms,bound,parse_money,rate_value
from market_rates.multi_bank_validation import matched_offers
from scripts.run_three_bank_pilot import config_for

class MultiBankTests(unittest.TestCase):
    def test_strict_upper_amount_preserves_fractional_dollar_boundary(self):
        self.assertEqual(bound('< S$100,000',True,upper=True),('100000',False))
        self.assertEqual(bound('≤ S$100,000',False,upper=True),('100000',True))
        with self.assertRaises(ValueError):bound('> S$100,000',True,upper=True)

    def test_cimb_literal_currency_typo_is_bounded(self):
        self.assertEqual(parse_money('$S$10,000'),'10000')
        for value in ['USD10,000','about S$10,000','S$10,00','$SG$10,000']:
            with self.assertRaises(ValueError):parse_money(value)

    def test_abbreviated_campaign_dates(self):
        self.assertEqual(dates_in_quote('available from 25 Sep 2026'),{'2026-09-25'})

    def test_both_lanes_agreeing_on_invented_endpoint_is_not_enough(self):
        row=offer('HLF','hlf-branch-promo');row.update(amount_max='99999',max_inclusive=True)
        pages=[dict(id='HLF',url='https://www.hlf.com.sg/promo')]
        terms=[dict(product_id=row['product_id'],page_id='HLF',locator='image.png',text='S$20,000 to < S$100,000')]
        with self.assertRaisesRegex(ValueError,'not printed'):bind_primary_terms([row],terms,pages,'llm')

    def test_bonus_campaign_must_not_supply_base_campaign_bounds_or_dates(self):
        row=offer('CIMB','cimb-wwfd-online');row.update(valid_from=None,valid_to=None,amount_max=None,fresh_funds='unknown')
        pages=[dict(id='bonus',url='https://www.cimb.com.sg/wwfd-i-promo.pdf'),dict(id='base',url='https://www.cimb.com.sg/tnc-wwfd-2026.pdf')]
        terms=[dict(product_id=row['product_id'],page_id='bonus',locator='bonus.png',text='valid from 1 September 2026 to 30 September 2026 maximum of S$200,000 per placement'),
               dict(product_id=row['product_id'],page_id='base',locator='base.png',text='valid from 21 September 2026 to 30 September 2026 maximum of S$1,000,000 per placement')]
        bind_primary_terms([row],terms,pages,'llm')
        self.assertEqual(row['valid_from'],'2026-09-21');self.assertEqual(row['amount_max'],'1000000')

    def test_missing_or_changed_tier_blocks_whole_product_group(self):
        a=offer();b=offer(audience='premier',rate='2.0');run=text_run([a,b])
        run['llm']['coverage_complete']=False
        good,bad=matched_offers(run);self.assertEqual(good,[]);self.assertEqual(len(bad),1)
        run['llm']['coverage_complete']=True;self.assertEqual(len(matched_offers(run)[0]),2)
        run['llm']['offers'][1]['evidence'][0]['quote']='invented'
        self.assertEqual(matched_offers(run)[0],[])

    def test_duplicate_tiers_do_not_pass_the_set_comparison(self):
        a=offer();run=text_run([a,a])
        self.assertEqual(matched_offers(run)[0],[])

    def test_explicit_welcome_minimum_maximum_include_endpoints(self):
        row=offer('CIMB','cimb-preferred-welcome');row['max_inclusive']=False
        terms=[dict(product_id=row['product_id'],page_id='welcome',locator='welcome.png',text='Minimum S$10,000 Maximum S$250,000 New-to-Preferred customers')]
        bind_primary_terms([row],terms,[dict(id='welcome',url='https://www.cimbpreferred.com.sg/ntp-fd.pdf')],'llm')
        self.assertEqual((row['amount_min'],row['amount_max'],row['min_inclusive'],row['max_inclusive']),('10000','250000',True,True))
        self.assertEqual(row['channel'],'unknown')

    def test_compound_or_ambiguous_rates_rejected(self):
        for value in ['1.7% / 1.8%','up to 1.8%','1.8% cashback','NaN']:
            with self.assertRaises(ValueError):rate_value(value)


class CimbTermsDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.bonus_url = 'https://www.cimb.com.sg/promotions/wwfd-i-promo.pdf'
        self.wwfd_terms = 'https://www.cimb.com.sg/accounts/tnc-wwfd-2026.pdf'
        self.links = {
            'RHB': ['https://www.rhbgroup.com.sg/dam/jcr:terms/Fixed%20Deposit.pdf'],
            'CIMB-product': ['https://www.cimb.com.sg/accounts/tnc-sgfd-2026.pdf', self.bonus_url],
            'CIMB-wwfd': [self.wwfd_terms],
            'CIMB-preferred': ['https://www.cimbpreferred.com.sg/promotions/ntp-fd.pdf'],
        }

    def sources(self):
        def load(path):
            if path == 'config/project.local.json':
                return {'models': {}}
            return {'links': [{'url': url} for url in self.links[Path(path).parent.name]]}

        origins = {
            'RHB': 'https://www.rhbgroup.com.sg/rates',
            'CIMB': 'https://www.cimb.com.sg/rates',
            'HLF': 'https://www.hlf.com.sg/rates',
        }
        with (
            patch('scripts.run_three_bank_pilot.load', side_effect=load),
            patch('scripts.run_three_bank_pilot.bank_link', side_effect=lambda links, bank, *_: {'url': origins[bank]}),
            patch('market_rates.table_validation.sha', return_value='fixture'),
        ):
            config = config_for('links.xlsx')
        return {source['id']: source for source in config['sources']}

    def test_expired_bonus_left_on_other_product_page_does_not_block_capture(self):
        sources = self.sources()
        self.assertNotIn('wwfd-i-promo.pdf', sources)
        self.assertEqual(sources['tnc-wwfd-2026.pdf']['urls'], [self.wwfd_terms])
        self.assertEqual(sources['tnc-wwfd-2026.pdf']['product_ids'], ['cimb-wwfd-online'])

    def test_bonus_link_from_wwfd_page_keeps_separate_terms_role(self):
        self.links['CIMB-wwfd'].extend([self.bonus_url, self.bonus_url])
        bonus = self.sources()['wwfd-i-promo.pdf']
        self.assertEqual(bonus['urls'], [self.bonus_url])
        self.assertEqual(bonus['product_ids'], ['cimb-wwfd-online'])
        self.assertEqual(bonus['terms_role'], 'bonus')

    def test_required_primary_terms_still_fail_when_missing(self):
        self.links['CIMB-wwfd'].clear()
        with self.assertRaisesRegex(ValueError, 'Missing official discovered link: tnc-wwfd-2026'):
            self.sources()

    def test_conflicting_bonus_links_still_require_review(self):
        self.links['CIMB-wwfd'].extend([
            self.bonus_url, 'https://www.cimb.com.sg/other/wwfd-i-promo.pdf',
        ])
        with self.assertRaisesRegex(ValueError, 'Ambiguous campaign links require review: wwfd-i-promo'):
            self.sources()


if __name__=='__main__':unittest.main()
