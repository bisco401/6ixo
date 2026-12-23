# Ghana and Kenya dealer imports

`refresh-africa-dealer-listings.py` adds new listings to the shared `data/scraped-listings.csv` feed. The marketplace workflow schedules each dealer independently every four hours, starting at 01:17 UTC. GitHub can delay scheduled jobs. Use `dealer_sources_only=true` for a manual run limited to these dealers. Successful additions can publish even if another source fails.

| Source | Market | Public discovery |
|---|---|---|
| Valmont Gadgets | Accra, Ghana electronics | Sitemap, product offer and visible price, SKU and main photo |
| Patmos Varieties | Accra, Ghana appliances, TVs and home goods | Sitemap, product offer, cash price and main photo |
| MachineWura | Accra, Ghana electronics | Sitemap and exact Product pages |
| TFB Networks | Accra, Ghana electronics | Sitemap and exact Product pages |
| EBA Motors | Accra, Ghana vehicles | The public catalogue, config and ID-specific API used by its website |
| CarNation Auto Mart | Nairobi, Kenya vehicles | Vehicle sitemap and exact Car pages |
| Hive Motors Ltd | Nairobi, Kenya vehicles | Sitemap plus homepage new arrivals and exact Car pages |

Baron Autos is excluded pending authentic vehicle-photo evidence. No login, hidden contact lookup or private endpoint is used.

Run `python scripts/refresh-africa-dealer-listings.py --dry-run --export output/africa-dealer-candidates.json` to verify candidates without changing feeds. Use `--sources eba` (or another source ID) to isolate one dealer. An ordinary run only appends new source URLs. Known URLs, including aliases and review holds, and unavailable-source tombstones are skipped. Existing ads and original source posting dates are preserved. Newly discovered inventory is not necessarily newly posted by the seller.

Publication requires an exact primary URL/ID, matching title, confirmed public dealer phone and location, local currency, a positive advertised price, explicit availability, and reachable primary photos. Related galleries, placeholders, generated-image filenames and Unsplash images are excluded. Retained photos are limited to four to match the feed contract. A failed image request is retried once; missing images never get replaced by another item's photos. Price outliers below KES 500,000 / GHS 20,000 for cars are held for manual review, not corrected with guessed values. Hive's conflicting NewCondition field is omitted, so a fresh import is never automatically described as a new car. EBA condition stays unspecified unless supported by source data.

The shared availability check uses EBA's exact public vehicle API to detect sold or removed cars. Transient errors and unrecognized responses retain existing stock. The existing availability checker handles the other dealers' exact structured offers.

The separate jobs step checks recent Jobly Ghana postings. A vacancy needs a matching role and employer, a public phone in the ad, a work location, a flyer and an open deadline. The availability check reads the closing date from the vacancy body on subsequent runs.

Validation:

- `python -m unittest discover -s tests -p test_africa_dealer_refresh.py`
- `python -m unittest discover -s tests -p test_listing_availability.py`
- `python -m unittest discover -s tests -p test_listing_discovery_cadence.py`
- `node scripts/africa-dealer-publication.test.cjs output/africa-dealer-candidates.json`
- `npm run test:listings`, `npm run test:location`, and `npm test`

The publication test runs the actual application normalizer, seller identity, country/city filters, photos, phone contacts, vehicle routing and duplicate source identity for the exported rows or current feed. Each workflow run retains a separate report and success checkpoint for every new dealer.
