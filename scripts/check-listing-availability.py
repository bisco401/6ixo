#!/usr/bin/env python3
"""Recheck every imported feed without treating failed requests as removals."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import threading
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import requests
from bs4 import BeautifulSoup

FEEDS = [f"data/{name}" for name in (
    "scraped-listings.csv", "jamaica-listings.csv", "dubai-listings.csv",
    "guyana-listings.csv", "kenya-listings.csv", "kijiji-gta-recent-with-phones.csv",
    "oxglow-auto-parts-accessories-recent.csv", "oxglow-electronics-recent.csv", "oxglow-real-estate-recent.csv",
)]
UNAVAILABLE = {"sold", "unavailable", "gone"}
FIELDS = ["source_availability", "source_availability_checked_at", "source_http_status",
          "source_unavailable_reason", "source_last_seen_at", "source_resolved_url",
          "source_miss_count", "source_miss_recorded_at", "status", "sync_visibility",
          "sync_visibility_reason"]
USER_AGENT = "Mozilla/5.0 (compatible; 6ixoMarketplace/1.0; +https://6ixo.com)"
_policy_file = Path(__file__).resolve().parent / 'source-access-policy.json'
SOURCE_ACCESS = json.loads(_policy_file.read_text()).get('sources', {}) if _policy_file.exists() else {}
REVIEW_STATES = {'reviewed_image_mismatch','foreign_gallery','foreign_contact','foreign_seller',
                 'foreign_location','source_identity_mismatch','source_availability_review',
                 'source_url_superseded','unverified_transaction','source_request_not_inventory'}

def is_review_state(value):
    return value in REVIEW_STATES or str(value or '').startswith('reviewed_')

def write_source_cache(cache,result,body=None):
    """Publish complete source evidence before its classification metadata."""
    if body is not None:
        html_file=cache.with_suffix('.html');temporary=html_file.with_suffix('.html.tmp')
        temporary.write_bytes(body.encode('utf-8'));temporary.replace(html_file)
        result['body_sha256']=hashlib.sha256(body.encode()).hexdigest()
    temporary=cache.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(result));temporary.replace(cache)


def source_url(row):
    value = (row.get("source_url") or row.get("url") or "").strip()
    if value.startswith("/") and "jacars" in row.get("source_site", "").lower():
        value = urljoin("https://www.jacars.net", value)
    return value if value.startswith(("https://", "http://")) else ""


def source_key(url):
    return re.sub(r"^https?://(?:www\.)?", "", url, flags=re.I).split("?")[0].split("#")[0].rstrip("/").lower()


def entities(value):
    if isinstance(value, list):
        for child in value:
            yield from entities(child)
    elif isinstance(value, dict):
        yield value
        if "@graph" in value:
            yield from entities(value["@graph"])


def job_expiry(value):
    """A date-only deadline includes the entire day; malformed dates are unknown."""
    try:
        text = str(value or '').strip()
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            parsed += timedelta(days=1)
        return parsed
    except (ValueError, TypeError):
        return None


def jobly_deadline(post):
    import unicodedata
    text = unicodedata.normalize('NFKC', post.get_text(' ', strip=True)) if post else ''
    matches = re.findall(r'\b(?:deadline|closing date)\s*[:–-]?\s*(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]+),?\s+(20\d\d)\b', text, re.I)
    if len(matches) == 1:
        try:
            return datetime.strptime(' '.join(matches[0]), '%d %B %Y').date().isoformat()
        except ValueError:
            pass
    return ''


def availability_request_url(url):
    parts = urlsplit(url)
    match = re.fullmatch(r'/vehicle/(\d+)/?', parts.path)
    if parts.netloc.lower().removeprefix('www.') == 'ebamotor.com' and match:
        return 'https://www.ebamotor.com/api/public/vehicles/' + match[1]
    return url


def verified_dealer_redirect(row, body, resolved_url):
    """Recognize Korrect's old slug -> same slug plus public stock-ID migration."""
    original = source_url(row)
    if urlsplit(original).netloc.lower().removeprefix('www.') != 'korrectcars.com':
        return False
    if not re.fullmatch(re.escape(source_key(original)) + r'-kc\d+', source_key(resolved_url)):
        return False
    soup = BeautifulSoup(body, 'html.parser'); canonical = soup.select_one('link[rel="canonical"]')
    heading = soup.select_one('h1')
    if not canonical or not heading or source_key(urljoin(original, canonical.get('href',''))) != source_key(resolved_url):
        return False
    words = lambda value: re.findall(r'\w+', str(value).casefold())
    if words(heading.get_text(' ',strip=True)) != words(row.get('title','')):
        return False
    for script in soup.select('script[type="application/ld+json"]'):
        try: nodes = list(entities(json.loads(script.get_text())))
        except (ValueError,TypeError): continue
        for node in nodes:
            kinds = node.get('@type',[]); kinds = [kinds] if isinstance(kinds,str) else kinds
            offer = node.get('offers') or {}
            if ('Car' in kinds and words(node.get('name','')) == words(row.get('title',''))
                    and source_key(node.get('url','')) == source_key(resolved_url)
                    and isinstance(offer,dict) and source_key(offer.get('url','')) == source_key(resolved_url)):
                return True
    return False


def attributes(row):
    try:
        value = json.loads(row.get("attributes") or "{}")
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def same_kijiji_ad(soup, row, ad, state):
    """A changed slug needs independent evidence beyond the numeric ID."""
    original = source_url(row)
    original_parts = urlsplit(original)
    target = urlsplit(ad.get("url") or "")
    canonical = soup.select_one('link[rel="canonical"]')
    if (not canonical or canonical.get("href", "").rstrip("/") != original.rstrip("/")
            or target.scheme != "https" or target.netloc != original_parts.netloc
            or not target.path.startswith("/v-")
            or target.path.rstrip("/").split("/")[-1] != original_parts.path.rstrip("/").split("/")[-1]):
        return False
    poster = ad.get("posterInfo") or {}
    poster = state.get(poster.get("__ref"), poster)
    seller = attributes(row).get("sellerId") or row.get("seller_id")
    if seller and str(poster.get("posterId")) != str(seller):
        return False
    def photo(url):
        return url.split("?", 1)[0] if url.startswith("https://media.kijiji.ca/") else ""
    photos = {photo(url) for url in row.get("image_urls", "").split("|")} - {""}
    shared = any(photo(url) in photos for url in ad.get("imageUrls") or [] if isinstance(url, str))
    return shared or bool(seller and ad.get("title") and ad["title"] == row.get("title"))


def kijiji_primary_status(soup, row):
    """Read the ad selected by the exact detail query, never a recommendation."""
    original = source_url(row)
    parts = urlsplit(original)
    ad_id = parts.path.rstrip("/").rsplit("/", 1)[-1]
    script = soup.select_one("script#__NEXT_DATA__")
    if not script or not ad_id.isdigit() or not parts.path.startswith("/v-"):
        return None
    try:
        state = json.loads(script.get_text())["props"]["pageProps"]["__APOLLO_STATE__"]
        refs = []
        for query, ref in state["ROOT_QUERY"].items():
            if query.startswith("listing(") and query.endswith(")"):
                if str(json.loads(query[8:-1]).get("id")) == ad_id:
                    refs.append(ref["__ref"])
        if not refs:
            return "unknown", "No matching primary Kijiji detail query"
        if len(set(refs)) != 1:
            return "unknown", "Conflicting Kijiji detail references"
        ad = state[refs[0]]
        changed = (ad.get("url") or "").rstrip("/") != original.rstrip("/")
        if str(ad.get("id")) != ad_id or (changed and not same_kijiji_ad(soup, row, ad, state)):
            return "unknown", "Kijiji primary ad identity changed"
        status = str(ad.get("status") or "").upper()
        if status in {"EXPIRED", "SOLD", "DELETED", "REMOVED"}:
            return ("sold" if status == "SOLD" else "unavailable",
                    f"Exact Kijiji ad {ad_id} reports {status}")
        if (status or changed) and status != "ACTIVE":
            return "unknown", "Kijiji status is inconclusive"
    except (ValueError, KeyError, TypeError, AttributeError):
        return "unknown", "Kijiji detail state could not be verified"
    # ACTIVE still requires the usual title and visible sold-marker checks.
    return None


def migrated_shop_status(row, soup, resolved_url):
    """Accept only positive stock evidence from the same product after a store URL change."""
    old = urlsplit(source_url(row))
    new = urlsplit(resolved_url)
    canonical = soup.select_one('link[rel="canonical"]')
    if (new.netloc != old.netloc or new.scheme != "https" or not canonical
            or canonical.get("href") != resolved_url or not new.path.startswith("/products/")):
        return None
    if old.hostname == "samtronixguyana.com" and old.path.startswith("/products/"):
        nodes = soup.select('script[type="application/json"][data-product-json]')
        if len(nodes) != 1:
            return None
        try:
            product = json.loads(nodes[0].get_text())["product"]
            variant = str(attributes(row).get("variantId") or "")
            if (not variant.isdigit() or not str(product["id"]).isdigit()
                    or row.get("id") != "samtronix-gy-" + str(product["id"])
                    or product["title"] != row.get("title") or not product["title"]
                    or "/products/" + product["handle"] != new.path
                    or product.get("available") is not True):
                return None
            matches = [v for v in product["variants"] if str(v["id"]) == variant]
            if len(matches) == 1 and matches[0].get("available") is True:
                return "active", "Exact Samtronix product and variant are available under the new handle"
        except (ValueError, TypeError, KeyError, AttributeError):
            return None
    if old.hostname == "www.mccosme.com" and old.path == "/collections/all" + new.path:
        for script in soup.select('script[type="application/ld+json"]'):
            try:
                product = json.loads(script.get_text())
            except ValueError:
                continue
            if (not isinstance(product, dict) or product.get("@type") != "Product"
                    or product.get("url") != resolved_url):
                continue
            offers = product.get("offers")
            if isinstance(offers, list) and any(
                    isinstance(o, dict) and isinstance(o.get("url"), str)
                    and o["url"].split("?")[0] == resolved_url
                    and o.get("availability") == "https://schema.org/InStock" for o in offers):
                return "active", "Exact MCcosme product handle and offer confirm availability"
    return None


def sebu_active(row, body, soup):
    # Reuse the importer's public JSON decoder. The page fills its h1 with JavaScript.
    canonical = soup.select_one('link[rel="canonical"]')
    original = source_url(row)
    if not canonical or canonical.get("href") != original:
        return False
    try:
        from sebu_scrape import clean_text, extract_ad_json
        ad = extract_ad_json(body)
        seller = str(attributes(row).get("sellerId") or "")
        photos = {i["url"] for i in ad["images"] if i.get("url")}
        return (ad.get("status") == "active" and ad.get("id")
                and row.get("id") == "sebu-" + str(ad["id"])
                and ad.get("titleid") and urljoin(original, ad["titleid"]) == original
                and seller and str(ad["userid"]) == str(ad["seller"]["userid"]) == seller
                and clean_text(ad["title"]) == row.get("title")
                and bool(photos.intersection(row.get("image_urls", "").split("|"))))
    except (ImportError, ValueError, TypeError, KeyError, AttributeError):
        return False


def craigslist_vehicle_sold(soup, title):
    """Recognize the dealer's primary sale notice even when schema still says InStock."""
    post = soup.select_one("#postingbody")
    heading = soup.select_one("#titletextonly")
    if not post or not heading:
        return False
    lead = post.find(["b", "strong"])
    if not lead:
        return False
    banner = " ".join(lead.stripped_strings)
    match = re.fullmatch(r"SOLD\s*[-–—]\s*((?:19|20)\d{2}\s+\S+\s+.+)", banner, re.I)
    if not match:
        return False

    def normalized(value):
        value = re.sub(r"\bchevy\s+chevrolet\b", "chevrolet", value.casefold())
        return re.sub(r"[^a-z0-9]", "", value)

    current = normalized(heading.get_text(" ", strip=True))
    if current != normalized(title) or not current.startswith(normalized(match[1])):
        return False
    text = " ".join(post.stripped_strings)
    text = re.sub(r"^QR Code Link to This Post\s*", "", text, flags=re.I)
    # Require the notice directly after the vehicle and dealer contact.
    # Later descriptions, trade-ins and related vehicles cannot trigger it.
    return bool(re.match(
        re.escape(banner) + r"\s+[^.!?]{1,85}\d\s+This vehicle has sold[!.]\s+Call for similar models available\b",
        text, re.I,
    ))


def classify(row, status, body, resolved_url=""):
    original = source_url(row)
    request_url = availability_request_url(original)
    if request_url != original and source_key(resolved_url) == source_key(request_url):
        # EBA renders a generic application shell at every vehicle URL. Read the
        # same public, ID-bound API its detail page uses, never the empty shell.
        if status in (401, 403, 429) or status >= 500 or not status:
            return 'unknown', f'Temporary public inventory error: HTTP {status}'
        try:
            vehicle = json.loads(body)
        except (ValueError, TypeError):
            return 'unknown', 'Public inventory response was not JSON'
        if not isinstance(vehicle, dict):
            return 'unknown', 'Invalid public inventory response'
        if status == 404 and re.fullmatch(r'vehicle not found', str(vehicle.get('detail', '')), re.I):
            return 'gone', 'Exact public vehicle API reports vehicle not found'
        if status != 200 or str(vehicle.get('id')) != request_url.rsplit('/', 1)[-1]:
            return 'unknown', 'Public inventory vehicle ID did not match'
        stock = str(vehicle.get('status', '')).casefold()
        if stock == 'available':
            return 'active', 'Exact public vehicle API confirms availability'
        if stock == 'reserved':
            return 'unknown', 'Exact public vehicle API reports reserved; final availability is unconfirmed'
        if stock in {'sold', 'unavailable'}:
            return ('sold' if stock == 'sold' else 'unavailable'), 'Exact public vehicle API reports ' + stock
        return 'unknown', 'Public inventory status is unspecified'
    soup = BeautifulSoup(body or "", "html.parser")
    for node in soup.select('[class*="related"], [class*="recommend"], [class*="similar"], [class*="up-sells"], [class*="cross-sells"], [id*="related"], .featured-vehicles'):
        node.decompose()
    heading = " ".join(h.get_text(" ", strip=True) for h in soup.select("h1"))
    page_title = soup.title.get_text(" ", strip=True) if soup.title else ""
    # Inspect challenge documents before their HTTP code: some return a fake 404.
    if re.search(r"just a moment|access denied|verify you are human|attention required|captcha|too many requests|unusual traffic|security check|robot challenge|bot verification|verifying your browser", page_title + " " + heading, re.I):
        return "unknown", "Source returned a verification or access page"
    if status in (401, 403, 429) or status >= 500 or status == 0:
        return "unknown", f"Blocked, limited, or temporary source error: HTTP {status}"
    original = source_url(row)
    original_parts, resolved_parts = urlsplit(original), urlsplit(resolved_url)
    host = lambda parts: parts.netloc.lower().removeprefix("www.")
    if resolved_url and host(original_parts) != host(resolved_parts):
        return "unknown", "Source redirected to a different website"
    own_id = re.search(r"/(\d+)/?$", original_parts.path)
    removed = parse_qs(resolved_parts.query).get("adRemoved", [""])[0]
    if host(original_parts) == "kijiji.ca" and (removed == "true" or (own_id and removed == own_id[1])):
        return "unavailable", "Kijiji redirected the exact ad to a confirmed removal"
    # These sources route a missing detail URL to a dedicated error document.
    # A search/category redirect, challenge page or an unrelated 404 is not proof.
    missing_route = (
        host(original_parts) == 'kijiji.ca'
        and re.fullmatch(r'/v-[^/]+/.+/\d+/?', original_parts.path)
        and resolved_parts.path.rstrip('/') == '/404'
        and page_title.casefold().startswith('page not found')
    ) or (
        host(original_parts) == 'oxglow.com.gh'
        and original_parts.path.startswith('/listing/')
        and resolved_parts.path.rstrip('/') == '/404-page-out'
        and heading.casefold().strip() == '404 not found'
        and page_title.casefold().strip() == '404 not found'
    )
    if status == 404 and missing_route:
        return 'gone', 'Exact source request returned its dedicated HTTP 404 document'
    if verified_dealer_redirect(row, body, resolved_url):
        original, original_parts = resolved_url, resolved_parts
    encoded_path = lambda value: re.sub(r'%[0-9a-f]{2}', lambda match: match[0].upper(), value, flags=re.I).rstrip('/')
    if resolved_url and original and encoded_path(urlsplit(resolved_url).path) != encoded_path(urlsplit(original).path):
        if status in (200, 301, 302) and host(original_parts) in {"samtronixguyana.com", "mccosme.com"}:
            shop = migrated_shop_status(row, soup, resolved_url)
            if shop:
                return shop
        return "unknown", "Source redirected away from the exact listing"
    if status in (404, 410):
        return "gone", f"Exact source URL returned HTTP {status}"
    if not 200 <= status < 400:
        return "unknown", f"Unexpected HTTP {status}"
    if host(original_parts) == "craigslist.org" and status == 200:
        # Some dealers replace the vehicle at the same post URL. A shared
        # make or model is not evidence that the original vehicle is active.
        old_vin = str(attributes(row).get("vin") or "").strip().upper()
        vin = soup.select_one(".attrgroup .attr.auto_vin .valu")
        if vin and re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", old_vin):
            current_vin = vin.get_text(strip=True).upper()
            if current_vin != old_vin:
                return "unknown", "Craigslist primary VIN changed; original vehicle needs review"
            if craigslist_vehicle_sold(soup, row.get("title") or ""):
                return "sold", "Matching Craigslist VIN and primary dealer notice confirm this vehicle has sold"
    if host(original_parts) == "kijiji.ca" and status == 200:
        primary_status = kijiji_primary_status(soup, row)
        if primary_status:
            return primary_status
    if host(original_parts) == 'sebu.co.ke':
        if status == 200 and sebu_active(row, body, soup):
            return "active", "Exact Sebu ad, seller and gallery match the active source record"
        error = soup.select_one('.error-container')
        code = error.select_one('.error-code') if error else None
        message = error.select_one('.error-message') if error else None
        canonical = soup.select_one('link[rel="canonical"]')
        if (code and message and canonical and code.get_text(strip=True) == '404'
                and message.get_text(' ', strip=True) == "Oops! The page you're looking for doesn't exist."
                and source_key(urljoin(original, canonical.get('href', ''))) == 'sebu.co.ke'
                and original_parts.path not in ('', '/')):
            return 'gone', 'Exact Sebu detail request displays its own missing-page document'
    if host(original_parts) == "jacars.net":
        # Its exact-ad sidebar can show expiry while Product offers remain InStock.
        ad_id = re.match(r"/adv/(\d+)(?:_|/|$)", original_parts.path)
        canonical = soup.select_one('link[rel="canonical"]')
        unavailable_page = (re.fullmatch(r"ad unavailable\s*[—–-]\s*browse others", heading, re.I)
                            and page_title.casefold().strip() == heading.casefold().strip())
        legacy_not_found = (heading.casefold().strip() == page_title.casefold().strip() == "404 error"
                            and soup.find(string=re.compile(r"^\s*Page not found[.!]?\s*$", re.I)))
        if ad_id and (unavailable_page or legacy_not_found):
            return "unavailable", f"Exact JACars ad {ad_id[1]} returns its unavailable page"
        if (ad_id and canonical
                and source_key(urljoin(original, canonical.get('href', ''))) == source_key(original)):
            for sidebar in soup.select('[data-component="AdvertSidebarDesktop"], [data-component="AdvertSidebarMobile"]'):
                notice = sidebar.select_one(
                    '[data-component="ClosedNotice"][data-marker="advert-closed-advert:' + ad_id[1] + '"]')
                if notice and re.fullmatch(r"(?:the|this) ad (?:has )?expired[.!]?", notice.get_text(' ', strip=True), re.I):
                    return "unavailable", f"Exact JACars ad {ad_id[1]} displays its expired notice"
    if host(original_parts) == "net-cart.com" and original_parts.path.startswith("/product/"):
        canonical = soup.select_one('link[rel="canonical"]')
        stock = soup.select_one('.nc-pdp__stock')
        if canonical and stock and source_key(urljoin(original, canonical.get('href', ''))) == source_key(original):
            if stock.get_text(' ', strip=True).casefold() == 'available to order':
                return "unavailable", "Exact product now requires a special order"
    if host(original_parts) == "sublimemotorcars.com" and original_parts.path.startswith("/vehicle/"):
        # The dealer's visible primary badge can mark a car sold while its schema says InStock.
        canonical = soup.select_one('link[rel="canonical"]')
        sold = soup.select_one('.veh-gallery .vg-main .sold-flag')
        if (canonical and source_key(urljoin(original, canonical.get('href', ''))) == source_key(original)
                and sold and sold.get_text(strip=True).casefold() == 'sold'):
            return "sold", "Exact vehicle gallery displays the dealer's Sold badge"
    if host(original_parts) == "allsoppandallsopp.com":
        # The exact property's source state outranks its sometimes stale
        # InStock Product offer. Never read this from recommended properties.
        script = soup.select_one("script#__NEXT_DATA__")
        try:
            data = json.loads(script.get_text()) if script else {}
            fields = data["props"]["pageProps"]["data"]["data"]["listingDetails"]["hits"]["hits"][0]["fields"]
            def field(name):
                value = fields.get(name)
                return value[0] if isinstance(value, list) and value else value
            reference = str(field("pba__broker_s_listing_id__c") or "")
            if reference and original_parts.path.rstrip("/").rsplit("/", 1)[-1] == reference:
                state = str(field("pba__status__c") or "").strip()
                removed = any(field(name) in (True, "true", "True") for name in ("isdeleted", "pba_archived__c"))
                if re.search(r"\bsold\b", state, re.I):
                    return "sold", f"Exact property {reference} is marked {state}"
                if removed or re.search(r"\b(?:off[ -]market|withdrawn|expired|deleted|archived)\b", state, re.I):
                    return "unavailable", f"Exact property {reference} is marked {state or 'deleted/archived'}"
                # Lead Pool and Offered alone do not imply removal. Only trust
                # the exact property's own agent-panel notice, never a nearby card.
                notices = soup.select(".property_details_agent_content .agent_contact > .info_banner > p")
                if (status == 200 and any(re.fullmatch(r"this property is no longer available[.!]?",
                                                       n.get_text(" ", strip=True), re.I) for n in notices)):
                    return "unavailable", f"Exact property {reference} explicitly states it is no longer available"
                if state and state != "To Let - Live":
                    return "unknown", f"Exact property {reference} has source status {state}; final availability is unconfirmed"
        except (ValueError, KeyError, IndexError, TypeError):
            pass
    title = row.get("title", "")
    words = [w for w in re.findall(r"[\w]+", title.lower()) if len(w) >= 3 and w not in {"sale", "used", "with", "for", "the", "and", "wholesale", "export"}]
    identity = (heading + " " + page_title).lower()
    matched = bool(words) and sum(w in identity for w in words) >= min(2, len(words))
    if host(original_parts) == 'joblyghana.com' and row.get('app_category') == 'jobs':
        posting = soup.select_one('h1.post-title')
        deadline = job_expiry(jobly_deadline(soup.select_one('.post-body')))
        if not posting or posting.get_text(' ', strip=True) != title or not deadline:
            return 'unknown', 'Vacancy title or closing date unconfirmed'
        if deadline <= datetime.now(timezone.utc):
            return 'unavailable', 'The Ghana vacancy has passed its application deadline'
    # A seller may leave an active ad up with an explicit SOLD title marker.
    # Bind that marker to the exact item's remaining title, never a recommendation.
    own_headings = soup.select('h1 #titletextonly, h1 #titletext') or soup.select('h1')
    def title_words(value):
        tokens = re.findall(r"\w+", value.casefold())
        while tokens and tokens[0] == "sold": tokens.pop(0)
        while tokens and tokens[-1] == "sold": tokens.pop()
        return tokens
    for node in own_headings:
        own_title = node.get_text(" ", strip=True)
        marker = re.search(r"^\s*[-–—*|]*\s*SOLD\s*[-–—*|]+|[-–—|*]\s*SOLD(?:\s*[-–—|*]\s*SOLD)*\s*[-–—|*]*\s*$", own_title, re.I)
        if marker and len(title_words(title)) >= 2 and title_words(own_title) == title_words(title):
            return "sold", "Exact source heading explicitly marks this listing SOLD"
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            structured = json.loads(script.string or script.get_text(), strict=False)
        except (ValueError, TypeError):
            continue
        structured_entities = list(entities(structured))
        referenced = {e["@id"]: e for e in structured_entities if e.get("@id")}
        for entity in structured_entities:
            kinds = entity.get("@type", [])
            kinds = kinds if isinstance(kinds, list) else [kinds]
            if not set(kinds) & {"Product", "ProductGroup", "Vehicle", "Car", "Apartment", "House", "RealEstateListing", "JobPosting"}:
                continue
            own_name = str(entity.get("title") if 'JobPosting' in kinds else entity.get("name", "")).lower()
            own_url = str(entity.get("url") or entity.get("@id") or "").split("#")[0]
            exact = bool(own_url) and source_key(urljoin(original, own_url)) == source_key(original)
            if own_url and not exact:
                continue
            if not exact and not (matched and own_name and own_name.strip() == title.lower().strip()):
                continue
            if 'JobPosting' in kinds:
                deadline = job_expiry(entity.get('validThrough'))
                if deadline and deadline <= datetime.now(timezone.utc):
                    return 'unavailable', 'This exact vacancy has passed its source closing date'
                # Continue to the visible closed-vacancy checks below.
                continue
            offers = entity.get("offers", [])
            if 'ProductGroup' in kinds:
                offers = [o for variant in entity.get('hasVariant', []) if isinstance(variant, dict)
                          for o in (variant.get('offers', []) if isinstance(variant.get('offers', []), list) else [variant.get('offers')])]
            offers = offers if isinstance(offers, list) else [offers]
            offers = [referenced.get(o.get("@id"), o) for o in offers if isinstance(o, dict)]
            offers = [o for o in offers if not o.get("url") or source_key(urljoin(original, o["url"])) == source_key(original)]
            stock = [str(o.get("availability", "")).rsplit("/", 1)[-1] for o in offers]
            if any(s in {"InStock", "LimitedAvailability", "PreOrder", "BackOrder"} for s in stock):
                return "active", "Matching listing has an available source offer"
            if stock and all(s in {"SoldOut", "OutOfStock", "Discontinued"} for s in stock):
                return "sold" if "SoldOut" in stock else "unavailable", "All offers for this exact listing are unavailable"
    for node in soup.select("script,style,nav,footer,header,template"):
        node.decompose()
    # Never scan recommendations for availability text belonging to another ad.
    for node in soup.select('[class*="related"], [class*="recommend"], [class*="similar"], [id*="related"], .featured-vehicles'):
        node.decompose()
    if matched:
        # Explicit badges and alerts; exclude seller descriptions such as "never sold".
        for node in soup.find_all(string=re.compile(r"sold|out of stock|no longer available|expired|removed|closed|filled", re.I)):
            text = str(node).strip()
            if len(text) > 140 or (node.parent and node.parent.name in {"option", "label"}):
                continue
            if re.fullmatch(r"(?:this )?(?:item|ad|listing|vehicle|property) (?:has been |is |already )?sold[.!]?|sold(?: out)?[.!]?", text, re.I):
                return "sold", f"Matching source listing displays: {text}"
            if re.fullmatch(r"(?:this )?(?:ad|listing|item|property) (?:is )?(?:no longer available|expired|removed)[.!]?", text, re.I):
                return "unavailable", f"Matching source listing displays: {text}"
            if re.fullmatch(r"out of stock[.!]?", text, re.I):
                return "unavailable", "Matching source listing displays: Out of stock"
            if row.get('app_category') == 'jobs' and re.fullmatch(r"(?:this )?(?:job|role|vacancy|position|applications) (?:has been |is |are |has )?(?:closed|filled|expired|no longer available)[.!]?|applications (?:are )?closed[.!]?", text, re.I):
                return 'unavailable', f'Matching source vacancy displays: {text}'
        # WooCommerce stores can expose stock only as a class on the primary product.
        primary = soup.select_one('[data-elementor-type="product"].type-product, div[id^="product-"].type-product')
        if primary and 'outofstock' in primary.get('class', []) and primary.select_one('h1.product_title'):
            return 'unavailable', 'Matching primary product is explicitly out of stock'
    if not matched:
        return "unknown", "Source loaded but the listing identity was not confirmed"
    return "active", "Source title still matches the exact listing"


def apply_result(row, result, checked_at, preserve_review=False):
    availability, reason = result["availability"], result["reason"]
    review = preserve_review or is_review_state(row.get('sync_visibility',''))
    review_fields = {name:row.get(name,'') for name in ['sync_visibility','sync_visibility_reason']} if review else {}
    if review:
        review_fields['status']='rejected'
    # A generic active flag cannot clear a separately reviewed sold-photo or
    # identity hold. Keep its last confirmed removal until that review clears.
    if review and availability == 'active' and row.get('source_availability') in UNAVAILABLE:
        row.update(source_http_status=str(result['status']),**review_fields)
        return
    # A later blocked request must not undo a previously confirmed removal.
    if availability == "unknown" and row.get("source_availability") in UNAVAILABLE:
        row["source_http_status"] = str(result["status"])
        row.update(review_fields)
        return
    row.update(source_availability=availability, source_availability_checked_at=checked_at,
               source_http_status=str(result["status"]), source_unavailable_reason=reason,
               source_resolved_url=result["resolved_url"])
    if availability in UNAVAILABLE:
        misses = int(row.get("source_miss_count") or 0)
        if row.get("source_miss_recorded_at") != checked_at:
            misses += 1
        row.update(status="rejected", sync_visibility="unavailable", sync_visibility_reason=reason,
                   source_miss_count=str(misses), source_miss_recorded_at=checked_at)
    elif availability == "active":
        row.update(source_last_seen_at=checked_at, source_miss_count="0", source_miss_recorded_at="")
        if row.get("sync_visibility") == "unavailable":
            row.update(status="published", sync_visibility="visible", sync_visibility_reason="")
    row.update(review_fields)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", nargs="+", default=FEEDS)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--countries", nargs="+", help="Check only these countries; preserve all other rows")
    parser.add_argument("--max-urls", type=int, default=0)
    parser.add_argument("--crawl4ai-url", default=os.getenv("CRAWL4AI_URL", ""))
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--report", type=Path, default=Path("output/listing-availability-report.json"))
    parser.add_argument("--ledger", type=Path, default=Path("data/listing-availability.json"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--prune-confirmed", action="store_true", help="Remove confirmed unavailable records from feeds, retaining source tombstones")
    args = parser.parse_args()
    checked_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    feeds, by_url = {}, defaultdict(list)
    for name in args.files:
        path = Path(name)
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            rows, headers = list(reader), list(reader.fieldnames or [])
        feeds[path] = (headers, rows)
        for row in rows:
            if url := source_url(row):
                by_url[url].append(row)
    urls = sorted(by_url, key=lambda u: min(r.get("source_availability_checked_at") or "" for r in by_url[u]))
    if args.countries:
        # Legacy Oxglow feeds have no country column. Once a source URL is
        # selected, update every duplicate, including those legacy copies.
        urls = [u for u in urls if any(r.get("country") in args.countries for r in by_url[u])
                or (urlsplit(u).netloc.removeprefix("www.") == "oxglow.com.gh" and "Ghana" in args.countries)]
    if args.max_urls:
        urls = urls[:args.max_urls]
    if args.cache_dir:
        args.cache_dir.mkdir(parents=True, exist_ok=True)
    # Reuse connections and interleave hosts so one slow source cannot occupy
    # every worker while other countries wait. Limit each source to six requests.
    host_queues = defaultdict(list)
    for url in urls:
        host_queues[urlsplit(url).netloc].append(url)
    from itertools import zip_longest
    urls = [url for batch in zip_longest(*host_queues.values()) for url in batch if url]
    limits = defaultdict(lambda: threading.Semaphore(6))
    clients = threading.local()
    def load(url):
        cache = args.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".json") if args.cache_dir else None
        policy=SOURCE_ACCESS.get(urlsplit(url).netloc.removeprefix('www.'),{})
        if policy.get('status')=='deferred':
            result=dict(url=url,availability='unknown',reason='Source deferred: '+policy['reason'],status=0,resolved_url=url)
            if cache:write_source_cache(cache,result)
            return result
        if cache and cache.exists():
            try:
                saved=json.loads(cache.read_text())
                valid=(isinstance(saved,dict)and saved.get('url')==url
                       and saved.get('availability')in UNAVAILABLE|{'active','unknown'}
                       and isinstance(saved.get('status'),int)and isinstance(saved.get('resolved_url'),str))
                if valid and saved['status']:
                    html_file=cache.with_suffix('.html')
                    valid=html_file.is_file()
                    if valid and saved.get('body_sha256'):
                        valid=hashlib.sha256(html_file.read_bytes()).hexdigest()==saved['body_sha256']
                if valid:return saved
            except(OSError,ValueError,TypeError):
                pass  # Interrupted or mismatched evidence requires a fresh request.
        body=None
        with limits[urlsplit(url).netloc]:
            try:
                if not hasattr(clients, "session"):
                    clients.session = requests.Session()
                response = clients.session.get(availability_request_url(url), headers={"User-Agent": USER_AGENT}, timeout=22)
                status, body, resolved = response.status_code, response.text, response.url
                availability, reason = classify(by_url[url][0], status, body, resolved)
            except requests.RequestException as error:
                status, availability, reason, resolved = 0, "unknown", type(error).__name__, url
        result = dict(url=url, availability=availability, reason=reason, status=status, resolved_url=resolved)
        if cache:
            write_source_cache(cache,result,body)
        return result
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for future in as_completed([pool.submit(load, url) for url in urls]):
            results.append(future.result())
            if len(results) % 100 == 0:
                print(json.dumps({"checked": len(results), "of": len(urls), "counts": dict(Counter(r["availability"] for r in results))}), flush=True)
    if args.crawl4ai_url:
        blocked = [
            r for r in results
            if r["availability"] == "unknown" and (r["status"] in (0, 403, 429) or r["status"] >= 500)
            and SOURCE_ACCESS.get(urlsplit(r["url"]).netloc.removeprefix("www."), {}).get("status") != "deferred"
        ]
        consecutive_errors = 0
        # Crawl4AI can reject a whole request if one URL presents a challenge.
        # Keep source refusals separate from renderer outages and from other sites.
        by_host = defaultdict(list)
        for result in blocked:
            by_host[urlsplit(result["url"]).netloc].append(result)
        batches = deque((group[i:i + 20], False) for group in by_host.values()
                        for i in range(0, len(group), 20))
        deferred_hosts = set()
        finished = 0
        while batches:
            batch, retried = batches.popleft()
            host = urlsplit(batch[0]["url"]).netloc
            if host in deferred_hosts:
                finished += len(batch)
                continue
            try:
                response = requests.post(args.crawl4ai_url, json={"urls": [r["url"] for r in batch],
                    "browser_config": {"type": "BrowserConfig", "params": {"headless": True}},
                    "crawler_config": {"type": "CrawlerRunConfig", "params": {"stream": False, "cache_mode": "bypass", "page_timeout": 30000}}}, timeout=(5, 180))
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                    raise ValueError("Invalid crawl results")
                crawled = {r["url"]: r for r in payload["results"]
                           if isinstance(r, dict) and isinstance(r.get("url"), str)}
                consecutive_errors = 0
                for result in batch:
                    item = crawled.get(result["url"], {})
                    resolved = item.get("redirected_url") or result["url"]
                    html = item.get("html")
                    code = str(item.get("status_code"))
                    if (item.get("success") is not True or not re.fullmatch(r"[1-5][0-9]{2}", code)
                            or not isinstance(resolved, str) or not isinstance(html, str) or not html.strip()):
                        continue
                    status = int(code)
                    availability, reason = classify(by_url[result["url"]][0], status, html, resolved)
                    result.update(availability=availability, reason=reason, status=status, resolved_url=resolved)
                    if args.cache_dir:
                        write_source_cache(args.cache_dir/(hashlib.sha256(result['url'].encode()).hexdigest()+'.json'),result,item.get('html')or'')
            except (requests.RequestException, ValueError) as error:
                if (isinstance(error, requests.HTTPError) and error.response is not None
                        and error.response.status_code == 500
                        and "Blocked by anti-bot protection:" in error.response.text):
                    deferred_hosts.add(host)
                    consecutive_errors = 0
                    finished += len(batch)
                    print(f"Source challenge on {host}, retaining unconfirmed listings", flush=True)
                    continue
                print(f"Crawler batch deferred: {type(error).__name__}", flush=True)
                consecutive_errors += 1
                if consecutive_errors >= 2:
                    print("Browser unavailable, retaining unknown listings for the next refresh", flush=True)
                    break
                # A failed renderer request can strand an entire batch. Retry
                # that batch once in smaller groups, never a source refusal.
                retryable = (isinstance(error, requests.Timeout)
                             or (isinstance(error, requests.HTTPError) and error.response is not None
                                 and error.response.status_code >= 500))
                if retryable and not retried and len(batch) > 1:
                    size = min(5, (len(batch) + 1) // 2)
                    pieces = [batch[i:i + size] for i in range(0, len(batch), size)]
                    batches.extendleft((piece, True) for piece in reversed(pieces))
                    continue
            finished += len(batch)
            print(f"Browser recheck {finished}/{len(blocked)}", flush=True)
    # Kijiji sometimes sends active ads to its generic /404 page during a
    # burst. Revisit the original URLs after the batch, including browser and
    # cached results. A failed confirmation cannot justify a tombstone.
    for result in results:
        url = result["url"]
        if not (result["availability"] == "gone" and result["status"] == 404
                and urlsplit(url).hostname in ("www.kijiji.ca", "kijiji.ca")
                and urlsplit(result["resolved_url"]).path.rstrip("/") == "/404"):
            continue
        try:
            response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=22)
            status, body, resolved = response.status_code, response.text, response.url
            availability, reason = classify(by_url[url][0], status, body, resolved)
        except requests.RequestException as error:
            status, body, resolved = 0, None, url
            availability, reason = "unknown", "Could not confirm Kijiji 404: " + type(error).__name__
        result.pop("body_sha256", None)
        result.update(availability=availability, reason=reason, status=status, resolved_url=resolved)
        if args.cache_dir:
            write_source_cache(args.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".json"), result, body)
    repair_file=args.ledger.parent/'listing-integrity-repairs.json'
    repairs=json.loads(repair_file.read_text()).get('listings',{}) if repair_file.exists() else {}
    previous_ledger=json.loads(args.ledger.read_text()).get('listings',{}) if args.ledger.exists() else {}
    review_sources={source for source,repair in repairs.items() if repair.get('holdReason')}
    review_sources.update(source_key(source_url(row)) for _,rows in feeds.values()for row in rows
                          if is_review_state(row.get('sync_visibility','')))
    for result in results:
        for row in by_url[result["url"]]:
            source=source_key(result['url']);repair=repairs.get(source,{})
            if repair.get('holdReason'):
                row.update(status='rejected',sync_visibility=repair['holdReason'],
                           sync_visibility_reason=repair.get('reviewNote')or'Preserved explicit source review hold')
            previous=previous_ledger.get(source,{})
            if previous.get('availability') in UNAVAILABLE:
                # Imported copies cannot invalidate an existing removal record.
                row.update(status="rejected", source_availability=previous["availability"],
                           source_unavailable_reason=previous.get("reason", "Previously confirmed source removal"))
                if source not in review_sources:
                    row.update(sync_visibility="unavailable", sync_visibility_reason=row["source_unavailable_reason"])
                if result["availability"] not in UNAVAILABLE:
                    continue
            apply_result(row, result, checked_at, preserve_review=source in review_sources)
    removed_rows, pruned_confirmations = {}, {}
    checked_keys = {source_key(r["url"]) for r in results}
    for path, (headers, rows) in list(feeds.items()):
        removed = [r for r in rows if args.prune_confirmed and source_key(source_url(r)) in checked_keys
                   and r.get("source_availability") in UNAVAILABLE]
        removed_rows[str(path)] = len(removed)
        for row in removed:
            pruned_confirmations[source_key(source_url(row))] = {
                "availability": row["source_availability"],
                "checkedAt": row.get("source_availability_checked_at") or checked_at,
                "reason": row.get("source_unavailable_reason") or "Previously confirmed unavailable source",
            }
        if removed:
            # The availability ledger prevents other feed copies or stale imports
            # from bringing a confirmed removal back onto the public site.
            removed_ids = {id(r) for r in removed}
            feeds[path] = (headers, [r for r in rows if id(r) not in removed_ids])
    if not args.dry_run:
        for path, (headers, rows) in feeds.items():
            headers = list(dict.fromkeys(headers + FIELDS))
            temporary = path.with_suffix(".availability.tmp")
            with temporary.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=headers, lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)
            temporary.replace(path)
        ledger = json.loads(args.ledger.read_text()).get("listings", {}) if args.ledger.exists() else {}
        for key, confirmation in pruned_confirmations.items():
            ledger.setdefault(key, confirmation)
        for result in results:
            key = source_key(result["url"])
            if result["availability"] in UNAVAILABLE and previous_ledger.get(key, {}).get("availability") not in UNAVAILABLE:
                ledger[key] = {"availability": result["availability"], "checkedAt": checked_at, "reason": result["reason"]}
        args.ledger.parent.mkdir(parents=True, exist_ok=True)
        args.ledger.write_text(json.dumps({"checkedAt": checked_at, "listings": ledger}, indent=2) + "\n")
    report = {"checkedAt": checked_at, "checkedUrls": len(results), "counts": dict(Counter(r["availability"] for r in results)),
              "removedRowsByFeed": removed_rows,
              "byDomain": {h: dict(Counter(r["availability"] for r in results if urlsplit(r["url"]).netloc == h)) for h in sorted({urlsplit(r["url"]).netloc for r in results})},
              "results": results}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != "results"}, indent=2))


if __name__ == "__main__":
    main()
