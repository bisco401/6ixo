#!/usr/bin/env python3
"""Refresh photo/phone-equipped ads across the site's existing source regions."""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import re
import sys
import threading
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import kijiji_scrape as kijiji

spec = importlib.util.spec_from_file_location("availability", ROOT / "scripts/check-listing-availability.py")
availability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(availability)

NANP = re.compile(r"(?<!\d)(?:\+?1[ .-]*)?\(?([2-9]\d{2})\)?[ .-]*([2-9]\d{2})[ .-]*(\d{4})(?!\d)")
CANADA = [
    ("Hamilton", "hamilton", "80014"), ("Toronto", "city-of-toronto", "1700273"),
    ("Brampton", "brampton", "1700276"), ("Mississauga", "mississauga-peel-region", "1700276"),
    ("Scarborough", "scarborough", "1700272"), ("Vaughan", "markham-york-region", "1700274"),
    ("Edmonton", "edmonton", "1700203"), ("Waterloo", "kitchener-waterloo", "1700212"),
    ("Cambridge", "cambridge", "1700210"), ("Ottawa", "ottawa", "1700185"),
    ("Montreal", "ville-de-montreal", "1700281"), ("Windsor", "windsor-area-on", "1700220"),
    ("Winnipeg", "winnipeg", "1700192"), ("Canada", "canada", "0"),
]
K_CATEGORIES = [("cars-trucks", "174", "vehicles", "vehicles"),
                ("auto-parts-tires", "31", "vehicles", "auto_parts"),
                ("real-estate", "34", "real_estate", "for_sale"),
                ("electronics", "15", "electronics", "other")]
CL_CATEGORIES = [("cta", "vehicles", "vehicles"), ("pta", "vehicles", "auto_parts"),
                 ("rea", "real_estate", "for_sale"), ("apa", "real_estate", "for_rent_long"),
                 ("ele", "electronics", "other"), ("ppa", "other", "appliances")]
# Canonical /view/d URLs no longer contain the source area's hostname.
CL_REGIONS = {
    "newyork": "New York City", "atlanta": "Atlanta / Metro",
    "miami": "Miami", "tampa": "Tampa Bay", "orlando": "Orlando", "jacksonville": "Jacksonville",
    "houston": "Houston / Surrounding", "dallas": "Dallas / Fort Worth", "austin": "Austin",
    "sanantonio": "San Antonio", "elpaso": "El Paso", "mcallen": "McAllen", "lubbock": "Lubbock",
}
US_STATES = dict(zip(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split(),
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming".split("|")))
JA_CATEGORIES = [("cars/", "vehicles", "vehicles"), ("car-parts/car-parts/", "vehicles", "auto_parts"),
                 ("car-parts/car-accessories/", "vehicles", "auto_parts"), ("car-parts/tyres-and-rims/", "vehicles", "tires_rims"),
                 ("other/real-estate/", "real_estate", "for_sale"), ("other/telephones/", "electronics", "phones_accessories"),
                 ("other/computers-and-games/", "electronics", "computers_tablets"), ("other/electronics-and-appliances/", "electronics", "other")]


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def public_contact_hours(body):
    text=BeautifulSoup(body,'html.parser').get_text(' ',strip=True)
    day=r'(?:Mon(?:day)?|Tue(?:s(?:day)?)?|Wed(?:nesday)?|Thu(?:r(?:s(?:day)?)?)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)'
    marker=r'[ap]\.?m\.?'
    hour=rf'(?:\d{{1,2}}:\d{{2}}\s*(?:{marker})?|\d{{1,2}}\s*{marker})'
    pattern=rf'\b{day}\s*(?:-|–|—|to|through)\s*{day}.{{0,35}}?{hour}\s*(?:-|–|—|to)\s*{hour}'
    matches=[m.group(0).strip() for m in re.finditer(pattern,text,re.I)]
    everyday=rf'\b(?:open\s+)?(?:every\s*day|daily|7\s*days\s*(?:a|per)\s*week)\b.{{0,20}}?{hour}\s*(?:-|–|—|to)\s*{hour}'
    matches.extend(m.group(0).strip() for m in re.finditer(everyday,text,re.I))
    # Preserve explicitly labelled seller calling/opening windows, including
    # descriptions that supply clock times without a weekday range.
    labelled=rf'\b(?:call(?:ing)?|contact|office|business|opening)\s*(?:hours)?\s*(?:between|from|:)?\s*(?:the\s+hours\s+of\s*)?{hour}\s*(?:-|–|—|to|and)\s*{hour}(?:\s+only)?'
    matches.extend(m.group(0).strip() for m in re.finditer(labelled,text,re.I))
    closed=rf'\b(?:office|store|shop|business)\s+closed\s+(?:on\s+)?{day}(?:\s*(?:,|and|&|/)\s*{day})*'
    matches.extend(m.group(0).strip() for m in re.finditer(closed,text,re.I))
    return '; '.join(dict.fromkeys(matches))


def public_phone(text, country):
    if country in {"Canada", "United States", "Jamaica"}:
        matches = []
        for m in NANP.finditer(text):
            # A Craigslist posting ID or a bare model/SKU is never a phone.
            if re.search(r"(?:posting\s*(?:id|#)|sku|stock\s*(?:#|number))\s*[:#]?\s*$", text[max(0, m.start()-25):m.start()], re.I):
                continue
            context = text[max(0, m.start()-60):m.end()+25]
            if not re.search(r"call|text|phone|contact|whatsapp|tel|cell|\+1|\(\d{3}\)", context, re.I):
                continue
            digits = "".join(m.groups())
            if digits in kijiji.NON_SELLER_PHONES:
                continue
            if country == "Jamaica" and digits[:3] not in {"876", "658"}:
                continue
            matches.append("+1" + digits)
        return " | ".join(dict.fromkeys(matches))
    return ""


def vehicle_request_or_service(title):
    text = unicodedata.normalize("NFKD", title.casefold()).encode("ascii", "ignore").decode()
    intent = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return bool(re.search(
        r"^(?:looking for|in search of|wanted|wtb|we buy|buying|cash for|income approves you)\b"
        r"|\b(?:towing services?|free towing for scrap|pre purchase inspections?|truck tire installation guy|"
        r"mechanic mobile service|mobile mechanic service|seasonal tire swaps|flat tire repair mobile service|"
        r"diesel def system specialist)\b",
        intent,
    )) or bool(re.search(
        r"\b(?:(?:scrap|junk) (?:cars?|vehicles?|trucks?) removal|auto insurance rates?|"
        r"cash for (?:your |scrap |junk )?(?:cars?|vehicles?|trucks?))\b", intent,
    ))


def row_base(url, title, city, country, phone, images, category, subcategory, checked, source, ident="", *, allow_unspecified_city=False):
    if category == "vehicles" and vehicle_request_or_service(title or ""):
        raise ValueError("Purchase request or service is outside vehicle inventory")
    if not all((url, title, phone, images)) or (not city and not allow_unspecified_city):
        raise ValueError("Missing source title, city, public phone, or gallery")
    images = [i for i in images if i.startswith("https://") and not re.search("placeholder|logo|no.image", i, re.I)][:4]
    if not images:
        raise ValueError("No source gallery")
    return dict(id=ident or f"import-{hashlib.sha256(url.encode()).hexdigest()[:18]}", status="published",
                target_surface="vehicles" if category == "vehicles" else "marketplace", app_category=category,
                app_subcategory=subcategory, title=title, city=city, country=country, phone=phone,
                image_urls="|".join(images), source_site=source, source_url=url, scraped_at=checked,
                source_availability="active", source_availability_checked_at=checked, source_last_seen_at=checked,
                source_http_status="200", source_resolved_url=url, source_miss_count="0", source_miss_recorded_at="",
                source_unavailable_reason="", sync_visibility="visible", sync_visibility_reason="",
                attributes=json.dumps({"parser": "public_marketplace_refresh", "contactSource": url, "phoneVerifiedAt": checked,
                                       "imageSourceUrl": url, "imageVerifiedAt": checked, "imageIntegrityVersion": "2026-09-16.1"}, separators=(",", ":")))


def product_schema(body):
    soup = BeautifulSoup(body, "html.parser")
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        for entity in availability.entities(value):
            kinds = entity.get("@type", [])
            kinds = kinds if isinstance(kinds, list) else [kinds]
            if set(kinds) & {"Product", "Car", "Vehicle", "Apartment", "House", "SingleFamilyResidence", "RealEstateListing"}:
                return soup, entity
    return soup, {}


def craigslist_source_category(soup, url):
    routes = {
        **{code: ('vehicles', 'vehicles') for code in ['cta', 'ctd', 'cto']},
        **{code: ('vehicles', 'auto_parts') for code in ['pta', 'ptd', 'pto']},
        **{code: ('vehicles', 'tires_rims') for code in ['wta', 'wtd', 'wto']},
        **{code: ('real_estate', 'for_sale') for code in ['rea', 'reb', 'reo']},
        **{code: ('real_estate', 'for_rent_long') for code in ['apa', 'roo', 'sub']},
        'ele': ('electronics', 'other'), 'mob': ('electronics', 'phones_accessories'),
        'fua': ('other', 'furniture_home_decor'), 'tls': ('other', 'tools_equipment'),
        'cla': ('clothing', 'other'), 'ppa': ('other', 'appliances'),
        'sss': ('services', 'other'), 'jjj': ('jobs', 'other'),
    }
    for nav in soup.select('nav.breadcrumbs-container, #crumbs'):
        if nav.find_parent(id='postingbody'):
            continue
        links = nav.select('a[href]')
        for link in reversed(links):
            parts = urlsplit(urljoin(url, link['href']))
            if parts.hostname != 'craigslist.org' and not (parts.hostname or '').endswith('.craigslist.org'):
                continue
            code = parse_qs(parts.query).get('cat', [''])[0]
            if not code:
                match = re.search(r'/search/([a-z]{3})/?$', parts.path)
                code = match[1] if match else ''
            if code in routes:
                return (*routes[code], code)
    return None


def craigslist_source_specifications(soup):
    facts = []
    for node in soup.select('.attrgroup .attr'):
        label, value = node.select_one('.labl'), node.select_one('.valu')
        if label and value:
            facts.append({'label': clean(label.get_text()).rstrip(':'), 'value': clean(value.get_text())})
    for selector, label in [('.attrgroup .year', 'Year'), ('.attrgroup .makemodel', 'Make/model')]:
        node = soup.select_one(selector)
        if node:
            facts.append({'label': label, 'value': clean(node.get_text())})
    # Older source pages place each complete label/value pair in one span.
    for node in soup.select('.attrgroup > span'):
        pair = clean(node.get_text(' ', strip=True)).split(':', 1)
        if len(pair) == 2 and len(pair[0]) < 55:
            facts.append({'label': pair[0].strip(), 'value': pair[1].strip()})
    return facts


CRAIGSLIST_AMOUNT = r"\$\s*(\d[\d,]*(?:\.\d{1,2})?)(?:\s*([kK])\b)?"


def craigslist_amount(match):
    value = match.group(1).replace(",", "")
    if match.group(2):
        return str(int(Decimal(value) * 1000))
    return value


def craigslist_vehicle_price(description, title, source_price):
    """Distinguish an asking price from the seller's financing examples."""
    amount = CRAIGSLIST_AMOUNT
    text = clean(description)
    terms = []
    for label, pattern in [
        ("Down payment (source)", rf"(?:down\s*payment|enganche)\s*[:_–—-]*\s*{amount}"),
        ("Down payment (source)", rf"{amount}\s*(?:down\b|drive\s*off\b|de\s+enganche\b)"),
        ("Monthly payment (source)", rf"(?:monthly\s*(?:payment)?|mensualidad)\s*[:_–—-]*\s*{amount}"),
    ]:
        for match in re.finditer(pattern, f"{title} {text}", re.I):
            value = craigslist_amount(match)
            if not any(t["label"] == label and t["amount"] == value for t in terms):
                terms.append({"label": label, "value": match.group(0), "amount": value, "currency": "USD"})
    cash = re.search(rf"(?:cash\s*price|precio\s+del\s+veh[ií]culo|precio\s+de\s+contado)\s*[:_–—-]*\s*{amount}", text, re.I)
    if cash:
        return f"{float(craigslist_amount(cash)):.2f}", terms, "cash_price"
    try:
        financing_amount = any(float(t["amount"]) == float(source_price) for t in terms)
    except (ValueError, TypeError):
        financing_amount = False
    return ("", terms, "financing_only") if financing_amount or (terms and not source_price) else (str(source_price or ""), terms, "")


def craigslist_source_seller(soup, product):
    offers = product.get("offers") or {}
    seller = product.get("seller") or (offers.get("seller") if isinstance(offers, dict) else {}) or {}
    if isinstance(seller, dict) and seller.get("name"):
        return clean(seller["name"])
    post = soup.select_one("#postingbody")
    text = clean(post.get_text(" ", strip=True)) if post else ""
    # Accept a name only when the primary post explicitly pairs it with
    # the advertised contact. Ignore dealer banners and other page content.
    names = set()
    for pattern in (r"\boffered by:\s*([\w .&'’-]{2,70}?)\s+[—–-]\s*",
                    r"\bcall\s*/\s*text\s+([A-Za-z'’-]{2,25})\s+ASAP:\s*"):
        for declaration in re.finditer(pattern, text, re.I):
            number = NANP.match(text, declaration.end())
            if number and "+1" + "".join(number.groups()) in public_phone(text, "United States").split(" | "):
                names.add(declaration[1].strip())
    if len(names) == 1:
        return names.pop()
    for declaration in [r"🏪\s*(Callahan Auto Parts)\b",
                        r"Come in today!\s*(Choice Ride Inc)\s+6009 Dawson St",
                        r"\bat (RJ Fox Automotive),\s*801 David Walker Dr"]:
        match = re.search(declaration, text, re.I)
        if match:
            return match[1]
    return ""


def craigslist_row(body, url, region, category, subcategory, checked):
    soup, product = product_schema(body)
    post = soup.select_one("#postingbody")
    if not post or not product:
        raise ValueError("No exact posting body/product")
    source_category = craigslist_source_category(soup, url)
    if source_category:
        category, subcategory, _ = source_category
    description = re.sub(r"^QR Code Link to This Post\s*", "", clean(post.get_text(" ", strip=True)), flags=re.I)
    phone = public_phone(description, "United States")
    offers = product.get("offers") or {}
    address = offers.get("availableAtOrFrom", {}).get("address", {}) or product.get("address", {})
    if not offers.get("price"):
        visible_price = soup.select_one(".postingtitletext .price")
        if visible_price:
            matched_price = re.fullmatch(CRAIGSLIST_AMOUNT, clean(visible_price.get_text()))
            if matched_price:
                offers = {**offers, "price": craigslist_amount(matched_price)}
    city = clean(address.get("addressLocality") or region)
    images = product.get("image", []) or [img.get("src", "") for img in soup.select('.gallery img, .slide img')]
    images = images if isinstance(images, list) else [images]
    images = [re.sub(r"_\d+x\d+(?=\.)", "_1200x900", i) for i in images]
    row = row_base(url, clean(product.get("name")), city, "United States", phone, images, category, subcategory, checked, "Craigslist", "craigslist-" + url.rstrip("/").rsplit("/", 1)[-1])
    row.update(description=description, price_value=str(offers.get("price") or ""), currency="USD",
               price_text=f"US$ {float(offers['price']):,.0f}" if offers.get("price") else "Contact seller",
               seller=craigslist_source_seller(soup, product), year=(re.search(r"\b(?:19|20)\d{2}\b", row["title"])[0] if category == "vehicles" and subcategory == "vehicles" and re.search(r"\b(?:19|20)\d{2}\b", row["title"]) else ""))
    attrs = json.loads(row["attributes"])
    if category == "vehicles" and subcategory == "vehicles":
        price, terms, kind = craigslist_vehicle_price(description, row["title"], offers.get("price"))
        if terms or kind:
            row.update(price_value=price, price_text=f"US$ {float(price):,.0f}" if price else "Contact seller")
            attrs.update(sourcePaymentTerms=terms, sourcePriceKind=kind)
    attrs.update(sourceRegion=region, sourceCategory=subcategory if category == "vehicles" else category, sourcePostedAt=(soup.select_one("time[datetime]") or {}).get("datetime", ""))
    # Search area can contain cross-posts from other states; use the item's address.
    source_state = clean(address.get("addressRegion"))
    if source_state:
        attrs["region"] = US_STATES.get(source_state.upper(), source_state)
        if attrs["region"] == "New York" and city in {"Brooklyn", "Bronx", "Manhattan", "Queens", "Staten Island"}:
            attrs["searchMetro"] = "New York City"
    if source_category:
        attrs['sourceCategoryCode'] = source_category[2]
    facts = craigslist_source_specifications(soup)
    facts.extend({"label": term["label"], "value": term["value"]} for term in attrs.get("sourcePaymentTerms", []))
    # The source's US odometer is unitless; do not label it as kilometres.
    facts = [{**fact, 'label': 'Odometer (source units)'} if fact['label'].lower() == 'odometer' else fact for fact in facts]
    attrs.update(details=facts, sourceSpecifications=facts, detailsSourceUrl=url, detailsVerifiedAt=checked)
    fields = {'year': 'year', 'condition': 'condition', 'transmission': 'transmission',
              'paint color': 'color', 'drive': 'drivetrain', 'fuel': 'fuel', 'title status': 'titleStatus'}
    for fact in facts:
        field = fields.get(fact['label'].lower())
        if field:
            attrs[field] = fact['value']
            if field in {'year', 'condition', 'transmission', 'color'}:
                row[field] = fact['value']
    # Keep the genuine town; metro records enable searching the existing region.
    attrs["metro"] = region
    row["attributes"] = json.dumps(attrs, separators=(",", ":"))
    return row


def verify_gallery(row):
    """Check each exact gallery photo. Keep the identity proof in sync."""
    working = []
    for image in dict.fromkeys(row["image_urls"].split("|")):
        try:
            with requests.get(image, headers={"User-Agent": availability.USER_AGENT}, stream=True, timeout=20) as response:
                if image_response_is_usable(response):
                    working.append(image)
        except requests.RequestException:
            continue
    if not working:
        return False
    row["image_urls"] = "|".join(working)
    attrs = json.loads(row["attributes"])
    if attrs.get("listingIdentity"):
        attrs["listingIdentity"]["images"] = working
        row["attributes"] = json.dumps(attrs, separators=(",", ":"))
    return True


def image_response_is_usable(response):
    if response.status_code != 200:
        return False
    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type.startswith("image/"):
        return True
    if content_type not in {"", "application/octet-stream", "binary/octet-stream"}:
        return False
    try:
        header = response.raw.read(32, decode_content=True)
    except Exception:
        return False
    return (header.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a"))
            or header[:4] == b"RIFF" and header[8:12] == b"WEBP"
            or header[4:8] == b"ftyp" and header[8:12] in {b"avif", b"avis"})


def jacars_source_category(soup, url):
    """Use only breadcrumbs belonging to this exact ad, not search recommendations."""
    own = []
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            nodes = list(availability.entities(json.loads(tag.get_text())))
        except (ValueError, TypeError):
            continue
        for node in nodes:
            if node.get('@type') != 'BreadcrumbList':
                continue
            items = sorted(node.get('itemListElement') or [], key=lambda item: item.get('position', 0))
            if not items or availability.source_key(str(items[-1].get('item', ''))) != availability.source_key(url):
                continue
            own = [urlsplit(str(item.get('item', ''))).path.strip('/') for item in items[:-1]]
    if not own:
        return None
    path = own[-1].lower()
    if 'real-estate' in path:
        return 'real_estate', 'for_rent_long' if 'rent' in path else 'for_sale', path
    if 'clothing-shoes-and-accessories' in path:
        sub = 'shoes' if '/shoes' in path else 'kids' if 'kids' in path else 'women' if 'women' in path else 'men' if '/men' in path else 'other'
        return 'clothing', sub, path
    if 'auto-parts' in path or 'car-parts' in path:
        return 'vehicles', 'tires_rims' if re.search('tires|tyres|rims', path) else 'auto_parts', path
    if path.startswith('vehicles/cars'):
        return 'vehicles', 'vehicles', path
    for segment, sub in [('telephones', 'phones_accessories'), ('computers', 'computers_tablets'), ('audio-visual', 'other')]:
        if segment in path:
            return 'electronics', sub, path
    return None


def retain_vehicle_schema_fields(row, product):
    if row.get('app_category') != 'vehicles' or availability.source_key(product.get('url') or product.get('@id') or '') != availability.source_key(row['source_url']):
        return row
    attrs = json.loads(row['attributes']); facts = list(attrs.get('details') or [])
    def value(v):
        if isinstance(v, dict): v = v.get('name') or v.get('value') or ''
        return clean(v) if v is not None else ''
    def add(key, label, v):
        if value(v).lower() not in {'', 'unknown', 'other', 'n/a', 'not specified'} and not attrs.get(key):
            attrs[key] = v; facts.append({'label': label, 'value': str(v)})
    engine = product.get('vehicleEngine') or {}
    if isinstance(engine, dict):
        displacement = engine.get('engineDisplacement') or {}
        if isinstance(displacement, dict):
            amount, unit = displacement.get('value'), value(displacement.get('unitCode') or displacement.get('unitText'))
            try: number = float(amount)
            except (TypeError, ValueError): number = 0
            if number > 0:
                litres = unit.lower() in {'ltr', 'l', 'liter', 'liters', 'litre', 'litres'}
                cubic = unit.lower() in {'cmq', 'cc', 'cm3', 'cm³'}
                if (litres or cubic) and not attrs.get('engineCc'):
                    cc = number * 1000 if litres else number
                    attrs['engineCc'] = int(cc) if cc.is_integer() else cc
                    facts.append({'label': 'Engine', 'value': f"{amount} {'L' if litres else unit}"})
                elif not (litres or cubic): facts.append({'label': 'Engine displacement (source units)', 'value': f'{amount} {unit}'.strip()})
        for name, key, label in [('engineType', 'engineType', 'Engine type'), ('name', 'engineModel', 'Engine model')]:
            add(key, label, value(engine.get(name)))
    for names, key, label in [(['vehicleSeatingCapacity', 'seatingCapacity', 'numberOfSeats'], 'seats', 'Seats'), (['numberOfDoors'], 'doors', 'Doors'), (['numberOfPreviousOwners', 'numberOfOwners'], 'ownerCount', 'Owners')]:
        for name in names:
            v = product.get(name)
            try: positive = float(v) > 0
            except (TypeError, ValueError): positive = False
            if positive: add(key, label, v); break
    drive = value(product.get('driveWheelConfiguration') or product.get('drivetrain'))
    if drive:
        drive = {'FourWheelDriveConfiguration':'4WD','AllWheelDriveConfiguration':'AWD','FrontWheelDriveConfiguration':'FWD','RearWheelDriveConfiguration':'RWD'}.get(drive.rstrip('/').rsplit('/',1)[-1], drive)
        add('drivetrain', 'Drivetrain', drive)
    for name, key, label in [('fuelType', 'fuel', 'Fuel'), ('vehicleTransmission', 'transmission', 'Transmission'), ('accidentHistory', 'accidentHistory', 'Accident history')]:
        add(key, label, value(product.get(name)))
    if row.get('app_subcategory') == 'vehicles':
        for key, raw in [('make', product.get('brand') or product.get('manufacturer')), ('model', product.get('model')), ('trim', product.get('trim') or product.get('vehicleTrim'))]:
            v = value(raw)
            if v.lower() not in {'', 'unknown', 'other', 'n/a', 'not specified'} and not row.get(key): row[key] = v; add(key, key.title(), v)
    attrs.update(details=facts, sourceSpecifications=facts, detailsSourceUrl=row['source_url'], detailsVerifiedAt=row['scraped_at'])
    row['attributes'] = json.dumps(attrs, separators=(',', ':'))
    return row


def jacars_row(body, url, category, subcategory, checked):
    soup, product = product_schema(body)
    source_category = jacars_source_category(soup, url)
    if source_category:
        # A broad cars breadcrumb does not overrule the specific parts inventory.
        if not (source_category[:2] == ('vehicles', 'vehicles') and category == 'vehicles' and subcategory in {'auto_parts', 'tires_rims'}):
            category, subcategory, _ = source_category
    contact = soup.select_one('[data-component="SidebarContacts"]')
    phone = public_phone("phone " + (contact.get_text(" ", strip=True) if contact else ""), "Jamaica")
    offer = product.get("offers") or {}
    if offer.get("availability", "").rsplit("/", 1)[-1] != "InStock":
        raise ValueError("Listing is not in stock")
    seller = offer.get("seller") or {}
    city = clean(seller.get("address", {}).get("addressLocality"))
    if not city:
        raise ValueError("Missing advertised city")
    ident = str(product.get("sku") or re.search(r"/adv/(\d+)", url)[1])
    row = row_base(url, clean(product.get("name")), city, "Jamaica", phone, product.get("image", []), category, subcategory, checked, "JACars", "jacars-" + ident)
    row.update(description=clean(product.get("description")), seller=clean(seller.get("name")), price_value=str(offer.get("price") or ""),
               currency=offer.get("priceCurrency") or "JMD", price_text=f"JA$ {float(offer['price']):,.0f}" if offer.get("price") else "Contact seller",
               year=str(product.get("productionDate") or ""), transmission=product.get("vehicleTransmission") or "",
               mileage_km=str(product.get("mileageFromOdometer", {}).get("value") or ""))
    if source_category:
        attrs = json.loads(row['attributes'])
        attrs.update(sourceCategory=source_category[2], sourceSubcategory=source_category[2].rsplit('/', 1)[-1])
        row['attributes'] = json.dumps(attrs, separators=(',', ':'))
    return retain_vehicle_schema_fields(row, product)


def kijiji_seller(item, state):
    """Resolve only the public profile referenced by this exact ad's poster ID."""
    poster_id = str((item.get("posterInfo") or {}).get("posterId") or "")
    if not poster_id:
        return ""
    query = "profile(" + json.dumps({"id": poster_id}, separators=(",", ":")) + ")"
    ref = (state.get("ROOT_QUERY") or {}).get(query)
    profile = state.get(ref.get("__ref")) if isinstance(ref, dict) else None
    if isinstance(profile, dict) and str(profile.get("id")) == poster_id:
        return clean(profile.get("name"))
    return ""


def kijiji_row(item, fallback_city, checked, detail_state=None):
    url, title = item.get("url", ""), clean(item.get("title"))
    intent = re.sub(r"[^a-z0-9]+", " ", title.lower())
    if (re.search(r"\b(?:we buy|we pay|paying|wanted|get cash for your car|cash for cars)\b", intent)
            and re.search(r"\b(?:cars?|scrap|towing|hyundai|kia)\b", intent)):
        raise ValueError("Buying or towing service is outside vehicle/parts inventory")
    location = item.get("location") or {}
    description = clean(item.get("description"))
    phone = public_phone(description + " " + title, "Canada")
    category, subcategory = "electronics", "other"
    slug = (re.search(r"/v-([^/]+)/", url) or [None, ""])[1]
    if re.search("parts|tires|rims|engine|transmission", slug):
        category, subcategory = "vehicles", "auto_parts"
    elif slug in {"cars-trucks", "motorcycles", "boats", "atv", "rv-motorhome"}:
        category, subcategory = "vehicles", "vehicles"
    elif re.search("rent|sale|apartments|commercial|room-rental|land", slug):
        category, subcategory = "real_estate", "for_sale" if "sale" in slug else "for_rent_long"
    elif not re.search("electronic|phone|computer|laptop|tablet|tv|camera|speaker|headphone|video-game|stereo|audio", slug):
        raise ValueError("Outside focus categories")
    city = clean(location.get("name"))
    if not city or city.casefold() == "canada":
        raise ValueError("Source ad has no specific location")
    row = row_base(url, title, city, "Canada", phone, [kijiji.normalize_image_url(i) for i in item.get("imageUrls", [])], category, subcategory, checked, "Kijiji", "kijiji-" + str(item["id"]))
    price = item.get("price") or {}
    row.update(description=description, price_value=str(float(price["amount"]) / 100) if isinstance(price.get("amount"), (int, float)) else "", currency="CAD",
               price_text=kijiji.format_price(price), seller=kijiji_seller(item, detail_state or {}), scraped_at=item.get("activationDate") or checked)
    attrs = json.loads(row["attributes"])
    attrs.update(sellerId=str((item.get("posterInfo") or {}).get("posterId") or ""), locationAddress=location.get("address"), sourcePostedAt=item.get("activationDate"), sourceLocationId=location.get("id"))
    if detail_state is not None:
        # The detail page can also contain other listings and other sellers.
        # Only the active primary query and its own profile can supply proof.
        parts = urlsplit(url)
        primary = [ref for key, ref in (detail_state.get("ROOT_QUERY") or {}).items()
                   if key.startswith("listing(") and isinstance(ref, dict)]
        if (parts.scheme != "https" or parts.hostname not in {"www.kijiji.ca", "kijiji.ca"}
                or parts.path.rstrip("/").split("/")[-1] != str(item["id"])
                or not any(detail_state.get(ref.get("__ref")) is item for ref in primary)
                or item.get("status") != "ACTIVE" or not row["seller"]):
            raise ValueError("Cannot verify active Kijiji listing and poster")
        gallery = list(dict.fromkeys(kijiji.normalize_image_url(i) for i in item["imageUrls"]
                                     if i and not re.search("placeholder|logo|no.image", i, re.I)))
        gallery = [i for i in gallery if i.startswith("https://")][:12]
        row["image_urls"] = "|".join(gallery)
        attrs["sourceIdentityRequired"] = True
        attrs["listingIdentity"] = dict(version="2026-10-07.1", sourceUrl=url, title=title,
                                        images=gallery, phones=phone.split(" | "), sellerId=attrs["sellerId"],
                                        city=city, checkedAt=checked)
    row["attributes"] = json.dumps(attrs, separators=(",", ":"))
    for attribute in (item.get("attributes") or {}).get("all", []):
        key = attribute.get("canonicalName")
        value = ", ".join(attribute.get("values") or [])
        if key in {"carmake", "carmodel", "caryear", "cartransmission", "carmileage", "carcolor"}:
            field = {"carmake": "make", "carmodel": "model", "caryear": "year", "cartransmission": "transmission", "carmileage": "mileage_km", "carcolor": "color"}[key]
            row[field] = value
    return row


def kenya_retail_row(body, url, checked):
    soup, product = product_schema(body)
    organization = None
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            for entity in availability.entities(json.loads(script.string or script.get_text())):
                if entity.get("@type") == "ComputerStore" and entity.get("name") == "Laptops in Kenya":
                    organization = entity
        except (ValueError, TypeError):
            pass
    if not organization or organization.get("address", {}).get("addressLocality") != "Nairobi":
        raise ValueError("Store identity/location not verified")
    phone = str(organization.get("telephone") or "").replace(" ", "")
    if not re.fullmatch(r"\+254[17]\d{8}", phone):
        raise ValueError("Missing complete public Kenyan store phone")
    offers = product.get("offers") or {}
    offers = offers if isinstance(offers, list) else [offers]
    offer = next((o for o in offers if o.get("availability", "").endswith("/InStock") and o.get("priceCurrency") == "KES"), None)
    if not offer:
        raise ValueError("No verified in-stock KES offer")
    heading = soup.select_one("h1")
    title = clean(heading.get_text(" ", strip=True)) if heading else clean(product.get("name"))
    images = product.get("image") or []
    images = images if isinstance(images, list) else [images]
    images = [i.get("url") if isinstance(i, dict) else i for i in images]
    row = row_base(url, title, "Nairobi", "Kenya", phone, images, "electronics", "computers_tablets", checked, "Laptops in Kenya", "kenya-retail-" + hashlib.sha256(url.encode()).hexdigest()[:16])
    description = soup.select_one(".woocommerce-product-details__short-description")
    row.update(seller="Laptops in Kenya", currency="KES", price_value=str(offer.get("price") or ""),
               price_text=f"KSh {float(offer['price']):,.0f}", description=clean(description.get_text(" ", strip=True)) if description else clean(product.get("description")))
    attrs = json.loads(row["attributes"])
    attrs.update(contactSource="public ComputerStore schema on exact product page", stockStatus="in_stock")
    row["attributes"] = json.dumps(attrs, separators=(",", ":"))
    return row


def merge(path, incoming, new_only=False):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        headers, existing = list(reader.fieldnames or []), list(reader)
    # Match by URL as well as ID so a changed importer cannot create duplicate ads.
    by_url = {availability.source_url(row).rstrip("/"): row for row in existing if availability.source_url(row)}
    def craigslist_identity(url):
        parts = urlsplit(url)
        match = re.fullmatch(r'/view/d/[^/]+/([A-Za-z0-9_-]+)', parts.path.rstrip('/'))
        return match[1] if parts.netloc.lower().removeprefix('www.') == 'craigslist.org' and match else ''
    by_craigslist = {craigslist_identity(availability.source_url(r)):r for r in existing if craigslist_identity(availability.source_url(r))}
    new, updated = 0, 0
    repair_file = path.parent / 'listing-integrity-repairs.json'
    availability_file = path.parent / 'listing-availability.json'
    repairs = json.loads(repair_file.read_text()).get('listings', {}) if repair_file.exists() else {}
    removals = json.loads(availability_file.read_text()).get('listings', {}) if availability_file.exists() else {}
    for row in incoming:
        old = by_url.get(row["source_url"].rstrip("/"))
        if not old and craigslist_identity(row['source_url']):
            old = by_craigslist.get(craigslist_identity(row['source_url']))
        sources = {availability.source_key(row['source_url'])}
        if old:
            sources.add(availability.source_key(availability.source_url(old)))
        # A newly parsed row is not permission to clear a manual review or
        # revive a removed item in another country's cached copy.
        if any(repairs.get(source, {}).get('holdReason')
               or removals.get(source, {}).get('availability') in availability.UNAVAILABLE for source in sources):
            continue
        visibility = old.get('sync_visibility', '') if old else ''
        if availability.is_review_state(visibility):
            continue
        if old:
            if new_only:
                continue
            row["id"] = old["id"]
            from ghana_marketplace_sync import preserve_listing_date
            row = preserve_listing_date(row, old)
            old.update(row)
            updated += 1
        else:
            existing.append(row)
            by_url[row["source_url"].rstrip("/")] = row
            new += 1
    headers = list(dict.fromkeys(headers + [key for row in existing for key in row]))
    temporary = path.with_suffix(".refresh.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writeheader(); writer.writerows(existing)
    temporary.replace(path)
    return {"new": new, "updated": updated}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", default="canada,craigslist,jamaica,kenya")
    parser.add_argument("--categories", default="", help="Comma-separated category filter; empty includes all categories")
    parser.add_argument("--new-only", action="store_true", help="Only import source URLs absent from all saved feeds")
    parser.add_argument("--limit-per-region-category", type=int, default=5)
    parser.add_argument("--candidate-limit", type=int, default=24)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--crawl4ai-url", default="")
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--report", type=Path, default=Path("output/marketplace-refresh-report.json"))
    args = parser.parse_args()
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    sources = set(args.sources.split(","))
    rows = list(csv.DictReader((ROOT / "data/scraped-listings.csv").open()))
    countries = {r.get("country") for r in rows}
    category_filter = set(filter(None, args.categories.split(",")))
    existing_urls = {availability.source_url(row).rstrip("/") for file in (ROOT / "data").glob("*.csv") for row in csv.DictReader(file.open())}
    def eligible_url(url):
        return not args.new_only or url.rstrip("/") not in existing_urls
    locks = defaultdict(lambda: threading.Semaphore(3))
    failures = []
    if args.cache_dir:
        args.cache_dir.mkdir(parents=True, exist_ok=True)
    def fetch(url):
        path = args.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".html") if args.cache_dir else None
        if path and path.exists():
            return path.read_text()
        with locks[urlsplit(url).netloc]:
            r = requests.get(url, headers={"User-Agent": availability.USER_AGENT}, timeout=30)
        if r.status_code in (403, 429) and urlsplit(url).netloc.removeprefix('www.') == 'kijiji.ca' and args.crawl4ai_url:
            rendered = crawl([url]).get(url)
            if rendered:
                return rendered
        r.raise_for_status()
        if path:
            path.write_text(r.text)
            path.with_suffix(".json").write_text(json.dumps({"url": url, "status": r.status_code, "resolvedUrl": r.url}))
        return r.text
    def crawl(urls, phone=False, cl_contact=False):
        if not args.crawl4ai_url:
            return {}
        params = {"stream": False, "cache_mode": "bypass", "page_timeout": 30000}
        if phone:
            params["js_code"] = 'await new Promise(r=>setTimeout(r,1000)); const b=document.querySelector(\'button[data-marker^="advert-cta_call-advert:"]\'); if(b){ b.click(); await new Promise(r=>setTimeout(r,1600)); }'
        if cl_contact:
            params["js_code"] = 'await new Promise(r=>setTimeout(r,500)); const b=document.querySelector("#postingbody a.show-contact"); if(b){ b.click(); await new Promise(r=>setTimeout(r,1200)); }'
        r = requests.post(args.crawl4ai_url, json={"urls": urls, "browser_config": {"type": "BrowserConfig", "params": {"headless": True}}, "crawler_config": {"type": "CrawlerRunConfig", "params": params}}, timeout=180)
        r.raise_for_status()
        items = {item["url"]: item for item in r.json().get("results", []) if item.get("success") and 200 <= int(item.get("status_code") or 0) < 400}
        result = {url: item.get("html") or "" for url, item in items.items()}
        if args.cache_dir:
            for url, body in result.items():
                stem = args.cache_dir / hashlib.sha256(url.encode()).hexdigest()
                stem.with_suffix(".html").write_text(body)
                item = items[url]
                stem.with_suffix(".json").write_text(json.dumps({"url": url, "status": int(item["status_code"]), "resolvedUrl": item.get("redirected_url") or url}))
        return result
    incoming = []
    if "canada" in sources:
        tasks = [(city, slug, loc, cat) for city, slug, loc in CANADA for cat in K_CATEGORIES if not category_filter or cat[2] in category_filter]
        def load_canada(task):
            city, slug, loc, (cat_slug, cat_id, category, subcategory) = task
            url = f"https://www.kijiji.ca/b-{cat_slug}/{slug}/c{cat_id}l{loc}?sort=dateDesc"
            found = []
            try:
                state = kijiji.extract_state(fetch(url))
                items = [item for item in state.values() if isinstance(item, dict) and item.get("title") and item.get("imageUrls") and item.get("url")]
                if not items:
                    raise ValueError("No recognizable inventory in the source catalogue")
                items = [item for item in items if eligible_url(item.get("url", ""))]
                items.sort(key=lambda item: str(item.get("activationDate") or ""), reverse=True)
                for item in items[:args.candidate_limit]:
                    try:
                        # Read complete details and keep the expected source identity.
                        body = fetch(item["url"])
                        detail_state = kijiji.extract_state(body)
                        detail = next((value for value in detail_state.values() if isinstance(value, dict)
                            and str(value.get("id")) == str(item["id"])
                            and value.get("url", "").rstrip("/") == item["url"].rstrip("/")
                            and clean(value.get("title")).casefold() == clean(item.get("title")).casefold()
                            and value.get("imageUrls")), None)
                        if not detail:
                            continue
                        item = detail
                        row = kijiji_row(item, city, checked, detail_state)
                        attrs = json.loads(row["attributes"])
                        attrs["sourceSpecifications"] = [{"label": a.get("name") or a.get("canonicalName"), "value": ", ".join(map(str, a.get("values") or a.get("canonicalValues") or []))} for a in (item.get("attributes") or {}).get("all", []) if a.get("name") or a.get("canonicalName")]
                        row["attributes"] = json.dumps(attrs, separators=(",", ":"))
                        if availability.classify(row, 200, body, item["url"])[0] != "active":
                            continue
                        if row["app_category"] != category:
                            continue
                        if verify_gallery(row): found.append(row)
                    except (requests.RequestException, ValueError, KeyError, TypeError):
                        pass
                    if len(found) >= args.limit_per_region_category:
                        break
            except (requests.RequestException, ValueError) as error:
                failures.append({"url": url, "reason": type(error).__name__})
            print(f"Canada {city}/{category}/{subcategory}: {len(found)}", flush=True)
            return found
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            incoming.extend(row for group in pool.map(load_canada, tasks) for row in group)
    if "craigslist" in sources:
        regions = {}
        for row in rows:
            host = urlsplit(row.get("source_url") or "").netloc
            if host.endswith(".craigslist.org") and host not in {"www.craigslist.org"}:
                regions.setdefault(host.split(".")[0], row["city"])
        regions.update(CL_REGIONS)
        tasks = [(region, city, cat) for region, city in regions.items() for cat in CL_CATEGORIES if not category_filter or cat[1] in category_filter]
        def load_cl(task):
            region, city, (cat, category, subcategory) = task
            url = f"https://www.craigslist.org/search/area/{region}?cat={cat}&sort=date&query=call"
            found = []
            try:
                soup = BeautifulSoup(fetch(url), "html.parser")
                links = list(dict.fromkeys(a["href"] for a in soup.select('a[href]') if '/view/d/' in a["href"] or re.search(r'/d/[^/]+/\d+\.html', a["href"])))
                links = [link for link in links if eligible_url(link)]
                crawled = crawl(links[:args.candidate_limit], cl_contact=True) if category == "real_estate" and args.crawl4ai_url else {}
                for link in links[:args.candidate_limit]:
                    try:
                        row = craigslist_row(crawled.get(link) or fetch(link), link, city, category, subcategory, checked)
                        if row.get("seller") and verify_gallery(row):
                            found.append(row)
                    except (requests.RequestException, ValueError, KeyError, TypeError):
                        pass
                    if len(found) >= args.limit_per_region_category:
                        break
            except requests.RequestException as error:
                failures.append({"url": url, "reason": type(error).__name__})
            print(f"Craigslist {city}/{cat}: {len(found)}", flush=True)
            return found
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            incoming.extend(row for group in pool.map(load_cl, tasks) for row in group)
    if "jamaica" in sources:
        tasks = [("https://www.jacars.net/" + path, category, subcategory) for path, category, subcategory in JA_CATEGORIES if not category_filter or category in category_filter]
        pages = crawl([url for url, _, _ in tasks]) if args.crawl4ai_url else {}
        for url, category, subcategory in tasks:
            try:
                soup = BeautifulSoup(pages.get(url) or fetch(url), "html.parser")
                links = list(dict.fromkeys(urljoin(url, a["href"]) for a in soup.select('a[href]') if "/adv/" in a["href"]))
                links = [link for link in links if eligible_url(link)][:args.candidate_limit]
                found = []
                for start in range(0, len(links), 12):
                    details = crawl(links[start:start+12], phone=True)
                    for link in links[start:start+12]:
                        try:
                            row = jacars_row(details.get(link) or fetch(link), link, category, subcategory, checked)
                            if verify_gallery(row): found.append(row)
                        except (requests.RequestException, ValueError, KeyError, TypeError):
                            pass
                incoming.extend(found)
                print(f"Jamaica {category}/{subcategory}: {len(found)}", flush=True)
            except (requests.RequestException, ValueError) as error:
                failures.append({"url": url, "reason": type(error).__name__})
    if "kenya" in sources and (not category_filter or "electronics" in category_filter):
        home = "https://laptopsinkenya.com/"
        try:
            soup = BeautifulSoup(fetch(home), "html.parser")
            links = list(dict.fromkeys(a["href"] for a in soup.select('a[href]') if a["href"].startswith(home + "product/") and eligible_url(a["href"])))[:args.candidate_limit]
            def load_kenya(link):
                try:
                    row = kenya_retail_row(fetch(link), link, checked)
                    return row if verify_gallery(row) else None
                except (requests.RequestException, ValueError, KeyError, TypeError):
                    return None
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                incoming.extend(row for row in pool.map(load_kenya, links) if row)
        except requests.RequestException as error:
            failures.append({"url": home, "reason": type(error).__name__})
    incoming = list({row["source_url"]: row for row in incoming}.values())
    for row in incoming:
        # Contact and native specifications are extracted before shortening copy.
        description = row.get("description") or ""
        hours = public_contact_hours(description)
        if hours:
            attrs = json.loads(row["attributes"])
            attrs["contactHours"] = hours
            row["attributes"] = json.dumps(attrs, separators=(",", ":"))
        if len(description) > 1000:
            fragment = description[:999].rstrip()
            boundary = fragment.rfind(" ")
            row["description"] = (fragment[:boundary] if boundary > 700 else fragment).rstrip() + "…"
    destinations = {ROOT / "data/scraped-listings.csv": incoming}
    ja = [row for row in incoming if row["country"] == "Jamaica"]
    if ja:
        destinations[ROOT / "data/jamaica-listings.csv"] = ja
    ke = [row for row in incoming if row["country"] == "Kenya"]
    if ke:
        destinations[ROOT / "data/kenya-listings.csv"] = ke
    merged = {str(path.relative_to(ROOT)): merge(path, batch, new_only=args.new_only) for path, batch in destinations.items()}
    report = {"checkedAt": checked, "eligible": len(incoming), "countries": dict(Counter(r["country"] for r in incoming)),
              "categories": dict(Counter(r["app_category"] + "/" + r["app_subcategory"] for r in incoming)),
              "cities": dict(Counter(r["city"] + ", " + r["country"] for r in incoming)), "merged": merged,
              "failures": failures, "ids": [r["id"] for r in incoming]}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k not in {"ids", "cities", "failures"}}, indent=2))
    if not incoming and (failures or not args.new_only):
        raise SystemExit("No qualifying new records; existing records preserved")


if __name__ == "__main__":
    main()
