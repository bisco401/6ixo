import csv
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('africa', Path(__file__).resolve().parents[1] / 'scripts/refresh-africa-dealer-listings.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
CHECKED = '2026-12-09T19:00:00Z'


class DealerTests(unittest.TestCase):
    def test_ghana_store_stock_requires_exact_gallery_and_cash_price(self):
        for sid in ('patmos', 'valmont'):
            base = m.SOURCES[sid]['base']
            path = '/p/tv.html' if sid == 'patmos' else '/p/laptop'
            url = base + path
            image = '/assets/products/tv-p12.jpg' if sid == 'patmos' else '/uploads/laptop.jpg'
            title = '55 inch TV' if sid == 'patmos' else 'Business Laptop'
            old, body = self.page(sid, image=base + image, sku='p12', offer_type='Offer',
                                  category='TVs' if sid == 'patmos' else 'laptops')
            body = body.replace(old, url).replace('Business Laptop', title).replace('"type": "Offer"', '"@type": "Offer"')
            if sid == 'patmos':
                body += f'<div class="pdp"><div class="pim"><img src="{image}?v=123" alt="{title}"></div></div><div id="ppr">GH₵ 2,500.00</div>'
            else:
                body += f'<img data-product-page-main-image src="{image}" alt="{title}"><span data-product-page-price data-product-id="p12">GH₵ 2,500</span>'
            with self.subTest(sid=sid):
                row = m.parse_html(sid, body, url, CHECKED)
                self.assertEqual(row['country'], 'Ghana')
                self.assertEqual(row['image_urls'], base + image)
                self.assertEqual(row['app_subcategory'], 'tv_video_home_theatre' if sid == 'patmos' else 'computers_tablets')
                for bad in (body.replace('2,500', '625'), body.replace('InStock', 'SoldOut'),
                            body.replace('"Offer"', '"AggregateOffer"'), body.replace('src="' + image, 'src="/other.jpg'),
                            body.replace('"sku": "p12"', '"sku": "p13"')):
                    with self.assertRaises(m.Hold):
                        m.parse_html(sid, bad, url, CHECKED)
                if sid == 'valmont':
                    with self.assertRaises(m.Hold):
                        m.parse_html(sid, body.replace(title, 'iPhone 16 Pro').replace('laptop.jpg', 'iphone-16-promax.jpg'), url, CHECKED)

    def page(self, sid='tfb', **changes):
        source = m.SOURCES[sid]
        path = '/product/laptop' if sid == 'tfb' else '/p/laptop' if sid == 'machinewura' else '/cars/toyota'
        url = source['base'] + path
        title = 'Business Laptop' if source['kind'] == 'product' else '2021 Toyota Corolla'
        p = {'@type': 'Product' if source['kind'] == 'product' else 'Car', 'name': title, 'url': url,
             'category': 'Laptops', 'image': [source['base'] + '/photos/exact.jpg'],
             'datePublished': '2026-11-04T10:00:00Z', 'vehicleModelDate': '2021',
             'mileageFromOdometer': {'value': 49000, 'unitCode': 'KMT'},
             'offers': {'price': 2500 if source['kind'] == 'product' else 1600000,
                        'url': url, 'priceCurrency': source['currency'], 'availability': 'https://schema.org/InStock',
                        'itemCondition': 'https://schema.org/NewCondition', 'seller': {'name': source['name']}}}
        for field, value in changes.items():
            if field.startswith('offer_'): p['offers'][field[6:]] = value
            else: p[field] = value
        body = f'<link rel="canonical" href="{url}"><h1>{title}</h1><a href="tel:{source["phone"]}">Call</a><footer>{source["city"]}</footer><script type="application/ld+json">{json.dumps(p)}</script><aside class="related"><img src="https://other.example/recommended.jpg"></aside>'
        return url, body

    def test_machinewura_missing_schema_photo_needs_exact_main_image(self):
        url, body = self.page('machinewura', image=None)
        photo = '<img alt="Business Laptop in Ghana - MachineWura" src="/images/laptops/laptop.png">'
        def parse(tags):
            return m.parse_html('machinewura', body + '<main>' + tags + '</main>', url, CHECKED)
        self.assertEqual(parse(photo)['image_urls'], 'https://machinewura.com/images/laptops/laptop.png')
        for tags in ['', photo * 2, photo.replace('Business Laptop', 'Other Laptop'),
                     photo.replace('laptop.png', 'related.png'), photo.replace('/images/', 'https://other.example/images/')]:
            with self.subTest(tags=tags), self.assertRaises(m.Hold):
                parse(tags)

    def test_machinewura_versioned_asset_must_match_the_full_model(self):
        url, body = self.page('machinewura', image=None)
        target = url.replace('/p/laptop', '/p/dell-xps-13')
        body = body.replace(url, target).replace('Business Laptop', 'Dell XPS 13')
        path = '/images/products/dell_xps_13_v2_1771027144592.png'
        def parse(src):
            photo = f'<main><img alt="Dell XPS 13 in Ghana - MachineWura" src="{src}"></main>'
            return m.parse_html('machinewura', body + photo, target, CHECKED)
        self.assertEqual(parse(path)['image_urls'], 'https://machinewura.com' + path)
        for wrong in ['15', '13_pro', '13_2025', '13_alt']:
            with self.subTest(model=wrong), self.assertRaises(m.Hold):
                parse(path.replace('_13_', '_' + wrong + '_'))

    def test_machinewura_exact_local_asset_instead_of_stock_metadata(self):
        url, body = self.page('machinewura', image=['https://images.unsplash.com/photo-123'],
                              sku='c741c24f-6a6d-42d1-837a-2a370d9debb0')
        def parse(slug, stem):
            target = url.replace('/p/laptop', '/p/' + slug)
            photo = f'<main><img alt="Business Laptop in Ghana - MachineWura" src="/images/products/{stem}.png"></main>'
            return m.parse_html('machinewura', body.replace(url, target) + photo, target, CHECKED)
        for slug, stem in [('laptop-c741c2', 'laptop'), ('laptop-m4-pro', 'laptop-m4pro')]:
            self.assertEqual(parse(slug, stem)['image_urls'], f'https://machinewura.com/images/products/{stem}.png')
        for slug, stem in [('laptop-c741c3', 'laptop'), ('laptop-m4-pro', 'laptop-m3pro'),
                           ('laptop-c741c2', 'laptop-pro'), ('laptop-m4-pro', 'laptop-m4')]:
            with self.assertRaises(m.Hold):
                parse(slug, stem)

    def test_machinewura_short_accessory_name_needs_matching_product_panel(self):
        sku = '12345678-0000-0000-0000-000000000044'
        slug = 'k9-wireless-microphone'
        name = 'K9 Wireless Microphone'
        url, body = self.page('machinewura', image=None, sku=sku, category='Creators')
        target = url.replace('/p/laptop', '/p/' + slug)
        src = '/images/products/k9-microphone.png'
        body = body.replace(url, target).replace('Business Laptop', name)
        record = dict(id=sku, slug=slug, name=name, category='Creators', image_url=src,
                      images=[src], stock=3, price=2500, is_on_sale=False)

        def parse(repeat=1, **changes):
            item = dict(record, **changes)
            component = json.dumps(dict(slug=slug, product=item), separators=(',', ':'))
            payload = json.dumps([1, '14:["$","$L1f",null,' + component + ']'])
            page = body + f'<main><img alt="{name} in Ghana - MachineWura" src="{src}"></main>'
            page += f'<script>self.__next_f.push({payload})</script>' * repeat
            return m.parse_html('machinewura', page, target, CHECKED)

        self.assertEqual(parse()['image_urls'], 'https://machinewura.com' + src)
        for change in [dict(repeat=0), dict(repeat=2), dict(id='other'), dict(slug='other'),
                       dict(name='K8 microphone'), dict(category='Other'), dict(stock=0),
                       dict(price=5), dict(is_on_sale=True), dict(images=['/other.png']),
                       dict(image_url='/images/products/k8-microphone.png')]:
            with self.subTest(change=change), self.assertRaises(m.Hold):
                parse(**change)

    def test_machinewura_product_routing(self):
        url, body = self.page('machinewura')
        for name, route in [('Wireless RGB Gaming Headset', ('electronics', 'audio_headphones')),
                            ('Digital Wrist Blood Pressure Monitor', ('other', 'miscellaneous'))]:
            row = m.parse_html('machinewura', body.replace('Business Laptop', name), url, CHECKED)
            self.assertEqual((row['app_category'], row['app_subcategory']), route)

    def test_all_structured_sources_bind_photo_phone_price_city_and_date(self):
        for sid in ['tfb', 'machinewura', 'carnation', 'hive']:
            with self.subTest(source=sid):
                url, body = self.page(sid)
                row = m.parse_html(sid, body, url, CHECKED)
                self.assertEqual(row['phone'], m.SOURCES[sid]['phone'])
                self.assertEqual(row['country'], m.SOURCES[sid]['country'])
                self.assertEqual(row['scraped_at'], '2026-11-04T10:00:00Z')
                proof = json.loads(row['attributes'])['listingIdentity']
                self.assertEqual(proof['images'], [m.SOURCES[sid]['base'] + '/photos/exact.jpg'])
                self.assertEqual(proof['sourceUrl'], url)
                self.assertEqual(proof['title'], row['title'])
                if sid == 'hive': self.assertEqual(row['condition'], '')

    def test_hive_yearless_heading_uses_same_exact_offer(self):
        url, body = self.page('hive')
        body = body.replace('<h1>2021 Toyota Corolla</h1>', '<h1>Toyota Corolla</h1>')
        self.assertEqual(m.parse_html('hive', body, url, CHECKED)['title'], '2021 Toyota Corolla')

    def test_bad_identity_contact_currency_and_seller_fail_closed(self):
        for changes in [dict(url='https://elsewhere.example/item'), dict(name='Unrelated laptop'),
                        dict(offer_url='https://elsewhere.example/item'), dict(offer_priceCurrency='USD'),
                        dict(offer_seller={'name': 'Different seller'})]:
            url, body = self.page(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError): m.parse_html('tfb', body, url, CHECKED)
        url, body = self.page()
        for bad in [body.replace('tel:+233505663141', 'tel:+233000000000'), body.replace('Accra', 'Kumasi'),
                    body.replace(f'href="{url}"', 'href="https://example.com/other"')]:
            with self.assertRaises(ValueError): m.parse_html('tfb', bad, url, CHECKED)

    def test_hive_keeps_exact_about_description_and_explicit_engine_units(self):
        url, body = self.page('hive', description='Generic schema summary')
        own = '2021 Toyota Corolla. Notable features: 1500cc petrol engine. ' + 'Source feature. ' * 90
        body += '<section><h2>About this 2021 Toyota Corolla</h2><div><p>' + own + '</p></div></section>'
        body += '<aside class="related"><h2>About this 2023 Different Car</h2><p>3000cc unrelated vehicle</p></aside>'
        row = m.parse_html('hive', body, url, CHECKED)
        attrs = json.loads(row['attributes'])
        self.assertTrue(row['description'].startswith('2021 Toyota Corolla. Notable features:'))
        self.assertLessEqual(len(row['description']), 1000)
        self.assertEqual(attrs['sourceDescriptionFull'], own.strip())
        self.assertEqual(attrs['engineCc'], 1500)
        self.assertNotIn('unrelated', attrs['sourceDescriptionFull'])
        comma_row = m.parse_html('hive', body.replace('1500cc', '3,000 cc'), url, CHECKED)
        self.assertEqual(json.loads(comma_row['attributes'])['engineCc'], 3000)
        conflicting = m.parse_html('hive', body.replace('1500cc', '1500cc or 2000cc'), url, CHECKED)
        self.assertNotIn('engineCc', json.loads(conflicting['attributes']))
        _, unrelated = self.page('hive', description='Generic schema summary')
        unrelated += '<aside><h2>About this 2023 Different Car</h2><p>3000cc unrelated vehicle</p></aside>'
        attrs = json.loads(m.parse_html('hive', unrelated, url, CHECKED)['attributes'])
        self.assertNotIn('sourceDescriptionFull', attrs)

    def test_hours_belong_to_verified_public_dealer_identity(self):
        url, body = self.page('hive')
        source = m.SOURCES['hive']
        hours = [{'dayOfWeek': ['Monday', 'Tuesday'], 'opens': '08:00', 'closes': '18:00'}]
        dealer = {'@type': 'AutoDealer', 'url': source['base'], 'name': source['name'],
                  'telephone': source['phone'], 'openingHoursSpecification': hours}
        for name, expected in [(source['name'], True), ('Unrelated recommendation seller', False)]:
            dealer['name'] = name
            row = m.parse_html('hive', body + '<script type="application/ld+json">' + json.dumps(dealer) + '</script>', url, CHECKED)
            attrs = json.loads(row['attributes'])
            self.assertEqual(bool(attrs.get('contactHours')), expected)
            if expected:
                self.assertEqual(attrs['sourceOpeningHours'], hours)
                self.assertEqual(attrs['contactHours'], 'Monday, Tuesday: 08:00–18:00')

    def test_missing_placeholder_generated_and_related_only_galleries_are_held(self):
        for images in [[], ['https://example.com/placeholder.jpg'], ['https://example.com/generated_image.png']]:
            url, body = self.page(image=images)
            with self.assertRaises(m.Hold): m.parse_html('tfb', body, url, CHECKED)

    def test_sold_preorder_zero_nan_and_suspicious_car_prices_are_held(self):
        for changes in [dict(offer_availability='https://schema.org/SoldOut'), dict(offer_availability='https://schema.org/PreOrder'),
                        dict(offer_price=0), dict(offer_price='NaN')]:
            url, body = self.page(**changes)
            with self.assertRaises(m.Hold): m.parse_html('tfb', body, url, CHECKED)
        url, body = self.page('hive', offer_price=62000)
        with self.assertRaises(m.Hold): m.parse_html('hive', body, url, CHECKED)

    def eba(self):
        return ({'id': 147, 'brand': 'Toyota', 'model': 'Highlander', 'year': 2021, 'price': 390000,
                 'mileage': 182499, 'location': 'Accra', 'status': 'Available', 'created_at': '2026-09-24T19:47:27',
                 'images': [{'url': '/uploads/car/own.jpg', 'sort_order': 0}]},
                {'brand_name': 'EBA Motors', 'phone': '+233 540607221', 'address': 'Dansoman, Accra, Ghana'},
                'https://www.ebamotor.com/vehicle/147')

    def test_eba_public_api_matches_id_location_contact_and_source_date(self):
        p, config, url = self.eba()
        row = m.parse_eba(p, config, url, CHECKED)
        self.assertEqual(row['title'], '2021 Toyota Highlander')
        self.assertEqual(row['mileage_km'], '182499')
        self.assertEqual(row['scraped_at'], p['created_at'])
        self.assertEqual(row['image_urls'], 'https://www.ebamotor.com/uploads/car/own.jpg')
        for field, value in [('id', 999), ('location', 'Kumasi'), ('status', 'Sold'), ('images', [{'url': 'https://other.example/car.jpg'}])]:
            with self.subTest(field=field), self.assertRaises(ValueError): m.parse_eba({**p, field: value}, config, url, CHECKED)
        with self.assertRaises(ValueError): m.parse_eba(p, {**config, 'phone': ''}, url, CHECKED)

    def test_carnation_retains_first_listing_date_instead_of_price_change_date(self):
        url, body = self.page('carnation', datePublished='')
        row = m.parse_html('carnation', body + '<p>First listed at KES 1,400,000 on 20 Nov 2026. Changed on 9 Dec 2026.</p>', url, CHECKED)
        self.assertTrue(row['scraped_at'].startswith('2026-11-20'))

    def test_eba_retains_literal_engine_description_without_guessing_missing_values(self):
        product, config, url = self.eba()
        supplied = '1.8L Plug-in Hybrid'
        features = 'Double Cab, Four-Door Cabin, Touchscreen Infotainment'
        row = m.parse_eba({**product, 'engine_size': supplied, 'features': features}, config, url, CHECKED)
        attrs = json.loads(row['attributes'])
        self.assertEqual(attrs['engineText'], supplied)
        self.assertIn({'label': 'Engine', 'value': supplied}, attrs['sourceSpecifications'])
        self.assertEqual(attrs['sourceFeatureStatement'], features)
        self.assertIn({'label': 'Features (source)', 'value': features}, attrs['sourceSpecifications'])
        for missing in (None, ''):
            attrs = json.loads(m.parse_eba({**product, 'engine_size': missing}, config, url, CHECKED)['attributes'])
            self.assertNotIn('engineText', attrs)
            self.assertNotIn('sourceFeatureStatement', attrs)
            self.assertFalse(any(fact.get('label') == 'Engine' for fact in attrs.get('sourceSpecifications', [])))

    def test_future_dates_are_not_published_as_new_source_dates(self):
        url, body = self.page(datePublished='2099-01-01')
        row = m.parse_html('tfb', body, url, CHECKED)
        self.assertEqual(row['scraped_at'], CHECKED)
        self.assertEqual(json.loads(row['attributes'])['sourcePostedAt'], '')

    def test_repeat_imports_dont_duplicate_redate_or_clear_holds(self):
        url, body = self.page()
        row = m.parse_html('tfb', body, url, CHECKED)
        held = {**row, 'source_url': url + '-held', 'status': 'rejected', 'sync_visibility': 'foreign_gallery'}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'feed.csv'
            with path.open('w') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(row)); writer.writeheader(); writer.writerow(held)
            self.assertEqual(m.refresh.merge(path, [row], new_only=True)['new'], 1)
            self.assertEqual(m.refresh.merge(path, [{**row, 'scraped_at': CHECKED}, {**held, 'status': 'published'}], new_only=True)['new'], 0)
            with path.open() as handle: saved = list(csv.DictReader(handle))
            self.assertEqual(saved[0]['status'], 'rejected')
            self.assertEqual(saved[1]['scraped_at'], row['scraped_at'])

    def test_new_only_discovery_skips_known_aliases_and_tombstones(self):
        source = m.SOURCES['tfb']; url, body = self.page()
        sitemap = f'<urlset><url><loc>{url}</loc></url><url><loc>{url}-sold</loc></url></urlset>'
        fetched = []
        def fetch(u): fetched.append(u); return sitemap
        rows, report = m.run('tfb', fetch, None, {m.key(url.replace('www.', ''))}, {m.key(url+'-sold')}, CHECKED)
        self.assertEqual(rows, [])
        self.assertEqual(report['checked'], 0)
        self.assertEqual(fetched, [source['base'] + source['sitemap']])

    def test_source_outage_records_error_not_sold_or_deletion(self):
        url, body = self.page()
        def fetch(u):
            if u.endswith('sitemap.xml'): return f'<urlset><url><loc>{url}</loc></url></urlset>'
            raise m.requests.ConnectionError('temporarily offline')
        rows, report = m.run('tfb', fetch, None, set(), set(), CHECKED)
        self.assertEqual(rows, [])
        self.assertEqual(report['errors'], 1)
        self.assertEqual(report['issues'][0]['kind'], 'error')

    def test_partial_photo_failure_retains_only_working_identity_bound_photos(self):
        url, body = self.page(image=['https://img.example/good.jpg', 'https://img.example/missing.jpg'])
        row = m.parse_html('tfb', body, url, CHECKED)
        class Response:
            headers = {'Content-Type': 'image/jpeg'}
            def __init__(self, status): self.status_code = status
            def __enter__(self): return self
            def __exit__(self, *args): pass
        with patch.object(m.time, 'sleep'):
            row = m.verified_photos(row, lambda u, **kw: Response(200 if 'good' in u else 404))
        self.assertEqual(row['image_urls'], 'https://img.example/good.jpg')
        self.assertEqual(json.loads(row['attributes'])['listingIdentity']['images'], ['https://img.example/good.jpg'])

    def test_eba_availability_uses_exact_public_api_and_preserves_unknowns(self):
        a = m.refresh.availability
        row = {'source_url': 'https://www.ebamotor.com/vehicle/147', 'title': '2021 Toyota Highlander'}
        api = a.availability_request_url(row['source_url'])
        self.assertEqual(api, 'https://www.ebamotor.com/api/public/vehicles/147')
        for stock, expected in [('Available', 'active'), ('Sold', 'sold'), ('Unavailable', 'unavailable'), ('Reserved', 'unknown'), ('Mystery', 'unknown')]:
            self.assertEqual(a.classify(row, 200, json.dumps({'id':147,'status':stock}), api)[0], expected)
        self.assertEqual(a.classify(row, 200, json.dumps({'id':999,'status':'Sold'}), api)[0], 'unknown')
        self.assertEqual(a.classify(row, 503, '{}', api)[0], 'unknown')
        self.assertEqual(a.classify(row, 404, '<h1>Access denied</h1>', api)[0], 'unknown')
        self.assertEqual(a.classify(row, 404, '{"detail":"Vehicle not found"}', api)[0], 'gone')


if __name__ == '__main__': unittest.main()
