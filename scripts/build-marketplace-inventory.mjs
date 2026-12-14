// Use the same validation, deduplication and display fields as the browser.
// Review evidence stays in the source feeds instead of being sent to each buyer.
import fs from 'node:fs';
import vm from 'node:vm';
import { gzipSync } from 'node:zlib';
import { fileURLToPath } from 'node:url';

const root = new URL('../', import.meta.url);
const source = fs.readFileSync(new URL('app.js', root), 'utf8');
const context = { console, URL, URLSearchParams, window: {
    location: { href: 'https://6ixo.com/', origin: 'https://6ixo.com' },
    setTimeout: callback => callback()
} };
vm.runInNewContext(source.slice(0, source.indexOf('// Initialize the app when the page loads'))
    + '\nglobalThis.app = Object.create(DatingApp.prototype); globalThis.integrity = ListingIntegrity;', context);
const { app, integrity } = context;
const inputs = {};
function read(file) {
    const bytes = fs.readFileSync(new URL('data/' + file, root));
    inputs[file] = bytes.length;
    return bytes.toString('utf8');
}
const csv = file => app.parseCsvRows(read(file));
app.scrapedListingIntegrityRepairs = JSON.parse(read('listing-integrity-repairs.json')).listings;
app.scrapedListingAvailability = JSON.parse(read('listing-availability.json')).listings;
const main = ['scraped-listings.csv', 'jamaica-listings.csv', 'dubai-listings.csv', 'guyana-listings.csv', 'kenya-listings.csv'];
const inventory = await app.prepareImportedInventory(main.map(csv));
if (!inventory.normalizedRows.length) throw new Error('Refusing to publish an empty inventory');

// The four smaller feeds still normalize on the client. Keep their complete
// repairs along with global holds and canonical moves for cached listings.
const legacy = ['kijiji-gta-recent-with-phones.csv', 'oxglow-real-estate-recent.csv',
    'oxglow-electronics-recent.csv', 'oxglow-auto-parts-accessories-recent.csv'];
const keys = new Set(legacy.flatMap(csv).flatMap(row =>
    [integrity.sourceUrl(row), row.url, row.source_url].filter(Boolean).map(url => integrity.key(url))));
const repairs = Object.fromEntries(Object.entries(app.scrapedListingIntegrityRepairs)
    .filter(([key, value]) => keys.has(key) || value.holdReason || value.supersededBy)
    .map(([key, repair]) => {
        if (keys.has(key)) return [key, repair];
        const { sourceUrl, holdReason, supersededBy } = repair;
        return [key, { sourceUrl, holdReason, supersededBy }];
    }));
const json = JSON.stringify({version: 1, inputs, repairs, ...inventory});
const target = fileURLToPath(new URL('data/marketplace-inventory.json', root));
fs.writeFileSync(target + '.tmp', json);
fs.renameSync(target + '.tmp', target);
console.log('Public inventory:', inventory.normalizedRows.length, 'listings;', gzipSync(json).length, 'bytes gzipped');

// Deliver actual records for the first screen while the full catalogue loads.
// Include smaller markets and the busiest cities, not just the newest country.
const cityKey = item => [item.country, item.city].join('|');
const sizes = new Map();
for (const {item} of inventory.normalizedRows) {
    const key = cityKey(item);
    sizes.set(key, (sizes.get(key) || 0) + 1);
}
const cities = new Set([...sizes].sort((a,b) => b[1] - a[1]).slice(0, 24).map(([key]) => key));
// Include the newest general marketplace cards so the default first page
// stays stable even when a busy city has already reached its starter quota.
const newest = new Set(inventory.normalizedRows
    .filter(({item, isVehicle}) => !isVehicle && !item.realestate && !item.service)
    .sort((a, b) => (Date.parse(b.item.postedDate) || 0) - (Date.parse(a.item.postedDate) || 0))
    .slice(0, 24).map(({item}) => item));
const counts = new Map();
const starter = inventory.normalizedRows.filter(({item}) => {
    const city = cityKey(item);
    const country = item.country;
    if ((counts.get(country) || 0) >= 16 && (!cities.has(city) || (counts.get(city) || 0) >= 16)) return newest.has(item);
    for (const key of [country, city]) counts.set(key, (counts.get(key) || 0) + 1);
    return true;
});
// Starter cards can request their first photo before the full gallery map arrives.
const photos = JSON.parse(fs.readFileSync(new URL('data/listing-image-cache.json', root), 'utf8'));
const previews = {};
for (const {item} of starter) {
    const url = item.images?.[0] || item.image;
    if (url && photos[url]?.startsWith('/data/listing-image-cache/')) previews[url] = photos[url];
}
const firstPhotos = [...newest].slice(0, 2).map(item => previews[item.images?.[0] || item.image]).filter(Boolean);
const start = JSON.stringify({version: 1, inputs, normalizedRows: starter, previews, firstPhotos});
const startPath = fileURLToPath(new URL('data/marketplace-start.json', root));
fs.writeFileSync(startPath + '.tmp', start);
fs.renameSync(startPath + '.tmp', startPath);
console.log('First listings:', starter.length, 'listings;', gzipSync(start).length, 'bytes gzipped');
