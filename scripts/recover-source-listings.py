#!/usr/bin/env python3
"""Export freshly requalified old-source candidates for gallery/publication review.

Never merges feeds, clears review holds, or treats failed requests as removals.
Existing Craigslist ad tokens can retain an obsolete slug after a seller edits
the ad. Korrect Cars now appends a public stock ID to its canonical URLs.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('recovery_expansion', ROOT/'scripts/refresh-expansion-listings.py')
expansion = importlib.util.module_from_spec(spec); spec.loader.exec_module(expansion)
refresh, availability = expansion.refresh, expansion.availability
clean, key = refresh.clean, availability.source_key


def craigslist_token(url):
    parts = urlsplit(url)
    match = re.fullmatch(r'/view/d/[^/]+/([A-Za-z0-9_-]+)', parts.path.rstrip('/'))
    return match[1] if parts.netloc.lower().removeprefix('www.') == 'craigslist.org' and match else ''


def blocked_source(url, blocked):
    if key(url) in blocked:return True
    token=craigslist_token(url)
    if token and any(craigslist_token('https://'+k).casefold()==token.casefold() for k in blocked):return True
    if urlsplit(url).netloc.removeprefix('www.')=='korrectcars.com':
        return any(re.fullmatch(re.escape(k)+r'-kc\d+',key(url)) for k in blocked if k.startswith('korrectcars.com/cars/'))
    return False


def recover(row, body, resolved, checked):
    original = row['source_url']; host = urlsplit(original).netloc.lower().removeprefix('www.')
    soup = BeautifulSoup(body, 'html.parser'); tag = soup.select_one('link[rel="canonical"]')
    canonical = urljoin(resolved, tag.get('href','')) if tag else ''
    if not canonical or urlsplit(canonical).netloc.lower().removeprefix('www.') != host:
        raise ValueError('Same-site primary canonical required')
    if host == 'korrectcars.com':
        if key(resolved) != key(canonical):raise ValueError('Resolved URL must match exact canonical vehicle')
        # An old slug can redirect only to that same slug plus its public stock ID.
        if key(original) != key(canonical) and not re.fullmatch(re.escape(key(original))+r'-kc\d+',key(canonical)):
            raise ValueError('Unrelated dealer redirect')
        fresh = expansion.parse_listing('lagos',body,canonical,checked)
        if row.get('title') and clean(row['title']).casefold() != clean(fresh['title']).casefold():
            raise ValueError('Dealer redirect changed the vehicle title; requires separate review')
        stock = re.search(r'-kc(\d+)$',urlsplit(canonical).path.rstrip('/'))
        if not stock:raise ValueError('Public dealer stock ID required')
        own = {'dealerStockId':'kc'+stock[1]}
    elif host == 'craigslist.org':
        token = craigslist_token(original)
        if not token or token != craigslist_token(canonical) or token != craigslist_token(resolved):
            raise ValueError('Canonical and requested Craigslist ad tokens differ')
        posting = soup.select_one('#postingbody'); title = soup.select_one('#titletextonly')
        if not posting or not title:raise ValueError('Own posting title/body required')
        primary, product = refresh.product_schema(body)
        if clean(product.get('name')).casefold() != clean(title.get_text(' ',strip=True)).casefold():
            raise ValueError('Own Product name differs from visible posting title')
        numeric = re.search(r'\bpost(?:ing)?\s+id\s*:\s*(\d{8,12})\b',soup.get_text(' ',strip=True),re.I)
        if not numeric:raise ValueError('Public numeric posting ID required')
        offer = product.get('offers') or {}; address = offer.get('availableAtOrFrom',{}).get('address',{}) or product.get('address',{})
        if not address.get('addressLocality'):raise ValueError('Actual source locality required')
        old = json.loads(row.get('attributes') or '{}')
        if old.get('publicPostingId') and str(old['publicPostingId']) != numeric[1]:
            raise ValueError('Previously confirmed numeric posting identity changed; retain for review')
        fresh = refresh.craigslist_row(body,canonical,old.get('sourceRegion') or address['addressLocality'],row.get('app_category','vehicles'),row.get('app_subcategory','vehicles'),checked)
        own = {'craigslistAdToken':token,'publicPostingId':numeric[1]}
        a = json.loads(fresh['attributes']); description = posting.get_text(' ',strip=True)
        a['sourceDescriptionFull'] = description
        for line in posting.get_text('\n',strip=True).split('\n'):
            match=re.fullmatch(r'(Engine|Trim|Doors|Seats|Ownership|Accident history)\s*:\s*(.{1,180})',line.strip(),re.I)
            if match:
                fact={'label':match[1],'value':match[2]}
                for field in ['details','sourceSpecifications']:
                    if fact not in a.setdefault(field,[]):a[field].append(fact)
                if match[1].casefold()=='engine':a['engineText']=match[2]
        # A down payment is not the full vehicle sale price.
        heading = title.get_text(' ',strip=True)
        down = re.search(refresh.CRAIGSLIST_AMOUNT + r'\s*(?:down\b|drive\s*off\b)',heading,re.I)
        if down:
            a['sourceAdvertisedDownPayment'] = refresh.craigslist_amount(down)
            prices = {refresh.craigslist_amount(m) for m in re.finditer(r'cash\s*price\s*[:_\-–—]*\s*' + refresh.CRAIGSLIST_AMOUNT, description, re.I)}
            fresh['price_value'] = next(iter(prices)) if len(prices)==1 else ''
            fresh['price_text'] = 'US$ '+format(float(fresh['price_value']),',.0f') if fresh['price_value'] else 'Contact seller'
            a['sourcePriceBasis'] = 'Explicit own posting cash price' if fresh['price_value'] else 'Full sale price not supplied; source down payment retained separately'
        for fact in a.get('sourceSpecifications',[]):
            if fact.get('label','').casefold()=='vin':a['vin']=fact['value']
        fresh['attributes'] = json.dumps(a,ensure_ascii=False)
    else:
        raise ValueError('Unsupported source recovery adapter')
    a = json.loads(fresh['attributes']);a.update(own)
    a['listingIdentity'] = {'sourceUrl':canonical,'title':fresh['title'],'images':fresh['image_urls'].split('|'),'phones':fresh['phone'].split(' | '),'city':fresh['city'],'checkedAt':checked}
    a['sourceRecoveryEvidence'] = {'requestedUrl':original,'resolvedUrl':resolved,'canonicalUrl':canonical,'checkedAt':checked,'bodySha256':hashlib.sha256(body.encode()).hexdigest(),**own}
    fresh['description'] = fresh.get('description','').encode('utf-16-le')[:2000].decode('utf-16-le',errors='ignore')
    fresh['attributes'] = json.dumps(a,ensure_ascii=False)
    return fresh


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cache-dir',type=Path,required=True)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--export',type=Path,required=True)
    parser.add_argument('--discover-korrect',action='store_true')
    args = parser.parse_args(); args.cache_dir.mkdir(parents=True,exist_ok=True)
    checked = datetime.now(timezone.utc).isoformat()
    repairs = json.loads((ROOT/'data/listing-integrity-repairs.json').read_text())['listings']
    ledger = json.loads((ROOT/'data/listing-availability.json').read_text())['listings']
    rows = {r['source_url']:r for f in availability.FEEDS for r in csv.DictReader((ROOT/f).open()) if r.get('source_url')}
    targets = {u:r for u,r in rows.items() if urlsplit(u).netloc.removeprefix('www.') in {'korrectcars.com','craigslist.org'} and r.get('source_availability')=='unknown'}
    blocked = {key(u) for u,r in rows.items() if (repairs.get(key(u),{}).get('holdReason') and repairs[key(u)]['holdReason']!='source_url_superseded') or key(u) in ledger}
    blocked.update(k for k,r in repairs.items() if r.get('holdReason') and r['holdReason']!='source_url_superseded')
    targets = {u:r for u,r in targets.items() if not blocked_source(u,blocked)}
    def fetch(u):
        stem=args.cache_dir/hashlib.sha256(u.encode()).hexdigest()
        if stem.with_suffix('.json').exists() and stem.with_suffix('.html').exists():
            m=json.loads(stem.with_suffix('.json').read_text());return m,stem.with_suffix('.html').read_text()
        r=requests.get(u,headers={'User-Agent':availability.USER_AGENT},timeout=(7,25));m={'url':u,'status':r.status_code,'resolvedUrl':r.url,'checkedAt':checked}
        stem.with_suffix('.json').write_text(json.dumps(m)+'\n');stem.with_suffix('.html').write_text(r.text);return m,r.text
    if args.discover_korrect:
        m,b=fetch(expansion.SOURCES['lagos']['catalog'])
        if m['status']==200:
            for n in BeautifulSoup(b,'html.parser').select('a[href]'):
                u=urljoin(expansion.SOURCES['lagos']['catalog'],n['href']).split('#')[0]
                if urlsplit(u).netloc=='www.korrectcars.com' and re.fullmatch(expansion.SOURCES['lagos']['pattern'],urlsplit(u).path) and not blocked_source(u,blocked):
                    if u not in rows:targets.setdefault(u,{'source_url':u,'title':''})
    limits={h:threading.Semaphore(3)for h in ['www.korrectcars.com','www.craigslist.org']}
    def one(item):
        u,r=item
        try:
            with limits.setdefault(urlsplit(u).netloc,threading.Semaphore(3)):m,b=fetch(u)
            if m['status']!=200:raise ValueError('Source HTTP '+str(m['status']))
            fresh=recover(r,b,m.get('resolvedUrl')or m.get('resolved_url')or u,checked)
            if blocked_source(fresh['source_url'],blocked):raise ValueError('Canonical source is review-held or removed')
            return fresh,None
        except (requests.RequestException,ValueError,KeyError,TypeError) as e:return None,{'url':u,'reason':str(e)}
    with ThreadPoolExecutor(max_workers=6)as pool:result=list(pool.map(one,targets.items()))
    unique={}
    for r,e in result:
        if not r:continue
        u=r['source_url'];a=json.loads(r['attributes']);existing=unique.get(u)
        if existing:
            old=json.loads(existing['attributes']);prior=old['sourceRecoveryEvidence']['requestedUrl']
            if key(prior)!=key(u):continue  # Keep the evidence linking an old URL to its new canonical.
        unique[u]=r
    deferred=[e for r,e in result if e]
    args.export.parent.mkdir(parents=True,exist_ok=True);args.export.write_text(json.dumps(list(unique.values()),ensure_ascii=False,indent=2)+'\n')
    args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps({'checkedAt':checked,'attempted':len(targets),'qualifiedCandidates':len(unique),'deferred':deferred,'publication':'Candidates only; source gallery, category, contact and publication review still required.'},indent=2)+'\n')
    print('Source recovery:',len(targets),'attempted;',len(unique),'qualified candidate identities;',len(deferred),'deferred',flush=True)


if __name__=='__main__':main()
