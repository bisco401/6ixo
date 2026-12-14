import importlib.util
import json
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('china', Path(__file__).resolve().parents[1] / 'scripts/refresh-china-supplier-listings.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class ChinaSupplierTests(unittest.TestCase):
    url = 'https://supplier.example/product/office-desk/'
    base = {'source_site': 'Supplier', 'seller': 'Furniture Supplier', 'city': 'Foshan',
            'phone': '+8675728827856', 'app_category': 'other', 'app_subcategory': 'furniture_home_decor',
            'attributes': '{"supplierWhatsapp":"+8611111111111"}'}

    def page(self, product_url=None, stock='InStock', contact=True):
        entity = {'@type': 'Product', 'name': 'Office desk', 'url': product_url or self.url,
                  'image': ['https://supplier.example/media/own.jpg'],
                  'offers': {'availability': 'https://schema.org/' + stock}}
        return '<link rel="canonical" href="'+self.url+'"><h1>Office desk</h1>' + (
            '<a href="tel:+8675728827856">Call our office</a>' if contact else '') + (
            '<script type="application/ld+json">'+json.dumps(entity)+'</script><div class="related"><img src="https://supplier.example/foreign.jpg"></div>')

    def test_discovery_excludes_articles_before_limiting_new_products(self):
        host = 'www.sinovcleglobal.com'
        paths = ['/product/verified-vehicle']
        self.assertTrue(module.product_url('https://' + host + '/product/new-vehicle', host, paths))
        self.assertFalse(module.product_url('https://' + host + '/press-release/our-new-car-factory-news', host, paths))
        self.assertFalse(module.product_url('https://' + host + '/official-partner-brands-trusted-car-export-partnerships', host, paths))
        self.assertTrue(module.product_url('https://www.oneday-global.com/new-magnetic-power-bank.html', 'www.oneday-global.com', ['/existing-power-bank.html']))

    def test_exact_product_contact_gallery_and_quote_are_verified(self):
        row = module.parse_product(self.page(), self.url, self.base, '2026-11-06T06:00:00Z')
        self.assertEqual(row['country'], 'China')
        self.assertEqual(row['image_urls'], 'https://supplier.example/media/own.jpg')
        self.assertEqual(row['phone'], self.base['phone'])
        self.assertEqual(row['price_value'], '')
        self.assertEqual(row['price_text'], 'Contact supplier for price')
        self.assertNotIn('supplierWhatsapp', json.loads(row['attributes']))

    def test_sold_foreign_and_uncontactable_products_do_not_publish(self):
        for page in [self.page(stock='SoldOut'), self.page(product_url='https://supplier.example/product/other/'), self.page(contact=False)]:
            with self.assertRaises(ValueError):
                module.parse_product(page, self.url, self.base, '2026-11-06T06:00:00Z')

    def test_public_contact_page_can_verify_the_supplier_phone(self):
        row = module.parse_product(self.page(contact=False), self.url, self.base, '2026-11-06T06:00:00Z',
                                   '<p>Business phone: +86 757 2882 7856</p>')
        self.assertEqual(row['phone'], self.base['phone'])

    def test_dedicated_product_titles_ignore_marketing_headings(self):
        for host, heading, gallery in [
            ('d-wireless.com', '<h3 class="product_title entry-title">Office desk</h3>',
             '<div class="woocommerce-product-gallery"><img data-large_image="/own.jpg"></div>'),
            ('www.yanxicosmetics.com', '<h1 class="product_h1">Office desk</h1>',
             '<a class="example-image-link" href="/own.jpg"></a>')]:
            url='https://'+host+'/product/office-desk/'
            body=self.page().replace(self.url,url).replace('<h1>Office desk</h1>',heading)
            body+='<div class="product-description"><h1>Custom wholesale supplier</h1><h1>Contact our factory</h1></div>'+gallery
            row=module.parse_product(body,url,self.base,'2026-12-14T02:00:00Z')
            self.assertEqual(row['title'],'Office desk')
            self.assertEqual(row['image_urls'],'https://'+host+'/own.jpg')
            with self.assertRaises(ValueError):
                module.parse_product(body.replace(heading,''),url,self.base,'2026-12-14T02:00:00Z')

    def test_collection_aliases_keep_the_exact_shopify_product_handle(self):
        host='www.mccosme.com'
        alias='https://'+host+'/collections/makeup/products/cream-blush?variant=123'
        self.assertEqual(module.catalogue_product_url(alias,host),'https://'+host+'/products/cream-blush')
        foreign='https://other.example/collections/makeup/products/cream-blush'
        self.assertEqual(module.catalogue_product_url(foreign,host),foreign)
        self.assertNotEqual(module.catalogue_product_url(alias.replace('cream-blush','face-serum'),host),
                            module.catalogue_product_url(alias,host))

    def test_charging_accessories_do_not_inherit_an_earbud_category(self):
        for title in ['Magnetic Power Bank', '65W GaN Charger', 'Universal Travel Adapter']:
            base={**self.base,'app_category':'electronics','app_subcategory':'audio_headphones'}
            row=module.parse_product(self.page().replace('Office desk',title),self.url,base,'today')
            self.assertEqual(row['app_subcategory'],'phones_accessories')


if __name__ == '__main__':
    unittest.main()
