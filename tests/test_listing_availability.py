import importlib.util
import pathlib
import csv
import hashlib
import json
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import unittest

spec = importlib.util.spec_from_file_location("availability", pathlib.Path(__file__).resolve().parents[1] / "scripts/check-listing-availability.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class AvailabilityTest(unittest.TestCase):
    def test_interrupted_foreign_or_hash_mismatched_cache_is_freshly_rechecked(self):
        url='https://example.com/car/1';body='<h1>Toyota Corolla 2022</h1>'
        cases=['',json.dumps({'url':'https://example.com/foreign','availability':'gone','status':404,'resolved_url':url}),
               json.dumps({'url':url,'availability':'gone','status':404,'resolved_url':url,'body_sha256':'wrong'})]
        for value in cases:
            with self.subTest(cache=value),tempfile.TemporaryDirectory()as folder:
                root=pathlib.Path(folder);cache=root/'cache';cache.mkdir();feed=root/'feed.csv'
                with feed.open('w')as handle:
                    writer=csv.DictWriter(handle,fieldnames=list(self.row));writer.writeheader();writer.writerow(self.row)
                stem=cache/hashlib.sha256(url.encode()).hexdigest();stem.with_suffix('.json').write_text(value)
                stem.with_suffix('.html').write_text(body)
                response=SimpleNamespace(status_code=200,text=body,url=url)
                with patch('sys.argv',['check','--files',str(feed),'--dry-run','--cache-dir',str(cache),'--report',str(root/'report.json')]),\
                     patch.object(module.requests.Session,'get',return_value=response)as request:module.main()
                request.assert_called_once()
                result=json.loads((root/'report.json').read_text())['results'][0]
                self.assertEqual(result['availability'],'active')
                saved=json.loads(stem.with_suffix('.json').read_text())
                self.assertEqual(saved['body_sha256'],hashlib.sha256(body.encode()).hexdigest())

    def test_explicit_source_deferral_makes_no_request_and_never_implies_removal(self):
        with tempfile.TemporaryDirectory()as folder:
            root=pathlib.Path(folder);feed=root/'feed.csv'
            row={**self.row,'source_url':'https://www.guyanahomehub.com/properties/own'}
            with feed.open('w')as handle:
                writer=csv.DictWriter(handle,fieldnames=list(row));writer.writeheader();writer.writerow(row)
            with patch('sys.argv',['check','--files',str(feed),'--prune-confirmed','--ledger',str(root/'ledger.json'),'--report',str(root/'report.json')]),\
                 patch.object(module.requests.Session,'get')as request:module.main()
            request.assert_not_called()
            with feed.open()as handle:actual=next(csv.DictReader(handle))
            self.assertEqual((actual['status'],actual['source_availability']),('published','unknown'))
            self.assertEqual(json.loads((root/'ledger.json').read_text())['listings'],{})

    def test_active_metadata_does_not_clear_reviewed_removal_or_republish_country_copy(self):
        with tempfile.TemporaryDirectory()as folder:
            root=pathlib.Path(folder);source=module.source_key(self.row['source_url']);feeds=[root/'main.csv',root/'country.csv']
            for feed in feeds:
                with feed.open('w')as handle:
                    writer=csv.DictWriter(handle,fieldnames=list(self.row));writer.writeheader();writer.writerow(self.row)
            evidence={'availability':'sold','reason':'Exact owned source photo confirms JUST SOLD','checkedAt':'2026-12-13T20:00:00Z'}
            ledger=root/'listing-availability.json';ledger.write_text(json.dumps({'listings':{source:evidence}}))
            (root/'listing-integrity-repairs.json').write_text(json.dumps({'listings':{source:{'holdReason':'source_availability_review','reviewNote':'Retain exact sold-photo evidence'}}}))
            response=SimpleNamespace(status_code=200,text='<h1>Toyota Corolla 2022</h1>',url=self.row['source_url'])
            with patch('sys.argv',['check','--files',*map(str,feeds),'--ledger',str(ledger),'--report',str(root/'report.json')]),\
                 patch.object(module.requests.Session,'get',return_value=response):module.main()
            self.assertEqual(json.loads(ledger.read_text())['listings'][source],evidence)
            for feed in feeds:
                with feed.open()as handle:row=next(csv.DictReader(handle))
                self.assertEqual((row['status'],row['sync_visibility'],row['source_availability']),('rejected','source_availability_review','sold'))

    def test_negative_check_preserves_existing_explicit_review_reason(self):
        row={**self.row,'status':'rejected','sync_visibility':'reviewed_price_basis','sync_visibility_reason':'Price requires review'}
        module.apply_result(row,{'availability':'gone','reason':'Exact source HTTP 404','status':404,'resolved_url':row['source_url']},'now')
        self.assertEqual((row['status'],row['source_availability'],row['sync_visibility'],row['sync_visibility_reason']),
                         ('rejected','gone','reviewed_price_basis','Price requires review'))

    def test_dealer_stock_id_migration_requires_own_car_title_canonical_and_offer(self):
        old = 'https://www.korrectcars.com/cars/2021-toyota'
        new = old+'-kc42'
        row = dict(self.row,source_url=old,title='2021 Toyota')
        car = {'@type':'Car','name':row['title'],'url':new,'offers':{'url':new,'availability':'https://schema.org/InStock'}}
        body = f'<link rel="canonical" href="{new}"><h1>2021 Toyota</h1><script type="application/ld+json">{json.dumps(car)}</script>'
        self.assertEqual(module.classify(row,200,body,new)[0],'active')
        self.assertEqual(module.classify(row,200,body.replace('InStock','SoldOut'),new)[0],'sold')
        self.assertEqual(module.classify(row,200,body.replace('<h1>2021 Toyota','<h1>2023 Honda'),new)[0],'unknown')
        self.assertEqual(module.classify(row,200,body.replace('"Car"','"CollectionPage"'),new)[0],'unknown')
        self.assertEqual(module.classify(row,403,body,new)[0],'unknown')
        self.assertEqual(module.classify(row,200,body,new.replace('toyota','honda'))[0],'unknown')

    def test_native_missing_detail_routes_require_the_real_error_document(self):
        cases = [
            ('https://www.kijiji.ca/v-cars-trucks/hamilton/own-car/123', 'https://www.kijiji.ca/404', '<title>Page not found | Kijiji</title>'),
            ('https://oxglow.com.gh/listing/own-car-123', 'https://oxglow.com.gh/404-page-out', '<title>404 Not Found</title><h1>404 Not Found</h1>'),
        ]
        for original, resolved, body in cases:
            row = dict(self.row, source_url=original)
            self.assertEqual(module.classify(row,404,body,resolved)[0], 'gone')
            self.assertEqual(module.classify(row,200,body,resolved)[0], 'unknown')
            self.assertEqual(module.classify(row,404,'<title>Security check</title>'+body,resolved)[0], 'unknown')
            self.assertEqual(module.classify(row,404,body,resolved.replace('/404','/search'))[0], 'unknown')

    def test_kijiji_redirected_404_needs_a_second_check_of_the_original_ad(self):
        url = "https://www.kijiji.ca/v-cars-trucks/hamilton/own-car/123"
        missing = SimpleNamespace(status_code=404, url="https://www.kijiji.ca/404",
                                  text="<title>Page not found | Kijiji</title>")
        active = SimpleNamespace(status_code=200, url=url, text="<h1>Toyota Corolla 2022</h1>")
        blocked = SimpleNamespace(status_code=429, url=url, text="Too many requests")
        for retry, expected in [(active, "active"), (blocked, "unknown"), (missing, "gone"),
                                (module.requests.Timeout(), "unknown")]:
            with self.subTest(retry=retry), tempfile.TemporaryDirectory() as folder:
                root = pathlib.Path(folder)
                feed = root / "feed.csv"
                feed.write_text(f"source_url,title\n{url},Toyota Corolla 2022\n")
                args = ["check", "--files", str(feed), "--crawl4ai-url", "", "--dry-run",
                        "--cache-dir", str(root / "cache"), "--report", str(root / "report.json")]
                with patch("sys.argv", args), patch.object(module.requests.Session, "get", return_value=missing), \
                     patch.object(module.requests, "get", side_effect=[retry]) as confirm:
                    module.main()
                self.assertEqual(confirm.call_args.args[0], url)
                result = json.loads((root / "report.json").read_text())["results"][0]
                self.assertEqual(result["availability"], expected)
                saved = json.loads(next((root / "cache").glob("*.json")).read_text())
                self.assertEqual(saved["availability"], expected)
                if retry is active:
                    self.assertEqual(saved["body_sha256"], hashlib.sha256(active.text.encode()).hexdigest())

    def test_sebu_soft_404_is_bound_to_its_error_container(self):
        row = dict(self.row, source_url='https://sebu.co.ke/own-car-abc123')
        body = '''<link rel="canonical" href="https://sebu.co.ke/">
        <div class="error-container"><div class="error-code">404</div>
        <div class="error-message">Oops! The page you're looking for doesn't exist.</div></div>'''
        self.assertEqual(module.classify(row,200,body,row['source_url'])[0], 'gone')
        self.assertEqual(module.classify(row,403,body,row['source_url'])[0], 'unknown')
        self.assertEqual(module.classify(row,200,body.replace('error-container','recommendations'),row['source_url'])[0], 'unknown')
        self.assertEqual(module.classify(row,200,body,'https://sebu.co.ke/search')[0], 'unknown')

    def test_pruning_removes_confirmed_deletions_from_all_feeds_and_keeps_unknowns(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            gone = dict(self.row, country='Ghana')
            unknown = dict(self.row, country='Kenya', source_url='https://example.com/car/blocked')
            active = dict(self.row, country='China', source_url='https://example.com/car/active')
            prior = dict(self.row, country='Jamaica', source_url='https://example.com/car/prior', source_availability='gone', source_unavailable_reason='Exact source URL returned HTTP 404')
            fields = list(dict.fromkeys(k for r in [gone, unknown, active, prior] for k in r))
            feeds = [root/'main.csv', root/'backup.csv']
            for feed in feeds:
                with feed.open('w') as handle:
                    writer = csv.DictWriter(handle, fieldnames=fields); writer.writeheader(); writer.writerows([gone, unknown, active, prior])
            def response(url, **kwargs):
                status = 404 if url == gone['source_url'] else 200 if url == active['source_url'] else 403
                return SimpleNamespace(status_code=status, text='<h1>Toyota Corolla 2022</h1>', url=url)
            args = ['check', '--files', *map(str, feeds), '--crawl4ai-url', '', '--prune-confirmed', '--ledger', str(root/'ledger.json'), '--report', str(root/'report.json')]
            with patch('sys.argv', args), patch.object(module.requests.Session, 'get', side_effect=response):
                module.main()
            for feed in feeds:
                with feed.open() as handle:
                    rows = list(csv.DictReader(handle))
                self.assertEqual({r['country'] for r in rows}, {'Kenya', 'China'})
            ledger = json.loads((root/'ledger.json').read_text())['listings']
            self.assertEqual(ledger['example.com/car/1']['availability'], 'gone')
            self.assertEqual(ledger['example.com/car/prior']['availability'], 'gone')
            self.assertNotIn('example.com/car/blocked', ledger)
            self.assertEqual(set(json.loads((root/'report.json').read_text())['removedRowsByFeed'].values()), {2})

    def test_country_check_removes_duplicates_and_preserves_other_countries(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            rows = [dict(self.row, country='Kenya'), dict(self.row, source_url='https://other.example/keep', country='Canada')]
            feeds = [root / 'main.csv', root / 'kenya.csv']
            for feed in feeds:
                with feed.open('w') as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
            args = ['check', '--files', *map(str, feeds), '--countries', 'Kenya', '--ledger', str(root/'ledger.json'), '--report', str(root/'report.json')]
            response = SimpleNamespace(status_code=404, text='<title>Page Not Found</title>', url=self.row['source_url'])
            with patch('sys.argv', args), patch.object(module.requests.Session, 'get', return_value=response) as fetch:
                module.main()
            self.assertEqual(fetch.call_count, 1)
            for feed in feeds:
                with feed.open() as handle:
                    actual = list(csv.DictReader(handle))
                self.assertEqual(actual[0]['status'], 'rejected')
                self.assertEqual(actual[1]['status'], 'published')
                self.assertFalse(actual[1]['source_availability'])
            self.assertIn('example.com/car/1', json.loads((root/'ledger.json').read_text())['listings'])

    def setUp(self):
        self.row = {"title": "Toyota Corolla 2022", "source_url": "https://example.com/car/1", "status": "published"}

    def test_cache_retains_exact_response_for_detail_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            feed = root / "feed.csv"
            with feed.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(self.row))
                writer.writeheader(); writer.writerow(self.row)
            body = '<title>Toyota Corolla 2022</title><h1>Toyota Corolla 2022</h1>\r\n<p>Source specifications</p>'
            args = ["check", "--files", str(feed), "--cache-dir", str(root / "cache"), "--report", str(root / "report.json"), "--dry-run"]
            with patch("sys.argv", args), patch.object(module.requests.Session, "get", return_value=SimpleNamespace(status_code=200, text=body, url=self.row["source_url"])):
                module.main()
            cached = root / "cache" / (hashlib.sha256(self.row["source_url"].encode()).hexdigest() + ".html")
            self.assertEqual(cached.read_bytes(), body.encode("utf-8"))
            with patch("sys.argv", args), patch.object(module.requests.Session, "get", side_effect=AssertionError("Cached status must not refetch")):
                module.main()
            self.assertEqual(cached.read_bytes(), body.encode("utf-8"))

    def test_browser_cache_retains_the_rendered_response(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            feed = root / 'feed.csv'
            with feed.open('w', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=list(self.row))
                writer.writeheader(); writer.writerow(self.row)
            body = '<h1>Toyota Corolla 2022</h1><p>Current rendered details</p>'
            direct = SimpleNamespace(status_code=403, text='<title>Access denied</title>', url=self.row['source_url'])
            rendered = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'results': [
                {'url': self.row['source_url'], 'success': True, 'status_code': 200, 'html': body}]})
            args = ['check', '--files', str(feed), '--cache-dir', str(root/'cache'), '--report', str(root/'report.json'),
                    '--dry-run', '--crawl4ai-url', 'http://local-crawler/crawl']
            with patch('sys.argv', args), patch.object(module.requests.Session, 'get', return_value=direct), patch.object(module.requests, 'post', return_value=rendered):
                module.main()
            stem = root/'cache'/hashlib.sha256(self.row['source_url'].encode()).hexdigest()
            self.assertEqual(stem.with_suffix('.html').read_text(), body)
            self.assertEqual(json.loads(stem.with_suffix('.json').read_text())['availability'], 'active')

    def test_challenged_sources_do_not_cancel_other_browser_checks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            feed = root / "feed.csv"
            url = self.row["source_url"]
            with feed.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(self.row))
                writer.writeheader()
                for i in range(21):
                    writer.writerow(dict(self.row, source_url=f"https://first.example/car/{i}"))
                writer.writerow(dict(self.row, source_url="https://second.example/car/1"))
                writer.writerow(self.row)

            def direct(url, **kwargs):
                return SimpleNamespace(status_code=403, text="Denied", url=url)

            def render(endpoint, json, timeout):
                if url not in json["urls"]:
                    response = module.requests.Response()
                    response.status_code = 500
                    response._content = b'{"detail":"Crawl request failed: Blocked by anti-bot protection: JS challenge"}'
                    response.raise_for_status()
                self.assertEqual(json["urls"], [url])
                item = dict(url=url, success=True, status_code=200, html="<h1>Toyota Corolla 2022</h1>")
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"results": [item]})

            args = ["check", "--files", str(feed), "--report", str(root/"report.json"),
                    "--dry-run", "--workers", "1", "--crawl4ai-url", "http://local-crawler/crawl"]
            with patch("sys.argv", args), patch.object(module.requests.Session, "get", side_effect=direct), \
                    patch.object(module.requests, "post", side_effect=render) as post:
                module.main()
            self.assertEqual(post.call_count, 3)
            self.assertEqual(json.loads((root/"report.json").read_text())["counts"], {"active": 1, "unknown": 22})

    def test_browser_recovers_small_batches_without_accepting_malformed_removal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            feed = root/"feed.csv"
            urls = [self.row["source_url"] + suffix for suffix in ("a", "b")]
            with feed.open("w") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(self.row))
                writer.writeheader()
                writer.writerows(dict(self.row, source_url=u) for u in urls)

            def render(endpoint, json, timeout):
                if len(json["urls"]) > 1:
                    raise module.requests.Timeout()
                url = json["urls"][0]
                item = dict(url=url, success=True, status_code=200, html="<h1>Toyota Corolla 2022</h1>")
                if url == urls[0]:
                    item.update(status_code=404, html=None)
                return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"results": [item]})

            args = ["check", "--files", str(feed), "--report", str(root/"report.json"),
                    "--dry-run", "--crawl4ai-url", "http://local-crawler/crawl"]
            with patch("sys.argv", args), patch.object(module.requests.Session, "get", side_effect=module.requests.Timeout()), \
                    patch.object(module.requests, "post", side_effect=render) as post:
                module.main()
            self.assertEqual(post.call_count, 3)
            self.assertEqual(json.loads((root/"report.json").read_text())["counts"], {"active":1,"unknown":1})

    def test_browser_retries_temporary_errors_and_skips_deferred_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            feed = root / "feed.csv"
            url = self.row['source_url']
            with feed.open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(self.row))
                writer.writeheader()
                writer.writerow(self.row)
                writer.writerow(dict(self.row, source_url="https://www.guyanahomehub.com/properties/1"))
            direct = SimpleNamespace(status_code=502, text='Bad gateway', url=url)
            rendered = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {'results': [
                {'url': url, 'success': True, 'status_code': 200, 'html': '<h1>Toyota Corolla 2022</h1>'}]})
            args = ['check', '--files', str(feed), '--report', str(root/'report.json'),
                    '--dry-run', '--crawl4ai-url', 'http://local-crawler/crawl']
            with patch('sys.argv', args), patch.object(module.requests.Session, 'get', return_value=direct), \
                    patch.object(module.requests, 'post', return_value=rendered) as post:
                module.main()
            self.assertEqual(post.call_args.kwargs['json']['urls'], [url])
            self.assertEqual(json.loads((root/'report.json').read_text())['counts'], {'active': 1, 'unknown': 1})

    def test_jacars_exact_expiry_outranks_stale_available_offer(self):
        row = {**self.row, 'source_url': 'https://www.jacars.net/adv/2530115_toyota-corolla/'}
        primary = ('<link rel="canonical" href="' + row['source_url'] + '"><h1>Toyota Corolla 2022</h1>'
                   '<script type="application/ld+json">' + json.dumps({'@type': 'Product', 'url': row['source_url'],
                    'offers': {'availability': 'https://schema.org/InStock'}}) + '</script>')
        notice = '<div data-component="ClosedNotice" data-marker="advert-closed-advert:2530115">The ad expired</div>'
        own = '<div data-component="AdvertSidebarDesktop">' + notice + '</div>'
        self.assertEqual(module.classify(row, 200, primary + own, row['source_url'])[0], 'unavailable')
        self.assertEqual(module.classify(row, 403, primary + own, row['source_url'])[0], 'unknown')
        self.assertEqual(module.classify(row, 200, primary + own, 'https://www.jacars.net/search/')[0], 'unknown')
        for unrelated in [notice, own.replace(':2530115', ':2530116'), '<div class="related">' + own + '</div>']:
            with self.subTest(unrelated=unrelated):
                self.assertEqual(module.classify(row, 200, primary + unrelated, row['source_url'])[0], 'active')
        foreign = primary.replace('href="' + row['source_url'], 'href="https://www.jacars.net/adv/999_other/')
        self.assertNotEqual(module.classify(row, 200, foreign + own, row['source_url'])[0], 'unavailable')

    def test_jacars_unavailable_page_is_bound_to_the_exact_response(self):
        row = {**self.row, 'source_url': 'https://www.jacars.net/adv/2522772_18-inch-rims-with-tires/'}
        body = '<title>Ad unavailable — browse others</title><h1>Ad unavailable — browse others</h1><div class="similar">Other active ads</div>'
        self.assertEqual(module.classify(row, 200, body, row['source_url'])[0], 'unavailable')
        legacy = '<title>404 error</title><h1>404 error</h1><p>Page not found</p>'
        self.assertEqual(module.classify(row, 200, legacy, row['source_url'])[0], 'unavailable')
        self.assertEqual(module.classify(row, 500, legacy, row['source_url'])[0], 'unknown')
        self.assertEqual(module.classify(row, 403, body, row['source_url'])[0], 'unknown')
        self.assertEqual(module.classify(row, 200, body, 'https://www.jacars.net/search/')[0], 'unknown')
        recommendation = '<title>Toyota Corolla 2022</title><h1>Toyota Corolla 2022</h1><div class="related">' + body + '</div>'
        self.assertEqual(module.classify(row, 200, recommendation, row['source_url'])[0], 'active')

    def test_errors_are_not_removals(self):
        for code in (0, 403, 429, 500):
            self.assertEqual(module.classify(self.row, code, "Sold out")[0], "unknown")
        self.assertEqual(module.classify(self.row, 404, "<title>Just a moment</title>")[0], "unknown")
        for title in ["Robot Challenge Screen", "Bot Verification", "Verifying your browser"]:
            self.assertEqual(module.classify(self.row, 404, '<title>'+title+'</title>')[0], 'unknown')

    def test_exact_property_state_outranks_stale_available_offer(self):
        row = {**self.row, "source_url": "https://www.allsoppandallsopp.com/dubai/property/lettings/L-123"}
        offer = '<h1>Toyota Corolla 2022</h1><script type="application/ld+json">' + json.dumps({"@type": "Product", "url": row["source_url"], "offers": {"availability": "https://schema.org/InStock"}}) + '</script>'
        def body(state, reference="L-123", deleted=False):
            fields = {"pba__broker_s_listing_id__c": [reference], "pba__status__c": [state], "isdeleted": [deleted]}
            data = {"props": {"pageProps": {"data": {"data": {"listingDetails": {"hits": {"hits": [{"fields": fields}]}}}}}}}
            return offer + '<script id="__NEXT_DATA__">' + json.dumps(data) + '</script>'
        self.assertEqual(module.classify(row, 200, body("To Let - Off-Market"))[0], "unavailable")
        self.assertEqual(module.classify(row, 200, body("Sold"))[0], "sold")
        self.assertEqual(module.classify(row, 200, body("To Let - Live", deleted=True))[0], "unavailable")
        self.assertEqual(module.classify(row, 200, body("Offered"))[0], "unknown")
        self.assertEqual(module.classify(row, 200, body("To Let - Live"))[0], "active")
        self.assertEqual(module.classify(row, 200, body("To Let - Off-Market", reference="L-OTHER"))[0], "active")
        self.assertEqual(module.classify(row, 200, body("To Let - Live", deleted="false"))[0], "active")

    def test_exact_404_hides_without_deleting(self):
        availability, reason = module.classify(self.row, 404, "Missing")
        module.apply_result(self.row, dict(availability=availability, reason=reason, status=404, resolved_url=self.row["source_url"]), "2026-09-30T12:00:00Z")
        self.assertEqual(self.row["status"], "rejected")
        self.assertEqual(self.row["source_miss_count"], "1")
        self.assertIn("title", self.row)

    def test_percent_escape_case_is_not_a_different_source_path(self):
        self.row['source_url']='https://example.com/product/%e2%81%a0own-part/'
        self.assertEqual(module.classify(self.row,404,'<title>Page Not Found</title>','https://example.com/product/%E2%81%A0own-part/')[0],'gone')
        self.assertEqual(module.classify(self.row,404,'<title>Page Not Found</title>','https://example.com/product/another-part/')[0],'unknown')

    def test_recommendation_sold_does_not_hide_available_item(self):
        body = '<h1>Toyota Corolla 2022</h1><div class="related"><span>Sold out</span></div>'
        self.assertEqual(module.classify(self.row, 200, body)[0], "active")
        body += '<script type="application/ld+json">{"@type":"Product","name":"Honda Civic","url":"https://example.com/car/2","offers":{"availability":"https://schema.org/SoldOut"}}</script>'
        self.assertEqual(module.classify(self.row, 200, body)[0], "active")

    def test_own_sold_badge(self):
        self.assertEqual(module.classify(self.row, 200, '<h1>Toyota Corolla 2022</h1><span>Item already sold</span>')[0], "sold")

    def test_sold_title_requires_exact_item(self):
        self.assertEqual(module.classify(self.row, 200, '<h1><span id="titletextonly">SOLD**Toyota Corolla 2022</span></h1>')[0], "sold")
        self.assertEqual(module.classify(self.row, 200, '<h1>Toyota Corolla 2022 | SOLD | SOLD |</h1>')[0], "sold")
        self.assertEqual(module.classify(self.row, 200, '<h1>Toyota Corolla 2022</h1><div class="related"><h1>SOLD**Toyota Corolla 2022</h1></div>')[0], "active")
        self.assertNotEqual(module.classify(self.row, 200, '<h1>SOLD**Toyota Corolla 2025</h1>')[0], "sold")

    def test_same_model_recommendation_offer_is_not_own_stock(self):
        body = '<h1>Toyota Corolla 2022</h1><script type="application/ld+json">{"@type":"Product","name":"Toyota Corolla 2022","url":"https://example.com/car/2","offers":{"availability":"https://schema.org/SoldOut"}}</script>'
        self.assertEqual(module.classify(self.row, 200, body)[0], "active")
        self.assertEqual(module.classify(self.row, 200, '<h1>Toyota Corolla 2022</h1><div class="up-sells"><span>Out of stock</span></div>')[0], "active")
        self.assertEqual(module.classify(self.row, 200, '<h1>Toyota Corolla 2022</h1><span>Out of stock</span>')[0], "unavailable")

    def test_delimited_sold_heading_outranks_stale_available_offer(self):
        offer = '<script type="application/ld+json">' + json.dumps({"@type": "Product", "url": self.row["source_url"], "offers": {"availability": "https://schema.org/InStock"}}) + '</script>'
        for title in ("Toyota Corolla 2022 - SOLD", "Toyota Corolla 2022 — SOLD ****", "SOLD - Toyota Corolla 2022", "**SOLD** Toyota Corolla 2022", "*** SOLD *** Toyota Corolla 2022"):
            with self.subTest(title=title):
                self.assertEqual(module.classify(self.row, 200, '<h1>' + title + '</h1>' + offer)[0], "sold")
        for title in ("Toyota Corolla 2025 - SOLD", "Toyota Corolla 2022 - SOLD AS IS", "Toyota Corolla 2022 - NEVER SOLD", "**SOLD** Toyota Corolla 2025", "**SOLD AS IS** Toyota Corolla 2022", "PENDING SOLD - Toyota Corolla 2022"):
            with self.subTest(title=title):
                self.assertNotEqual(module.classify(self.row, 200, '<h1>' + title + '</h1>' + offer)[0], "sold")

    def test_stock_with_available_variant(self):
        body = '<h1>Toyota Corolla 2022</h1><script type="application/ld+json">{"@type":"Product","url":"https://example.com/car/1","offers":[{"availability":"https://schema.org/SoldOut"},{"availability":"https://schema.org/InStock"}]}</script>'
        self.assertEqual(module.classify(self.row, 200, body)[0], "active")

    def test_stock_schema_with_literal_description_newline(self):
        body = '<h1>Toyota Corolla 2022</h1><script type="application/ld+json">{"@type":"Product","name":"Toyota Corolla 2022","description":"Actual description\nwith a newline","url":"https://example.com/car/1","offers":{"availability":"https://schema.org/OutOfStock"}}</script>'
        self.assertEqual(module.classify(self.row, 200, body)[0], "unavailable")

    def test_kijiji_terminal_status_requires_exact_detail_reference(self):
        url = "https://www.kijiji.ca/v-cars-trucks/hamilton/car/123"
        row = {**self.row, "source_url": url}
        def classify(status, query_id="123", ad_id="123", detail_url=url, http=200):
            query = "listing(" + json.dumps({"id": query_id, "trackView": True}) + ")"
            state = {"ROOT_QUERY": {query: {"__ref": "primary"}},
                     "primary": {"id": ad_id, "url": detail_url, "status": status},
                     "other": {"id": "555", "url": url + "5", "status": "SOLD"}}
            data = {"props": {"pageProps": {"__APOLLO_STATE__": state}}}
            html = '<h1>Toyota Corolla 2022</h1><script id="__NEXT_DATA__">' + json.dumps(data) + '</script>'
            return module.classify(row, http, html, url)[0]
        for status in ("EXPIRED", "DELETED", "REMOVED"):
            self.assertEqual(classify(status), "unavailable")
        self.assertEqual(classify("SOLD"), "sold")
        self.assertEqual(classify("ACTIVE"), "active")
        self.assertEqual(classify("EXPIRED", query_id="555"), "unknown")
        self.assertEqual(classify("EXPIRED", ad_id="555"), "unknown")
        self.assertEqual(classify("EXPIRED", detail_url=url + "5"), "unknown")
        self.assertEqual(classify("EXPIRED", http=429), "unknown")
        self.assertEqual(classify("PENDING"), "unknown")

    def test_property_notice_requires_primary_agent_panel_and_reference(self):
        url = "https://www.allsoppandallsopp.com/dubai/property/lettings/L-123"
        row = dict(self.row, source_url=url)
        fields = {"pba__broker_s_listing_id__c": ["L-123"], "pba__status__c": ["Lead Pool"]}
        details = {"hits": {"hits": [{"fields": fields}]}}
        state = {"props": {"pageProps": {"data": {"data": {"listingDetails": details}}}}}
        panel = ('<div class="property_details_agent_content"><div class="agent_contact">'
                 '<div class="info_banner"><p>This property is no longer available!</p></div></div></div>')

        def check(html):
            body = '<script id="__NEXT_DATA__">' + json.dumps(state) + '</script>' + html
            return module.classify(row, 200, body, url)[0]

        self.assertEqual(check(panel), "unavailable")
        self.assertEqual(check('<div class="related">' + panel + '</div>'), "unknown")
        self.assertEqual(check(''), "unknown")
        fields["pba__broker_s_listing_id__c"] = ["L-456"]
        self.assertEqual(check(panel), "unknown")

    def test_kijiji_slug_edit_requires_canonical_and_independent_identity(self):
        url = "https://www.kijiji.ca/v-cars-trucks/hamilton/car/123"
        photo = "https://media.kijiji.ca/photos/a"
        row = dict(self.row, source_url=url, image_urls=photo+"?rule=full", attributes='{"sellerId":"42"}')
        ad = {"url": url.replace("/car/", "/edited/"), "id": "123", "posterInfo": {"posterId": "42"},
              "title": "2022 Toyota Corolla", "imageUrls": [photo+"?rule=thumb"], "status": "ACTIVE"}
        state = {"ROOT_QUERY": {'listing({"id":"123"})': {"__ref": "primary"}}, "primary": ad}

        def check(canonical=url):
            data = {"props": {"pageProps": {"__APOLLO_STATE__": state}}}
            body = (f'<link rel="canonical" href="{canonical}"><h1>2022 Toyota Corolla</h1>'
                    '<script id="__NEXT_DATA__">' + json.dumps(data) + '</script>')
            return module.classify(row, 200, body, url)[0]

        self.assertEqual(check(), "active")
        ad["status"] = "EXPIRED"
        self.assertEqual(check(), "unavailable")
        self.assertEqual(check(url + "4"), "unknown")
        ad["posterInfo"]["posterId"] = "43"
        self.assertEqual(check(), "unknown")
        ad["posterInfo"]["posterId"] = "42"
        ad["imageUrls"] = []
        self.assertEqual(check(), "unknown")
        ad["title"] = row["title"]
        ad["url"] = "https://other.site/v-cars/foo/123"
        self.assertEqual(check(), "unknown")

    def test_samtronix_handle_migration_needs_identical_available_variant(self):
        url = "https://samtronixguyana.com/products/old"
        new = "https://samtronixguyana.com/products/current"
        row = dict(self.row, source_url=url, id="samtronix-gy-12", attributes='{"variantId":"51"}')
        product = dict(id=12, title=row["title"], handle="current", available=True,
                       variants=[dict(id=51, available=True)])

        def check():
            html = (f'<link rel="canonical" href="{new}"><script type="application/json" data-product-json>'
                    + json.dumps({"product": product}) + '</script>')
            return module.classify(row, 301, html, new)[0]

        self.assertEqual(check(), "active")
        product["variants"][0]["available"] = False
        self.assertEqual(check(), "unknown")
        product["variants"][0].update(id=52, available=True)
        self.assertEqual(check(), "unknown")
        product["id"] = 21
        self.assertEqual(check(), "unknown")

    def test_mccosme_collection_route_must_retain_exact_handle(self):
        site = "https://www.mccosme.com"
        row = dict(self.row, source_url=site+"/collections/all/products/cream")
        for handle, expected in [("cream", "active"), ("other", "unknown")]:
            new = site + "/products/" + handle
            product = {"@type": "Product", "url": new, "offers": [
                {"url": new + "?variant=3", "availability": "https://schema.org/InStock"}]}
            html = (f'<link rel="canonical" href="{new}"><script type="application/ld+json">'
                    + json.dumps(product) + '</script>')
            self.assertEqual(module.classify(row, 200, html, new)[0], expected)

    def test_sebu_json_needs_same_seller_id_photo_and_ad(self):
        url = "https://sebu.co.ke/ad-k5.html"
        photo = "https://pictures.sebu.co.ke/ads/image.jpg"
        row = dict(self.row, source_url=url, id="sebu-23", image_urls=photo, attributes='{"sellerId":"19"}')
        ad = dict(id="23", titleid="ad-k5.html", title=row["title"], userid=19, seller={"userid":"19"},
                  status="active", images=[{"url": photo}])
        for override, expected in [({}, "active"), ({"id": "22"}, "unknown"),
                                   ({"images": []}, "unknown"), ({"userid": 17}, "unknown")]:
            html = (f'<link rel="canonical" href="{url}"><h1></h1><script>const ad = JSON.parse(\''
                    + json.dumps({**ad, **override}) + '\')</script>')
            self.assertEqual(module.classify(row, 200, html, url)[0], expected)

    def test_craigslist_dealer_sale_requires_own_notice_title_and_vin(self):
        url = "https://www.craigslist.org/view/d/car/xyz"
        title = "2020 Ford F250 pickup Red"
        row = dict(self.row, title=title, source_url=url, attributes='{"vin":"W1KAF4GB0SR270495"}')
        body = (f'<h1><span id="titletextonly">{title}</span></h1>'
                '<div class="attrgroup"><div class="attr auto_vin">'
                '<span class="valu">W1KAF4GB0SR270495</span></div></div>'
                '<section id="postingbody"><div>QR Code Link to This Post</div>'
                '<big><b>SOLD - 2020 Ford F-250 pickup</b></big><br>'
                'Example Dealer - <b>555-555-0100</b><br>This vehicle has sold! '
                'Call for similar models available.</section>'
                '<script type="application/ld+json">{"@type":"Product",'
                f'"name":"{title}","url":"{url}",'
                '"offers":{"availability":"https://schema.org/InStock"}}</script>')
        self.assertEqual(module.classify(row, 200, body, url)[0], "sold")
        self.assertEqual(module.classify(row, 429, body, url)[0], "unknown")
        self.assertEqual(module.classify(row, 200, body, url + "/other")[0], "unknown")
        self.assertEqual(module.classify(row, 200, body.replace("270495", "270496"), url)[0], "unknown")
        for changed in (body.replace("SOLD -", "For sale -"),
                        body.replace("F-250", "F-150"),
                        body.replace("has sold!", "has never sold!"),
                        body.replace("auto_vin", "other_vin"),
                        body.replace("<big>", "Similar vehicles: <big>"),
                        body.replace("postingbody", "related")):
            self.assertNotIn(module.classify(row, 200, changed, url)[0], module.UNAVAILABLE)

    def test_replaced_vehicle_cannot_be_verified_by_similar_title(self):
        row = dict(self.row, source_url="https://www.craigslist.org/view/d/car/xyz",
                   attributes='{"vin":"W1KAF4GB0SR270495"}')
        body = ('<h1>Toyota Corolla 2022</h1><div class="attrgroup"><div class="attr auto_vin">'
                '<span class="valu">W1KAF4GB0SR270497</span></div></div>')
        self.assertEqual(module.classify(row, 200, body)[0], "unknown")

    def test_stale_import_cannot_clear_ledger_even_without_an_extra_review_hold(self):
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            feed, ledger = root/"feed.csv", root/"ledger.json"
            with feed.open("w") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(self.row))
                writer.writeheader()
                writer.writerow(self.row)
            prior = {module.source_key(self.row["source_url"]): {"availability":"gone","reason":"HTTP 410"}}
            ledger.write_text(json.dumps({"listings":prior}))
            response = SimpleNamespace(status_code=200, text="<h1>Toyota Corolla 2022</h1>", url=self.row["source_url"])
            args = ["check", "--files", str(feed), "--ledger", str(ledger), "--report", str(root/"report.json")]
            with patch("sys.argv", args), patch.object(module.requests.Session, "get", return_value=response):
                module.main()
            self.assertEqual(json.loads(ledger.read_text())["listings"], prior)
            with feed.open() as stream:
                self.assertEqual(next(csv.DictReader(stream))["status"], "rejected")

    def test_removed_kijiji_redirect(self):
        row = {**self.row, "source_url": "https://www.kijiji.ca/v-cars-trucks/hamilton/car/123"}
        self.assertEqual(module.classify(row, 200, "Search results", "https://www.kijiji.ca/b-hamilton/l80014?adRemoved=true")[0], "unavailable")
        self.assertEqual(module.classify(row, 200, "Search results", "https://www.kijiji.ca/b-hamilton/l80014?adRemoved=123")[0], "unavailable")
        self.assertEqual(module.classify(row, 200, "Search results", "https://www.kijiji.ca/b-hamilton/l80014?adRemoved=456")[0], "unknown")
        self.assertEqual(module.classify(row, 200, "Search results", "https://example.com/?adRemoved=true")[0], "unknown")

    def test_foreign_error_response_is_not_exact_removal(self):
        self.assertEqual(module.classify(self.row, 404, "Missing", "https://different.example/car/1")[0], "unknown")
        self.assertEqual(module.classify(self.row, 404, "<h1>Security check</h1>", self.row["source_url"])[0], "unknown")

    def test_search_redirect_is_not_matching_active_ad(self):
        self.assertEqual(module.classify(self.row, 200, '<h1>Toyota Corolla 2022 search results</h1>', 'https://example.com/search')[0], "unknown")

    def test_unknown_does_not_restore_confirmed_sold(self):
        self.row.update(source_availability="sold", status="rejected", sync_visibility="unavailable")
        module.apply_result(self.row, dict(availability="unknown", reason="Blocked", status=403, resolved_url=self.row["source_url"]), "2026-09-30T12:00:00Z")
        self.assertEqual(self.row["source_availability"], "sold")
        self.assertEqual(self.row["status"], "rejected")


if __name__ == "__main__":
    unittest.main()
