import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

spec = importlib.util.spec_from_file_location('guyana', Path(__file__).resolve().parents[1] / 'guyana_marketplace_scrape.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class GuyanaFailureIsolationTests(unittest.TestCase):
    def product_page(self):
        product={'id':123,'handle':'own-tablet','title':'Galaxy Tab A11','type':'Tablets','vendor':'Samsung',
                 'description':'<table><tr><th>Physical RAM</th><td>8GB</td></tr></table>',
                 'published_at':'2026-12-01T00:00:00Z','images':['/own.jpg'],
                 'variants':[{'id':456,'title':'GRAY','available':True,'price':7990000}]}
        schema={'@type':'Product','name':product['title'],'url':'/products/own-tablet',
                'offers':[{'url':'/products/own-tablet?variant=456','availability':'https://schema.org/InStock','price':79900,'priceCurrency':'GYD'}]}
        return ('<link rel="canonical" href="https://samtronixguyana.com/products/own-tablet"><h1>Galaxy Tab A11</h1>'
                '<img alt="SAMTRONIX"><a href="tel:+5927000279">Branches in Guyana</a>'
                '<script type="application/json">'+json.dumps({'product':product})+'</script>'
                '<script type="application/ld+json">'+json.dumps(schema)+'</script>')

    def test_public_product_binds_stock_price_photo_and_phone_without_invented_city(self):
        row=module.samtronix_public_row(self.product_page(),'https://samtronixguyana.com/products/own-tablet',status='published')
        self.assertEqual((row['id'],row['phone']),('samtronix-gy-123','+5927000279'))
        self.assertEqual(float(row['price_value']),79900)
        self.assertEqual((row['city'],row['condition'],row['app_subcategory']),('','','computers_tablets'))
        self.assertEqual(row['image_urls'],'https://samtronixguyana.com/own.jpg')
        attrs=json.loads(row['attributes'])
        self.assertIn({'label':'Physical RAM','value':'8GB'},attrs['sourceSpecifications'])
        self.assertEqual(attrs['listingIdentity']['phones'],[row['phone']])

    def test_public_product_rejects_foreign_identity_unavailable_variant_and_mismatched_price(self):
        for before,after in [('href="https://samtronixguyana.com/products/own-tablet"','href="https://samtronixguyana.com/products/foreign"'),
                             ('<h1>Galaxy Tab A11</h1>','<h1>Other tablet</h1>'),('tel:+5927000279','tel:700XXXX'),
                             ('variant=456','variant=999'),('InStock','OutOfStock'),('79900,','1,'),('"GYD"','"USD"')]:
            with self.subTest(before=before),self.assertRaises(ValueError):
                module.samtronix_public_row(self.product_page().replace(before,after),'https://samtronixguyana.com/products/own-tablet',status='published')

    def test_rate_limited_catalog_uses_fresh_public_browser_discovery_only_when_configured(self):
        error=HTTPError(module.SAMTRONIX_CATALOG,429,'Rate limit',{},None)
        with patch.object(module,'request_text',side_effect=error),patch.object(module,'scrape_samtronix_browser',return_value=['verified'])as browser:
            self.assertEqual(module.scrape_samtronix(limit=10,status='published',crawl4ai_url='http://renderer/crawl'),['verified'])
            browser.assert_called_once()
        with patch.object(module,'request_text',side_effect=error),self.assertRaises(HTTPError):
            module.scrape_samtronix(limit=10,status='published')

    def test_tablets_styluses_and_watches_keep_their_actual_product_type(self):
        self.assertEqual(module.electronics_subcategory('Tablets','Samsung Galaxy Tab A11'),'computers_tablets')
        self.assertEqual(module.electronics_subcategory('Accessories','Apple Pencil'),'computers_tablets')
        self.assertEqual(module.electronics_subcategory('Smartwatches','Samsung Galaxy Watch9'),'other')
        self.assertEqual(module.electronics_subcategory('Smartphones','Samsung Galaxy A07'),'phones_accessories')

    def test_explicit_source_restriction_is_deferred_without_changing_client_identity(self):
        with patch.object(module,'urlopen')as request:
            with self.assertRaisesRegex(RuntimeError,'Source deferred'):
                module.request_text('https://www.guyanahomehub.com/properties/buy')
        request.assert_not_called()

    def test_property_photo_paths_resolve_on_the_exact_source_without_invented_fields(self):
        url = 'https://www.guyanahomehub.com/properties/own-home'
        row = module.normalize_home_hub_property({'id': 'own', 'status': 'active', 'title': 'Own home',
            'owner_whatsapp': '5926001234', 'images': ['/photos/v1/own.jpg.webp', 'https://cdn.example/own.jpg']},
            url, listing_type='for_sale', status='published')
        self.assertIsNotNone(row)
        self.assertEqual(row['image_urls'], 'https://www.guyanahomehub.com/photos/v1/own.jpg.webp|https://cdn.example/own.jpg')
        self.assertEqual(row['city'], '')
        self.assertEqual(row['condition'], '')
        self.assertEqual(row['seller'], '')

    def test_blocked_property_source_keeps_electronics_and_never_prunes(self):
        row = {'id': 'new', 'source_url': 'https://samtronixguyana.com/new', 'scraped_at': '2026-11-06'}
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / 'report.json'
            with patch('sys.argv', ['guyana', '--prune-missing', '--report', str(report)]), \
                 patch.object(module, 'SOURCE_ACCESS', {}), \
                 patch.object(module, 'scrape_samtronix', return_value=[row]), \
                 patch.object(module, 'scrape_home_hub', side_effect=HTTPError('https://source.example', 403, 'Forbidden', {}, None)), \
                 patch.object(module, 'align_rows_to_csv', side_effect=lambda path, rows: rows), \
                 patch.object(module, 'merge_csv', return_value=(1, 0)) as merge, \
                 patch.object(module, 'prune_missing_managed_rows') as prune:
                self.assertEqual(module.main(), 1)
            prune.assert_not_called()
            self.assertEqual(merge.call_args.args[1], [row])
            result = json.loads(report.read_text())
            self.assertEqual(result['inserted'], 1)
            self.assertEqual(result['failures'][0]['source'], 'Guyana Home Hub')

    def test_known_deferred_property_source_is_reported_without_losing_successful_stock(self):
        row={'id':'new','source_url':'https://samtronixguyana.com/new','scraped_at':'2026-12-13'}
        with tempfile.TemporaryDirectory() as folder:
            report=Path(folder)/'report.json'
            with patch('sys.argv',['guyana','--prune-missing','--report',str(report)]), \
                 patch.object(module,'scrape_samtronix',return_value=[row]), \
                 patch.object(module,'scrape_home_hub')as home, \
                 patch.object(module,'align_rows_to_csv',side_effect=lambda path,rows:rows), \
                 patch.object(module,'merge_csv',return_value=(1,0)), \
                 patch.object(module,'prune_missing_managed_rows')as prune:
                self.assertEqual(module.main(),0)
            home.assert_not_called();prune.assert_not_called()
            result=json.loads(report.read_text())
            self.assertEqual(result['failures'],[])
            self.assertEqual(result['deferred'][0]['source'],'Guyana Home Hub')


if __name__ == '__main__':
    unittest.main()
