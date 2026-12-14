import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

const source = fs.readFileSync(new URL('../app.js', import.meta.url), 'utf8');
const elements = new Map();
const context = {
    console, URL, URLSearchParams,
    window: { localStorage: { getItem: () => null, setItem() {} } },
    document: { getElementById: id => elements.get(id) || null, querySelectorAll: () => [], querySelector: () => null }
};
vm.runInNewContext(`${source.slice(0, source.indexOf('// Initialize the app when the page loads'))}\nglobalThis.App = DatingApp;`, context);
const geo = { 'Toronto|Canada': { lat: 43.6532, lng: -79.3832 }, 'Mississauga|Canada': { lat: 43.589, lng: -79.6441 }, 'Brampton|Canada': { lat: 43.7315, lng: -79.7624 }, 'Hamilton|Canada': { lat: 43.2557, lng: -79.8711 } };
const ids = items => Array.from(items, item => item.id);
const item = (id, city, extra = {}) => ({ id, title: 'Camera', city, country: 'Canada', category: 'electronics', price: 100, postedDate: new Date('2026-11-15'), ...extra });
function fixture() {
    elements.clear();
    elements.set('home-search-what', { value: 'camera' });
    elements.set('home-search-location', { value: 'Toronto, Canada', dataset: {} });
    const app = Object.assign(Object.create(context.App.prototype), {
        companionshipCityGeo: geo, marketplaceItems: [], vehicleListings: [], realestateListings: [], serviceProfiles: [], discoveryPosts: [], communityPosts: [],
        homeQuickFilters: {}, homeCategoryFilters: {},
        syncHomeCategoryNav() {}, syncHomeSmartFilters() {}, renderHomeListings() {},
        getCurrentListingLocationPriorityScope: () => ({ active: true, city: 'Toronto', country: 'Canada' }),
        syncHomeLocationHidden: () => ({ text: 'Toronto, Canada', city: 'Toronto', country: 'Canada' }),
        getHomeListingLocationScope: () => ({ active: true, city: 'Toronto', country: 'Canada' }),
        interpretHomeSearchQuery: term => ({ term, priceMin: null, priceMax: null }),
        fetchHomeLivePlaceResults: async () => [],
        getHomeNearMeTarget: () => ({ city: 'Toronto', country: 'Canada', ...geo['Toronto|Canada'] })
    });
    return app;
}
const options = { enabled: true, scope: { active: true, city: 'Toronto', country: 'Canada' }, target: { city: 'Toronto', country: 'Canada' } };

test('City-only results stay local; nearby results are bounded to 50 km', () => {
    const app = fixture();
    const nearby = [item('near', 'Mississauga'), item('far', 'Hamilton')];
    assert.deepEqual(ids(app.selectHomeNearbyResults(nearby, options).items), []);
    const result = app.selectHomeNearbyResults([...nearby, item('local', 'Toronto')], { ...options, allowExpansion: true });
    assert.deepEqual(ids(result.items), ['local', 'near']);
    assert.equal(result.radiusKm, 50);
    assert.equal(result.expanded, true);
    assert.match(result.message, /about 50 km/);
    assert.deepEqual(ids(app.selectHomeNearbyResults(nearby, options).items), [], 'Returning to local removes nearby listings');
});

test('Search relevance precedes distance; related accessories cannot block nearby actual items', () => {
    const app = fixture();
    const results = app.selectHomeNearbyResults([
        item('accessory', 'Toronto', { searchRelated: true, _queryScore: 40 }),
        item('broad', 'Mississauga', { _queryScore: 110 }),
        item('exact', 'Mississauga', { _queryScore: 140, lat: 43.5, lng: -79.5 })
    ], { ...options, allowExpansion: true });
    assert.deepEqual(ids(results.items), ['exact', 'broad', 'accessory']);
    assert.equal(results.expanded, true);
});

test('Country boundaries, missing coordinates, aliases and inaccurate device locations are respected', () => {
    const app = fixture();
    assert.deepEqual(ids(app.selectHomeNearbyResults([item('foreign', 'Toronto', { country: 'United States' }), item('alias', 'Toronto / Surrounding', { country: 'CA' })], options).items), ['alias']);
    const unknown = { ...options, target: { city: 'Unknown city', country: 'Canada', lat: null, lng: null } };
    let result = app.selectHomeNearbyResults([item('local', 'Unknown city'), item('near', 'Toronto')], unknown);
    assert.deepEqual(ids(result.items), ['local']);
    assert.equal(result.expanded, false);
    app.hasBrowserGeolocation = true;
    app.isDeviceLocationCityAccurate = () => false;
    result = app.selectHomeNearbyResults([item('one', 'Toronto'), item('two', 'Hamilton')], { enabled: true, useDeviceTarget: true, scope: { active: true, country: 'Canada' }, target: { country: 'Canada', ...geo['Toronto|Canada'] } });
    assert.equal(result.active, false);
    assert.equal(result.items.length, 2);
});

test('Home applies price and category filters before nearby expansion and retries the original city', async () => {
    const app = fixture();
    elements.set('home-filter-price-max', { value: '200' });
    app.marketplaceItems = [item('expensive', 'Toronto', { price: 300 }), item('near', 'Mississauga')];
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), ['near']);
    assert.equal(app.homeSearchContext.searchArea.radiusKm, 50);
    app.homeCityOnlySearchKey = app.homeSearchCriteria.nearbySearch.key;
    app.marketplaceItems.push(item('local', 'Toronto'));
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), ['local']);
    assert.equal(app.homeSearchContext.searchArea.expanded, false);
    assert.equal(elements.get('home-search-location').value, 'Toronto, Canada');
    assert.equal(app.homeFilterCandidates.length, 3, 'Preview retains candidates outside the original city.');
});

test('Explicit country and worldwide searches stay broad; device-default searches start locally', async () => {
    const app = fixture();
    app.marketplaceItems = [item('local', 'Toronto'), item('near', 'Hamilton')];
    app.syncHomeLocationHidden = () => ({ text: 'Canada', country: 'Canada' });
    app.getHomeListingLocationScope = () => ({ active: true, country: 'Canada' });
    await app.applyHomeFilters();
    assert.equal(app.homeFilteredItems.length, 2);
    assert.equal(app.homeSearchContext.searchArea.active, false);
    elements.get('home-search-location').dataset.autoLocationDefault = '1';
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), ['local']);
    elements.get('home-search-location').dataset = {};
    elements.get('home-search-location').value = '';
    app.browseWorldwideSelected = true;
    app.syncHomeLocationHidden = () => ({ text: '' });
    app.getHomeListingLocationScope = () => ({ active: false });
    await app.applyHomeFilters();
    assert.equal(app.homeFilteredItems.length, 2);
    assert.equal(app.homeSearchContext.searchArea.active, false);
});

test('Changing a query resets pagination while rerunning the same search preserves it', async () => {
    const app = fixture();
    app.marketplaceItems = [item('local', 'Toronto')];
    await app.applyHomeFilters();
    app.homePagination.page = 2;
    app.homePagination.expanded = true;
    await app.applyHomeFilters();
    assert.equal(app.homePagination.page, 2);
    assert.equal(app.homePagination.expanded, true);
    elements.get('home-search-what').value = 'phone';
    await app.applyHomeFilters();
    assert.equal(app.homePagination.page, 1);
    assert.equal(app.homePagination.expanded, false);
});

test('Rendering keeps relevance order across categories and labels related results separately', () => {
    const app = fixture();
    const grid = { innerHTML: '', querySelectorAll: () => [] };
    elements.set('home-listings-grid', grid);
    Object.assign(app, {
        homeSearchContext: { rawQuery: 'camera', groupedResults: true },
        bindImageCarousels() {}, bindFeaturedAdCardLightbox() {}, renderHomePagination() {}
    });
    const entries = [
        { ...item('best', 'Toronto'), type: 'marketplace', raw: { category: 'electronics' } },
        { ...item('less-relevant-car', 'Toronto'), type: 'vehicle' },
        { ...item('accessory', 'Toronto'), type: 'marketplace', searchRelated: true }
    ];
    context.App.prototype.renderHomeListings.call(app, entries, { hasFilters: true });
    assert.ok(grid.innerHTML.indexOf('data-id="best"') < grid.innerHTML.indexOf('data-id="less-relevant-car"'));
    assert.match(grid.innerHTML, /data-home-results-group="matches"/);
    assert.match(grid.innerHTML, /Related mentions &amp; accessories/);
    assert.ok(grid.innerHTML.indexOf('data-id="less-relevant-car"') < grid.innerHTML.indexOf('data-id="accessory"'));
});

test('Opening a Home search listing records it without moving results by rebuilding the recent row', () => {
    const app = fixture();
    app.activeScreen = 'home';
    app.homeSearchContext = { rawQuery: 'camera' };
    app.marketplaceItems = [item('local', 'Toronto')];
    let recent, opened, renders = 0;
    app.recordMarketplaceRecent = id => { recent = id; };
    app.renderHomePersonalizedRows = () => { renders++; };
    app.openMarketplaceItemModal = entry => { opened = entry.id; };
    app.openHomeListing('marketplace', 'local');
    assert.equal(opened, 'local');
    assert.equal(recent, 'local');
    assert.equal(renders, 0);
    app.homeSearchContext.rawQuery = '';
    app.openHomeListing('marketplace', 'local');
    assert.equal(renders, 1, 'General browsing still updates the recent row.');
});

test('Near me without any usable location never falls back to worldwide listings', async () => {
    const app = fixture();
    app.homeQuickFilters = { nearMe: true };
    app.getHomeNearMeTarget = () => ({ lat: null, lng: null });
    app.getHomeListingLocationScope = () => ({ active: false });
    app.syncHomeLocationHidden = () => ({ text: '' });
    elements.get('home-search-location').value = '';
    app.marketplaceItems = [item('somewhere', 'Toronto')];
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), []);
});

test('Explicit price/rating intent keeps its ordering when relevance ties', () => {
    const app = fixture();
    const result = app.selectHomeNearbyResults([
        item('cheap', 'Mississauga', { _queryScore: 140, lat: 43.5, lng: -79.5 }),
        item('expensive', 'Mississauga', { _queryScore: 140 })
    ], { ...options, sortByDistance: false, allowExpansion: true });
    assert.deepEqual(ids(result.items), ['cheap', 'expensive']);
});


test('City-only selection resets when the visitor changes search criteria', async () => {
    const app = fixture();
    app.marketplaceItems = [item('near', 'Mississauga')];
    await app.applyHomeFilters();
    app.homeCityOnlySearchKey = app.homeSearchCriteria.nearbySearch.key;
    await app.applyHomeFilters();
    assert.equal(app.homeFilteredItems.length, 0);
    elements.set('home-filter-price-max', { value: '90' });
    await app.applyHomeFilters();
    assert.equal(app.homeCityOnlySearchKey, '');
    assert.equal(app.homeSearchCriteria.nearbySearch.allowExpansion, true);
});

test('An empty keyword search includes nearby cities unless city-only is selected', async () => {
    const app = fixture();
    elements.get('home-search-what').value = '';
    app.marketplaceItems = [item('near', 'Mississauga')];
    await app.applyHomeFilters();
    assert.equal(app.homeFilteredItems.length, 1);
    app.homeCityOnlySearchKey = app.homeSearchCriteria.nearbySearch.key;
    await app.applyHomeFilters();
    assert.equal(app.homeFilteredItems.length, 0);
});


test('Burlington uses the full city catalog, includes neighbouring towns, and preserves selected location', async () => {
    const app = fixture();
    const rows = JSON.parse(fs.readFileSync(new URL('../data/geography/CA.json', import.meta.url), 'utf8'));
    let loads = 0;
    context.window.SIXO_GEOGRAPHY = {
        countries: async () => [{ name: 'Canada', code: 'CA' }],
        cities: async () => { loads++; return rows.map(([city, region, lat, lng]) => ({ city, region, lat, lng })); }
    };
    try {
        const scope = { active: true, city: 'Burlington', region: 'ON', country: 'Canada' };
        elements.get('home-search-location').value = 'Burlington, ON Canada';
        elements.get('home-search-what').value = '';
        app.syncHomeLocationHidden = () => scope;
        app.getHomeListingLocationScope = () => scope;
        app.marketplaceItems = ['Oakville', 'Hamilton', 'Milton', 'Mississauga', 'London', 'Burlington']
            .map(city => item(city, city));
        app.marketplaceItems.push(item('foreign', 'Burlington', { country: 'United States', lat: 43.38, lng: -79.83 }));
        await app.applyHomeFilters();
        assert.equal(app.homeFilteredItems[0].id, 'Burlington');
        assert.deepEqual(new Set(ids(app.homeFilteredItems)), new Set(['Burlington', 'Oakville', 'Hamilton', 'Milton', 'Mississauga']));
        assert.equal(elements.get('home-search-location').value, 'Burlington, ON Canada');
        assert.match(app.homeSearchContext.searchArea.message, /about 50 km/);
        app.homeCityOnlySearchKey = app.homeSearchCriteria.nearbySearch.key;
        await app.applyHomeFilters();
        assert.deepEqual(ids(app.homeFilteredItems), ['Burlington']);
        assert.equal(loads, 1, 'City catalog is reused across searches');
        assert.equal(app.userLocation, undefined, 'Search coordinates never overwrite device GPS');
    } finally { delete context.window.SIXO_GEOGRAPHY; }
});

test('City-coordinate lookup rejects an ambiguous city and matches region abbreviations', () => {
    const app = fixture();
    app.homeSearchCityCatalogs = new Map([['canada', new Map([['testville', [
        { city: 'Testville', region: 'Ontario', lat: 43, lng: -79 },
        { city: 'Testville', region: 'Quebec', lat: 45, lng: -73 }
    ]]])]]);
    assert.equal(app.getHomeSearchCityCoordinates('Testville', 'Canada'), null);
    assert.equal(app.getHomeSearchCityCoordinates('Testville', 'CA', 'ON').lat, 43);
});

test('Car searches separate complete vehicles from vehicle services, parts and misleading titles', async () => {
    const app = fixture();
    elements.get('home-search-what').value = 'cars';
    app.vehicleListings = [
        ['mat', 'Jeep floor mats', 'auto_parts'],
        ['tracker', 'Car Tracker Device', 'vehicles'],
        ['tires', 'Winter tires for sale', 'tires_rims'],
        ['bike', 'Rye 10012 Motorcycle for Sale', 'vehicles'],
        ['car', 'Toyota Corolla', 'vehicles']
    ].map(([id, title, category]) => item(id, 'Toronto', { title, category }));
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), ['car']);
    elements.get('home-search-what').value = 'Jeep floor mats';
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), ['mat']);
});

test('Toronto and City of Toronto both match a city-only search', () => {
    const app = fixture();
    const results = app.selectHomeNearbyResults([item('city', 'City of Toronto'), item('local', 'Toronto'), item('other', 'Hamilton')], options);
    assert.deepEqual(ids(results.items), ['city', 'local']);
});

test('City searches retain country aliases and nearby cities without ranking foreign inventory', async () => {
    const app = fixture();
    const seen = new Set();
    const original = app.getImportedListingIdentityKeys;
    app.getImportedListingIdentityKeys = function(row, ...args) {
        seen.add(row.id);
        return original.call(this, row, ...args);
    };
    app.marketplaceItems = [item('local','Toronto',{country:'CA'}),item('near','Mississauga'),
        item('abroad','Toronto',{country:'United States'})];
    await app.applyHomeFilters();
    assert.deepEqual(ids(app.homeFilteredItems), ['local','near']);
    assert.ok(seen.has('near'));
    assert.ok(!seen.has('abroad'));
});

test('Car requests distinguish brands, conditions, parts and actual vehicle offers', () => {
    const app = fixture();
    const matches = (query,title,fields={}) => {
        const raw = {category:'vehicles',title, ...fields};
        return app.scoreHomeSearchMatch({type:'vehicle',raw,title},query.split(' '),undefined,['car','cars',raw.description]).matched;
    };
    assert.equal(matches('toyota cars','Toyota floor mats',{category:'auto_parts'}),false);
    assert.equal(matches('toyota cars','2018 BMW X3',{description:'similar to Toyota'}),false);
    assert.equal(matches('toyota cars','2018 Toyota Harrier'),true);
    assert.equal(matches('jeep floor mats','Jeep floor mats',{category:'auto_parts'}),true);
    assert.equal(matches('cars','Tyres',{make:'Cadillac',year:2025}),false);
    assert.equal(matches('cars','2023 Kia Forte with winter tires',{make:'Kia'}),true);
    assert.equal(matches('cars','2019 Volkswagen Jetta Financing Available'),true);
    assert.equal(matches('cars','Bicycle'),false);
    assert.equal(matches('new cars','2011 Subaru Forester with new seats',{condition:'Used'}),false);
    assert.equal(matches('used cars','2011 Subaru Forester',{condition:'Used'}),true);
    assert.equal(matches('new cars','2025 Ford Raptor',{condition:'New'}),true);
    assert.equal(matches('used cars','2025 Ford Raptor',{condition:'New'}),false);
});

test('Country matching excludes a namesake city in a different country', () => {
    const app = fixture();
    const scope = {active:true,country:'jamaica'};
    assert.equal(app.matchesListingLocationScope({city:'Jamaica',country:'United States',label:'Jamaica, NY'},scope),false);
    assert.equal(app.matchesListingLocationScope({city:'Kingston',country:'Jamaica'},scope),true);
});

test('Exact model names keep words that would otherwise imply condition or parts', () => {
    const app = fixture();
    app.vehicleListings = [
        {make:'Volkswagen',model:'New Beetle',condition:'Used',title:'2010 Volkswagen New Beetle',category:'vehicles'},
        {make:'GMC',model:'1500 454 Big Block Engine',title:'1986 GMC 1500 454 Big Block Engine',category:'vehicles'}
    ];
    for (const raw of app.vehicleListings) {
        const query = (raw.make+' '+raw.model).toLowerCase().split(' ');
        assert.equal(app.scoreHomeSearchMatch({type:'vehicle',raw,title:raw.title},query).matched,true);
    }
    const raw = {...app.vehicleListings[0],model:'Beetle',title:'2010 Volkswagen Beetle'};
    assert.equal(app.scoreHomeSearchMatch({type:'vehicle',raw,title:raw.title},['volkswagen','new','beetle']).matched,false);
    assert.equal(app.homeVehicleMatch({type:'vehicle',title:'2016 Heartland Cyclone Fifth Wheel TH',raw},['cars']),false);
});
