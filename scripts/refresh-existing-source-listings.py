#!/usr/bin/env python3
"""Refresh existing B.M. Soat, Saitech and Sebu source feeds."""
from __future__ import annotations
import argparse,csv,hashlib,importlib.util,json,re,sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
from urllib.parse import urljoin,urlsplit
import requests
from bs4 import BeautifulSoup

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import sebu_scrape as sebu
spec=importlib.util.spec_from_file_location('existing_source_refresh',ROOT/'scripts/refresh-marketplace-listings.py')
refresh=importlib.util.module_from_spec(spec);spec.loader.exec_module(refresh)
clean,key=refresh.clean,refresh.availability.source_key
SOURCES={
 'bmsoat':{'name':'B.M. Soat Auto Sales','country':'Guyana','host':'bmsoat.com',
            'catalogs':[f'https://bmsoat.com/all-cars/?product-page={n}'for n in range(1,5)],'pattern':r'^/product/[^/]+/?$'},
 'saitech':{'name':'Saitech Auto','country':'United Arab Emirates','host':'saitechauto.com',
            'catalogs':['https://saitechauto.com/products/search/'+n for n in ['Toyota','Nissan','Mitsubishi','Honda','Suzuki']],
            'pattern':r'^/product/[^/]+-\d+$'},
 'sebu':{'name':'Sebu','country':'Kenya','host':'sebu.co.ke','catalogs':[sebu.DEFAULT_SITEMAP],'pattern':r'^/[^/]+$'},
}

class Hold(ValueError):
    """A current source item does not meet publication requirements."""

def specifications(soup,selector):
    facts={}
    for node in soup.select(selector):
        label,value=node.select_one('th'),node.select_one('td')
        if label and value:facts[clean(label.get_text()).rstrip(':')]=clean(value.get_text(' ',strip=True))
    return facts

def parse_listing(source,body,url,checked):
    config=SOURCES[source];soup=BeautifulSoup(body,'html.parser')
    if (urlsplit(url).scheme!='https' or urlsplit(url).netloc.removeprefix('www.')!=config['host']
            or not re.fullmatch(config['pattern'],urlsplit(url).path)):
        raise ValueError('Source URL does not identify this source item')
    canonical=soup.select_one('link[rel="canonical"]')
    if canonical and key(urljoin(url,canonical.get('href','')))!=key(url):
        raise ValueError('Canonical source identity mismatch')
    facts={}
    if source=='sebu':
        if not canonical:raise ValueError('Exact canonical Sebu listing required')
        ad=sebu.extract_ad_json(body);seller=ad.get('seller')or{}
        if (not ad.get('titleid') or key(urljoin(url,str(ad['titleid'])))!=key(url)
                or not seller.get('userid') or str(seller['userid'])!=str(ad.get('userid'))):
            raise ValueError('Exact Sebu ad and seller identity required')
        digits=re.sub(r'\D','',str(seller.get('phone')or''))
        if re.fullmatch(r'0[17]\d{8}',digits):digits='254'+digits[1:]
        if not re.fullmatch(r'254[17]\d{8}',digits):raise Hold('No complete public seller phone')
        if not clean(seller.get('bizname')or seller.get('name')):raise Hold('No public seller name')
        candidate=sebu.sanitize_ad(ad,{'url':url})
        if not candidate:raise Hold('No available primary Sebu listing with photos')
        row=sebu.candidate_to_csv(candidate,checked)
        if not row.get('city'):raise Hold('No source-provided listing locality')
        row.update(status='published',phone='+'+digits,sync_visibility='visible',sync_visibility_reason='',
                   image_urls='|'.join(candidate['images'][:4]),description=clean(row.get('description'))[:1000])
        attrs=json.loads(row['attributes']);attrs['sourcePhoneRaw']=str(seller['phone'])
        facts={item['label']:item['value']for item in attrs.get('details',[])if item.get('label')and item.get('value')}
    else:
        heading=soup.select_one('h1.product_title'if source=='bmsoat'else'h1.product__title')
        title=clean(heading.get_text(' ',strip=True))if heading else''
        if not title:raise ValueError('Primary item title missing')
        if source=='bmsoat':
            if not canonical or not soup.select_one('form.cart')or soup.select_one('.out-of-stock'):
                raise Hold('No confirmed available vehicle offer')
            facts=specifications(soup,'table.woocommerce-product-attributes tr')
            city=facts.get('Location','')
            branch=next((node for node in soup.select('.elementor-icon-box-content')
                         if node.select_one('.elementor-icon-box-title')
                         and clean(node.select_one('.elementor-icon-box-title').get_text()).casefold()==city.casefold()),None)
            if not city:
                # The dealer sometimes omits the vehicle's branch. Retain its
                # public company contact and country; never invent Georgetown.
                branch=next((node for node in soup.select('.elementor-icon-box-content')
                             if re.search(r'(?<!\d)[2-9]\d{2}[- ]\d{4}(?!\d)',node.get_text())),None)
            contact=clean(branch.get_text(' ',strip=True))if branch else''
            numbers=re.findall(r'(?<!\d)[2-9]\d{2}[- ]\d{4}(?!\d)',contact)
            if not numbers:raise Hold('Exact public seller contact required')
            selected=next((number for number in numbers if number.startswith('6')),numbers[0])
            phone='+592'+re.sub(r'\D','',selected)
            images=[n.get('data-large_image')or n.get('data-src')or n.get('src')for n in soup.select('.woocommerce-product-gallery img')]
            price_node=soup.select_one('.summary .price')or soup.select_one('.price')
            price_text=clean(price_node.get_text(' ',strip=True))if price_node else''
            match=re.fullmatch(r'\$\s*([\d,]+(?:\.\d+)?)',price_text)
            amount=match[1].replace(',','')if match else''
            currency='GYD'if amount else''
            description=soup.select_one('#tab-description')
            row=refresh.row_base(url,title,city,config['country'],phone,[urljoin(url,i)for i in images if i],
                                 'vehicles','vehicles',checked,config['name'],allow_unspecified_city=not city)
            row.update(year=facts.get('Year',''),make=facts.get('Make',''),model=facts.get('Model',''),
                       trim=facts.get('Trim',''),mileage_km='',
                       transmission=facts.get('Transmission',''),fuel=facts.get('Fuel Type',''),color=facts.get('Colour',''))
            attrs=json.loads(row['attributes']);attrs.update(publicBranchContact=contact)
            attrs.update(contactScope='advertised_branch'if city else'company_contact_vehicle_location_unspecified',
                         sourcePhones=['+592'+re.sub(r'\D','',number)for number in numbers])
            if facts.get('Engine Capacity'):attrs['engineText']=facts['Engine Capacity']
            if facts.get('Chassis'):attrs['sourceChassis']=facts['Chassis']
        else:
            stock=soup.select_one('.product__stock')
            if not stock or clean(stock.get_text())!='In Stock':raise Hold('Exact part is not in stock')
            identity=soup.select_one('input[name="product_id"]');expected=url.rsplit('-',1)[-1]
            if not identity or identity.get('value')!=expected:raise ValueError('Saitech primary product ID mismatch')
            text=soup.get_text(' ',strip=True);public={n.get('href')for n in soup.select('a[href^="tel:"]')}
            if 'Ras Al Khor Industrial Area 2, Dubai'not in text or'tel:+97143332295'not in public:
                raise ValueError('Public parts seller contact/location changed')
            facts=specifications(soup,'.product__meta tr')
            for node in soup.select('.product__features li'):
                parts=clean(node.get_text(' ',strip=True)).split(':',1)
                if len(parts)==2:facts[parts[0].strip()]=parts[1].strip()
            images=[urljoin(url,n['src'])for n in soup.select('.product__gallery img[src]')]
            price_node=soup.select_one('.product__price--current');price_text=clean(price_node.get_text())if price_node else''
            price=re.fullmatch(r'AED\s*([\d,]+(?:\.\d+)?)',price_text)
            if not price:raise Hold('Exact advertised AED part price required')
            amount,currency=price[1].replace(',',''),'AED';description=soup.select_one('.product__excerpt')
            row=refresh.row_base(url,title,'Dubai',config['country'],'+97143332295',images,'vehicles','auto_parts',checked,config['name'])
            attrs=json.loads(row['attributes']);attrs['sourceProductId']=expected
            row.update(make=facts.get('Make',''),model=facts.get('Model',''))
            row.update(year='',trim='',mileage_km='',transmission='',fuel='',color='')
            if facts.get('Year'):attrs['fitmentYears']=facts['Year']
        row.update(seller=config['name'],price_value=amount,currency=currency,
                   price_text=price_text if amount else'Contact seller',
                   condition={'new':'new','brand new':'new','used':'used','refurbished':'refurbished'}.get(facts.get('Condition','').casefold(),''),
                   description=clean(description.get_text(' ',strip=True)if description else title)[:1000])
    if (re.search(r'\b(?:wanted|we buy|buying your|towing service)\b',row['title']+' '+row.get('description',''),re.I)
            and row['app_category']=='vehicles'):
        raise Hold('Wanted/buying/towing ads are not vehicle inventory')
    images=[i.strip()for i in row['image_urls'].split('|')if i.strip()][:4]
    if not images or any(re.search(r'logo|placeholder|no.image',i,re.I)for i in images):raise Hold('Actual primary item photos required')
    row['image_urls']='|'.join(images)
    attrs.update(parser='existing_source_refresh',detailsSourceUrl=url,detailsVerifiedAt=checked,
                 sourceSpecifications=[{'label':k,'value':v}for k,v in facts.items()],
                 details=[{'label':k,'value':v}for k,v in facts.items()],
                 imageSourceUrl=url,imageVerifiedAt=checked,
                 listingIdentity={'sourceUrl':url,'title':row['title'],'images':images,'phones':[row['phone']],
                                  'city':row['city'],'checkedAt':checked})
    if source != 'sebu': attrs['sourceKind'] = 'dealer'
    row['attributes']=json.dumps(attrs,ensure_ascii=False)
    return row

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sources',default=','.join(SOURCES));parser.add_argument('--candidate-limit',type=int,default=80)
    parser.add_argument('--workers',type=int,default=4);parser.add_argument('--new-only',action='store_true')
    parser.add_argument('--dry-run',action='store_true');parser.add_argument('--cache-dir',type=Path)
    parser.add_argument('--report',type=Path,default=Path('output/existing-source-refresh-report.json'))
    args=parser.parse_args();checked=datetime.now(timezone.utc).isoformat();existing={}
    for path in refresh.availability.FEEDS:
        with(ROOT/path).open()as handle:
            for row in csv.DictReader(handle):existing[key(refresh.availability.source_url(row))]=row
    if args.cache_dir:args.cache_dir.mkdir(parents=True,exist_ok=True)
    browser = refresh.Browser(cache=args.cache_dir)
    def fetch(url):
        response=browser.get(url,headers={'User-Agent':refresh.availability.USER_AGENT},timeout=25);response.raise_for_status()
        if key(response.url)!=key(url):raise ValueError('Request redirected to another source item')
        if args.cache_dir:
            stem=args.cache_dir/hashlib.sha256(url.encode()).hexdigest();stem.with_suffix('.html').write_text(response.text)
            stem.with_suffix('.json').write_text(json.dumps({'url':url,'status':response.status_code,'resolvedUrl':response.url,'checkedAt':checked})+'\n')
        return response.text
    incoming=[];reports={}
    for source in args.sources.split(','):
        config=SOURCES[source];report=reports[source]={'discovered':0,'checked':0,'verified':0,'held':[],'errors':[]};links=[]
        for catalog in config['catalogs']:
            try:
                body=fetch(catalog)
                if source=='sebu':
                    for index in sebu.parse_sitemap_index(body):
                        if '/listings'in index:links.extend(r['url']for r in sebu.parse_listing_sitemap(fetch(index)))
                else:
                    links.extend(urljoin(catalog,n['href']).split('#')[0]for n in BeautifulSoup(body,'html.parser').select('a[href]')
                                 if re.fullmatch(config['pattern'],urlsplit(urljoin(catalog,n['href'])).path)
                                 and urlsplit(urljoin(catalog,n['href'])).netloc==config['host'])
            except(requests.RequestException,ValueError)as error:report['errors'].append({'url':catalog,'reason':str(error)[:240]})
        links=list(dict.fromkeys(links));report['discovered']=len(links)
        links.sort(key=lambda u:(key(u)in existing,existing.get(key(u),{}).get('source_availability_checked_at','')))
        if args.new_only:links=[u for u in links if key(u)not in existing]
        candidates=links[:args.candidate_limit];report['checked']=len(candidates)
        def load(url):
            try:
                row=parse_listing(source,fetch(url),url,checked);images=[]
                for image in row['image_urls'].split('|'):
                    try:
                        with requests.get(image,headers={'User-Agent':refresh.availability.USER_AGENT},stream=True,timeout=15)as response:
                            if refresh.image_response_is_usable(response):images.append(image)
                    except requests.RequestException:pass
                if not images:raise Hold('No responding actual source photo')
                row['image_urls']='|'.join(images);attrs=json.loads(row['attributes']);attrs['listingIdentity']['images']=images
                row['attributes']=json.dumps(attrs,ensure_ascii=False);return row
            except Hold as error:report['held'].append({'url':url,'reason':str(error)})
            except(requests.RequestException,ValueError,KeyError,TypeError)as error:report['errors'].append({'url':url,'reason':str(error)[:240]})
        with ThreadPoolExecutor(max_workers=args.workers)as pool:found=[r for r in pool.map(load,candidates)if r]
        incoming.extend(found);report['verified']=len(found);print(source,json.dumps(report),flush=True)
    merged={}
    if incoming and not args.dry_run:
        for feed,country in [('scraped-listings.csv',None),('guyana-listings.csv','Guyana'),('dubai-listings.csv','United Arab Emirates'),('kenya-listings.csv','Kenya')]:
            batch=[r for r in incoming if country is None or r['country']==country]
            if batch:merged[feed]=refresh.merge(ROOT/'data'/feed,batch,new_only=args.new_only)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps({'browser':browser.stats,'checkedAt':checked,'sources':reports,'eligible':len(incoming),'merged':merged},indent=2)+'\n')
    if any(r['errors']or not r['discovered']for r in reports.values()):raise SystemExit('Some existing sources need a retry; successful sources were processed independently')

if __name__=='__main__':main()
