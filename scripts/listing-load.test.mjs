import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../app.js', import.meta.url), 'utf8');
const context = { console, window: { setTimeout }, URL, URLSearchParams };
vm.runInNewContext(source.slice(0, source.indexOf('// Initialize the app when the page loads')) + '\nglobalThis.App = DatingApp;', context);
const plain = value => JSON.parse(JSON.stringify(value));

test('CSV retains quoted descriptions, JSON, Unicode, empty cells and CRLF', () => {
    const app = Object.create(context.App.prototype);
    const input = '\uFEFFid,title,description,attributes,empty\r\n'
        + '1,"Couch, blue","First line\r\nSecond ""quoted"" line","{""color"":""blue""}",\r\n'
        + '2,雪,"Contains , commas and\nnewlines",{},\r\n\r\n';
    assert.deepEqual(plain(app.parseCsvRows(input)), [
        { id: '1', title: 'Couch, blue', description: 'First line\r\nSecond "quoted" line', attributes: '{"color":"blue"}', empty: '' },
        { id: '2', title: '雪', description: 'Contains , commas and\nnewlines', attributes: '{}', empty: '' }
    ]);
    assert.deepEqual(plain(app.parseCsvRows('a,b\n1,2')), [{ a: '1', b: '2' }]);
    assert.deepEqual(plain(app.parseCsvRows('a,b\n1,')), [{ a: '1', b: '' }]);
    assert.deepEqual(plain(app.parseCsvRows('')), []);
});

test('Large description fields remain intact without character-by-character accumulation', () => {
    const app = Object.create(context.App.prototype);
    const description = 'Full listing details 雪, "original".\n'.repeat(30000);
    const input = 'id,description\n1,"' + description.replaceAll('"', '""') + '"';
    assert.equal(app.parseCsvRows(input)[0].description, description);
});

test('Inventory yields for painting, then publishes all valid rows together without losing existing listings', async () => {
    let normalized = 0;
    let refreshed = 0;
    const yields = [];
    const rows = Array.from({ length: 200 }, (_, id) => ({ id: String(id), status: 'published' }));
    const app = Object.assign(Object.create(context.App.prototype), {
        csvScrapedListingIds: new Set(['old-import']),
        marketplaceItems: [{ sourceRowId: 'old-import' }, { sourceRowId: 'posted-by-user' }],
        vehicleListings: [], realestateListings: [], serviceProfiles: [],
        fetchImportedListingRows: async file => file === 'scraped-listings.csv' ? rows : [],
        dedupeScrapedListingRows: rows => rows,
        normalizeCsvScrapedListingRow(row) {
            normalized++;
            return Number(row.id) % 5 === 0 ? null : { item: { sourceRowId: row.id }, isVehicle: Number(row.id) % 2 === 0 };
        },
        buildRealestateFeedEntryFromMarketplaceItem: () => null,
        buildServiceProfileEntryFromMarketplaceItem: () => null,
        deduplicateImportedListingFeeds() {}, syncScrapedHomeFeaturedAds() {}, renderHomeTodayDeals() {},
        refreshImportedListingViews() { refreshed++; }
    });
    const originalTimer = context.window.setTimeout;
    context.window.setTimeout = (callback, delay) => {
        assert.equal(delay, 0);
        yields.push(normalized);
        assert.equal(refreshed, 0, 'Keep the currently visible inventory until the new snapshot is complete');
        assert.equal(app.marketplaceItems[0].sourceRowId, 'old-import');
        return setTimeout(callback, delay);
    };
    try {
        const result = await app.loadCsvScrapedListings();
        assert.deepEqual(yields, [75, 150]);
        assert.equal(normalized, 200);
        assert.equal(refreshed, 1);
        const expected = rows.filter(row => Number(row.id) % 5 !== 0).map(row => row.id);
        assert.deepEqual(plain(result.map(item => item.sourceRowId)), expected);
        assert.equal(app.csvScrapedListingIds.size, expected.length);
        const inventory = [...app.marketplaceItems, ...app.vehicleListings].map(item => item.sourceRowId);
        assert.equal(inventory.length, expected.length + 1);
        assert.ok(inventory.includes('posted-by-user'));
        assert.ok(!inventory.includes('old-import'));
        for (const id of expected) assert.ok(inventory.includes(id));
    } finally { context.window.setTimeout = originalTimer; }
});

test('Published inventory is shared and falls back to full verification when published manifests disagree', async () => {
    const app = Object.create(context.App.prototype);
    const snapshot = {version:1, inputs:{'scraped-listings.csv':100, 'listing-integrity-repairs.json':120},
        repairs:{held:{holdReason:'review'}}, rowIds:['1'], normalizedRows:[{item:{sourceRowId:'1'}}]};
    app.csvScrapedListingIds = new Set(['existing']);
    let changed = false;
    const downloads = [];
    context.fetch = async (url, options) => {
        assert.notEqual(options.method, 'HEAD');
        downloads.push(url);
        if (url.endsWith('marketplace-start.json')) {
            const inputs = {...snapshot.inputs, 'scraped-listings.csv':changed ? 101 : 100};
            return {ok:true, json:async () => ({inputs,version:1,normalizedRows:snapshot.normalizedRows})};
        }
        return {ok:true, json: async () => url.endsWith('marketplace-inventory.json') ? snapshot : {listings:{fresh:true}}};
    };
    try {
        const imports = await Promise.all([app.loadScrapedListingIntegrityRepairs(), app.loadScrapedListingIntegrityRepairs()]);
        assert.equal(imports[0], snapshot);
        assert.equal(imports[1], snapshot);
        assert.equal(downloads.filter(url=>url.endsWith('marketplace-inventory.json')).length,1);
        assert.equal(app.scrapedListingIntegrityRepairs.held.holdReason,'review');
        assert.equal(app.scrapedListingAvailability.fresh,true);
        changed = true;
        assert.equal(await app.loadScrapedListingIntegrityRepairs(),undefined);
        assert.equal(app.scrapedListingIntegrityRepairs.fresh,true);
    } finally { delete context.fetch; }
});

test('First batch waits for availability, then yields to the full catalog without replacing user posts', async () => {
    const views = [];
    const app = Object.assign(Object.create(context.App.prototype), {
        marketplaceItems: [{sourceRowId:'user-post'}],
        buildRealestateFeedEntryFromMarketplaceItem: () => null,
        buildServiceProfileEntryFromMarketplaceItem: () => null,
        deduplicateImportedListingFeeds() {}, renderHomeTodayDeals() {},
        refreshImportedListingViews() { views.push(this.marketplaceItems.map(item => item.sourceRowId)); }
    });
    const batch = ids => ({version:1, inputs:{'scraped-listings.csv':100, 'listing-integrity-repairs.json':120},
        repairs:{}, rowIds:ids, normalizedRows:ids.map(sourceRowId => ({item:{sourceRowId}}))});
    let sendFull, sendAvailability;
    const full = new Promise(resolve => { sendFull = resolve; });
    const availability = new Promise(resolve => { sendAvailability = resolve; });
    context.fetch = async url => ({ ok:true, json: () => url.endsWith('marketplace-start.json')
        ? batch(['one']) : url.endsWith('marketplace-inventory.json') ? full : availability });
    try {
        const loading = app.loadCsvScrapedListings();
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(views.length, 0);
        sendAvailability({listings:{}});
        await new Promise(resolve => setImmediate(resolve));
        assert.deepEqual(plain(views), [['one','user-post']]);
        sendFull(batch(['one','two']));
        await loading;
        assert.deepEqual(plain(views), [['one','user-post'],['one','two','user-post']]);
    } finally { delete context.fetch; }
});

test('A late first batch cannot overwrite the full catalog', async () => {
    const app = Object.create(context.App.prototype);
    const data = {version:1, inputs:{'scraped-listings.csv':10,'listing-integrity-repairs.json':20},
        normalizedRows:[{item:{sourceRowId:'1'}}], repairs:{}, rowIds:['1']};
    let sendStart, rendered = false;
    const start = new Promise(resolve => { sendStart = resolve; });
    app.installImportedInventory = () => { rendered = true; };
    context.fetch = async url => ({ok:true,json:() => url.endsWith('marketplace-start.json') ? start : data});
    try {
        assert.equal(await app.loadPublishedInventory(Promise.resolve(true)),data);
        sendStart(data);
        await new Promise(resolve => setImmediate(resolve));
        assert.equal(rendered,false);
    } finally { delete context.fetch; }
});

for (const hasMain of [true, false]) {
    test('Small listing feeds share a single refresh ' + (hasMain ? 'with the catalog' : 'when the catalog is empty'), async () => {
        const calls = [];
        const row = sourceRowId => ({ sourceRowId });
        const app = Object.assign(Object.create(context.App.prototype), {
            marketplaceItems: [row('user')], vehicleListings: [], realestateListings: [], serviceProfiles: [],
            fetchImportedListingRows: async () => [{}],
            normalizeKijijiGtaRow: () => ({ item: row('kijiji') }),
            normalizeOxglowElectronicsRow: () => row('electronics'),
            normalizeOxglowAutoPartsRow: () => row('parts'),
            normalizeOxglowRealestateRow: () => row('house'),
            buildRealestateFeedEntryFromMarketplaceItem: () => null,
            buildServiceProfileEntryFromMarketplaceItem: () => null,
            loadScrapedListingIntegrityRepairs: async () => hasMain
                ? { normalizedRows: [{ item: row('main') }], rowIds: ['main'] }
                : { normalizedRows: [], rowIds: [] },
            loadSupabaseMarketplaceListings() {}, loadSupabaseShortTermListings() {}, loadSupabaseVehicleRentalListings() {},
            deduplicateImportedListingFeeds() { calls.push('dedupe'); },
            refreshImportedListingViews() { calls.push('view'); },
            renderHomeTodayDeals() { calls.push('deals'); }
        });
        await Promise.all([app.refreshListingInventory(), app.refreshListingInventory()]);
        assert.deepEqual(calls, ['dedupe', 'view', 'deals']);
        const ids = [...app.marketplaceItems, ...app.vehicleListings, ...app.realestateListings].map(item => item.sourceRowId);
        assert.deepEqual(ids.sort(), ['electronics', 'house', 'kijiji', ...(hasMain ? ['main'] : []), 'parts', 'user']);
    });
}

test('Initial photo hints only preload local first photos of starter listings', () => {
    const data = JSON.parse(readFileSync(new URL('../data/marketplace-start.json', import.meta.url)));
    const originals = new Set(data.normalizedRows.map(({ item }) => item.images?.[0] || item.image));
    assert.ok(data.firstPhotos.length <= 2);
    for (const [url, path] of Object.entries(data.previews)) {
        assert.ok(originals.has(url));
        assert.match(path, /^\/data\/listing-image-cache\/[a-f0-9]+\.(?:jpg|png|webp)$/);
    }
    for (const photo of data.firstPhotos) {
        assert.ok(Object.values(data.previews).includes(photo));
        assert.ok(readFileSync(new URL('..' + photo, import.meta.url)).length);
    }
});

test('Batched checks retain rejected status and recheck availability if it changes before install', async () => {
    const item = {sourceTable: 'csv_scraped_listings', sourceRowId: 'import'};
    const app = Object.assign(Object.create(context.App.prototype), {
        marketplaceItems: [item], scrapedListingAvailability: { sold: true },
        isImportedListingPublishable() { return !this.scrapedListingAvailability.sold; }
    });
    const prepared = await app.prepareListingChecks([{item}]);
    app.deduplicateImportedListingFeeds(prepared);
    assert.equal(app.marketplaceItems.length, 0);
    app.marketplaceItems = [item];
    app.scrapedListingAvailability = { sold: false };
    app.deduplicateImportedListingFeeds(prepared);
    assert.equal(app.marketplaceItems[0], item);
    const allowed = await app.prepareListingChecks([{item}]);
    app.scrapedListingAvailability = { sold: true };
    app.deduplicateImportedListingFeeds(allowed);
    assert.equal(app.marketplaceItems.length, 0);
});
