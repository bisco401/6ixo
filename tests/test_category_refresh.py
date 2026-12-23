import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
import unittest
import tempfile
import csv
from unittest.mock import patch,MagicMock

spec = importlib.util.spec_from_file_location('categories', Path(__file__).resolve().parents[1] / 'scripts/refresh-category-listings.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CategorySourceTests(unittest.TestCase):
    checked = '2026-11-06T09:00:00Z'

    def test_refresh_existing_updates_verified_contact_without_duplicating_saved_property(self):
        source=module.SOURCES['juha_sales'];url='https://www.juhaproperties.com/property/own/'
        agency={'@type':'RealEstateAgent','name':source['name'],'url':'https://www.juhaproperties.com/',
                'telephone':'+256703111793','address':{'addressCountry':'UG','addressLocality':'Kampala'}}
        contact='<p>Kampala</p><a href="tel:+256703111793">Call</a><script type="application/ld+json">'+json.dumps(agency)+'</script>'
        def get(target,**kwargs):
            text=contact if target==source['contact'] else '<a href="'+url+'">Own property</a>'
            response=MagicMock(status_code=200,url=target,text=text)
            response.__enter__.return_value=response
            return response
        with tempfile.TemporaryDirectory()as folder:
            root=Path(folder);(root/'data').mkdir();feed=root/'data/scraped-listings.csv'
            old={'id':'saved','source_url':url,'status':'published','title':'Own property','phone':source['phone']}
            with feed.open('w')as handle:
                writer=csv.DictWriter(handle,fieldnames=list(old));writer.writeheader();writer.writerow(old)
            (root/'data/listing-availability.json').write_text('{"listings":{}}')
            refreshed={**old,'id':'new-parser-id','phone':'+256703111793',
                       'image_urls':'https://www.juhaproperties.com/uploads/properties/own.jpg',
                       'app_category':'real_estate','app_subcategory':'for_sale',
                       'attributes':json.dumps({'listingIdentity':{'sourceUrl':url}})}
            report=root/'report.json'
            with patch.object(module,'ROOT',root),patch.object(module.availability,'FEEDS',['data/scraped-listings.csv']),\
                 patch.object(module.requests,'get',side_effect=get),patch.object(module.time,'sleep'),\
                 patch.object(module,'parse_property',return_value=refreshed)as parse,\
                 patch.object(module.availability,'classify',return_value=('active','Current exact property')),\
                 patch.object(module.refresh,'image_response_is_usable',return_value=True),\
                 patch('sys.argv',['refresh','--sources','juha_sales','--refresh-existing','--report',str(report)]):
                module.main()
            self.assertEqual(parse.call_args.kwargs['public_phone'],'+256703111793')
            with feed.open()as handle:rows=list(csv.DictReader(handle))
            self.assertEqual(len(rows),1);self.assertEqual((rows[0]['id'],rows[0]['phone']),('saved','+256703111793'))
            state=json.loads(report.read_text());self.assertEqual(state['sources']['juha_sales']['new'],0)
            self.assertEqual(state['sources']['juha_sales']['recheckedExisting'],1)

    def test_changed_property_phone_requires_exact_agency_and_public_contact(self):
        source=module.SOURCES['juha_rentals']
        agency={'@type':'RealEstateAgent','name':'Juha Properties','url':'https://www.juhaproperties.com/',
                'telephone':'+256703111793','address':{'addressCountry':'UG','addressLocality':'Kampala'}}
        def page(entity, visible='+256703111793'):
            return '<p>Kampala</p><a href="tel:'+visible+'">Call</a><script type="application/ld+json">'+json.dumps(entity)+'</script>'
        self.assertEqual(module.contact(source,page(agency)),'+256703111793')
        for invalid in [page({**agency,'name':'Unrelated agent'}),
                        page({**agency,'url':'https://other.example/'}),
                        page({**agency,'address':{'addressCountry':'KE','addressLocality':'Kampala'}}),
                        page(agency,'+256755555555')]:
            with self.assertRaises(ValueError):module.contact(source,invalid)

    def test_legacy_exports_cannot_start_competing_schedules(self):
        for path in (module.ROOT / 'automations/n8n').glob('*.json'):
            workflow = json.loads(path.read_text())
            for node in workflow.get('nodes', []):
                if node.get('type') == 'n8n-nodes-base.scheduleTrigger':
                    self.assertTrue(node.get('disabled'), path.name)
                    self.assertFalse(workflow.get('active'), path.name)

    def product(self, state='InStock', foreign=False):
        url = 'https://kriselectronics.com/product/hisense-refrigerator/'
        product = {'@type': 'Product', '@id': url + '#product', 'name': 'Hisense Refrigerator',
                   'image': [{'url': 'https://kriselectronics.com/own.jpg'}],
                   'offers': {'url': url + ('other/' if foreign else ''), 'price': 355000,
                              'priceCurrency': 'NGN', 'availability': 'https://schema.org/' + state}}
        return url, f'<link rel="canonical" href="{url}"><h1>Hisense Refrigerator</h1><script type="application/ld+json">{json.dumps(product)}</script><div class="related"><img src="other.jpg"></div>'

    def job(self, closing='2026-12-01', location='London', salary=True, foreign=False):
        url = 'https://www.twrecruitment.com/jobs/123-science-technician'
        job = {'@type': 'JobPosting', 'url': url + ('other' if foreign else ''), 'title': 'Science Technician',
               'image': 'https://www.twrecruitment.com/science.jpg', 'validThrough': closing, 'datePosted': '2026-11-05T12:00:00Z', 'employmentType': 'TEMPORARY',
               'jobLocation': {'address': {'addressCountry': 'GB', 'addressLocality': location}},
               'hiringOrganization': {'name': 'Tradewind Recruitment', 'logo': 'https://www.twrecruitment.com/own-logo.jpg'}}
        if salary:
            job['baseSalary'] = {'currency': 'GBP', 'value': {'minValue': 95, 'maxValue': 110, 'unitText': 'DAY'}}
        return url, f'<link rel="canonical" href="{url}"><h1>Science Technician</h1><script type="application/ld+json">{json.dumps(job)}</script>'

    def test_exact_product_and_appliance_routing(self):
        url, body = self.product()
        row = module.parse_product('kris', body, url, self.checked)
        self.assertEqual((row['app_category'], row['app_subcategory']), ('other', 'appliances'))
        self.assertEqual(row['image_urls'], 'https://kriselectronics.com/own.jpg')
        self.assertEqual((row['price_value'], row['currency']), ('355000', 'NGN'))
        self.assertEqual(module.product_category('Hisense 43 inch TV'), ('electronics', 'tv_video_home_theatre'))
        self.assertEqual(module.product_category('Hisense 1.5HP Inverter Split Air Conditioner'), ('other', 'appliances'))

    def test_rejects_sold_and_foreign_offers(self):
        for url, body in [self.product('SoldOut'), self.product(foreign=True)]:
            with self.assertRaises(ValueError):
                module.parse_product('kris', body, url, self.checked)

    def test_product_name_normalizes_quotes_and_repeated_html_entities(self):
        self.assertEqual(module.name_tokens('Hisense 43” TV'), module.name_tokens("Hisense 43'' TV"))
        self.assertEqual(module.name_tokens('Headset &amp;amp; Mic'), module.name_tokens('Headset & Mic'))

    def test_variant_availability_uses_only_this_product(self):
        url = 'https://fonavia.co.uk/products/charger'
        product = {'@type': 'ProductGroup', '@id': url+'#product', 'name': 'USB Charger', 'hasVariant': [
            {'offers': {'url': url+'?variant=1', 'availability': 'https://schema.org/OutOfStock'}},
            {'offers': {'url': url+'?variant=2', 'availability': 'https://schema.org/InStock'}}]}
        body = f'<h1>USB Charger</h1><script type="application/ld+json">{json.dumps(product)}</script>'
        row = {'source_url': url, 'title': 'USB Charger'}
        self.assertEqual(module.availability.classify(row, 200, body, url)[0], 'active')
        self.assertEqual(module.availability.classify(row, 200, body.replace('InStock', 'OutOfStock'), url)[0], 'unavailable')

    def test_current_sale_price_and_own_woocommerce_gallery(self):
        url = 'https://www.products4u.co.za/product/washer/'
        body = f'''<link rel="canonical" href="{url}"><div data-elementor-type="product" class="type-product instock">
            <h1 class="product_title">Samsung Washer</h1><div class="elementor-widget-woocommerce-product-price"><p class="price">
            <del><span class="amount">R6,799.00</span></del><ins><span class="amount">R4,999.00</span></ins></p></div>
            <div class="woocommerce-product-gallery__image"><a href="https://www.products4u.co.za/own.jpg"></a></div></div>
            <div class="related"><span class="price">R99</span><img src="other.jpg"></div>'''
        row = module.parse_product('products4u', body, url, self.checked)
        self.assertEqual(row['price_value'], '4999.00')
        self.assertEqual(row['image_urls'], 'https://www.products4u.co.za/own.jpg')
        state, _ = module.availability.classify(row, 200, body.replace('instock', 'outofstock'), url)
        self.assertEqual(state, 'unavailable')

    def test_kampala_property_requires_exact_available_monthly_offer(self):
        url = 'https://www.juhaproperties.com/property/own/'
        image = 'https://www.juhaproperties.com/uploads/properties/own.webp'
        title = 'Apartment for Rent in Kampala'
        data = [{'@type': 'Product', 'category': 'Real Estate', 'name': title, 'image': image,
                 'offers': {'url': url, 'price': 1200, 'priceCurrency': 'USD',
                            'availability': 'https://schema.org/InStock', 'seller': {'name': 'Juha Properties'}}},
                {'@type': 'BreadcrumbList', 'itemListElement': [{'item': 'https://www.juhaproperties.com/rentals/'}]}]
        body = f'''<link rel="canonical" href="{url}"><h1>{title}</h1>
            <div id="mainPriceDisplay">$1,200</div><p class="semantic-description">Asking $1,200 per month.</p>
            <div class="gallery-container"><div class="swiper-main">
            <a data-fancybox="property-gallery" href="{image}"></a></div></div>
            <script type="application/ld+json">{json.dumps(data)}</script>'''
        row = module.parse_property('juha_rentals', body, url, self.checked)
        self.assertEqual((row['country'], row['city'], row['price_text']), ('Uganda', 'Kampala', 'USD 1,200 / month'))
        self.assertEqual(json.loads(row['attributes'])['priceTerm'], 'per_month')
        refreshed = module.parse_property('juha_rentals',body,url,self.checked,public_phone='+256703111793')
        self.assertEqual(refreshed['phone'],'+256703111793')
        for invalid in (body.replace('per month', 'per night'), body.replace('InStock', 'OutOfStock'),
                        body.replace('$1,200</div>', 'UGX 1,200</div>'), body.replace('own.webp"></a>', 'other.webp"></a>')):
            with self.assertRaises(ValueError):
                module.parse_property('juha_rentals', invalid, url, self.checked)

    def test_kampala_retailer_distinguishes_local_stock_and_special_orders(self):
        url = 'https://net-cart.com/product/own/'
        product = {'@type': 'Product', '@id': url + '#product', 'name': 'Example Smartphone',
                   'category': 'Electronics &gt; Phones', 'image': 'https://net-cart.com/own.jpg',
                   'offers': {'url': url, 'price': 250000, 'priceCurrency': 'UGX',
                              'availability': 'https://schema.org/InStock'}}
        body = f'''<link rel="canonical" href="{url}"><h1>Example Smartphone</h1>
            <span class="nc-pdp__stock nc-pdp__stock--ok">In stock · ready to ship</span>
            <script type="application/ld+json">{json.dumps(product)}</script>'''
        row = module.parse_product('netcart_kampala', body, url, self.checked)
        self.assertEqual((row['app_subcategory'], row['currency']), ('phones_accessories', 'UGX'))
        special_order = body.replace('In stock · ready to ship', 'Available to order')
        with self.assertRaises(module.SkipListing):
            module.parse_product('netcart_kampala', special_order, url, self.checked)
        self.assertEqual(module.availability.classify(row, 200, special_order, url)[0], 'unavailable')

    def test_current_property_listing_schema_binds_residence_agency_and_monthly_price(self):
        url = 'https://www.juhaproperties.com/property/own/'
        image = 'https://www.juhaproperties.com/uploads/properties/own.webp'
        title = 'Furnished Apartment for Rent in Bugolobi'
        listing = {'@type': 'RealEstateListing', 'url': url, 'name': title, 'image': image,
                   'mainEntity': {'@type': 'Apartment', 'name': title,
                                  'address': {'addressLocality': 'Bugolobi', 'addressCountry': 'UG'}},
                   'publisher': {'@type': 'RealEstateAgent', 'name': 'Juha Properties',
                                 'url': 'https://www.juhaproperties.com/'},
                   'offers': {'url': url, 'price': 2500, 'priceCurrency': 'USD',
                              'availability': 'https://schema.org/InStock',
                              'priceSpecification': {'unitText': 'month'}}}
        breadcrumbs = {'@type': 'BreadcrumbList', 'itemListElement': [
            {'item': 'https://www.juhaproperties.com/rentals/'}]}
        def document(item):
            return f'''<link rel="canonical" href="{url}"><h1>{title}</h1>
                <div id="mainPriceDisplay">$2,500 /mo</div>
                <p class="semantic-description">Apartment in Kampala.</p>
                <div class="gallery-container"><div class="swiper-main">
                <a data-fancybox="property-gallery" href="{image}"></a></div></div>
                <script type="application/ld+json">{json.dumps([item, breadcrumbs])}</script>'''
        row = module.parse_property('juha_rentals', document(listing), url, self.checked)
        self.assertEqual((row['price_value'], row['currency'], row['phone']), ('2500', 'USD', '+256772596660'))
        self.assertEqual(row['city'], 'Bugolobi')
        self.assertEqual(row['image_urls'], image)
        accommodation = {**listing, 'mainEntity': {**listing['mainEntity'], '@type': 'Accommodation'}}
        self.assertEqual(module.parse_property('juha_rentals', document(accommodation), url, self.checked)['city'], 'Bugolobi')
        starting_price = document(listing).replace(title, title + ' from $2,500')
        self.assertEqual(module.parse_property('juha_rentals', starting_price, url, self.checked)['price_text'],
                         'From USD 2,500 / month')
        for update in [
                {'url': url + 'another/'},
                {'publisher': {**listing['publisher'], 'name': 'Another agency'}},
                {'publisher': {**listing['publisher'], 'url': 'https://example.com/'}},
                {'mainEntity': {'@type': 'Apartment', 'name': 'Another residence'}},
                {'mainEntity': {**listing['mainEntity'], 'address': {'addressCountry': 'UG'}}},
                {'mainEntity': {**listing['mainEntity'], 'address': {'addressLocality': 'Nairobi', 'addressCountry': 'KE'}}},
                {'offers': {**listing['offers'], 'availability': 'https://schema.org/OutOfStock'}},
                {'offers': {**listing['offers'], 'price': 1500}},
                {'offers': {**listing['offers'], 'priceSpecification': {'unitText': 'night'}}}]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                module.parse_property('juha_rentals', document({**listing, **update}), url, self.checked)

    def test_property_sale_keeps_its_locality_and_starting_price(self):
        url = 'https://www.juhaproperties.com/property/own/'
        image = 'https://www.juhaproperties.com/uploads/properties/own.webp'
        title = 'Luxury Townhouses for Sale in Entebbe from $295,000'
        listing = {'@type': 'RealEstateListing', 'url': url, 'name': title, 'image': image,
                   'mainEntity': {'@type': 'Accommodation', 'name': title,
                                  'address': {'addressLocality': 'Entebbe', 'addressCountry': 'UG'}},
                   'publisher': {'name': 'Juha Properties', 'url': 'https://www.juhaproperties.com/'},
                   'offers': {'url': url, 'price': 295000, 'priceCurrency': 'USD',
                              'availability': 'https://schema.org/InStock'}}
        breadcrumbs = {'@type': 'BreadcrumbList', 'itemListElement': [
            {'item': 'https://www.juhaproperties.com/sales/'}]}
        def document(item):
            return f'''<link rel="canonical" href="{url}"><h1>{title}</h1>
                <div id="mainPriceDisplay">$295,000</div>
                <div class="gallery-container"><div class="swiper-main">
                <a data-fancybox="property-gallery" href="{image}"></a></div></div>
                <script type="application/ld+json">{json.dumps([item, breadcrumbs])}</script>'''
        row = module.parse_property('juha_sales', document(listing), url, self.checked)
        self.assertEqual((row['city'], row['app_subcategory'], row['price_text']),
                         ('Entebbe', 'for_sale', 'From USD 295,000'))
        self.assertIn('in Entebbe', row['description'])
        monthly_payment = {**listing, 'offers': {**listing['offers'],
                                               'priceSpecification': {'unitText': 'month'}}}
        with self.assertRaises(ValueError):
            module.parse_property('juha_sales', document(monthly_payment), url, self.checked)

    def test_job_keeps_real_pay_unit_dates_and_recruiter(self):
        url, body = self.job()
        row = module.parse_job('tradewind', body, url, self.checked)
        attrs = json.loads(row['attributes'])
        self.assertEqual((row['currency'], attrs['payUnit'], attrs['employmentType']), ('GBP', 'day', 'temporary'))
        self.assertEqual(attrs['applicationUrl'], url)
        self.assertEqual(row['scraped_at'], '2026-11-05T12:00:00Z')
        self.assertEqual(attrs['experienceLevel'], '')
        self.assertEqual(row['image_urls'], 'https://www.twrecruitment.com/science.jpg')

    def test_recruiter_branding_cannot_stand_in_for_a_vacancy_photo(self):
        url, body = self.job()
        for filename in ('own-logo.jpg', 'images/og-image.jpg'):
            with self.assertRaises(module.SkipListing):
                module.parse_job('tradewind', body.replace('science.jpg', filename), url, self.checked)

    def test_missing_salary_is_not_invented(self):
        url, body = self.job(salary=False)
        row = module.parse_job('tradewind', body, url, self.checked)
        self.assertEqual(row['price_value'], '')
        self.assertEqual(row['price_text'], 'Pay not specified')
        self.assertNotIn('payMin', json.loads(row['attributes']))

    def test_job_location_uses_role_overview_instead_of_office_footer(self):
        url, body = self.job(salary=False)
        body = body.replace('Tradewind Recruitment', 'Taylored Appointments').replace('London', 'field_123')
        body += '<dl class="taylored-job-single__facts"><div><dt>Location</dt><dd>Johannesburg, Gauteng, ZA</dd></div></dl>'
        row = module.parse_job('taylored', body, url, self.checked)
        self.assertEqual(row['city'], 'Johannesburg')
        self.assertEqual(row['app_subcategory'], 'business_office')
        with self.assertRaises(module.SkipListing):
            module.parse_job('taylored', body.replace('Johannesburg, Gauteng, ZA', 'Cape Town, Western Cape, ZA')+'<footer>Johannesburg</footer>', url, self.checked)

    def test_closed_unrelated_and_wrong_city_jobs_are_not_imported(self):
        for url, body in [self.job(closing='2020-01-01'), self.job(location='Manchester'), self.job(foreign=True)]:
            with self.assertRaises(ValueError):
                module.parse_job('tradewind', body, url, self.checked)

    def test_job_expiry_checks_only_own_role_and_keeps_blocked_requests(self):
        url, body = self.job(closing='2020-01-01')
        row = {'source_url': url, 'title': 'Science Technician', 'app_category': 'jobs'}
        self.assertEqual(module.availability.classify(row, 200, body, url)[0], 'unavailable')
        self.assertEqual(module.availability.classify(row, 403, body, url)[0], 'unknown')
        _, foreign = self.job(closing='2020-01-01', foreign=True)
        self.assertEqual(module.availability.classify(row, 200, foreign, url)[0], 'active')
        self.assertEqual(module.availability.classify(row, 200, '<h1>Science Technician</h1><p>Applications closed</p>', url)[0], 'unavailable')

    def test_jobly_uses_vacancy_evidence_and_checks_deadline(self):
        url = 'https://www.joblyghana.com/2026/11/admin-assistant-example.html'
        body = f'''<link rel="canonical" href="{url}">
        <h1 class="post-title">Admin Assistant - Example Diagnostics</h1>
        <div class="post-body">Example Diagnostics needs an Admin Assistant.
        Send your CV. Deadline: 27th December 2099. Lapaz Branch. 📞 0530 000 123
        <img src="https://blogger.googleusercontent.com/img/b/flyer.jpg"></div>
        <footer>Call 0200000000. Kumasi. Deadline: 1 January 2010</footer>'''
        row = module.parse_job('jobly', body, url, self.checked)
        self.assertEqual((row['country'], row['city'], row['phone']), ('Ghana', 'Accra', '+233530000123'))
        self.assertEqual(row['seller'], 'Example Diagnostics')
        attrs = json.loads(row['attributes'])
        self.assertEqual(attrs['validThrough'], '2099-12-27')
        self.assertEqual(attrs['applicationUrl'], url)
        self.assertEqual(module.availability.classify(row, 200, body, url)[0], 'active')
        expired = body.replace('2099', '2020')
        self.assertEqual(module.availability.classify(row, 200, expired, url)[0], 'unavailable')
        self.assertEqual(module.availability.classify(row, 403, expired, url)[0], 'unknown')
        for bad in (expired, body.replace('0530 000 123', ''), body.replace('Lapaz', 'Unknown'),
                    body.replace('Deadline:', 'Posted:'), body.replace('blogger.googleusercontent.com', 'example.org'),
                    body.replace('Example Diagnostics needs', 'Unknown employer needs')):
            with self.assertRaises(module.SkipListing):
                module.parse_job('jobly', bad, url, self.checked)

    def test_date_only_expiry_includes_whole_day(self):
        self.assertEqual(module.availability.job_expiry('2026-11-06'), datetime(2026, 11, 7, tzinfo=timezone.utc))
        self.assertIsNone(module.availability.job_expiry('not provided'))

    def test_phone_requires_public_contact_and_location(self):
        source = module.SOURCES['kris']
        self.assertEqual(module.contact(source, '<p>Lagos</p><a href="tel:07086063019">Call</a>'), '+2347086063019')
        for body in ['<p>Lagos</p><a href="tel:07081111111">Other</a>', '<a href="tel:07086063019">No address</a>']:
            with self.assertRaises(ValueError):
                module.contact(source, body)


if __name__ == '__main__':
    unittest.main()
