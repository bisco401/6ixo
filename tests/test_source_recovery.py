import importlib.util
import json
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location('recovery',Path(__file__).resolve().parents[1]/'scripts/recover-source-listings.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


class RecoveryTests(unittest.TestCase):
    def test_renamed_urls_cannot_bypass_existing_source_holds(self):
        self.assertTrue(module.blocked_source('https://www.craigslist.org/view/d/new-title/abc123',{'craigslist.org/view/d/old-title/abc123'}))
        self.assertTrue(module.blocked_source('https://www.craigslist.org/view/d/new-title/aBc_XY9',{'craigslist.org/view/d/old-title/abc_xy9'}))
        self.assertTrue(module.blocked_source('https://www.korrectcars.com/cars/2021-toyota-kc42',{'korrectcars.com/cars/2021-toyota'}))
        self.assertFalse(module.blocked_source('https://www.craigslist.org/view/d/new-title/xyz987',{'craigslist.org/view/d/old-title/abc123'}))

    def fixture(self):
        old='https://www.craigslist.org/view/d/hollywood-old-car/abc123'
        new='https://www.craigslist.org/view/d/hollywood-current-car/abc123'
        title='2022 HYUNDAI PALISADE $2K DOWN'
        product={'@type':'Product','name':title,'image':['https://images.craigslist.org/own_600x450.jpg'],
                 'offers':{'price':2000,'availableAtOrFrom':{'address':{'addressLocality':'Hollywood','addressRegion':'FL'}}}}
        body=f'<link rel="canonical" href="{new}"><h1><span id="titletextonly">{title}</span></h1><section id="postingbody">CALL 954 297 7317. CASH PRICE __ $16,400</section><p>post id: 7998175353</p><script type="application/ld+json">{json.dumps(product)}</script>'
        row={'source_url':old,'title':'Old car','app_category':'vehicles','app_subcategory':'vehicles','attributes':'{}'}
        return row,new,body

    def test_changed_ad_retains_token_and_requalifies_all_current_fields(self):
        row,new,body=self.fixture();fresh=module.recover(row,body,row['source_url'],'2026-12-10T05:00:00Z')
        self.assertEqual(fresh['source_url'],new);self.assertEqual(fresh['phone'],'+19542977317')
        self.assertEqual(fresh['price_value'],'16400');self.assertEqual(fresh['city'],'Hollywood')
        attrs=json.loads(fresh['attributes']);self.assertEqual(attrs['publicPostingId'],'7998175353')
        self.assertEqual(attrs['sourceAdvertisedDownPayment'],'2000');self.assertEqual(attrs['listingIdentity']['sourceUrl'],new)

    def test_unrelated_canonical_or_missing_public_phone_is_not_accepted(self):
        row,new,body=self.fixture()
        for altered in [body.replace('abc123','different'),body.replace('CALL 954 297 7317.',''),body.replace('post id: 7998175353','')]:
            with self.assertRaises(ValueError):module.recover(row,altered,row['source_url'],'2026-12-10T05:00:00Z')
        row['attributes']=json.dumps({'publicPostingId':'7990000000'})
        with self.assertRaises(ValueError):module.recover(row,body,row['source_url'],'2026-12-10T05:00:00Z')

    def test_down_payment_without_cash_price_does_not_become_full_sale_price(self):
        row,new,body=self.fixture();fresh=module.recover(row,body.replace('CASH PRICE __ $16,400',''),row['source_url'],'2026-12-10T05:00:00Z')
        self.assertEqual(fresh['price_value'],'');self.assertEqual(fresh['price_text'],'Contact seller')


if __name__=='__main__':unittest.main()
