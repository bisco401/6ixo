#!/usr/bin/env python3
"""Refresh photo/phone-equipped ads across the site's existing source regions."""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import os
import re
import sys
import threading
import time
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
from scripts.listing_browser import Browser

spec = importlib.util.spec_from_file_location("availability", ROOT / "scripts/check-listing-availability.py")
availability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(availability)

NANP = re.compile(r"(?<!\d)(?:\+?1[ .-]*)?\(?([2-9]\d{2})\)?[ .-]*([2-9]\d{2})[ .-]*(\d{4})(?!\d)")
CANADA = [
    ("Hamilton", "hamilton", "80014"), ("Toronto", "city-of-toronto", "1700273"),
    ("Mississauga", "mississauga-peel-region", "1700276"), ("Brampton", "brampton", "1700276"),
    ("Scarborough", "scarborough", "1700272"), ("Vaughan", "markham-york-region", "1700274"),
    ("Edmonton", "edmonton", "1700203"), ("Waterloo", "kitchener-waterloo", "1700212"),
    ("Cambridge", "cambridge", "1700210"), ("Ottawa", "ottawa", "1700185"),
    ("Montreal", "ville-de-montreal", "1700281"), ("Windsor", "windsor-area-on", "1700220"),
    ("Winnipeg", "winnipeg", "1700192"), ("London", "london", "1700214"),
    ("Calgary", "calgary", "1700199"), ("Vancouver", "vancouver", "1700287"),
    ("Victoria", "victoria-bc", "1700173"), ("Kelowna", "kelowna", "1700228"),
    ("Regina", "regina", "1700196"), ("Saskatoon", "saskatoon", "1700197"),
    ("Quebec City", "quebec-city", "1700124"), ("Halifax", "halifax", "80010"),
    ("Fredericton", "fredericton", "1700018"), ("Moncton", "moncton", "1700001"),
    ("Charlottetown", "charlottetown-pei", "1700119"), ("St. John's", "st-johns", "1700113"),
    ("Whitehorse", "whitehorse", "1700102"), ("Yellowknife", "yellowknife", "1700104"),
    ("Iqaluit", "iqaluit", "1700106"), ("Canada", "canada", "0"),
]
K_CATEGORIES = [("cars-trucks", "174", "vehicles", "vehicles"),
                ("auto-parts-tires", "31", "vehicles", "auto_parts"),
                ("real-estate", "34", "real_estate", "for_sale"),
                ("electronics", "15", "electronics", "other"),
                ("tools", "110", "other", "tools_equipment"),
                ("home-appliance", "107", "other", "appliances"),
                ("furniture", "235", "other", "furniture_home_decor"),
                ("home-indoor", "717", "other", "furniture_home_decor"),
                ("clothing", "274", "clothing", "other"),
                ("jobs", "45", "jobs", "other"),
                ("services", "72", "services", "other"),
                ("tires-rims", "320", "vehicles", "tires_rims"),
                ("cell-phone", "760", "electronics", "phones_accessories"),
                ("computer", "16", "electronics", "computers_tablets")]
CL_CATEGORIES = [("cta", "vehicles", "vehicles"), ("pta", "vehicles", "auto_parts"),
                 ("rea", "real_estate", "for_sale"), ("apa", "real_estate", "for_rent_long"),
                 ("ela", "electronics", "other"), ("ppa", "other", "appliances"),
                 ("wta", "vehicles", "tires_rims"), ("fua", "other", "furniture_home_decor"),
                 ("tla", "other", "tools_equipment"), ("cla", "clothing", "other"),
                 ("moa", "electronics", "phones_accessories")]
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
                 ("other/home-gardens-and-pools/", "other", "other"),
                 ("other/clothing-shoes-and-accessories/", "clothing", "other"),
                 ("other/services/", "services", "other"),
                 ("other/computers-and-games/", "electronics", "computers_tablets"), ("other/electronics-and-appliances/", "electronics", "other")]


def clean(value):
    return re.sub(r"\s+", " ", str(value or "")).strip()


def publication_description(text):
    """Match the browser's 1,000 UTF-16 unit limit without splitting a character."""
    encoded = text.encode("utf-16-le")
    if len(encoded) <= 2000:
        return text
    fragment = encoded[:1998].decode("utf-16-le", errors="ignore").rstrip()
    boundary = fragment.rfind(" ")
    return (fragment[:boundary] if boundary > 700 else fragment).rstrip() + "…"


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
            if not re.search(r"call|text|phone|contact|whatsapp|t[ée]l|appelez|cell|\+1|\(\d{3}\)", context, re.I):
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
        r"^(?:looking for|in search of|(?:(?:i|we) )?(?:need|want|looking) to buy|wanted|wtb|we buy|buying|(?:get )?(?:top )?cash for|income approves you)\b"
        r"|\b(?:towing services?|free towing for scrap|pre purchase inspections?|truck tire installation guy|"
        r"mechanic mobile service|mobile mechanic service|seasonal tire swaps|flat tire repair mobile service|"
        r"cash (?:for )?your (?:scrap|junk) (?:car|truck|vehicle)s?|starlink installation|diesel def system specialist)\b",
        intent,
    )) or bool(re.search(
        r"\b(?:(?:scrap|junk) (?:cars?|vehicles?|trucks?) removal|auto insurance rates?|"
        r"(?:scrap|junk) (?:car|truck|vehicle) buyers?|cash for (?:your |any |scrap |junk )?(?:cars?|vehicles?|trucks?))\b", intent,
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
        **{code: ('electronics', 'other') for code in ['ela', 'ele', 'eld']},
        **{code: ('electronics', 'phones_accessories') for code in ['moa', 'mob', 'mod']},
        **{code: ('other', 'tools_equipment') for code in ['tla', 'tls', 'tld']},
        'fua': ('other', 'furniture_home_decor'),
        'cla': ('clothing', 'other'), 'ppa': ('other', 'appliances'),
        'bbb': ('services', 'other'), 'jjj': ('jobs', 'other'),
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


# Reused seller instructions and advertising slides, verified visually.
# The CDN serves the same asset in several sizes. Exclude it before the photo cap.
CRAIGSLIST_ADVERTISING_IMAGES = frozenset({
    "01313_4N0w1rHQt9i_0nl0hx", "00i0i_dzhlpKimq55_0ew0ew",
    "00S0S_20NtcuxBI4e_0aH058", "00W0W_lEbWhYuC4G3_0kw0fJ",
    "00F0F_6IMZ8aczoOa_0e70aA", "00M0M_kceTBVuoRZH_0hy08C",
    "01313_l2qezlTVbp9_0dD06v",
    "00707_5w2rpeNmLGj_0ew0ew",
    "00X0X_lg6BX4RYuDH_0ew0ew",
    "00n0n_4BP4JqjUhiC_0jm0aR",
})


def craigslist_gallery(images):
    photos = []
    for image in images:
        if not isinstance(image, str) or not image.startswith("https://"):
            continue
        parsed = urlsplit(image)
        asset = re.sub(r"_\d+x\d+$", "", parsed.path.rsplit("/", 1)[-1].rsplit(".", 1)[0])
        if parsed.hostname == "images.craigslist.org" and asset in CRAIGSLIST_ADVERTISING_IMAGES:
            continue
        photos.append(re.sub(r"_\d+x\d+(?=\.)", "_1200x900", image))
    return list(dict.fromkeys(photos))


def craigslist_parts_price(row, attrs):
    """Use a single seller stock record, never a linked ad or a financing amount."""
    text = row['description']
    header = r'\bSTOCK\s*\|\s*STORE\s*\|\s*CURRENT PRICE\b'
    if row['seller'] != 'Callahan Auto Parts' or not re.search(header, text, re.I):
        return
    entries = re.findall(
        header + r'\s+([A-Z0-9-]+)\s*\|\s*([^|$]{2,60} Store)\s*\|\s*\$([\d,]+(?:\.\d{2})?)(?=\s|$)',
        text, re.I)
    if len(entries) != 1 or len(re.findall(header, text, re.I)) != 1:
        raise ValueError('Ambiguous seller stock table')
    stock, store, amount = entries[0]
    if store.casefold() != (row['city'] + ' Store').casefold() or store.casefold() not in re.split(header, text, flags=re.I)[0].casefold():
        raise ValueError('Unconfirmed parts store location')
    value = float(amount.replace(',', ''))
    if value <= 0 or len(re.findall(r'\$\s*\d', text)) != 1:
        raise ValueError('Ambiguous parts price')
    row.update(price_value=f'{value:.2f}', price_text=f'US$ {value:,.2f}')
    attrs.update(sourcePriceKind='seller_stock_table', sourceStockNumber=stock, sourceStore=store)


def craigslist_row(body, url, region, category, subcategory, checked):
    soup, product = product_schema(body)
    post = soup.select_one("#postingbody")
    if not post or not product:
        raise ValueError("No exact posting body/product")
    if availability.craigslist_vehicle_sold(soup, clean(product.get("name"))):
        raise ValueError("Craigslist dealer confirms this vehicle has sold")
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
    images = craigslist_gallery(images)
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
    if category == "vehicles" and subcategory == "auto_parts":
        craigslist_parts_price(row, attrs)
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
    if path.startswith('other/services'):
        return 'services', 'other', path
    if path.startswith('other/home-gardens-and-pools'):
        return 'other', 'furniture_home_decor' if 'furniture' in path else 'other', path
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


def jacars_specifications(row, soup, product):
    row = retain_vehicle_schema_fields(row, product)
    if (row['app_subcategory'] != 'vehicles'
            or availability.source_key(product.get('url') or product.get('@id') or '') != availability.source_key(row['source_url'])):
        return row
    # The ad's own specifications can span two definition lists. Ignore
    # recommendation cards, which are outside the section containing Year.
    year = next((dt for dt in soup.select('section dl dt') if dt.get_text(strip=True) == 'Year:'), None)
    if not year:
        return row
    attrs = json.loads(row['attributes'])
    facts = list(attrs.get('sourceSpecifications') or [])
    fields = {'Color': 'color', 'Body type': 'bodyType', 'Drivetrain': 'drivetrain',
              'Air conditioning': 'airConditioning', 'Alarm': 'alarm', 'Airbag': 'airbag',
              'Right hand drive': 'steeringSide', 'Power windows, doors': 'powerWindowsDoors'}
    for term in year.find_parent('section').select('dl dt'):
        label = term.get_text(strip=True).rstrip(':')
        key = fields.get(label)
        node = term.find_next_sibling('dd')
        value = clean(node.get_text(' ', strip=True)) if node else ''
        if not key or attrs.get(key) or value.lower() in {'', 'other', 'unknown', 'n/a', 'not specified'}:
            continue
        if key == 'color':
            row['color'] = value
        attrs[key] = value
        facts.append(dict(label=label, value=value))
    attrs.update(details=facts, sourceSpecifications=facts)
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
    return jacars_specifications(row, soup, product)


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


# Detail-page routes only. Broad searches can contain unrelated paid placements.
K_ROUTES = {
    ("vehicles", "tires_rims"): "tires-rims",
    ("other", "tools_equipment"): "power-tool hand-tool tool-other tool-storage-bench industrial-shelving-racking",
    ("other", "appliances"): "washer-dryer stove-oven-range refrigerator-fridge dishwasher other-home-appliance heater-humidifier-dehumidifier vacuum microwave coffee-maker-espresso-machine toaster-toaster-oven iron-garment-steamer processor-blender-juicer",
    ("other", "furniture_home_decor"): "indoor-lighting-fan indoor-decor-accent hutch-display-cabinet window-treatment bed-mattress couch-futon buy-sell-desks rug-carpet-runner dining-table-set home-indoor storage-organization kitchen-dining other-furniture bookcase-shelves coffee-table-ottoman tv-table-entertainment-unit chair-recliner dresser-wardrobe",
    ("clothing", "men"): "clothing-men",
    ("clothing", "women"): "clothing-women women-tops-outerwear women-dresses-skirts women-pants-shorts women-other-clothing",
    ("clothing", "kids"): "clothing-kids clothing-kid-youth baby-clothes",
    ("clothing", "shoes"): "mens-shoes women-shoes womens-shoes kids-shoes",
    ("clothing", "accessories"): "jewelry-watch women-bags-wallets clothing-other",
    ("services", "home_services"): "cleaners-cleaning-service appliance-repair-installation roofing-service-roofer lawn-tree-eavestrough moving-storage snow-removal-property-maintenance",
    ("services", "skilled_trades"): "drywall-stucco-removal plumber electrician renovation-contracting-handyman heating-cooling-air excavation-demolition-waterproof",
    ("services", "events_services"): "photography-video",
    ("services", "other"): "other-services",
    ("electronics", "phones_accessories"): "cell-phone cell-phone-accessories",
    ("electronics", "computers_tablets"): "computer-components networking monitors laptops desktop-computers ipads-tablets computer-accessories laptop-accessories",
}
K_BY_SLUG = {slug: pair for pair, slugs in K_ROUTES.items() for slug in slugs.split()}


def kijiji_empty_search(state, url):
    """An explicit zero on this search is useful for coverage only, never for removals."""
    root = state.get("ROOT_QUERY")
    if not isinstance(root, dict):
        return False
    parts = urlsplit(url)
    page = root.get("searchResultsPageByUrl:" + parts.path + "?" + parts.query)
    if not isinstance(page, dict) or page.get("__typename") != "SearchResultsPage":
        return False
    pagination, results = page.get("pagination"), page.get("results")
    if not isinstance(pagination, dict) or not isinstance(results, dict):
        return False
    main = [value for key, value in results.items() if key.startswith("mainListings(")]
    total = pagination.get("totalCount")
    return (type(total) is int and total == 0 and pagination.get("offset") == 0
            and main == [[]] and results.get("topListings") == [])


def canada_searches(categories, slot, sections=None, regions=None):
    """Search national catalogues every run and distribute extra regional queries over a day."""
    seen = set()
    for city, slug, loc in CANADA:
        if loc in seen or (regions and slug not in regions):
            continue
        seen.add(loc)
        for i, cat in enumerate(K_CATEGORIES):
            if categories and cat[2] not in categories:
                continue
            if sections and cat[0] not in sections:
                continue
            if not categories and not sections and loc != "0" and i >= 4 and (i - 4 + len(seen)) % 5 != slot % 5:
                continue
            yield city, slug, loc, cat


def kijiji_row(item, fallback_city, checked, detail_state=None):
    url, title = item.get("url", ""), clean(item.get("title"))
    intent = re.sub(r"[^a-z0-9]+", " ", title.lower())
    if (re.search(r"\b(?:we buy|we pay|paying|wanted|get cash for your car|cash for cars)\b", intent)
            and re.search(r"\b(?:cars?|scrap|towing|hyundai|kia)\b", intent)):
        raise ValueError("Buying or towing service is outside vehicle/parts inventory")
    location = item.get("location") or {}
    description = clean(item.get("description"))
    if re.search(r"<(?:br|p|div|span|li|strong|a)\b", description, re.I):
        description = clean(BeautifulSoup(description, "html.parser").get_text(" ", strip=True))
    phone = public_phone(description + " " + title, "Canada")
    category, subcategory = "electronics", "other"
    slug = (re.search(r"/v-([^/]+)/", url) or [None, ""])[1]
    if slug in K_BY_SLUG:
        category, subcategory = K_BY_SLUG[slug]
    elif slug.endswith("-jobs"):
        category, subcategory = "jobs", "other"
    elif re.search("parts|tires|rims|engine|transmission", slug):
        category, subcategory = "vehicles", "auto_parts"
    elif slug in {"cars-trucks", "motorcycles", "boats", "atv", "rv-motorhome"}:
        category, subcategory = "vehicles", "vehicles"
    elif re.search("rent|sale|apartments|commercial|room-rental|land", slug):
        category, subcategory = "real_estate", "for_sale" if "sale" in slug else "for_rent_long"
    elif not re.search("electronic|phone|computer|laptop|tablet|tv|camera|speaker|headphone|video-game|stereo|audio", slug):
        raise ValueError("Outside focus categories")
    if category == "vehicles":
        # Some short titles ("Scrap Cars") hide a purchase request behind
        # a phone number in the opening line. Ignore incidental trade-in copy.
        opening = re.sub(r"^[\W\d_]+", "", description.casefold())
        if (re.match(r"(?:we buy (?:any |all (?:types of )?|your )?(?:scrap |junk |damaged )?"
                     r"(?:cars?|vehicles?|trucks?)|cash for (?:scrap |junk )?(?:cars?|trucks?|vehicles?)"
                     r"|(?:scrap|junk) car removal|towing services?)\b", opening)
                or re.search(r"\b(?:scrap|junk) (?:cars?|vehicles?) removal\b", intent)
                or re.match(r"(?:mobile|winter|summer|seasonal) (?:tyre|tire)s? swaps?\b", intent.strip())):
            raise ValueError("Buying or towing service is outside vehicle/parts inventory")
    if category == "vehicles" and re.search(r"\b(?:temporary fencing|privacy panels|chain link fence)\b", intent):
        raise ValueError("Non-vehicle promotion")
    if subcategory == "tires_rims" and re.search(r"\b(?:for parts|parting out|front grille)\b", intent):
        subcategory = "auto_parts"
    if category not in {"services", "jobs"} and re.search(r"^(?:wanted|looking for|buying|we buy|wtb)\b", intent):
        raise ValueError("Wanted listing")
    if category == "electronics" and re.search(
            r"\b(?:on ach[eè]te|nous achetons)\s+(?:(?:des|vos|les)\s+)?(?:iphones?|samsung|t[ée]l[ée]phones?|cellulaires?)\b",
            title, re.I):
        raise ValueError("Buyback request")
    if category == "electronics" and re.search(
            r"\b(?:sell (?:us )?your|trade your .{1,48} for (?:instant )?(?:money|cash)|we (?:buy|repair)|(?:cell ?phone|phone|iphone|laptop|computer|tablet)s? repair(?:s| service)?|cash for (?:phones|electronics))\b", intent):
        raise ValueError("Buyback or repair service")
    if category == "jobs" and (re.search(r"\b(?:seeking work|looking for (?:a )?(?:job|work)|(?:job|work) wanted)\b", intent)
            or not re.search(r"\b(?:hir(?:e|ing)|wanted|need(?:ed)?|recruiting|looking for|apply|vacanc(?:y|ies)|embauche|recherch[eé])\b", title + " " + description, re.I)):
        raise ValueError("Not an open position")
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
    fields = {"carmake": "make", "carmodel": "model", "caryear": "year", "cartransmission": "transmission",
              "carmileage": "mileage_km", "carmileageinkms": "mileage_km", "carcolor": "color",
              "carcolour": "color", "cartrim": "trim", "carfueltype": "fuel", "condition": "condition",
              "vehicletype": "condition"}
    vehicle_details = {"noofseats": "seats", "noofdoors": "doors", "drivetrain": "drivetrain",
                       "carengine": "engineType", "carbodytype": "bodyType", "accidenthistory": "accidentHistory",
                       "numberofowners": "ownerCount"}
    facts = []
    for attribute in (item.get("attributes") or {}).get("all", []):
        key = attribute.get("canonicalName")
        label = attribute.get("name") or key
        value = ", ".join(map(str, attribute.get("values") or attribute.get("canonicalValues") or []))
        if not label or not value:
            continue
        # A dealer sometimes enters a salesperson's phone in the trim field.
        if key == "cartrim" and NANP.search(value):
            continue
        facts.append({"label": label, "value": value})
        if key in fields:
            row[fields[key]] = value
        if subcategory == "vehicles" and key in vehicle_details:
            attrs[vehicle_details[key]] = value
    if subcategory == "vehicles" and not attrs.get("engineType"):
        engine = re.search(r"\bEngine:\s*([^\n;]{1,85}?)\s+(?:L\s*/\s*100\s*km|Safety Equipment|Transmission:)", description, re.I)
        # A lone digit before fuel consumption does not specify the engine.
        if engine and not engine[1].strip().isdigit() and not re.search(r"L\s*/\s*100\s*km", engine[1], re.I):
            attrs["engineType"] = engine[1].strip()
            facts.append({"label": "Engine", "value": engine[1]})
    attrs.update(sourceSpecifications=facts, detailsSourceUrl=url, detailsVerifiedAt=checked)
    row["attributes"] = json.dumps(attrs, separators=(",", ":"))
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


def kijiji_id(url):
    match = re.fullmatch(r"kijiji\.ca/v-[^/]+/(?:[^/]+/)+(\d+)", availability.source_key(url))
    return match[1] if match else ""


def blocked_sources(directory):
    blocked = set()
    for name in ("listing-availability.json", "listing-integrity-repairs.json"):
        ledger = directory / name
        if ledger.exists():
            for key, entry in json.loads(ledger.read_text()).get("listings", {}).items():
                if entry.get("holdReason") or entry.get("availability") in availability.UNAVAILABLE:
                    blocked.add(key)
    return blocked


def craigslist_parts_identity(row):
    """Match reposts only when the exact store, stock and product link agree."""
    if (row.get('seller') != 'Callahan Auto Parts' or row.get('app_subcategory') != 'auto_parts'
            or not row.get('phone') or not row.get('city')
            or urlsplit(row.get('source_url') or '').hostname != 'www.craigslist.org'):
        return None
    text = row.get('description') or ''
    links = re.findall(r'https://callahanautoparts\.store/products/([\w-]+)/?(?=\s|$)', text)
    entries = re.findall(
        r'\bSTOCK\s*\|\s*STORE\s*\|\s*CURRENT PRICE\s+([A-Z0-9-]+)\s*\|\s*([^|$]{2,60}?) Store\s*\|',
        text, re.I)
    if len(links) != 1 or len(entries) != 1 or entries[0][1].casefold() != row['city'].casefold():
        return None
    return row['phone'], row['city'].casefold(), entries[0][0].upper(), links[0]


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
    parts = {craigslist_parts_identity(row) for row in existing if row.get('status') == 'published'}
    kijiji_ids = {kijiji_id(url) for url in by_url}
    held_ids = {kijiji_id(url) for url, entry in list(repairs.items()) + list(removals.items())
                if entry.get("holdReason") or entry.get("availability") in availability.UNAVAILABLE}
    for row in incoming:
        old = by_url.get(row["source_url"].rstrip("/"))
        ad_id = kijiji_id(row["source_url"])
        if ad_id and (ad_id in held_ids or (not old and ad_id in kijiji_ids)):
            continue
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
        part = craigslist_parts_identity(row)
        if part and not old and part in parts:
            continue
        if part:
            parts.add(part)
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
            kijiji_ids.add(ad_id)
            by_url[row["source_url"].rstrip("/")] = row
            new += 1
    headers = list(dict.fromkeys(headers + [key for row in existing for key in row]))
    temporary = path.with_suffix(".refresh.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
        writer.writeheader(); writer.writerows(existing)
    temporary.replace(path)
    return {"new": new, "updated": updated}


def casaos_hints(payload, eligible_url, accepted, load_page, checked):
    """Treat LAN search previews as suggestions. Only the exact live ad can supply a row."""
    report = Counter()
    try:
        batch = json.loads(payload)
        candidates = batch['candidates']
        if not isinstance(candidates, list) or len(candidates) > 48:
            raise ValueError
    except (KeyError, TypeError, ValueError, RecursionError):
        return [], {"invalidBatch": 1}
    found = []
    seen = {kijiji_id(row['source_url']) for row in accepted}
    for hint in candidates:
        if not (isinstance(hint, list) and len(hint) == 2
                and all(isinstance(v, str) and 0 < len(v) <= 300 for v in hint)
                and re.fullmatch(r"/v-[a-z0-9-]+/[a-z0-9-]+/[a-z0-9-]+/[0-9]{8,12}", hint[0])):
            report['invalid'] += 1
            continue
        url = 'https://www.kijiji.ca' + hint[0]
        ad_id = kijiji_id(url)
        if not ad_id or ad_id in seen or not eligible_url(url):
            report['excluded'] += 1
            continue
        seen.add(ad_id)
        try:
            state, body = load_page(url)
            detail = next((v for v in state.values() if isinstance(v, dict)
                           and str(v.get('id')) == ad_id and v.get('url') == url
                           and clean(v.get('title')).casefold() == clean(hint[1]).casefold()
                           and v.get('imageUrls')), None)
            if not detail:
                report['unmatched'] += 1
                continue
            row = kijiji_row(detail, '', checked, state)
            if availability.classify(row, 200, body, url)[0] != 'active' or not verify_gallery(row):
                report['unconfirmed'] += 1
                continue
            found.append(row)
        except requests.RequestException as exc:
            report['networkErrors'] += 1
            if exc.response is not None and exc.response.status_code in (403, 429):
                break
        except (ValueError, KeyError, TypeError, AttributeError):
            report['ineligible'] += 1
    report['accepted'] = len(found)
    return found, dict(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", default="canada,craigslist,jamaica,kenya")
    parser.add_argument("--categories", default="", help="Comma-separated category filter; empty includes all categories")
    parser.add_argument("--new-only", action="store_true", help="Only import source URLs absent from all saved feeds")
    parser.add_argument("--limit-per-region-category", type=int, default=5)
    parser.add_argument("--candidate-limit", type=int, default=24)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--crawl4ai-url", default=os.getenv("CRAWL4AI_URL", ""))
    parser.add_argument("--render-canada", action="store_true", help="Try Crawl4AI first for Kijiji catalogues and detail pages")
    parser.add_argument("--canada-sections", help="Limit to these comma-separated catalogue slugs, without rotation")
    parser.add_argument("--canada-regions", help="Limit to these comma-separated location slugs")
    parser.add_argument("--dry-run", action="store_true", help="Report candidates without modifying feeds")
    parser.add_argument("--export", type=Path, help="Write discovery candidates for photo and identity review")
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--report", type=Path, default=Path("output/marketplace-refresh-report.json"))
    args = parser.parse_args()
    checked = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    sources = set(args.sources.split(","))
    with (ROOT / "data/scraped-listings.csv").open() as feed:
        rows = list(csv.DictReader(feed))
    category_filter = set(filter(None, args.categories.split(",")))
    existing_urls = set()
    for file in (ROOT / "data").glob("*.csv"):
        with file.open() as feed:
            existing_urls.update(availability.source_key(availability.source_url(row)) for row in csv.DictReader(feed))
    blocked_keys = blocked_sources(ROOT / "data")
    excluded = blocked_keys | existing_urls if args.new_only else blocked_keys
    excluded_ids = {kijiji_id(url) for url in excluded} - {""}

    def eligible_url(url):
        return availability.source_key(url) not in excluded and kijiji_id(url) not in excluded_ids

    browser = Browser(args.crawl4ai_url, args.cache_dir)
    locks = defaultdict(lambda: threading.Semaphore(3))
    failures = []
    if args.cache_dir:
        args.cache_dir.mkdir(parents=True, exist_ok=True)
    def fetch(url):
        path = args.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".html") if args.cache_dir else None
        if path and path.exists():
            return path.read_text()
        with locks[urlsplit(url).netloc]:
            r = browser.get(url, headers={"User-Agent": availability.USER_AGENT}, timeout=30)
        r.raise_for_status()
        if ("/v-" in url or "/adv/" in url or "/d/" in url or "/product/" in url) and (
                availability.source_key(r.url) != availability.source_key(url)):
            raise ValueError("Redirect away from requested listing")
        if getattr(r, "rendered", False):
            return r.text
        if path:
            path.write_text(r.text)
            path.with_suffix(".json").write_text(json.dumps({"url": url, "status": r.status_code, "resolvedUrl": r.url}))
        return r.text
    def render_canada(urls):
        # A renderer timeout opens a one-minute circuit breaker. Without
        # backpressure the workers can exhaust every remaining region in
        # that minute. Limit waiting during sustained renderer outages.
        delay = browser.paused_until - time.monotonic()
        # Scattered failures separated by successful pages do not signal
        # a sustained outage. Keep respecting later cooldowns in long runs.
        if delay > 0 and browser.consecutive_failures <= 3:
            time.sleep(min(delay, 60))
        return browser.render(urls)

    def crawl(urls, phone=False, cl_contact=False):
        if not args.crawl4ai_url:
            return {}
        script = None
        if phone:
            script = 'await new Promise(r=>setTimeout(r,1000)); const b=document.querySelector(\'button[data-marker^="advert-cta_call-advert:"]\'); if(b){ b.click(); await new Promise(r=>setTimeout(r,1600)); }'
        if cl_contact:
            script = 'await new Promise(r=>setTimeout(r,500)); const b=document.querySelector("#postingbody a.show-contact"); if(b){ b.click(); await new Promise(r=>setTimeout(r,1200)); }'
        return browser.render(urls, script)

    def kijiji_page(url, rendered=None):
        body = rendered or fetch(url)
        try:
            state = kijiji.extract_state(body)
            if state:
                return state, body
        except ValueError:
            pass
        if not rendered and not args.render_canada:
            rendered = crawl([url]).get(url)
            if rendered:
                return kijiji.extract_state(rendered), rendered
        raise ValueError("Missing Kijiji listing state")

    incoming = []
    canada_reports = {}
    casaos_report = {}
    if "canada" in sources:
        sections = set(filter(None, (args.canada_sections or "").split(",")))
        regions = set(filter(None, (args.canada_regions or "").split(",")))
        tasks = list(canada_searches(category_filter, int(datetime.now(timezone.utc).timestamp() // 14400), sections, regions))
        def load_canada(task):
            city, slug, loc, (cat_slug, cat_id, category, subcategory) = task
            url = f"https://www.kijiji.ca/b-{cat_slug}/{slug}/c{cat_id}l{loc}?sort=dateDesc"
            found = []
            try:
                report = canada_reports[url] = Counter(catalogue=0, checked=0, accepted=0)
                state, _ = kijiji_page(url, render_canada([url]).get(url) if args.render_canada else None)
                if kijiji_empty_search(state, url):
                    report["confirmedEmpty"] = 1
                    return found
                items = [item for item in state.values() if isinstance(item, dict) and item.get("title") and item.get("imageUrls") and item.get("url")]
                report["catalogue"] = len(items)
                if not items:
                    raise ValueError("No recognizable inventory in the source catalogue")
                items = [item for item in items if eligible_url(item["url"])
                         and item["url"].startswith(("https://www.kijiji.ca/v-", "https://kijiji.ca/v-"))]
                # Search previews are hints only. Verify every selected phone on its exact detail page.
                items.sort(key=lambda item: str(item.get("activationDate") or ""), reverse=True)
                likely = [item for item in items if NANP.search(clean(item.get("description")) + " " + clean(item.get("title")))]
                items = likely + [item for item in items if item not in likely]
                if cat_slug not in {"cars-trucks", "auto-parts-tires", "electronics", "real-estate"}:
                    items = items[:max(len(likely), 2)]

                candidates = items[:args.candidate_limit]
                page_batch = {}
                for index, item in enumerate(candidates):
                    try:
                        # Read complete details and keep the expected source identity.
                        report["checked"] += 1
                        if args.render_canada and index % 6 == 0:
                            page_batch = render_canada([ad["url"] for ad in candidates[index:index+6]])
                        detail_state, body = kijiji_page(item["url"], page_batch.get(item["url"]))
                        detail = next((value for value in detail_state.values() if isinstance(value, dict)
                            and str(value.get("id")) == str(item["id"])
                            and value.get("url", "").rstrip("/") == item["url"].rstrip("/")
                            and clean(value.get("title")).casefold() == clean(item.get("title")).casefold()
                            and value.get("imageUrls")), None)
                        if not detail:
                            report["unmatched"] += 1
                            continue
                        item = detail
                        row = kijiji_row(item, city, checked, detail_state)
                        if availability.classify(row, 200, body, item["url"])[0] != "active":
                            report["unconfirmed"] += 1
                            continue
                        if row["app_category"] != category or (cat_slug == "tires-rims" and row["app_subcategory"] != subcategory):
                            report["otherCategory"] += 1
                            continue
                        if verify_gallery(row):
                            found.append(row)
                            report["accepted"] += 1
                        else:
                            report["noGallery"] += 1
                    except requests.RequestException:
                        report["networkErrors"] += 1
                    except (ValueError, KeyError, TypeError):
                        report["ineligibleOrIncomplete"] += 1
                    if len(found) >= args.limit_per_region_category:
                        break
            except (requests.RequestException, ValueError) as error:
                failures.append({"url": url, "reason": type(error).__name__})
            print(f"Canada {city}/{category}/{subcategory}: {len(found)}", flush=True)
            return found
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            incoming.extend(row for group in pool.map(load_canada, tasks) for row in group)
        payload = os.getenv("CASAOS_CANDIDATES")
        if payload and args.new_only and not (category_filter or sections or regions):
            extra, casaos_report = casaos_hints(payload, eligible_url, incoming, kijiji_page, checked)
            incoming.extend(extra)
            print("CasaOS discovery:", casaos_report, flush=True)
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
                links = list(dict.fromkeys(urljoin(url, a["href"]) for a in soup.select('a[href]') if '/view/d/' in a["href"] or re.search(r'/d/[^/]+/\d+\.html', a["href"])))
                links = [link for link in links if eligible_url(link)
                         and re.match(r"^https://(?:[a-z0-9-]+\.)?craigslist\.org/", link)]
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
                links = [link for link in links if eligible_url(link)
                         and link.startswith("https://www.jacars.net/adv/")][:args.candidate_limit]
                found = []
                for start in range(0, len(links), 12):
                    details = crawl(links[start:start+12], phone=True)
                    for link in links[start:start+12]:
                        try:
                            row = jacars_row(details.get(link) or fetch(link), link, category, subcategory, checked)
                            if row.get("seller") and verify_gallery(row): found.append(row)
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
            candidates = (urljoin(home, a["href"]) for a in soup.select("a[href]"))
            links = list(dict.fromkeys(link for link in candidates
                                      if link.startswith(home + "product/") and eligible_url(link)))[:args.candidate_limit]
            def load_kenya(link):
                try:
                    row = kenya_retail_row(fetch(link), link, checked)
                    return row if verify_gallery(row) else None
                except (requests.RequestException, ValueError, KeyError, TypeError):
                    return None
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                incoming.extend(row for row in pool.map(load_kenya, links) if row)
        except (requests.RequestException, ValueError) as error:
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
        row["description"] = publication_description(description)
    destinations = {ROOT / "data/scraped-listings.csv": incoming}
    ja = [row for row in incoming if row["country"] == "Jamaica"]
    if ja:
        destinations[ROOT / "data/jamaica-listings.csv"] = ja
    ke = [row for row in incoming if row["country"] == "Kenya"]
    if ke:
        destinations[ROOT / "data/kenya-listings.csv"] = ke
    if args.export:
        args.export.parent.mkdir(exist_ok=True, parents=True)
        args.export.write_text(json.dumps({"rows": incoming}, ensure_ascii=False))
    merged = {} if args.dry_run else {str(path.relative_to(ROOT)): merge(path, batch, new_only=args.new_only) for path, batch in destinations.items()}
    report = {"checkedAt": checked, "eligible": len(incoming), "countries": dict(Counter(r["country"] for r in incoming)),
              "categories": dict(Counter(r["app_category"] + "/" + r["app_subcategory"] for r in incoming)),
              "cities": dict(Counter(r["city"] + ", " + r["country"] for r in incoming)), "merged": merged,
              "canadaSearches": canada_reports, "casaos": casaos_report, "browser": browser.stats, "failures": failures, "ids": [r["id"] for r in incoming]}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k not in {"ids", "cities", "failures", "canadaSearches"}}, indent=2))
    if not incoming and (failures or not args.new_only):
        raise SystemExit("No qualifying new records; existing records preserved")


if __name__ == "__main__":
    main()
