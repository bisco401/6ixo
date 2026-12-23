#!/usr/bin/env python3
"""Import new Ghana/Kenya dealer stock with exact identity and public contacts."""
import argparse
import csv
import hashlib
import html
import importlib.util
import json
import math
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('dealer_refresh', ROOT / 'scripts/refresh-marketplace-listings.py')
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)
key, clean = refresh.availability.source_key, refresh.clean
SOURCES = {
    'valmont': dict(name='Valmont Gadgets', base='https://valmontgadgets.com', sitemap='/sitemap.xml', pattern=r'^/p/[^/]+$', phone='+233542451578', city='Accra', country='Ghana', currency='GHS', kind='product'),
    'patmos': dict(name='Patmos Varieties', base='https://patmosvarieties.com', sitemap='/sitemap.xml', pattern=r'^/p/[^/]+\.html$', phone='+233559915778', city='Accra', country='Ghana', currency='GHS', kind='product'),
    'machinewura': dict(name='MachineWura', base='https://machinewura.com', sitemap='/sitemap.xml', pattern=r'^/p/[^/]+$', phone='+233550314351', city='Accra', country='Ghana', currency='GHS', kind='product'),
    'tfb': dict(name='TFB Networks', base='https://www.tfbnetworks.com', sitemap='/sitemap.xml', pattern=r'^/product/[^/]+$', phone='+233505663141', city='Accra', country='Ghana', currency='GHS', kind='product'),
    'carnation': dict(name='CarNation Auto Mart', base='https://www.carnationkenya.com', sitemap='/sitemaps/cars.xml', pattern=r'^/cars/[^/]+$', phone='+254740666444', city='Nairobi', country='Kenya', currency='KES', kind='car'),
    'hive': dict(name='Hive Motors Ltd', base='https://www.hivemotorsltd.com', sitemap='/sitemap.xml', pattern=r'^/cars/[^/]+$', phone='+254722800436', city='Nairobi', country='Kenya', currency='KES', kind='car'),
    'eba': dict(name='EBA Motors', base='https://www.ebamotor.com', pattern=r'^/vehicle/\d+$', phone='+233540607221', city='Accra', country='Ghana', currency='GHS', kind='car'),
}


class Hold(ValueError):
    """Known ineligible inventory; retain report evidence without publishing."""


def tokens(value):
    return re.findall(r'\w+', html.unescape(str(value or '')).casefold())


def own_url(source, url):
    parts = urlsplit(url)
    return (parts.scheme == 'https' and key(url).split('/')[0] == key(source['base'])
            and not parts.query and not parts.fragment and re.fullmatch(source['pattern'], parts.path))


def amount(value, source):
    try:
        number = float(value)
    except (ValueError, TypeError):
        raise Hold('Missing advertised price')
    if not math.isfinite(number) or number <= 0:
        raise Hold('Missing positive finite price')
    # Flag incomplete asking prices, never substitute an estimate.
    if source['kind'] == 'car' and number < (500000 if source['currency'] == 'KES' else 20000):
        raise Hold('Vehicle price requires manual review')
    return str(int(number)) if number.is_integer() else str(number)


def source_date(value, checked):
    from ghana_marketplace_sync import parse_timestamp
    parsed = parse_timestamp(str(value or ''))
    # Do not turn a future timestamp into a newly posted ad.
    return str(value) if parsed and parsed <= parse_timestamp(checked) else ''


def make_row(sid, url, title, images, price, checked, product=None, posted='', description='', category=None):
    source = SOURCES[sid]
    if not own_url(source, url) or not title:
        raise ValueError('Exact public listing URL and title required')
    images = list(dict.fromkeys(urljoin(url, i) for i in images if isinstance(i, str) and i))
    if not images or any(re.search(r'placeholder|no.image|generated_image|unsplash|/logo', i, re.I) for i in images):
        raise Hold('Missing or suspect primary gallery')
    if any(urlsplit(i).scheme != 'https' for i in images):
        raise Hold('HTTPS product photos required')
    cat, sub = category or ('vehicles', 'vehicles')
    row = refresh.row_base(url, title, source['city'], source['country'], source['phone'], images,
                           cat, sub, checked, source['name'], 'africa-dealer-' + hashlib.sha256(key(url).encode()).hexdigest()[:18])
    posted = source_date(posted, checked)
    row.update(seller=source['name'], currency=source['currency'], price_value=amount(price, source),
               scraped_at=posted or checked, condition='', description=clean(BeautifulSoup(description or title, 'html.parser').get_text(' ', strip=True))[:1000])
    row['price_text'] = f"{source['currency']} {float(row['price_value']):,.2f}"
    if product and source['kind'] == 'car':
        row = refresh.retain_vehicle_schema_fields(row, {**product, 'url': url})
        mileage = product.get('mileageFromOdometer') or {}
        row.update(year=str(product.get('vehicleModelDate') or product.get('modelDate') or ''),
                   transmission=clean(product.get('vehicleTransmission')), color=clean(product.get('color')))
        if isinstance(mileage, dict) and mileage.get('unitCode') == 'KMT' and mileage.get('value') is not None:
            row['mileage_km'] = str(mileage['value'])
    attrs = json.loads(row['attributes'])
    # Hive's NewCondition conflicts with its visible fresh-import/used inventory.
    # Leave condition unspecified rather than copying that unreliable label.
    offer = (product or {}).get('offers') or {}
    condition = str(offer.get('itemCondition') or (product or {}).get('itemCondition') or '').rsplit('/', 1)[-1]
    if sid != 'hive':
        row['condition'] = {'UsedCondition': 'used', 'NewCondition': 'new', 'RefurbishedCondition': 'refurbished'}.get(condition, '')
        if row['condition'] == 'new' and float(row.get('mileage_km') or 0) > 1000:
            row['condition'] = ''
    attrs.update(parser='africa_public_dealer_v1', sourceKind='dealer', sourcePostedAt=posted,
                 listingIdentity={'sourceUrl': url, 'title': title, 'images': row['image_urls'].split('|'),
                                  'phones': [source['phone']], 'city': source['city'], 'checkedAt': checked})
    row['attributes'] = json.dumps(attrs, ensure_ascii=False)
    return row


def machinewura_photo_matches(soup, product, slug, stem, src):
    """Check a shortened accessory filename against the exact product panel."""
    words = slug.split('-')
    # Never drop a model number, colour, size or version. The store sometimes
    # omits one descriptive word when naming its accessory images.
    if len(words) < 3 or not any(
        token in {'selfie', 'gaming', 'desktop', 'wireless', 'led', 'phone', 'gooseneck', 'lazy', 'making', 'light'}
        and '-'.join(words[:i] + words[i+1:]) == stem for i, token in enumerate(words)
    ):
        return False
    sku = str(product.get('sku') or '')
    if not re.fullmatch(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}', sku):
        return False
    # Read serialized page data only. The component and nested record must
    # independently identify the same offer as the JSON-LD and the main img.
    panels = []
    for tag in soup.find_all('script'):
        match = re.fullmatch(r'self\.__next_f\.push\((.*)\);?', tag.get_text(strip=True), re.S)
        if not match:
            continue
        try:
            packet = json.loads(match[1])
        except ValueError:
            continue
        if not (isinstance(packet, list) and len(packet) == 2 and packet[0] == 1 and isinstance(packet[1], str)):
            continue
        for start in re.finditer(r'\{"slug":', packet[1]):
            try:
                panel, _ = json.JSONDecoder().raw_decode(packet[1], start.start())
            except ValueError:
                continue
            if panel.get('slug') == slug and 'product' in panel:
                panels.append(panel['product'])
    if len(panels) != 1 or not isinstance(panels[0], dict):
        return False
    item = panels[0]
    return (item.get('id') == sku and item.get('slug') == slug
            and item.get('name') == product['name'] and item.get('category') == product.get('category')
            and item.get('image_url') == src and item.get('images') in ([], [src])
            and item.get('is_on_sale') is False and item.get('price') == product['offers']['price']
            and type(item.get('stock')) is int and item['stock'] > 0)


def ghana_store_product(sid, soup, product, images):
    """Check the primary purchase panel, excluding related items and instalments."""
    valmont = sid == 'valmont'
    source = SOURCES[sid]
    photo = soup.select_one('img[data-product-page-main-image]' if valmont else '.pdp .pim img')
    price = soup.select_one('[data-product-page-price]' if valmont else '#ppr')
    sku = clean(product.get('sku'))
    if not price or not sku or (valmont and price.get('data-product-id') != sku):
        raise Hold('No matching purchase panel')
    cash = re.fullmatch(r'GH₵\s*([\d,]+(?:\.\d+)?)', clean(price.get_text()))
    if not cash or amount(cash[1].replace(',', ''), source) != amount(product['offers'].get('price'), source):
        raise Hold('Cash price differs from the exact offer')
    if not photo or tokens(photo.get('alt')) != tokens(product['name']):
        raise Hold('Primary photo label differs from the product')
    src = urljoin(source['base'] + '/', photo.get('src', '')).split('?')[0]
    if src not in images or not src.startswith(source['base'] + ('/uploads/' if valmont else '/assets/products/')):
        raise Hold('Missing matching primary product photo')
    # Patmos sometimes reuses another model's gallery on a different SKU.
    image_sku = re.search(r'-(p\d+)\.\w+$', src, re.I)
    if not valmont and image_sku and image_sku[1].casefold() != sku.casefold():
        raise Hold('Photo belongs to another SKU')
    kind = clean(product.get('category')).casefold()
    if valmont:
        # A labelled gallery can still reuse a different iPhone variant's image.
        variant = r'iphone[ -]?(\d+)[ -]?(pro[ -]?max|plus|pro|mini|air)?'
        def model(text):
            match = re.search(variant, text, re.I)
            return (match[1], re.sub('[ -]', '', match[2] or '').lower()) if match else None
        if model(src) and model(product['name']) != model(src):
            raise Hold('Photo identifies a different phone model')
        if kind == 'travel_acc' and 'fan' in product['name'].casefold():
            return [src], ('other', 'appliances')
        sub = {'audio': 'audio_headphones', 'gaming': 'gaming_consoles',
               'laptops': 'computers_tablets', 'tablets': 'computers_tablets'}.get(kind)
        if kind in {'iphones', 'samsung', 'chargers', 'phone_acc', 'android', 'phones'}:
            sub = 'phones_accessories'
        return [src], ('electronics', sub or 'other')
    if kind == 'tvs':
        return [src], ('electronics', 'tv_video_home_theatre')
    if kind in {'furniture', 'mattresses'}:
        return [src], ('other', 'furniture')
    return [src], ('other', 'miscellaneous' if kind == 'bulbs & lighting' else 'appliances')


def parse_html(sid, body, url, checked):
    source = SOURCES[sid]
    soup = BeautifulSoup(body, 'html.parser')
    canonical = soup.select_one('link[rel="canonical"]')
    if not canonical or key(urljoin(url, canonical.get('href', ''))) != key(url):
        raise ValueError('Canonical identity does not match')
    heading = soup.select_one('h1')
    title = clean(heading.get_text(' ', strip=True)) if heading else ''
    entities = []
    for node in soup.select('script[type="application/ld+json"]'):
        try:
            entities.extend(refresh.availability.entities(json.loads(node.get_text())))
        except (ValueError, TypeError):
            pass
    products = []
    for product in entities:
        kinds = product.get('@type', [])
        if not set(kinds if isinstance(kinds, list) else [kinds]) & ({'Car'} if source['kind'] == 'car' else {'Product'}):
            continue
        offer = product.get('offers') or {}
        if not isinstance(offer, dict):
            continue
        own = product.get('url') or product.get('@id') or offer.get('url')
        if own and key(own) == key(url):
            products.append(product)
    if len(products) != 1:
        raise ValueError('Unique exact primary entity required')
    product = products[0]
    pt, ht = tokens(product.get('name')), tokens(title)
    if not ht or (pt != ht and not (sid == 'hive' and pt[1:] == ht and re.fullmatch(r'\d{4}', pt[0]))):
        raise ValueError('Product name does not match primary heading')
    title = clean(product['name'])
    phone_links = [re.sub(r'\D', '', a['href'].split('?')[0]) for a in soup.select('a[href^="tel:"],a[href*="wa.me/"]')]
    if source['phone'][1:] not in phone_links or source['city'].casefold() not in soup.get_text(' ', strip=True).casefold():
        raise ValueError('Public dealer phone/location changed')
    offer = product.get('offers') or {}
    if sid in ('valmont', 'patmos') and offer.get('@type') != 'Offer':
        raise Hold('No single priced offer for this product')
    if key(offer.get('url', '')) != key(url) or offer.get('priceCurrency') != source['currency']:
        raise ValueError('Offer identity or currency mismatch')
    if str(offer.get('availability', '')).rsplit('/', 1)[-1] != 'InStock':
        raise Hold('Not explicitly in stock')
    if (offer.get('seller') or {}).get('name') != source['name']:
        raise ValueError('Offer seller differs from public dealer')
    images = product.get('image') or []
    # Some metadata still points to stock photography while the primary
    # product panel has a local, labelled photo. Never import the stock URL.
    if sid == 'machinewura' and isinstance(images, list) and len(images) == 1 and isinstance(images[0], str) and images[0].startswith('https://images.unsplash.com/'):
        images = []
    if sid == 'machinewura' and not images:
        # Some exact offers omit the image from JSON-LD. Only trust the single
        # main product photo when its label and file both identify this item.
        photos = soup.select('main img')
        slug = urlsplit(url).path.rstrip('/').split('/')[-1]
        if len(photos) == 1 and clean(photos[0].get('alt', '')) == title + ' in Ghana - MachineWura':
            src = photos[0].get('src', '')
            # The product CDN also uses underscores, a revision and a
            # millisecond timestamp. Require the entire product identifier.
            match = re.fullmatch(r'/images/[a-z0-9-]+/([a-z0-9_-]+)\.(?:png|webp|jpe?g)', src)
            if match:
                stem = re.sub(r'(?:_v\d+)?_1\d{12}$', '', match[1]).replace('_', '-')
                original_slug = slug
                # A UUID prefix appended by the catalogue is not a model
                # number. Strip it only when confirmed by this product's SKU.
                sku = str(product.get('sku', ''))
                if re.fullmatch(r'[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}', sku):
                    slug = slug.removesuffix('-' + sku[:6])
                # Apple silicon filenames join the chip and Pro suffix.
                if stem == slug or stem == re.sub(r'(?<=-m)(\d+)-pro$', r'\1pro', slug):
                    images = [src]
                elif machinewura_photo_matches(soup, product, original_slug, stem, src):
                    images = [src]
    images = images if isinstance(images, list) else [images]
    images = [i.get('contentUrl') or i.get('url') if isinstance(i, dict) else i for i in images]
    category = None
    if sid in ('valmont', 'patmos'):
        images, category = ghana_store_product(sid, soup, product, images)
    elif source['kind'] == 'product':
        kind = str(product.get('category') or '').casefold()
        if re.search(r'\bblood pressure monitor\b', title, re.I):
            category = ('other', 'miscellaneous')
        elif re.search(r'\bphone (?:mount|stand|holder)\b', title, re.I):
            category = ('electronics', 'phones_accessories')
        elif re.search(r'\b(?:headsets?|microphones?)\b', title, re.I):
            category = ('electronics', 'audio_headphones')
        elif 'laptop' in kind or re.search(r'\b(?:laptop|thinkpad|elitebook|latitude|macbook|zbook|omnibook|probook|desktop|tablet)\b', title, re.I):
            category = ('electronics', 'computers_tablets')
        elif re.search(r'phone|iphone|galaxy', kind + ' ' + title, re.I):
            category = ('electronics', 'phones_accessories')
        elif re.search(r'headphone|earbud|airpod|speaker|audio', kind + ' ' + title, re.I):
            category = ('electronics', 'audio_headphones')
        else:
            category = ('electronics', 'other')
    posted = product.get('datePublished') or product.get('datePosted') or ''
    if sid == 'carnation':
        match = re.search(r'First listed at .+? on (\d{1,2} [A-Za-z]{3} \d{4})\.', soup.get_text(' ', strip=True))
        if match:
            posted = datetime.strptime(match[1], '%d %b %Y').replace(tzinfo=timezone.utc).isoformat()
    description = product.get('description') or title
    own_description = ''
    if sid == 'hive':
        for about in soup.find_all('h2'):
            if tokens(re.sub(r'^About this\s*', '', about.get_text(' ', strip=True), flags=re.I)) == tokens(title):
                own_description = clean(' '.join(p.get_text(' ', strip=True) for p in about.parent.find_all('p')))
                if own_description:
                    description = own_description
                break
    row = make_row(sid, url, title, images, offer.get('price'), checked, product, posted, description, category)
    attrs = json.loads(row['attributes'])
    if own_description:
        attrs['sourceDescriptionFull'] = own_description
        capacities = {int(value.replace(',', '')) for value in re.findall(r'(?<![\d,.])(\d{1,2},\d{3}|\d{3,5})\s*cc\b', own_description, re.I)
                      if int(value.replace(',', '')) > 0}
        if len(capacities) == 1:
            capacity = next(iter(capacities))
            attrs['engineCc'] = capacity
            for field in ('details', 'sourceSpecifications'):
                attrs.setdefault(field, []).append({'label': 'Engine', 'value': str(capacity) + ' cc'})
    for dealer in entities:
        if (dealer.get('name') != source['name'] or key(dealer.get('url') or dealer.get('@id') or '') != key(source['base'])
                or re.sub(r'\D', '', str(dealer.get('telephone') or '')) != source['phone'][1:]):
            continue
        hours = dealer.get('openingHoursSpecification') or []
        hours = hours if isinstance(hours, list) else [hours]
        windows = []
        for window in hours:
            if not isinstance(window, dict) or not all(re.fullmatch(r'\d{2}:\d{2}', str(window.get(k) or '')) for k in ('opens', 'closes')):
                continue
            days = window.get('dayOfWeek') or []
            days = days if isinstance(days, list) else [days]
            if days:
                windows.append(', '.join(str(day).rsplit('/', 1)[-1] for day in days) + ': ' + window['opens'] + '–' + window['closes'])
        if windows:
            attrs['sourceOpeningHours'] = hours
            attrs['contactHours'] = '; '.join(windows)
            for field in ('details', 'sourceSpecifications'):
                attrs.setdefault(field, []).append({'label': 'Contact hours', 'value': attrs['contactHours']})
            break
    row['attributes'] = json.dumps(attrs, ensure_ascii=False)
    return row


def parse_eba(product, config, url, checked):
    source = SOURCES['eba']
    if not own_url(source, url) or str(product.get('id')) != urlsplit(url).path.rsplit('/', 1)[-1]:
        raise ValueError('Public API returned a different vehicle ID')
    if (config.get('brand_name') != source['name'] or re.sub(r'\D', '', config.get('phone', '')) != source['phone'][1:]
            or 'Accra, Ghana' not in config.get('address', '') or product.get('location') != 'Accra'):
        raise ValueError('Public dealer identity/contact/location changed')
    if product.get('status') != 'Available':
        raise Hold('Vehicle not available')
    if not product.get('brand') or not product.get('model') or not re.fullmatch(r'(?:19|20)\d{2}', str(product.get('year'))):
        raise ValueError('Exact vehicle make/model/year required')
    title = f"{product['year']} {product['brand']} {product['model']}"
    images = [i.get('url') for i in sorted(product.get('images') or [], key=lambda i: i.get('sort_order', 0))]
    if any(not isinstance(i, str) or not i.startswith('/uploads/') for i in images):
        raise ValueError('Unexpected vehicle gallery origin')
    schema = dict(brand={'name': product['brand']}, model=product['model'], vehicleModelDate=product['year'],
                  mileageFromOdometer={'value': product.get('mileage'), 'unitCode': 'KMT'}, color=product.get('color'),
                  vehicleTransmission=product.get('transmission'), fuelType=product.get('fuel_type'), bodyType=product.get('body_type'))
    row = make_row('eba', url, title, images, product.get('price'), checked, schema, product.get('created_at'), product.get('description'))
    attrs = json.loads(row['attributes'])
    attrs.update(publicApiSource=source['base'] + '/api/public/vehicles/' + str(product['id']),
                 contactSource=source['base'] + '/api/public/config')
    engine = clean(product.get('engine_size'))
    if engine:
        attrs['engineText'] = engine
        for field in ('details', 'sourceSpecifications'):
            attrs.setdefault(field, []).append({'label': 'Engine', 'value': engine})
    features = clean(product.get('features'))
    if features:
        attrs['sourceFeatureStatement'] = features
        for field in ('details', 'sourceSpecifications'):
            attrs.setdefault(field, []).append({'label': 'Features (source)', 'value': features})
    row['attributes'] = json.dumps(attrs, ensure_ascii=False)
    return row


def discover(sid, fetch):
    source = SOURCES[sid]
    if sid == 'eba':
        catalog = json.loads(fetch(source['base'] + '/api/public/vehicles'))
        if not isinstance(catalog, list):
            raise ValueError('Expected public vehicle catalogue')
        return list(dict.fromkeys(source['base'] + '/vehicle/' + str(p['id']) for p in catalog if isinstance(p, dict) and str(p.get('id', '')).isdigit()))
    root = ET.fromstring(fetch(source['base'] + source['sitemap']))
    urls = [n.text for n in root.iter() if n.tag.endswith('loc') and n.text and own_url(source, n.text)]
    if sid == 'hive':
        # New arrivals can appear on the homepage before reaching the sitemap.
        soup = BeautifulSoup(fetch(source['base'] + '/'), 'html.parser')
        urls = [urljoin(source['base'], a['href']).split('#')[0] for a in soup.select('a[href]')
                if own_url(source, urljoin(source['base'], a['href']).split('#')[0])] + urls
    return list({key(url): url for url in urls}.values())


def verified_photos(row, get):
    good = []
    for url in row['image_urls'].split('|'):
        for attempt in range(2):
            try:
                with get(url, stream=True, timeout=20) as response:
                    if refresh.image_response_is_usable(response):
                        good.append(url)
                        break
            except requests.RequestException:
                pass
            if attempt == 0:
                time.sleep(.3)
    if not good:
        raise Hold('No reachable exact product photo')
    row['image_urls'] = '|'.join(good)
    attrs = json.loads(row['attributes'])
    attrs['listingIdentity']['images'] = good
    row['attributes'] = json.dumps(attrs, ensure_ascii=False)
    return row


def run(sid, fetch, get, known, unavailable, checked, candidate_limit=250, limit=100, workers=3):
    urls = discover(sid, fetch)
    if not urls:
        raise ValueError('No inventory URLs discovered')
    candidates = [u for u in urls if key(u) not in known and key(u) not in unavailable][:candidate_limit]
    config = json.loads(fetch(SOURCES[sid]['base'] + '/api/public/config')) if sid == 'eba' else None
    def load(url):
        try:
            if sid == 'eba':
                product = json.loads(fetch(SOURCES[sid]['base'] + '/api/public/vehicles/' + url.rsplit('/', 1)[-1]))
                row = parse_eba(product, config, url, checked)
            else:
                row = parse_html(sid, fetch(url), url, checked)
            return verified_photos(row, get), None
        except Hold as e:
            return None, dict(url=url, kind='held', reason=str(e))
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            return None, dict(url=url, kind='error', reason=str(e)[:250])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(load, candidates))
    rows = [r for r, _ in results if r][:limit]
    issues = [i for _, i in results if i]
    return rows, dict(discovered=len(urls), checked=len(candidates), verified=len(rows),
                      held=sum(i['kind'] == 'held' for i in issues), errors=sum(i['kind'] == 'error' for i in issues), issues=issues)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sources', default=','.join(SOURCES))
    parser.add_argument('--candidate-limit', type=int, default=250)
    parser.add_argument('--limit-per-source', type=int, default=100)
    parser.add_argument('--workers', type=int, default=3)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--report', type=Path, default=Path('output/africa-dealer-refresh-report.json'))
    parser.add_argument('--export', type=Path, help='Save verified candidate rows as JSON for publication testing')
    args = parser.parse_args()
    checked = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    known = {key(refresh.availability.source_url(r)) for f in refresh.availability.FEEDS for r in csv.DictReader((ROOT / f).open())}
    unavailable = set(json.loads((ROOT / 'data/listing-availability.json').read_text()).get('listings', {}))
    repairs = json.loads((ROOT / 'data/listing-integrity-repairs.json').read_text()).get('listings', {})
    unavailable.update(url for url, repair in repairs.items() if repair.get('holdReason'))
    browser = refresh.Browser()
    def fetch(url):
        response = browser.get(url, headers={'User-Agent': refresh.availability.USER_AGENT}, timeout=25)
        response.raise_for_status()
        if key(response.url) != key(url):
            raise ValueError('Redirect away from requested source identity')
        return response.text
    rows, reports = [], {}
    for sid in args.sources.split(','):
        if sid not in SOURCES:
            parser.error('Unknown source: ' + sid)
        try:
            found, report = run(sid, fetch, requests.get, known, unavailable, checked,
                                args.candidate_limit, args.limit_per_source, args.workers)
            rows.extend(found)
            reports[sid] = report
        except (requests.RequestException, ValueError, KeyError, TypeError, ET.ParseError) as e:
            reports[sid] = dict(errors=1, error=str(e)[:250])
        print(sid + ': ' + json.dumps({k: v for k, v in reports[sid].items() if k != 'issues'}), flush=True)
    merged = {} if args.dry_run or not rows else refresh.merge(ROOT / 'data/scraped-listings.csv', rows, new_only=True)
    report = dict(browser=browser.stats, checkedAt=checked, dryRun=args.dry_run, sources=reports, eligible=len(rows), merged=merged)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    if args.export:
        args.export.parent.mkdir(parents=True, exist_ok=True)
        args.export.write_text(json.dumps(rows, indent=2) + '\n')
    if any(r.get('errors') for r in reports.values()):
        raise SystemExit('Source errors recorded; successful additions retained, other inventory unchanged')


if __name__ == '__main__':
    main()
