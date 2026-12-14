const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const integrity = require('../scripts/lib/listing-integrity.cjs');
const source = fs.readFileSync('app.js','utf8');
const context={console,Date,Map,Set,URL,URLSearchParams,window:{location:{href:'https://6ixo.com/'}},navigator:{}};
vm.runInNewContext(source.slice(0,source.indexOf('// Initialize the app when the page loads'))+'\nglobalThis.App=DatingApp;',context);
const app=Object.create(context.App.prototype);
app.scrapedListingIntegrityRepairs=JSON.parse(fs.readFileSync('data/listing-integrity-repairs.json')).listings;
// Stable source fixtures keep these publication regressions independent of
// current stock, review holds and historical aliases in the live CSV.
function fixture(id, category='vehicles', subcategory='vehicles') {
 const source='https://dealer.example/products/'+id,phone='+971501234567',images=['https://dealer.example/photos/'+id+'.jpg'];
 return {id,source_url:source,url:source,source_site:'Verified Dubai Dealer',status:'published',source_availability:'active',title:'Source item '+id,seller:'Verified Dubai Dealer',country:'United Arab Emirates',city:'Dubai',phone,phone_numbers:phone,image_urls:images.join('|'),description:'Complete source-provided listing description for the item.',app_category:category,app_subcategory:subcategory,target_surface:category==='vehicles'?'vehicles':category==='real_estate'?'realestate':'marketplace',price_text:'AED 140,000/year',price_value:'140000',currency:'AED',attributes:JSON.stringify({sourceKind:'dealer',contactSource:source,imageSourceUrl:source,phoneVerifiedAt:'2026-12-13T00:00:00Z',priceTerm:'per_year',propertyType:'apartment',bedrooms:2,bathrooms:2,sqft:1200,listingIdentity:{sourceUrl:source,title:'Source item '+id,images,phones:[phone],city:'Dubai',checkedAt:'2026-12-13T00:00:00Z'}})};
}
const rows=[fixture('vehicle-one'),fixture('rental-one','real_estate','for_rent_long'),...['one','two'].map(id=>{const r=fixture('hgc-dubai-'+id,'electronics','other');const url='https://dealer.example/catalogue';r.source_url=r.url=url;const a=JSON.parse(r.attributes);a.catalogItemId=id;a.contactSource=a.imageSourceUrl=url;a.listingIdentity.sourceUrl=url;r.attributes=JSON.stringify(a);return r;})];

test('Dubai publishes only unique ads with complete source seller phones and photos',()=>{
 assert.equal(new Set(rows.map(r=>r.id)).size,rows.length);
 const published=rows.filter(r=>r.status==='published');
 assert.ok(published.length>0,'Dubai must have phone-equipped listings');
 for(const row of published){
  assert.equal(row.city,'Dubai');assert.equal(row.country,'United Arab Emirates');
  assert.equal(integrity.publicationIssue(row),'',row.id);
  assert.match(row.phone,/^\+971\d{8,9}$/);
  assert.equal(row.source_availability,'active');
  const item=app.normalizeCsvScrapedListingRow(row)?.item;
  assert.ok(item,row.id);assert.equal(item.contactPhone || item.phone,row.phone);
  const a=JSON.parse(row.attributes);
  assert.equal(a.contactSource,row.source_url);
  assert.equal(a.imageSourceUrl,row.source_url);
  assert.ok(a.phoneVerifiedAt);
 }
});
test('Dubai cannot use a source-link-only fallback for a missing or masked phone',()=>{
 const valid=rows.find(r=>r.status==='published');
 for(const phone of ['', 'Contact seller', '05015047XX']){
  const changed={...valid,phone,phone_numbers:phone};const a=JSON.parse(changed.attributes);a.listingIdentity.phones=phone?[phone]:[];changed.attributes=JSON.stringify(a);
  assert.equal(app.normalizeCsvScrapedListingRow(changed),null);
 }
 for(const row of rows.filter(r=>!integrity.phone(r.phone))) assert.notEqual(row.status,'published');
});

test('Dubai apartments keep annual AED prices and property details on the property feed',()=>{
 const rentals=rows.filter(r=>r.status==='published' && r.app_category==='real_estate');
 assert.ok(rentals.length>0);
 for(const row of rentals){
  const item=app.normalizeCsvScrapedListingRow(row).item;
  const profile=app.buildRealestateFeedEntryFromMarketplaceItem(item);
  const attrs=JSON.parse(row.attributes);
  assert.equal(item.category,'real_estate');
  assert.equal(profile.listingType,'for_rent_long');
  assert.equal(profile.propertyType,'apartment');
  assert.match(profile.price,/^AED 140,000(?:\.00)?\/year$/);
  assert.equal(profile.priceTerm,'per_year');
  assert.equal(profile.sqft,attrs.sqft);
  assert.equal(profile.bedrooms,attrs.bedrooms);
  assert.equal(profile.bathrooms,attrs.bathrooms);
  assert.equal(profile.contactPhone,row.phone);
 }
 const manual=app.buildRealestateFeedEntryFromMarketplaceItem({category:'real_estate',price:2500,realestate:{priceTerm:'per_month'}});
 assert.match(manual.price,/(?:^| )2,500(?:\.00)?\/mo$/);
 assert.equal(manual.priceTerm,'per_month');
});

test('different products in one public catalogue survive both dedupe stages',()=>{
 const products=rows.filter(r=>r.status==='published' && r.id.startsWith('hgc-dubai-'));
 assert.ok(products.length>1);
 const uniqueRows=app.dedupeScrapedListingRows([...products,products[0]]);
 assert.equal(uniqueRows.length,products.length);
 const items=uniqueRows.map(row=>app.normalizeCsvScrapedListingRow(row).item);
 assert.equal(new Set(items.map(i=>i.id)).size,items.length);
 app.marketplaceItems=[...items,{...items[0]}];
 app.deduplicateImportedListingFeeds();
 assert.equal(app.marketplaceItems.length,items.length);
 for(const item of items) assert.equal(item.category,'electronics');
});
