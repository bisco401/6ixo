#!/usr/bin/env python3
"""Import current public Guyana electronics and property listings.

Sources:
* Samtronix Guyana's public Shopify catalog for in-stock electronics.
* Guyana Home Hub's public verified property pages for sale and rent.

Only listings with a public Guyana phone number and at least one image are
eligible. The importer never signs in, opens private dashboards, or uses
transactional endpoints.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import requests
from bs4 import BeautifulSoup

from guyana_scrape import DEFAULT_CSV, clean, merge_csv


SAMTRONIX_BASE = "https://samtronixguyana.com"
SAMTRONIX_CATALOG = f"{SAMTRONIX_BASE}/products.json?limit=250"
SAMTRONIX_PHONE = "+5927000279"
HOME_HUB_BASE = "https://www.guyanahomehub.com"
HOME_HUB_PAGES = {
    "for_sale": f"{HOME_HUB_BASE}/properties/buy",
    "for_rent": f"{HOME_HUB_BASE}/properties/rent",
}
USER_AGENT = "6ixo-public-listing-import/1.0 (+https://6ixo.com)"
MANAGED_SOURCES = {"Samtronix Guyana", "Guyana Home Hub"}
_policy_file = Path(__file__).resolve().parent / 'scripts/source-access-policy.json'
SOURCE_ACCESS = json.loads(_policy_file.read_text()).get('sources', {}) if _policy_file.exists() else {}


def request_text(url: str, timeout: int = 60) -> str:
    policy = SOURCE_ACCESS.get(urlsplit(url).netloc.removeprefix('www.'), {})
    if policy.get('status') == 'deferred':
        raise RuntimeError('Source deferred: ' + policy['reason'])
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json,text/html;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return response.read().decode(response.headers.get_content_charset() or "utf-8", errors="replace")


def utc_iso(value: str | datetime | None = None) -> str:
    if isinstance(value, datetime):
        parsed = value
    elif value:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    else:
        parsed = datetime.now(timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def normalized_phone(value: Any) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 7:
        digits = f"592{digits}"
    return f"+{digits}" if len(digits) == 10 and digits.startswith("592") else ""


def format_gyd(value: Any, suffix: str = "") -> str:
    try:
        amount = float(str(value))
    except (TypeError, ValueError):
        return ""
    return f"G$ {amount:,.0f}{suffix}"


def electronics_subcategory(product_type: str, title: str) -> str:
    text = f"{product_type} {title}".lower()
    if re.search(r"tablet|ipad|galaxy\s+tab\b|apple\s+pencil|stylus", text):
        return "computers_tablets"
    if re.search(r"smart\s*watch|wearable", text):
        return "other"
    if re.search(r"phone|iphone|samsung galaxy|xiaomi|redmi|tecno|smartwatch|wearable|accessor", text):
        return "phones_accessories"
    if re.search(r"laptop|computer|tablet|ipad|printer|monitor|ssd|hard drive", text):
        return "computers_tablets"
    if re.search(r"gaming|console|playstation|xbox|controller", text):
        return "gaming"
    if re.search(r"television|smart tv|speaker|headphone|earbud|sound|audio|projector", text):
        return "tv_audio"
    if re.search(r"camera|drone", text):
        return "cameras"
    return "other"


def normalize_samtronix_product(product: dict[str, Any], *, status: str) -> dict[str, str] | None:
    available_variants = [variant for variant in product.get("variants") or [] if variant.get("available") is True]
    images = [clean(image.get("src")) for image in product.get("images") or [] if clean(image.get("src"))][:4]
    if not available_variants or not images:
        return None
    variant = min(available_variants, key=lambda item: float(item.get("price") or 0) or float("inf"))
    price = clean(variant.get("price"))
    title = clean(product.get("title"))
    handle = clean(product.get("handle"))
    source_url = f"{SAMTRONIX_BASE}/products/{handle}"
    published_at = utc_iso(product.get("published_at"))
    description = clean(BeautifulSoup(product.get("body_html") or "", "html.parser").get_text(" "))
    product_type = clean(product.get("product_type"))
    attributes = {
        "parser": "shopify_samtronix_guyana",
        "sourceKind": "retailer",
        "sourcePublishedAt": published_at,
        "sourceUpdatedAt": utc_iso(product.get("updated_at")) if product.get("updated_at") else "",
        "productType": product_type,
        "vendor": clean(product.get("vendor")),
        "tags": product.get("tags") if isinstance(product.get("tags"), list) else [],
        "variantId": str(variant.get("id") or ""),
        "contactSource": "public Samtronix Guyana store phone",
        "stockStatus": "in_stock",
    }
    facts = []
    native_description = BeautifulSoup(product.get('body_html') or '', 'html.parser')
    for node in native_description.select('tr,div,li'):
        children = node.find_all(recursive=False)
        if len(children) != 2: continue
        label, value = [clean(child.get_text(' ', strip=True)) for child in children]
        if re.fullmatch(r'[A-Za-z][A-Za-z0-9 ()/&+.-]{1,60}', label) and value and len(value) <= 800:
            facts.append({'label':label,'value':value})
    attributes.update(sourceSpecifications=facts, details=facts, detailsSourceUrl=source_url, detailsVerifiedAt=utc_iso(),
                      sourceProductId=product.get('id'), imageSourceUrl=source_url, imageVerifiedAt=utc_iso(),
                      contactScope='company_contact_stock_branch_unspecified',
                      listingIdentity={'sourceUrl':source_url,'title':title,'images':images,'phones':[SAMTRONIX_PHONE],'city':'','checkedAt':utc_iso()},
                      categoryReview={'sourceUrl':source_url,'title':title,'category':'electronics',
                                      'subcategory':electronics_subcategory(product_type,title),'reason':'Exact primary product type and title'})
    row = {
        "id": f"samtronix-gy-{product.get('id')}",
        "status": status,
        "target_surface": "marketplace",
        "app_category": "electronics",
        "app_subcategory": electronics_subcategory(product_type, title),
        "title": title,
        "price_text": format_gyd(price),
        "price_value": price,
        "currency": "GYD",
        "city": "",
        "country": "Guyana",
        "seller": "Samtronix Guyana",
        "phone": SAMTRONIX_PHONE,
        "description": description or f"In-stock {product_type or 'electronics'} product from Samtronix Guyana.",
        "image_urls": "|".join(images),
        "source_site": "Samtronix Guyana",
        "source_url": source_url,
        "scraped_at": published_at,
        "make": clean(product.get("vendor")),
        "model": "",
        "trim": "",
        "year": "",
        "condition": "",
        "transmission": "",
        "color": "",
        "mileage_km": "",
        "attributes": json.dumps(attributes, ensure_ascii=False, separators=(",", ":")),
        "source_availability": "active",
        "source_availability_checked_at": utc_iso(),
        "source_http_status": "200",
        "source_unavailable_reason": "",
        "source_last_seen_at": utc_iso(),
        "source_resolved_url": source_url,
        "source_miss_count": "0",
        "source_miss_recorded_at": "",
        "sync_visibility": "visible",
        "sync_visibility_reason": "",
    }
    required = (row["title"], row["price_value"], row["phone"], row["image_urls"], row["source_url"])
    return row if all(required) else None


def samtronix_public_row(body, url, *, status):
    """Read the exact public product and selected in-stock variant, without API access."""
    soup = BeautifulSoup(body, 'html.parser')
    canonical = soup.select_one('link[rel="canonical"]')
    if not canonical or canonical.get('href', '').rstrip('/') != url.rstrip('/'):
        raise ValueError('Exact Samtronix canonical product required')
    product = None
    for script in soup.select('script[type="application/json"]'):
        try: data = json.loads(script.get_text())
        except (ValueError, TypeError): continue
        own = data.get('product') if isinstance(data, dict) else None
        if isinstance(own, dict) and own.get('id') and own.get('handle') and own.get('variants'):
            if SAMTRONIX_BASE + '/products/' + own['handle'] == url:
                product = own; break
    heading = soup.select_one('h1')
    if not product or not heading or clean(heading.get_text(' ', strip=True)) != clean(product.get('title')):
        raise ValueError('Primary product ID, handle and title must match')
    phone = next((normalized_phone(link['href'][4:]) for link in soup.select('a[href^="tel:"]')
                  if normalized_phone(link['href'][4:])), '')
    if not phone or 'Guyana' not in soup.get_text(' ', strip=True) or not soup.select_one('img[alt="SAMTRONIX"]'):
        raise ValueError('Exact public Samtronix company contact required')
    offers = []
    for script in soup.select('script[type="application/ld+json"]'):
        try: entity = json.loads(script.get_text())
        except (ValueError, TypeError): continue
        if (isinstance(entity, dict) and entity.get('@type') == 'Product'
                and urljoin(url, entity.get('url') or '').rstrip('/') == url.rstrip('/')
                and clean(entity.get('name')) == clean(product['title'])):
            own_offers = entity.get('offers') or []
            offers += own_offers if isinstance(own_offers, list) else [own_offers]
    selected = None
    for variant in product['variants']:
        if variant.get('available') is not True: continue
        for offer in offers:
            if not isinstance(offer, dict): continue
            offer_url = urljoin(url, offer.get('url') or '')
            if (offer_url.split('?')[0] != url or not re.search(r'(?:\?|&)variant=' + re.escape(str(variant['id'])) + r'(?:&|$)', offer_url)
                    or offer.get('availability') != 'https://schema.org/InStock' or offer.get('priceCurrency') != 'GYD'):
                continue
            try: matching_price = float(offer['price']) > 0 and float(offer['price']) == float(variant['price']) / 100
            except (ValueError, TypeError, KeyError): matching_price = False
            if matching_price: selected = {**variant, 'price': str(offer['price'])}; break
        if selected: break
    if not selected: raise ValueError('Exact available variant and advertised GYD price required')
    images = [{'src': urljoin(url, image)} for image in product.get('images', []) if isinstance(image, str)]
    normalized = {**product, 'variants': [selected], 'images': images,
                  'body_html': product.get('description') or '', 'product_type': product.get('type') or ''}
    row = normalize_samtronix_product(normalized, status=status)
    if not row: raise ValueError('Usable primary product photos required')
    # Country and company contact are public; the stock's branch is unspecified.
    row.update(city='', condition='', seller='SAMTRONIX', phone=phone)
    attrs = json.loads(row['attributes']); facts = []
    description = BeautifulSoup(normalized['body_html'], 'html.parser')
    for tr in description.select('tr'):
        cells = tr.find_all(['th','td'], recursive=False)
        if len(cells) == 2: facts.append({'label': clean(cells[0].get_text()), 'value': clean(cells[1].get_text())})
    for dl in description.select('dl'):
        for dt in dl.select('dt'):
            dd = dt.find_next_sibling('dd')
            if dd: facts.append({'label': clean(dt.get_text()), 'value': clean(dd.get_text())})
    for node in description.select('div,li'):
        children = node.find_all(recursive=False)
        if len(children) == 2:
            label, value = [clean(child.get_text(' ', strip=True)) for child in children]
            if re.fullmatch(r'[A-Za-z][A-Za-z0-9 ()/&+.-]{1,60}', label) and value and len(value) <= 800:
                facts.append({'label':label, 'value':value})
    if selected.get('title') and selected['title'] != 'Default Title':
        facts.append({'label':'Variant', 'value':selected['title']})
    attrs.update(sourceProductId=product['id'], contactSource=url, contactScope='company_contact_stock_branch_unspecified',
                 sourceSpecifications=facts, details=facts, detailsSourceUrl=url, detailsVerifiedAt=utc_iso(),
                 imageSourceUrl=url, imageVerifiedAt=utc_iso(),
                 listingIdentity={'sourceUrl':url, 'title':row['title'], 'images':row['image_urls'].split('|'),
                                  'phones':[phone], 'city':'', 'checkedAt':utc_iso()})
    attrs['categoryReview'] = {'sourceUrl':url, 'title':row['title'], 'category':'electronics',
                               'subcategory':row['app_subcategory'], 'reason':'Exact primary product type and title'}
    row['description'] = clean(description.get_text(' ', strip=True))[:1000]
    row['attributes'] = json.dumps(attrs, ensure_ascii=False)
    return row


def scrape_samtronix_browser(*, limit, status, crawl4ai_url, cache_dir=None):
    def render(urls):
        response = requests.post(crawl4ai_url, json={'urls':urls,
            'browser_config':{'type':'BrowserConfig','params':{'headless':True}},
            'crawler_config':{'type':'CrawlerRunConfig','params':{'stream':False,'cache_mode':'bypass','page_timeout':30000}}}, timeout=180)
        response.raise_for_status(); result = {}
        for item in response.json().get('results', []):
            url = item.get('url'); resolved = item.get('redirected_url') or url
            if (url not in urls or not isinstance(resolved, str) or not item.get('success')
                    or item.get('status_code') != 200 or resolved.split('?')[0] != url.split('?')[0]): continue
            body = item.get('html') or ''; result[url] = body
            if cache_dir:
                cache_dir.mkdir(parents=True, exist_ok=True); stem = cache_dir/hashlib.sha256(url.encode()).hexdigest()
                stem.with_suffix('.html').write_text(body)
                stem.with_suffix('.json').write_text(json.dumps({'url':url,'status':200,'resolvedUrl':resolved}))
        return result
    catalogs = [SAMTRONIX_BASE + '/collections/all?sort_by=created-descending&page=' + str(page) for page in range(1,4)]
    links = []
    for body in render(catalogs).values():
        for node in BeautifulSoup(body, 'html.parser').select('a[href]'):
            candidate = urljoin(SAMTRONIX_BASE, node['href']).split('?')[0].split('#')[0]
            parts = urlsplit(candidate)
            if parts.netloc != urlsplit(SAMTRONIX_BASE).netloc: continue
            match = re.fullmatch(r'(?:/collections/[^/]+)?/products/([^/]+)/?', parts.path)
            if match: links.append(SAMTRONIX_BASE + '/products/' + match[1])
    rows = []; links = list(dict.fromkeys(links))[:max(limit*3,limit)]
    for start in range(0,len(links),12):
        for url, body in render(links[start:start+12]).items():
            try: rows.append(samtronix_public_row(body,url,status=status))
            except ValueError: continue
            if len(rows) >= limit: return rows
    if not rows: raise RuntimeError('Public Samtronix browser discovery did not yield verified current stock')
    return rows


def scrape_samtronix(*, limit: int, status: str, crawl4ai_url='', cache_dir=None) -> list[dict[str, str]]:
    try: payload = json.loads(request_text(SAMTRONIX_CATALOG))
    except HTTPError as error:
        if error.code not in (403,429) or not crawl4ai_url: raise
        return scrape_samtronix_browser(limit=limit,status=status,crawl4ai_url=crawl4ai_url,cache_dir=cache_dir)
    products = payload.get("products") if isinstance(payload, dict) else []
    rows = [normalize_samtronix_product(product, status=status) for product in products or []]
    eligible = [row for row in rows if row]
    eligible.sort(key=lambda row: json.loads(row["attributes"])["sourcePublishedAt"], reverse=True)
    return eligible[: max(0, limit)]


def home_hub_links(page_html: str) -> list[str]:
    soup = BeautifulSoup(page_html, "html.parser")
    links: list[str] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = clean(anchor.get("href"))
        if not re.fullmatch(r"/properties/(?!buy|rent|commercial|developments)[a-z0-9-]+", href):
            continue
        url = urljoin(HOME_HUB_BASE, href)
        if url not in seen:
            seen.add(url)
            links.append(url)
    return links


def decode_home_hub_property(page_html: str) -> dict[str, Any] | None:
    marker = page_html.find('\\"owner_whatsapp\\"')
    start = page_html.rfind('{\\"id\\"', 0, marker)
    if marker < 0 or start < 0:
        return None
    script_end = page_html.find("</script>", marker)
    encoded_tail = page_html[start:script_end]
    string_end = encoded_tail.rfind('\\n\"]')
    if string_end > 0:
        encoded_tail = encoded_tail[:string_end]
    try:
        decoded_tail = json.loads(f'"{encoded_tail}"')
        value, _ = json.JSONDecoder().raw_decode(decoded_tail)
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def timestamp_from_images(images: list[str]) -> str:
    timestamps: list[int] = []
    for url in images:
        match = re.search(r"/(1[0-9]{12})-[^/]+\.(?:jpe?g|png|webp)(?:\?|$)", url, re.I)
        if match:
            timestamps.append(int(match.group(1)))
    if not timestamps:
        return utc_iso()
    return utc_iso(datetime.fromtimestamp(max(timestamps) / 1000, tz=timezone.utc))


def normalize_home_hub_property(
    property_data: dict[str, Any],
    source_url: str,
    *,
    listing_type: str,
    status: str,
) -> dict[str, str] | None:
    if clean(property_data.get("status")).lower() != "active":
        return None
    images = [urljoin(source_url, clean(value)) for value in property_data.get("images") or [] if clean(value)][:4]
    profile = property_data.get("agent_profile") if isinstance(property_data.get("agent_profile"), dict) else {}
    phone = normalized_phone(property_data.get("owner_whatsapp") or profile.get("phone"))
    if not phone or not images:
        return None
    source_id = clean(property_data.get("id")) or clean(property_data.get("slug"))
    source_posted_at = timestamp_from_images(images)
    first_name = clean(profile.get("first_name"))
    last_name = clean(profile.get("last_name"))
    seller = clean(f"{first_name} {last_name}")
    property_type = clean(property_data.get("property_type"))
    price = clean(property_data.get("price"))
    neighborhood = clean(property_data.get("neighborhood"))
    city = clean(neighborhood.split(",", 1)[0]) or clean(property_data.get("city"))
    rent_suffix = "/month" if listing_type == "for_rent" else ""
    description = clean(property_data.get("description"))
    if not description or re.fullmatch(r"\$[a-z0-9]+", description, re.I):
        listing_label = "for rent" if listing_type == "for_rent" else "for sale"
        facts = []
        if property_data.get("bedrooms") not in (None, ""):
            facts.append(f"{clean(property_data.get('bedrooms'))} bedroom")
        if property_data.get("bathrooms") not in (None, ""):
            facts.append(f"{clean(property_data.get('bathrooms'))} bathroom")
        fact_text = f" Features: {', '.join(facts)}." if facts else ""
        description = (
            f"{property_type or 'Property'} {listing_label} in {city + ', ' if city else ''}Guyana."
            f"{fact_text} Contact {seller} for full details and current availability."
        )
    attributes = {
        "parser": "guyana_home_hub_public_property",
        "sourcePostedAt": source_posted_at,
        "propertyType": property_type,
        "bedrooms": property_data.get("bedrooms"),
        "bathrooms": property_data.get("bathrooms"),
        "listingType": listing_type,
        "propertyStatus": clean(property_data.get("status")),
        "agentSlug": clean(profile.get("slug")),
        "verifiedAgent": bool(profile.get("is_verified_agent")),
        "contactSource": "public listing owner/agent WhatsApp",
    }
    row = {
        "id": f"homehub-gy-{source_id}",
        "status": status,
        "target_surface": "marketplace",
        "app_category": "real_estate",
        "app_subcategory": listing_type,
        "title": clean(property_data.get("title")),
        "price_text": format_gyd(price, rent_suffix),
        "price_value": price,
        "currency": clean(property_data.get("currency")) or "GYD",
        "city": city,
        "country": "Guyana",
        "seller": seller,
        "phone": phone,
        "description": description,
        "image_urls": "|".join(images),
        "source_site": "Guyana Home Hub",
        "source_url": source_url,
        "scraped_at": source_posted_at,
        "make": "",
        "model": "",
        "trim": "",
        "year": clean(property_data.get("year_built")),
        "condition": clean(property_data.get("condition")),
        "transmission": "",
        "color": "",
        "mileage_km": "",
        "attributes": json.dumps(attributes, ensure_ascii=False, separators=(",", ":")),
        "source_availability": "active",
        "source_availability_checked_at": utc_iso(),
        "source_http_status": "200",
        "source_unavailable_reason": "",
        "source_last_seen_at": utc_iso(),
        "source_resolved_url": source_url,
        "source_miss_count": "0",
        "source_miss_recorded_at": "",
        "sync_visibility": "visible",
        "sync_visibility_reason": "",
    }
    required = (row["id"], row["title"], row["phone"], row["image_urls"], row["source_url"])
    return row if all(required) else None


def scrape_home_hub(*, limit: int, status: str, delay: float) -> list[dict[str, str]]:
    if limit <= 0:
        return []
    per_type = max(1, (limit + 1) // 2)
    rows: list[dict[str, str]] = []
    for listing_type, page_url in HOME_HUB_PAGES.items():
        links = home_hub_links(request_text(page_url))[:per_type]
        for source_url in links:
            property_data = decode_home_hub_property(request_text(source_url))
            if property_data:
                row = normalize_home_hub_property(
                    property_data,
                    source_url,
                    listing_type=listing_type,
                    status=status,
                )
                if row:
                    rows.append(row)
            if delay > 0:
                time.sleep(delay)
    rows.sort(key=lambda row: row["scraped_at"], reverse=True)
    return rows[:limit]


def csv_fieldnames(path: Path) -> list[str]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle).fieldnames or [])


def align_rows_to_csv(path: Path, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep the deployed CSV schema stable while allowing it to evolve later."""
    headers = csv_fieldnames(path)
    return [{header: row.get(header, "") for header in headers} for row in rows]


def prune_missing_managed_rows(
    path: Path,
    current_rows: list[dict[str, str]],
    *,
    dry_run: bool,
) -> int:
    """Remove older managed-source rows that are no longer in the current feed."""
    raw_text = path.read_text(encoding="utf-8-sig")
    with io.StringIO(raw_text, newline="") as handle:
        reader = csv.DictReader(handle)
        headers = list(reader.fieldnames or [])
        rows = list(reader)

    current_urls: dict[str, set[str]] = {source: set() for source in MANAGED_SOURCES}
    for row in current_rows:
        source = clean(row.get("source_site"))
        source_url = clean(row.get("source_url"))
        if source in current_urls and source_url:
            current_urls[source].add(source_url)

    kept_rows: list[dict[str, str]] = []
    removed = 0
    for row in rows:
        source = clean(row.get("source_site"))
        is_managed_guyana_row = clean(row.get("country")).lower() == "guyana" and source in MANAGED_SOURCES
        if is_managed_guyana_row and clean(row.get("source_url")) not in current_urls[source]:
            removed += 1
            continue
        kept_rows.append(row)

    if removed and not dry_run:
        with tempfile.NamedTemporaryFile(
            "w",
            newline="",
            encoding="utf-8",
            dir=path.parent,
            delete=False,
        ) as handle:
            writer = csv.DictWriter(handle, fieldnames=headers, extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            writer.writerows({header: row.get(header, "") for header in headers} for row in kept_rows)
            temporary = Path(handle.name)
        temporary.replace(path)
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    parser.add_argument("--max-electronics", type=int, default=12)
    parser.add_argument("--max-properties", type=int, default=20)
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--status", choices=("pending", "published"), default="published")
    parser.add_argument("--refresh-existing", action="store_true")
    parser.add_argument("--prune-missing", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--crawl4ai-url", default=os.getenv("CRAWL4AI_URL", ""))
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--report", type=Path, default=Path("output/guyana-marketplace-refresh-report.json"))
    args = parser.parse_args()

    failures = []
    deferred = []
    batches = {}
    for source, scrape in [
        ("Samtronix Guyana", lambda: scrape_samtronix(limit=max(0, args.max_electronics), status=args.status,
            crawl4ai_url=args.crawl4ai_url, cache_dir=args.cache_dir)),
        ("Guyana Home Hub", lambda: scrape_home_hub(limit=max(0, args.max_properties), status=args.status, delay=max(0, args.delay))),
    ]:
        if source == 'Guyana Home Hub' and SOURCE_ACCESS.get('guyanahomehub.com', {}).get('status') == 'deferred':
            deferred.append({'source':source,'reason':SOURCE_ACCESS['guyanahomehub.com']['reason']})
            batches[source] = []
            continue
        try:
            batches[source] = scrape()
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
            failures.append({"source": source, "reason": str(error)[:240]})
            batches[source] = []
    electronics, properties = batches["Samtronix Guyana"], batches["Guyana Home Hub"]
    normalized = electronics + properties
    by_url = {row["source_url"]: row for row in normalized}
    normalized = sorted(by_url.values(), key=lambda row: row["scraped_at"], reverse=True)
    removed = prune_missing_managed_rows(args.csv, normalized, dry_run=args.dry_run) if args.prune_missing and not failures and not deferred else 0
    normalized = align_rows_to_csv(args.csv, normalized)
    inserted, updated = merge_csv(
        args.csv,
        normalized,
        dry_run=args.dry_run,
        refresh_existing=args.refresh_existing,
    )
    report = {
        "sources": {name: len(rows) for name, rows in batches.items()},
        "eligible_public_listings": len(normalized), "inserted": inserted,
        "updated": updated, "removed": removed, "status": args.status,
        "dry_run": args.dry_run, "failures": failures, "deferred": deferred,
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 1 if failures else (0 if normalized else 2)


if __name__ == "__main__":
    raise SystemExit(main())
