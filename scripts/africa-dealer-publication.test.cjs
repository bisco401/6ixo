'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const {parseCsv} = require('./listing-sync-policy.cjs');
const source = fs.readFileSync('app.js', 'utf8');
const context = {console, Date, Map, Set, URL, URLSearchParams, window: {location: {href:'https://6ixo.com/'}}, navigator:{}};
vm.runInNewContext(source.slice(0, source.indexOf('// Initialize the app when the page loads'))+'\nglobalThis.App=DatingApp;',context);
const app = Object.create(context.App.prototype);
app.scrapedListingIntegrityRepairs = JSON.parse(fs.readFileSync('data/listing-integrity-repairs.json')).listings;
app.scrapedListingAvailability = JSON.parse(fs.readFileSync('data/listing-availability.json')).listings;
const rows = process.argv[2] ? JSON.parse(fs.readFileSync(process.argv[2])) : parseCsv(fs.readFileSync('data/scraped-listings.csv','utf8')).rows;
const counts = {};
for (const row of rows) {
    let attrs;
    try { attrs=JSON.parse(row.attributes || '{}'); } catch { continue; }
    if(attrs.parser!=='africa_public_dealer_v1' || row.status!=='published') continue;
    const normalized = app.normalizeCsvScrapedListingRow(row);
    assert.ok(normalized, `${row.source_url}: survives real app publication checks`);
    const item = normalized.item;
    assert.equal(item.country,row.country);
    assert.equal(item.city,row.city);
    assert.equal(app.getImportedListingSellerName(item),row.seller);
    assert.ok(app.getListingContactPhone(item));
    assert.deepEqual(Array.from(item.images),row.image_urls.split('|'));
    assert.equal(normalized.isVehicle,row.app_category==='vehicles');
    const sameCountry={active:true,country:app.normalizeLocationText(row.country),city:app.normalizeLocationText(row.city)};
    assert.equal(app.matchesListingLocationScope(item,sameCountry),true);
    assert.equal(app.matchesListingLocationScope(item,{...sameCountry,country:row.country==='Ghana'?'kenya':'ghana'}),false);
    if(row.source_site==='Hive Motors Ltd') assert.equal(item.condition,'','Fresh import does not mean new');
    assert.equal(attrs.listingIdentity.sourceUrl,row.source_url);
    assert.deepEqual(attrs.listingIdentity.images,row.image_urls.split('|'));
    const backup = app.normalizeCsvScrapedListingRow({...row,id:row.id+'-backup'}).item;
    const keys = new Set(app.getImportedListingIdentityKeys(item));
    assert.ok(app.getImportedListingIdentityKeys(backup).some(k=>keys.has(k)),'Source identity deduplicates copies with different feed IDs');
    counts[row.source_site]=(counts[row.source_site]||0)+1;
}
if(process.argv[2]) {
    const expected = process.argv.slice(3);
    if (expected.length) assert.deepEqual(Object.keys(counts).sort(), expected.sort());
    else assert.equal(Object.keys(counts).length, 7, 'Full release exercises every connected source');
}
console.log('Africa dealer publication passed:',JSON.stringify(counts));
