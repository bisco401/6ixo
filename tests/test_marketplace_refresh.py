import importlib.util
import pathlib
import unittest
import contextlib
import hashlib
import io
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("refresh", pathlib.Path(__file__).resolve().parents[1] / "scripts/refresh-marketplace-listings.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class RefreshTest(unittest.TestCase):
    def test_casaos_ignores_external_urls_duplicates_and_exclusions(self):
        path = "/v-cars-trucks/toronto/honda/1234567890"
        url = "https://www.kijiji.ca" + path
        load = Mock(return_value=({}, ""))
        batch = json.dumps({"candidates": [[url, "bad"], [path+"?redirect=1", "bad"],
                                          [path, "Honda"], [path, "Honda"]]})
        for eligible, accepted in [(False, []), (True, [{"source_url": url}])]:
            self.assertFalse(module.casaos_hints(batch, lambda u: eligible, accepted, load, "now")[0])
            load.assert_not_called()
        for bad in ["bad json", "{}", "null", json.dumps({"candidates": [[path, "x"]] * 49})]:
            self.assertEqual(module.casaos_hints(bad, bool, [], load, "now")[1], {"invalidBatch": 1})
        load.assert_not_called()
        self.assertFalse(module.casaos_hints(batch, bool, [], load, "now")[0])
        load.assert_called_once_with(url)

    def test_casaos_uses_only_verified_detail_and_gallery(self):
        path = "/v-cars-trucks/toronto/honda/1234567890"
        url = "https://www.kijiji.ca" + path
        ad = dict(title="Honda", id="1234567890", url=url, imageUrls=["photo"])
        row = {"source_url": url, "title": "Honda"}
        def run(**override):
            load = Mock(return_value=({"ad": dict(ad, **override)}, "body"))
            return module.casaos_hints(json.dumps({"candidates": [[path, "Honda"]]}),
                                       bool, [], load, "now")[0]
        with patch.object(module, "kijiji_row", return_value=row) as build, \
                patch.object(module.availability, "classify", return_value=("unknown", "")) as status, \
                patch.object(module, "verify_gallery", return_value=False) as gallery:
            for change in [dict(title="Different"), dict(id="1234567891"), dict(url=url+"x"), dict(imageUrls=[])]:
                self.assertFalse(run(**change))
            build.assert_not_called()
            self.assertFalse(run())
            gallery.assert_not_called()
            status.return_value = ("active", "")
            self.assertFalse(run())
            gallery.return_value = True
            self.assertEqual(run(), [row])
            status.assert_called_with(row, 200, "body", url)

    def test_only_matching_empty_kijiji_search_counts_as_empty(self):
        path = "/b-clothing/iqaluit/c274l1700106?sort=dateDesc"
        url = "https://www.kijiji.ca" + path
        main = 'mainListings({"pagination":{"limit":40,"offset":0}})'
        page = {"__typename": "SearchResultsPage", "pagination": {"totalCount": 0, "offset": 0},
                "results": {"topListings": [], main: []}}
        state = {"ROOT_QUERY": {"searchResultsPageByUrl:" + path: page}}
        self.assertTrue(module.kijiji_empty_search(state, url))
        self.assertFalse(module.kijiji_empty_search(state, url.replace("iqaluit", "toronto")))
        self.assertFalse(module.kijiji_empty_search({}, url))
        page["pagination"]["totalCount"] = 1
        self.assertFalse(module.kijiji_empty_search(state, url))
        page["pagination"]["totalCount"] = 0
        page["results"][main] = [{"__ref": "Listing:3"}]
        self.assertFalse(module.kijiji_empty_search(state, url))
        del page["results"][main]
        self.assertFalse(module.kijiji_empty_search(state, url))

    def test_reject_cash_pickup_and_installation_promotions(self):
        for title in ['✅CASH YOUR SCRAP CAR ✅ BEST OFFERS', 'Starlink Installation Trailer RV Roof']:
            self.assertTrue(module.vehicle_request_or_service(title))
        with self.assertRaisesRegex(ValueError, 'Buyback'):
            module.kijiji_row(dict(title='Trade your unused laptop for instant money',
                                   description='Call 306-555-0198', url='https://www.kijiji.ca/v-laptops/item/42'), '', 'now')

    def test_jamaica_own_vehicle_specs_only(self):
        url = 'https://www.jacars.net/adv/123_car/'
        row = dict(source_url=url, app_category='vehicles', app_subcategory='vehicles',
                   attributes='{}', scraped_at='today')
        soup = module.BeautifulSoup('<section><dl><dt>Year:</dt><dd>2017</dd><dt>Color:</dt><dd>White</dd></dl>'
                                    '<dl><dt>Body type:</dt><dd>Wagon</dd></dl></section>'
                                    '<section><dl><dt>Drivetrain:</dt><dd>AWD</dd></dl></section>', 'html.parser')
        result = module.jacars_specifications(row.copy(), soup, {'url': url})
        attrs = json.loads(result['attributes'])
        self.assertEqual(result['color'], 'White')
        self.assertEqual(attrs['bodyType'], 'Wagon')
        self.assertNotIn('drivetrain', attrs)
        self.assertEqual(module.jacars_specifications(row.copy(), soup, {'url': url + 'other'}), row)

    def test_kenya_only_resolves_local_products_against_store_home(self):
        home = 'https://laptopsinkenya.com/'
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            (root / 'data').mkdir()
            (root / 'data/scraped-listings.csv').write_text('id,source_url,status,country\n')
            def page(url, **kwargs):
                html = ('<a href="/product/laptop/">Laptop</a>'
                        '<a href="https://elsewhere.test/product/other/">Other</a>')
                return Mock(status_code=200, text=html, url=url, rendered=False)
            args = ['refresh', '--sources', 'kenya', '--dry-run', '--new-only',
                    '--cache-dir', str(root / 'cache'), '--report', str(root / 'report.json')]
            with patch.object(module, 'ROOT', root), patch.object(module.sys, 'argv', args), \
                 patch.object(module.requests, 'get', side_effect=page), \
                 patch.object(module, 'kenya_retail_row', side_effect=ValueError) as parse, \
                 contextlib.redirect_stdout(io.StringIO()):
                module.main()
            parse.assert_called_once()
            self.assertEqual(parse.call_args.args[1], home + 'product/laptop/')

    def test_national_search_and_regional_rotation_cover_every_section(self):
        sections = {cat[0] for cat in module.K_CATEGORIES}
        locations = {loc for _, _, loc in module.CANADA}
        self.assertTrue({"clothing", "jobs", "services", "tools", "furniture", "computer"} <= sections)
        covered = set()
        for slot in range(5):
            tasks = list(module.canada_searches(set(), slot))
            pairs = {(loc, cat[0]) for _, _, loc, cat in tasks}
            self.assertEqual(len(tasks), len(pairs))
            self.assertEqual({name for loc, name in pairs if loc == "0"}, sections)
            covered.update(pairs)
        self.assertEqual(covered, {(loc, section) for loc in locations for section in sections})
        self.assertEqual(len(list(module.canada_searches({"clothing"}, 0))), len(locations))
        self.assertEqual(len(list(module.canada_searches(set(), 0, {"tools"}, {"halifax"}))), 1)

    def test_vehicle_buyers_and_mobile_tire_services_do_not_enter_inventory(self):
        def parse(title, description):
            return module.kijiji_row(dict(id="42", title=title, description=description,
                url="https://www.kijiji.ca/v-cars-trucks/regina/item/42",
                imageUrls=["https://example.org/item.jpg"], location={"name":"Regina"}), "Regina", "now")
        for title, text in [("Scrap Cars", "3065550198 We Buy any cars Scrap & Damaged Cars"),
                            ("Old car?", "CASH FOR CARS | SCRAP CAR REMOVAL"),
                            ("✅ 24/7✔️SCRAP CAR REMOVAL VAUGHAN", "We Pay Cash For All Kinds Of Scrap & Used Car"),
                            ("Unwanted car", "We buy all types of vehicles!"),
                            ("Winter tires swap", "Call 306-555-0198"),
                            ("Mobile Tyre swap", "Call 306-555-0198")]:
            with self.assertRaisesRegex(ValueError, "outside vehicle"):
                parse(title, text)
        sale = parse("2018 Ford Escape", "Clean vehicle. We buy cars too. Call 306-555-0198")
        self.assertEqual(sale["app_category"], "vehicles")

    def test_engine_does_not_consume_fuel_economy(self):
        for engine, expected in [("4", None), ("V6", "V6"), ("2.0L Turbo", "2.0L Turbo")]:
            item = dict(id="42", title="2014 Audi Q5", location={"name": "Regina"},
                        description=f"Call 306-555-0198 Engine: {engine} L/100Km City: 10.5 L/100Km Hwy: 7.2 Safety Equipment",
                        url="https://www.kijiji.ca/v-cars-trucks/regina/q5/42", imageUrls=["https://example.org/ad.jpg"])
            attrs = json.loads(module.kijiji_row(item, "", "now")["attributes"])
            self.assertEqual(attrs.get("engineType"), expected)
            self.assertNotIn("City:", str(attrs["sourceSpecifications"]))

    def test_vehicle_trim_excludes_dealer_contact_details(self):
        for value in ["306-555-0198 Brian", "Sport"]:
            item = dict(id="42", title="2011 MINI Cooper", description="Call 306-555-0198",
                        url="https://www.kijiji.ca/v-cars-trucks/regina/mini/42",
                        imageUrls=["https://example.org/item.jpg"], location={"name": "Regina"},
                        attributes={"all": [{"canonicalName": "cartrim", "name": "Trim", "values": [value]}]})
            row = module.kijiji_row(item, "Regina", "now")
            self.assertEqual(row.get("trim", ""), "Sport" if value == "Sport" else "")
            self.assertNotIn("Brian", row["attributes"])

    def test_specific_ad_category_and_location_required(self):
        def parse(slug, title, city="Regina"):
            return module.kijiji_row(dict(id="42", title=title, description="<p>Call 306-555-0198</p>",
                url=f"https://www.kijiji.ca/v-{slug}/regina/item/42", imageUrls=["https://example.org/item.jpg"],
                location={"name": city}), "Canada", "now")
        for slug, cat, sub in [("power-tool", "other", "tools_equipment"),
                               ("washer-dryer", "other", "appliances"),
                               ("clothing-men", "clothing", "men"),
                               ("cell-phone", "electronics", "phones_accessories"),
                               ("construction-trades-jobs", "jobs", "other"),
                               ("electrician", "services", "skilled_trades")]:
            row = parse(slug, "Hiring for construction" if cat == "jobs" else "Entry")
            self.assertEqual((row["app_category"], row["app_subcategory"]), (cat, sub))
            self.assertEqual(row["description"], "Call 306-555-0198")
        for title in ("Sell Your Phone Now!", "CELLPHONE REPAIR IN CALGARY", "Looking for a phone",
                      "On Achète iPhones, Samsung Galaxy", "Nous achetons vos téléphones"):
            with self.assertRaises(ValueError):
                parse("cell-phone", title)
        with self.assertRaises(ValueError):
            parse("auto-body-parts", "GET TOP $$CASH$$ FOR FORD")
        with self.assertRaises(ValueError):
            parse("power-tool", "Drill", "Canada")
        with self.assertRaises(ValueError):
            parse("construction-trades-jobs", "Offering drywall services")

    def test_casaos_timeout_fallback_is_exact_and_preserves_rate_limit(self):
        url = "https://example.org/product/own"
        browser = module.Browser("http://renderer.test/crawl")
        response = Mock()
        result = dict(url=url, status_code=200, success=True, html="Exact public HTML")
        response.json.return_value = {"results": [result]}
        with patch.object(module.requests, "get", side_effect=module.requests.Timeout()), \
             patch.object(module.requests, "post", return_value=response):
            self.assertEqual(browser.get(url).text, "Exact public HTML")
            for bad in [dict(redirected_url=url + "-other"), dict(url=url + "-other"),
                        dict(status_code=404), dict(success=False), dict(html="")]:
                response.json.return_value = {"results": [{**result, **bad}]}
                self.assertEqual(browser.render([url]), {})
        for status in [404, 410, 429]:
            native = Mock(status_code=status)
            with patch.object(module.requests, "get", return_value=native), patch.object(module.requests, "post") as post:
                self.assertIs(browser.get(url), native)
                post.assert_not_called()

    def test_legacy_fallback_is_scoped_to_source_html(self):
        from scripts.listing_browser import public_html_fallback
        from urllib.error import HTTPError

        with patch.dict(module.os.environ, {"CRAWL4AI_URL": "http://renderer.test/crawl"}):
            @public_html_fallback("example.org")
            def fetch(url, status=403):
                raise HTTPError(url, status, "Unavailable", None, None)

        url = "https://example.org/listing/1"
        with patch.object(module.Browser, "render", return_value={url: "listing"}) as render:
            self.assertEqual(fetch(url), "listing")
            for target, status in [(url, 404), (url, 429), ("https://example.org/robots.txt", 403),
                                   ("https://another.org/listing/1", 403)]:
                with self.assertRaises(HTTPError):
                    fetch(target, status)
            render.assert_called_once()

    def test_casaos_outage_pauses_browser_without_losing_native_response(self):
        with patch.dict(module.os.environ, {"CRAWL4AI_URL": "http://renderer.test/crawl"}):
            browser = module.Browser()
        native = Mock(status_code=403)
        with patch.object(module.requests, "get", return_value=native), \
             patch.object(module.requests, "post", side_effect=module.requests.Timeout()) as post:
            for _ in range(2):
                self.assertIs(browser.get("https://example.org/product/1"), native)
            post.assert_called_once()
            self.assertEqual(browser.stats["failedBatches"], 1)

    def test_renderer_recovery_resets_outage_streak_without_erasing_report(self):
        browser = module.Browser("http://renderer.test/crawl")
        url = "https://www.kijiji.ca/b-city/ontario/c1l2"
        success = Mock()
        success.json.return_value = {"results": [
            {"url": url, "success": True, "status_code": 200, "html": "<html>ok</html>"}
        ]}
        with patch.object(module.requests, "post", side_effect=[
            module.requests.Timeout(), success, module.requests.Timeout()
        ]):
            self.assertEqual(browser.render([url]), {})
            self.assertEqual(browser.consecutive_failures, 1)
            browser.paused_until = 0
            self.assertIn(url, browser.render([url]))
            self.assertEqual(browser.consecutive_failures, 0)
            self.assertEqual(browser.render([url]), {})
            self.assertEqual(browser.consecutive_failures, 1)
            self.assertEqual(browser.stats["failedBatches"], 2)

    def test_renamed_kijiji_slug_cannot_revive_held_ad(self):
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "feed.csv"
            path.write_text("id,source_url\n")
            previous = "kijiji.ca/v-power-tool/regina/old-name/12345"
            path.with_name("listing-availability.json").write_text(json.dumps({
                "listings": {previous: {"availability": "sold"}}}))
            row = {"id": "kijiji-12345", "source_url": "https://www.kijiji.ca/v-power-tool/regina/new-name/12345"}
            self.assertEqual(module.merge(path, [row], new_only=True)["new"], 0)

    def test_shared_removal_and_review_ledgers_block_cached_country_republication(self):
        import csv
        url='https://source.example/item/own'
        for filename,record in [('listing-availability.json',{'availability':'sold'}),
                                ('listing-integrity-repairs.json',{'holdReason':'custom_explicit_review'})]:
            with self.subTest(ledger=filename), tempfile.TemporaryDirectory() as folder:
                path=pathlib.Path(folder)/'country.csv'
                path.write_text('id,source_url,status,title\n')
                (path.parent/filename).write_text(json.dumps({'listings':{module.availability.source_key(url):record}}))
                result=module.merge(path,[{'id':'new','source_url':url,'status':'published','title':'Own item'}])
                self.assertEqual(result,{'new':0,'updated':0})
                with path.open()as handle:self.assertEqual(list(csv.DictReader(handle)),[])

    def test_source_refresh_preserves_non_image_review_states(self):
        import csv
        for visibility in ['source_url_superseded','source_availability_review','reviewed_price_basis']:
            with self.subTest(visibility=visibility), tempfile.TemporaryDirectory()as folder:
                path=pathlib.Path(folder)/'feed.csv'
                old={'id':'own','source_url':'https://source.example/own','status':'rejected',
                     'title':'Own item','sync_visibility':visibility}
                with path.open('w')as handle:
                    writer=csv.DictWriter(handle,fieldnames=list(old));writer.writeheader();writer.writerow(old)
                result=module.merge(path,[{**old,'status':'published','title':'Refreshed title','sync_visibility':'visible'}])
                self.assertEqual(result['updated'],0)
                with path.open()as handle:self.assertEqual(list(csv.DictReader(handle)),[old])

    def test_craigslist_import_rejects_primary_dealer_sale_notice(self):
        body = ('<span id="titletextonly">2020 Ford F250 pickup</span>'
                '<section id="postingbody"><b>SOLD - 2020 Ford F-250 pickup</b><br>'
                'Example Dealer - 555-555-0100<br>This vehicle has sold! Call for similar models available.</section>'
                '<script type="application/ld+json">{"@type":"Product","name":"2020 Ford F250 pickup"}</script>')
        with self.assertRaisesRegex(ValueError, "vehicle has sold"):
            module.craigslist_row(body, "https://www.craigslist.org/view/d/car/xyz",
                                  "Austin", "vehicles", "vehicles", "now")

    def test_craigslist_gallery_excludes_verified_promos_before_limit(self):
        prefix = 'https://images.craigslist.org/'
        images = [prefix + '00W0W_lEbWhYuC4G3_0kw0fJ_600x450.jpg?cache=1',
                  prefix + '01313_l2qezlTVbp9_0dD06v_1200x900.jpg',
                  prefix + '00707_5w2rpeNmLGj_0ew0ew_1200x900.jpg',
                  prefix + '00X0X_lg6BX4RYuDH_0ew0ew_1200x900.jpg',
                  prefix + '00n0n_4BP4JqjUhiC_0jm0aR_1200x900.jpg',
                  prefix + '00i0i_dzhlpKimq55_0ew0ew_1200x900.jpg']
        self.assertEqual(module.craigslist_gallery(images), [])
        photos = [prefix + f'part{i}_600x450.jpg' for i in range(4)]
        gallery = module.craigslist_gallery(photos[:1] + images + photos)
        self.assertEqual(gallery, [p.replace('600x450', '1200x900') for p in photos])

    def test_parts_store_price_requires_a_unique_local_stock_row(self):
        row = dict(city="Fort Worth", seller="Callahan Auto Parts", price_value="20",
                   description="Fort Worth Store STOCK | STORE | CURRENT PRICE F36838 | Fort Worth Store | $800.00")
        attrs = {}
        module.craigslist_parts_price(row, attrs)
        self.assertEqual((row["price_value"], attrs["sourceStockNumber"]), ("800.00", "F36838"))
        for change in [dict(city="Mesquite"), dict(description=row["description"] + " $15 down")]:
            with self.assertRaises(ValueError):
                module.craigslist_parts_price({**row, **change}, {})
        unrelated = {**row, "seller": "Another store", "price_value": "20"}
        module.craigslist_parts_price(unrelated, {})
        self.assertEqual(unrelated["price_value"], "20")

    def test_public_parts_store_declaration_is_retained_as_seller(self):
        body = '<section id="postingbody">🏪 Callahan Auto Parts<br>Call (469) 398-8176</section><script type="application/ld+json">{"@type":"Product","name":"Ford transmission","image":["https://images.craigslist.org/own_600x450.jpg"],"offers":{"price":"500"}}</script>'
        row = module.craigslist_row(body, 'https://www.craigslist.org/view/d/parts/own', 'Mesquite', 'vehicles', 'auto_parts', 'today')
        self.assertEqual(row['seller'], 'Callahan Auto Parts')
        from bs4 import BeautifulSoup
        unrelated = BeautifulSoup('<section id="postingbody">I bought this from Callahan Auto Parts. Call me.</section>', 'html.parser')
        self.assertEqual(module.craigslist_source_seller(unrelated, {}), '')

    def test_vehicle_down_payment_does_not_become_the_sale_price(self):
        price, terms, kind = module.craigslist_vehicle_price("Enganche: $1500. Mensualidad: $645. Precio del vehículo: $35,890.", "2024 Hyundai Palisade", "1500")
        self.assertEqual((price, kind), ("35890.00", "cash_price"))
        self.assertEqual([t["amount"] for t in terms], ["1500", "645"])
        self.assertEqual(module.craigslist_vehicle_price("CALL FOR DETAILS. CASH PRICE __ $10,900", "$1000 DOWN", "1000")[0], "10900.00")

    def test_abbreviated_financing_terms_and_cash_price(self):
        price, terms, kind = module.craigslist_vehicle_price("Cash price $16.4K", "SUV $2K DOWN", "2000")
        self.assertEqual((price, terms[0]["amount"], kind), ("16400.00", "2000", "cash_price"))
        self.assertEqual(module.craigslist_vehicle_price("", "SUV $1.5k drive off", "1500")[::2], ("", "financing_only"))

    def test_craigslist_name_requires_a_primary_contact_declaration(self):
        def seller(text):
            body = f'<section id="postingbody">{text}</section><footer>Offered by: OTHER — (305) 555-0111</footer>'
            return module.craigslist_source_seller(module.BeautifulSoup(body, "html.parser"), {})
        self.assertEqual(seller("Offered by: Local Autos LLC — (305) 555-0111"), "Local Autos LLC")
        self.assertEqual(seller("CALL / TEXT YAS ASAP: 212-555-0101"), "YAS")
        self.assertEqual(seller("Offered by: Unknown — phone unavailable"), "")
        self.assertEqual(seller("Call (305) 555-0111"), "")
        self.assertEqual(seller("Offered by: A Dealer — (305) 555-0111. Offered by: B Dealer — (305) 555-0112"), "")

    def test_kijiji_uses_only_the_current_posters_profile(self):
        item = {"posterInfo": {"posterId": "123"}}
        state = {"ROOT_QUERY": {'profile({"id":"123"})': {"__ref": "StandardProfileV2:123"}},
                 "StandardProfileV2:123": {"name": "Local Autos", "id": "123"},
                 "CommercialProfileV2:999": {"name": "Unrelated Autos", "id": "999"}}
        self.assertEqual(module.kijiji_seller(item, state), "Local Autos")
        state["StandardProfileV2:123"]["id"] = "999"
        self.assertEqual(module.kijiji_seller(item, state), "")
        self.assertEqual(module.kijiji_seller({}, state), "")

    def test_subscription_support_does_not_qualify_as_seller_contact(self):
        for number in ("1-888-539-7474", "(888) 539-7474", "8885397474", "1-877-209-0079", "877.209.0079", "1-866-635-2349", "(866) 635-2349"):
            note = f"To cancel call SiriusXM at {number}"
            self.assertEqual(module.public_phone(note, "Canada"), "")
            self.assertEqual(module.kijiji.extract_phone_numbers(note), [])
            mixed = "Call dealer at 416-555-0198. " + note
            self.assertEqual(module.public_phone(mixed, "Canada"), "+14165550198")
            self.assertEqual(module.kijiji.extract_phone_numbers(mixed), ["4165550198"])

    def test_kijiji_proof_requires_active_primary_ad_and_matching_poster(self):
        ad = dict(id="12345", title="Sedan", status="ACTIVE", description="Call 416-555-0198",
                  url="https://www.kijiji.ca/v-cars-trucks/toronto/sedan/12345",
                  imageUrls=[f"https://example.test/{i}.jpg" for i in range(14)],
                  location={"name": "Toronto"}, posterInfo={"posterId": "7"})
        state = {"ROOT_QUERY": {'listing({"id":"12345"})': {"__ref": "ad"},
                                'profile({"id":"7"})': {"__ref": "owner"}},
                 "ad": ad, "owner": {"name": "Local Autos", "id": "7"}}
        row = module.kijiji_row(ad, "Elsewhere", "now", state)
        proof = json.loads(row["attributes"])["listingIdentity"]
        self.assertEqual((proof["city"], proof["sellerId"], proof["phones"]), ("Toronto", "7", ["+14165550198"]))
        self.assertEqual(proof["images"], row["image_urls"].split("|"))
        self.assertEqual(len(proof["images"]), 12)
        for changed in (dict(ad), dict(ad, status="SOLD"), dict(ad, id="42"), dict(ad, posterInfo={})):
            with self.assertRaises(ValueError):
                module.kijiji_row(changed, "Toronto", "now", state if changed == ad else {**state, "ad": changed})

    def test_gallery_checks_each_image_and_retains_only_working_images_in_proof(self):
        images = ["https://example.test/1.jpg", "https://example.test/2.jpg"]
        row = dict(image_urls="|".join(images), attributes=json.dumps({"listingIdentity": {"images": images}}))
        with patch.object(module.requests, "get") as get, patch.object(module, "image_response_is_usable", side_effect=[False, True]):
            self.assertTrue(module.verify_gallery(row))
            self.assertEqual(get.call_count, 2)
        self.assertEqual(row["image_urls"], images[1])
        self.assertEqual(json.loads(row["attributes"])["listingIdentity"]["images"], images[1:])

    def test_publication_limit_counts_supplementary_characters(self):
        exact = "🚙" * 500
        self.assertEqual(module.publication_description(exact), exact)
        self.assertEqual(module.publication_description(exact + "!"), "🚙" * 499 + "…")
        self.assertEqual(module.publication_description("a" * 998 + "🚙!"), "a" * 998 + "…")

    def test_public_seller_hours_are_extracted_from_full_description(self):
        self.assertEqual(module.public_contact_hours("More info. Call between 9am and 4pm"), "Call between 9am and 4pm")
        self.assertEqual(module.public_contact_hours("New tires and rims"), "")

    def test_inventory_ignores_requests_and_inspection_ads(self):
        for title in ["looking for truck tire installation guy", "Pré Purchase Inspectìon", "Towing service", "INCOME APPROVES YOU",
                      "I need to buy 4 used rims for Honda Civic", "Looking to buy rear bumper",
                      "➽ SCRAP CAR BUYERS ⭐ CASH TODAY", "FREE PICKUP ⭐ CASH FOR ANY CAR",
                      "FAST JUNK VEHICLES REMOVAL", "TORONTO SCRAP CAR REMOVAL", "GREAT AUTO INSURANCE RATES",
                      "Buying: Hyundai - Kia With Engine Problems", "Mechanic mobile service",
                      "Winter Tire Change Seasonal Tire Swaps", "Range Rover Diesel DEF System Specialist"]:
            self.assertTrue(module.vehicle_request_or_service(title))
        for title in ["2021 Silverado with towing package", "Towing hitch for sale", "Winter tires with installation",
                      "4 winter tires for sale, no need to buy rims"]:
            self.assertFalse(module.vehicle_request_or_service(title))

    def test_primary_heading_price_survives_missing_schema_price(self):
        product = {"@type": "Product", "name": "Rental", "image": ["https://images.craigslist.org/a.jpg"], "offers": {}}
        body = ('<h2 class="postingtitletext"><span class="price">$2,400</span></h2>'
                '<section id="postingbody">QR Code Link to This Post Call 212-555-3542</section>'
                '<span class="price">$900</span><script type="application/ld+json">' + json.dumps(product) + '</script>')
        row = module.craigslist_row(body, "https://www.craigslist.org/view/d/rental/abc", "New York", "real_estate", "for_rent_long", "today")
        self.assertEqual(row["price_value"], "2400")
        self.assertEqual(row["description"], "Call 212-555-3542")

    def test_financing_without_a_cash_price_leaves_sale_price_unspecified(self):
        self.assertEqual(module.craigslist_vehicle_price("$1,500 down. Call seller.", "2020 SUV", "1500")[::2], ("", "financing_only"))
        self.assertEqual(module.craigslist_vehicle_price("Financing available, $1,000 down.", "2020 SUV", "20000")[0], "20000")
        self.assertEqual(module.craigslist_vehicle_price("Cash only. Call seller.", "Used car", "8000")[0], "8000")

    def test_imported_vehicle_keeps_financing_terms_separate_from_cash_price(self):
        body = '<section id="postingbody">Call 713-555-1234. Enganche: $1500. Mensualidad: $645. Precio del vehículo: $35,890.</section><script type="application/ld+json">{"@type":"Product","name":"2024 Hyundai Palisade","image":["https://images.craigslist.org/own_600x450.jpg"],"offers":{"price":"1500"}}</script>'
        row = module.craigslist_row(body, 'https://www.craigslist.org/view/d/car/own', 'Houston', 'vehicles', 'vehicles', 'today')
        self.assertEqual(row['price_value'], '35890.00')
        self.assertEqual(row['price_text'], 'US$ 35,890')
        fields = json.loads(row['attributes'])
        self.assertEqual(fields['sourcePriceKind'], 'cash_price')
        self.assertIn({'label': 'Monthly payment (source)', 'value': 'Mensualidad: $645'}, fields['details'])

    def test_same_stock_repost_preserves_original_ad_and_distinct_parts(self):
        import csv
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / 'feed.csv'
            def ad(code, product='transmission-1', stock='F123'):
                return dict(id=code, status='published', seller='Callahan Auto Parts',
                            phone='+12145550100', city='Dallas', app_subcategory='auto_parts',
                            source_url='https://www.craigslist.org/view/d/item/' + code,
                            description=f'https://callahanautoparts.store/products/{product} '
                                        f'STOCK | STORE | CURRENT PRICE {stock} | Dallas Store | $250')
            original = ad('original')
            with path.open('w') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(original))
                writer.writeheader()
                writer.writerow(original)
            incoming = [ad('repost'), ad('other', 'engine-2'), ad('again', 'engine-2'),
                        ad('another', stock='F124')]
            self.assertEqual(module.merge(path, incoming, new_only=True)['new'], 2)
            with path.open() as handle:
                self.assertEqual([r['id'] for r in csv.DictReader(handle)], ['original', 'other', 'another'])
            self.assertIsNone(module.craigslist_parts_identity({**original, 'city': 'Austin'}))
            self.assertIsNone(module.craigslist_parts_identity({**original, 'description': ''}))

    def test_renamed_craigslist_slug_does_not_create_a_duplicate(self):
        import csv
        with tempfile.TemporaryDirectory() as folder:
            path=pathlib.Path(folder)/'feed.csv'
            old={'id':'own','source_url':'https://www.craigslist.org/view/d/old-title/abc123','status':'published','title':'Old title'}
            with path.open('w') as h:
                writer=csv.DictWriter(h,fieldnames=list(old));writer.writeheader();writer.writerow(old)
            result=module.merge(path,[{**old,'source_url':'https://www.craigslist.org/view/d/new-title/abc123','title':'New title'}],new_only=True)
            self.assertEqual(result['new'],0)
            self.assertEqual(len(list(csv.DictReader(path.open()))),1)

    def test_vehicle_schema_fields_preserve_supplied_units_and_capacity(self):
        row = {'app_category': 'vehicles', 'app_subcategory': 'vehicles', 'source_url': 'https://www.jacars.net/adv/123_car/', 'attributes': '{}', 'scraped_at': 'today'}
        product = {'url': row['source_url'], 'brand': {'name': 'Toyota'}, 'model': 'Aqua', 'seatingCapacity': 5,
                   'vehicleEngine': {'engineDisplacement': {'value': 1.3, 'unitCode': 'LTR'}}}
        result = module.retain_vehicle_schema_fields(dict(row), product)
        attrs = json.loads(result['attributes'])
        self.assertEqual((result['make'], result['model'], attrs['engineCc'], attrs['seats']), ('Toyota', 'Aqua', 1300, 5))
        self.assertIn({'label': 'Engine', 'value': '1.3 L'}, attrs['sourceSpecifications'])
        product['vehicleEngine']['engineDisplacement'].pop('unitCode')
        unknown = json.loads(module.retain_vehicle_schema_fields(dict(row), product)['attributes'])
        self.assertNotIn('engineCc', unknown)
        foreign = module.retain_vehicle_schema_fields(dict(row), {**product, 'url': 'https://www.jacars.net/adv/999_foreign/'})
        self.assertEqual(foreign, row)

    def test_jacars_uses_own_taxonomy_instead_of_discovery_bucket(self):
        url = 'https://www.jacars.net/adv/123_kickers/'
        def crumbs(own_url, path):
            return {'@type': 'BreadcrumbList', 'itemListElement': [
                {'position': 1, 'item': 'https://www.jacars.net/' + path},
                {'position': 2, 'item': own_url}]}
        data = {'@graph': [crumbs('https://www.jacars.net/adv/999_foreign/', 'other/real-estate/houses-and-villas-rent/'),
            crumbs(url, 'other/clothing-shoes-and-accessories/shoes/mens-shoes/'),
            {'@type': 'Product', 'url': url, 'name': 'Brand New Kickers', 'sku': '123',
             'image': ['https://example.com/shoes.jpg'], 'offers': {'availability': 'https://schema.org/InStock',
             'seller': {'name': 'Seller', 'address': {'addressLocality': 'Trelawny'}}}}]}
        body = '<div data-component="SidebarContacts">Call 876-555-0123</div><script type="application/ld+json">' + json.dumps(data) + '</script>'
        row = module.jacars_row(body, url, 'other', 'miscellaneous', 'today')
        self.assertEqual((row['app_category'], row['app_subcategory']), ('clothing', 'shoes'))
        self.assertEqual(json.loads(row['attributes'])['sourceSubcategory'], 'mens-shoes')

    def test_blocked_kijiji_discovery_uses_public_browser_and_keeps_resolved_url(self):
        url = 'https://www.kijiji.ca/b-cars-trucks/testville/c174l1?sort=dateDesc'
        canonical = 'https://www.kijiji.ca/b-cars-trucks/canonical-region/c174l1'
        for status in [403, 429]:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                root = pathlib.Path(folder)
                (root / 'data').mkdir()
                (root / 'data/scraped-listings.csv').write_text('id,source_url,status,country\nexisting,https://example.test/existing,published,Canada\n')
                blocked = Mock(status_code=status)
                blocked.raise_for_status.side_effect = module.requests.HTTPError('Blocked')
                rendered = Mock()
                rendered.json.return_value = {'results': [{'url': url, 'redirected_url': canonical,
                    'success': True, 'status_code': 200, 'html': 'Public browser catalogue'}]}
                args = ['refresh', '--sources', 'canada', '--workers', '1', '--new-only',
                        '--cache-dir', str(root / 'cache'), '--report', str(root / 'report.json'),
                        '--crawl4ai-url', 'http://public-renderer.test/crawl']
                with patch.multiple(module, ROOT=root, CANADA=[('Testville', 'testville', '1')],
                                    K_CATEGORIES=[('cars-trucks', '174', 'vehicles', 'vehicles')]), \
                     patch.object(module.requests, 'get', return_value=blocked), \
                     patch.object(module.requests, 'post', return_value=rendered) as browser, \
                     patch.object(module.kijiji, 'extract_state', return_value={'existing': {'id': 'existing', 'title': 'Existing car', 'imageUrls': ['https://example.test/photo.jpg'], 'url': 'https://example.test/existing'}}), \
                     patch.object(module.sys, 'argv', args), contextlib.redirect_stdout(io.StringIO()):
                    # A successful catalogue containing only saved ads is a
                    # completed new-only search, with no detail fetch or update.
                    module.main()
                browser.assert_called_once()
                self.assertEqual(browser.call_args.kwargs['json']['urls'], [url])
                cached = json.loads((root / 'cache' / (hashlib.sha256(url.encode()).hexdigest() + '.json')).read_text())
                self.assertEqual(cached['resolvedUrl'], canonical)
                self.assertEqual(cached['status'], 200)
                report = json.loads((root / 'report.json').read_text())
                self.assertEqual(report['eligible'], 0)
                self.assertEqual(report['failures'], [])

    def test_public_cdn_binary_photos_require_an_image_signature(self):
        response = SimpleNamespace(status_code=200, headers={"Content-Type": "application/octet-stream"}, raw=Mock())
        response.raw.read.return_value = b"RIFF\x20\x00\x00\x00WEBPVP8 "
        self.assertTrue(module.image_response_is_usable(response))
        response.raw.read.return_value = b"<html><title>Access denied</title>"
        self.assertFalse(module.image_response_is_usable(response))
        response.status_code = 404
        response.raw.read.return_value = b"RIFF\x20\x00\x00\x00WEBPVP8 "
        self.assertFalse(module.image_response_is_usable(response))

    def test_post_id_is_not_a_phone(self):
        self.assertEqual(module.public_phone("posting id: 7751234567", "United States"), "")
        self.assertEqual(module.public_phone("Call us about posting id: 7751234567", "United States"), "")
        self.assertEqual(module.public_phone("Call (780) 555-1234", "Canada"), "+17805551234")
        self.assertEqual(module.public_phone("phone +18765256833", "Jamaica"), "+18765256833")
        self.assertEqual(module.public_phone("Call +12125551234", "Jamaica"), "")

    def test_buyer_service_is_not_parts_inventory(self):
        # Actual public-title format returned in the auto-parts search results.
        item = {"url": "https://www.kijiji.ca/v-other-auto-parts-and-accessories/toronto/car-buying/123456",
                "title": "$200-$8000 WE PAY TOP $ FOR ANY CARS ✅CALL NOW!!",
                "description": "Call 416-555-1234", "imageUrls": ["https://example.com/car.jpg"],
                "location": {"name": "Toronto"}, "id": "123456"}
        with self.assertRaises(ValueError):
            module.kijiji_row(item, "Toronto", "2026-10-08")

    def test_kijiji_front_grille_is_a_part_even_under_tires(self):
        item = {"url": "https://www.kijiji.ca/v-tires-rims/toronto/grille/123456",
                "title": "BN- Mercedes Benz front grille PG152442",
                "description": "Call 416-555-1234", "imageUrls": ["https://example.com/grille.jpg"],
                "location": {"name": "Toronto"}, "id": "123456"}
        row = module.kijiji_row(item, "Toronto", "2026-12-21")
        self.assertEqual(row["app_subcategory"], "auto_parts")

    def test_missing_phone_is_never_published(self):
        with self.assertRaises(ValueError):
            module.row_base("https://example.com/1", "Car", "Houston", "United States", "", ["https://example.com/car.jpg"], "vehicles", "vehicles", "today", "Example")

    def test_craigslist_hash_links_use_exact_product(self):
        body = '<h1>2014 Toyota Corolla</h1><section id="postingbody">Call 713-555-1234</section><script type="application/ld+json">{"@type":"Product","name":"2014 Toyota Corolla","description":"Call 713-555-1234","image":["https://images.craigslist.org/a_600x450.jpg"],"offers":{"price":"8000","availableAtOrFrom":{"address":{"addressLocality":"Spring"}}}}</script>'
        row = module.craigslist_row(body, "https://www.craigslist.org/view/d/car/hashedId", "Houston", "vehicles", "vehicles", "today")
        self.assertEqual(row["id"], "craigslist-hashedId")
        self.assertEqual(row["city"], "Spring")
        self.assertEqual(row["phone"], "+17135551234")

    def test_appliances_are_discovered_and_keep_their_source_category(self):
        self.assertIn(('ppa', 'other', 'appliances'), module.CL_CATEGORIES)
        body = '<nav class="breadcrumbs-container"><a href="/search/area/houston?cat=ppa">appliances</a></nav><h1>Whirlpool Washer</h1><section id="postingbody">Call 713-555-1234</section><script type="application/ld+json">{"@type":"Product","name":"Whirlpool Washer","image":["https://images.craigslist.org/washer_600x450.jpg"],"offers":{"price":"250","availableAtOrFrom":{"address":{"addressLocality":"Houston"}}}}</script>'
        row = module.craigslist_row(body, 'https://www.craigslist.org/view/d/washer/own', 'Houston', 'other', 'appliances', 'today')
        self.assertEqual((row['app_category'], row['app_subcategory']), ('other', 'appliances'))
        self.assertEqual(row['price_value'], '250')

    def test_craigslist_own_category_outweighs_search_bucket_and_related_links(self):
        body = '<nav class="breadcrumbs-container"><a href="/search/area/houston?cat=ssq">for sale</a><a href="/search/area/houston?cat=ctd">cars+trucks</a></nav><h1>2014 Toyota Corolla</h1><section id="postingbody">Call 713-555-1234</section><aside><a href="/search/area/houston?cat=sss">Related services</a></aside><script type="application/ld+json">{"@type":"Product","name":"2014 Toyota Corolla","image":["https://example.com/car.jpg"],"offers":{"price":"8000","availableAtOrFrom":{"address":{"addressLocality":"Spring"}}}}</script>'
        row = module.craigslist_row(body, 'https://www.craigslist.org/view/d/car/AbC123', 'Houston', 'services', 'other', 'today')
        specs = module.craigslist_source_specifications(module.BeautifulSoup('<div class="attrgroup"><div class="attr"><span class="labl">odometer:</span><span class="valu">143,895</span></div><span class="valu year">2012</span></div>', 'html.parser'))
        self.assertIn({'label': 'odometer', 'value': '143,895'}, specs)
        self.assertIn({'label': 'Year', 'value': '2012'}, specs)
        self.assertEqual((row['app_category'], row['app_subcategory']), ('vehicles', 'vehicles'))
        self.assertEqual(json.loads(row['attributes'])['sourceCategoryCode'], 'ctd')


if __name__ == "__main__":
    unittest.main()
