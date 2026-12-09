# Ghana and Kenya dealer imports

`refresh-africa-dealer-listings.py` adds new listings to the shared `data/scraped-listings.csv` feed. The existing marketplace refresh workflow runs each dealer independently five times a day (01:17, 06:17, 11:17, 16:17 and 21:17 UTC; GitHub can delay scheduled jobs). `dealer_sources_only=true` is available for a manual verification run without unrelated legacy crawlers. Source failures are reported after successful additions have been published.

| Source | Market | Public discovery |
|---|---|---|
| MachineWura | Accra, Ghana electronics | Sitemap and exact Product pages |
| TFB Networks | Accra, Ghana electronics | Sitemap and exact Product pages |
| EBA Motors | Accra, Ghana vehicles | The public catalogue, config and ID-specific API used by its website |
| CarNation Auto Mart | Nairobi, Kenya vehicles | Vehicle sitemap and exact Car pages |
| Hive Motors Ltd | Nairobi, Kenya vehicles | Sitemap plus homepage new arrivals and exact Car pages |

Baron Autos is excluded pending authentic vehicle-photo evidence. No login, hidden contact lookup or private endpoint is used.

Run `python scripts/refresh-africa-dealer-listings.py --dry-run --export output/africa-dealer-candidates.json` to verify candidates without changing feeds. Use `--sources eba` (or another source ID) to isolate one dealer. An ordinary run only appends new source URLs. Known URLs, including aliases and review holds, and unavailable-source tombstones are skipped. Existing ads and original source posting dates are preserved. Newly discovered inventory is not necessarily newly posted by the seller.

Publication requires an exact primary URL/ID, matching title, confirmed public dealer phone and location, local currency, a positive advertised price, explicit availability, and reachable primary photos. Related galleries, placeholders, generated-image filenames and Unsplash images are excluded. Retained photos are limited to four to match the feed contract. A failed image request is retried once; missing images never get replaced by another item's photos. Price outliers below KES 500,000 / GHS 20,000 for cars are held for manual review, not corrected with guessed values. Hive's conflicting NewCondition field is omitted, so a fresh import is never automatically described as a new car. EBA condition stays unspecified unless supported by source data.

The normal daily shared availability check uses EBA's exact public vehicle API to detect sold/removed cars; its HTML shell alone cannot prove availability. Transient errors and unrecognized responses retain existing stock. The other dealers' exact structured offers are handled by the existing availability checker.

Validation:

- `python -m unittest discover -s tests -p test_africa_dealer_refresh.py`
- `python -m unittest discover -s tests -p test_listing_availability.py`
- `python -m unittest discover -s tests -p test_listing_discovery_cadence.py`
- `node scripts/africa-dealer-publication.test.cjs output/africa-dealer-candidates.json`
- `npm run test:listings`, `npm run test:location`, and `npm test`

The publication test runs the actual application normalizer, seller identity, country/city filters, photos, phone contacts, vehicle routing and duplicate source identity for the exported rows or current feed. Each workflow run retains a separate report and success checkpoint for every new dealer.
