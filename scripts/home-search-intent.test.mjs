import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

const source = fs.readFileSync(new URL('../app.js', import.meta.url), 'utf8');
const classSource = source.slice(source.indexOf('class DatingApp'), source.indexOf('// Initialize the app when the page loads'));
function fixture() {
    const controls = new Map(['home-search-what', 'home-search-category', 'home-filter-category', 'global-category-select'].map(id => [id, { value: '' }]));
    const context = { console, window: {}, document: { getElementById: id => controls.get(id) || null, querySelectorAll: () => [] } };
    vm.runInNewContext(`${classSource}\nglobalThis.App = DatingApp;`, context);
    const app = Object.create(context.App.prototype);
    Object.assign(app, {
        marketplaceItems: [{ title: 'Camera', category: 'electronics', city: 'Accra', country: 'Ghana' }, { city: 'Madrid', country: 'Spain' }, { city: 'Scarborough', country: 'Canada' }],
        vehicleListings: [], realestateListings: [], serviceProfiles: [], communityPosts: [], rewardsPosts: [], discoveryPosts: [],
        homeRecentSearchesLoaded: true, homeRecentSearches: [],
        getHomeSearchLocationSelection() { return this.selection || { text: '' }; },
        setHomeLocationControls(selection) { this.selection = selection; },
        syncHomeLocationHidden() { return this.getHomeSearchLocationSelection(); },
        rememberHomeRecentSearch() {}, hideHomeSmartSuggestions() {},
        applyHomeFilters() { this.resultCategory = controls.get('home-search-category').value || this.interpretHomeSearchQuery(controls.get('home-search-what').value).category; },
        switchScreen() { assert.fail('Search must stay on Home'); }
    });
    return { app, controls };
}

test('a service search followed by Ghana does not retain an inferred Services filter', async () => {
    const { app, controls } = fixture();
    controls.get('home-search-what').value = 'cleaning';
    await app.submitHomeSearch();
    assert.equal(app.resultCategory, 'services');
    controls.get('home-search-what').value = 'Ghana';
    await app.submitHomeSearch();
    assert.equal(app.resultCategory, '');
    assert.equal(app.selection.country, 'Ghana');
});

test('generic suggestions do not turn inferred categories into persistent filters', async () => {
    const { app, controls } = fixture();
    app.homeSmartSuggestions = [{ kind: 'search', query: 'cleaning', category: 'services' }];
    app.applyHomeSmartSuggestion(0);
    await Promise.resolve();
    controls.get('home-search-what').value = 'Ghana';
    await app.submitHomeSearch();
    assert.equal(app.resultCategory, '');
});

test('explicit category filters survive a new search without being overwritten by inference', async () => {
    const { app, controls } = fixture();
    controls.get('home-search-category').value = 'electronics';
    controls.get('home-search-what').value = 'cleaning in Ghana';
    await app.submitHomeSearch();
    assert.equal(controls.get('home-search-category').value, 'electronics');
});

test('location names do not contribute category keywords', () => {
    const { app } = fixture();
    for (const query of ['Ghana', 'Spain', 'Scarborough']) assert.equal(app.interpretHomeSearchQuery(query).category, '', query);
    assert.equal(app.interpretHomeSearchQuery('cameras in Ghana').category, 'electronics');
    assert.equal(app.interpretHomeSearchQuery('cleaning in Ghana').category, 'services');
    assert.equal(app.interpretHomeSearchQuery('cars in Scarborough').category, 'vehicles');
});

const countries = JSON.parse(fs.readFileSync(new URL('../data/geography/search/catalog.json', import.meta.url), 'utf8')).countries;
test('all catalog countries work before inventory loads, alone and with an item query', () => {
    const { app } = fixture();
    app.marketplaceItems = [];
    for (const { name } of countries) {
        for (const prefix of ['', 'cars in ']) {
            const query = `${prefix}${name}`;
            const result = app.interpretHomeSearchQuery(query);
            assert.equal(result.country, name, query);
            assert.equal(result.city, '', query);
            assert.equal(result.region, '', query);
            assert.equal(result.term, prefix ? 'cars' : '', query);
            assert.equal(result.category, prefix ? 'vehicles' : '', query);
        }
    }
});

test('country aliases are removed from search terms and resolve in the location control', () => {
    const { app } = fixture();
    for (const [alias, country] of [['USA', 'United States'], ['US', 'United States'], ['U.S.A.', 'United States'], ['UK', 'United Kingdom'], ['U.K.', 'United Kingdom'], ['Great Britain', 'United Kingdom'], ['UAE', 'United Arab Emirates'], ['U.A.E.', 'United Arab Emirates'], ['Türkiye', 'Turkey'], ["Côte d’Ivoire", "Ivory Coast"]]) {
        for (const prefix of ['', 'cars in ']) {
            const result = app.interpretHomeSearchQuery(`${prefix}${alias}`);
            assert.equal(result.country, country, alias);
            assert.equal(result.term, prefix ? 'cars' : '', alias);
            assert.equal(result.region, '', alias);
        }
        assert.equal(app.parseHomeLocationText(alias).country, country, alias);
    }
});

test('country names do not match a different country, city, or state', () => {
    const { app } = fixture();
    app.marketplaceItems.push({city:'Singapore',country:'Singapore'}, {city:'Mexico',country:'United States'});
    for (const country of ['Singapore', 'Mexico', 'Georgia', 'Guinea', 'Guinea-Bissau', 'Papua New Guinea', 'Niger', 'Nigeria', 'South Africa', 'Trinidad and Tobago']) {
        const result = app.interpretHomeSearchQuery(`cars in ${country}`);
        assert.equal(result.country, country);
        assert.equal(result.city, '', country);
        assert.equal(result.region, '', country);
        assert.equal(app.parseHomeLocationText(country).country, country);
        assert.equal(app.parseHomeLocationText(country).city, '');
    }
    for (const query of ['cars in Georgia, United States', 'cars in Georgia USA']) {
        const result = app.interpretHomeSearchQuery(query);
        assert.equal(result.country, 'United States');
        assert.equal(result.region, 'Georgia');
        assert.equal(result.term, 'cars');
    }
});

test('region abbreviations do not partially match the expanded country catalog', () => {
    const { app } = fixture();
    for (const [query, region, country] of [['cars in LA', 'Louisiana', 'United States'], ['cars in CA', 'California', 'United States'], ['cars in Ontario', 'Ontario', 'Canada']]) {
        const result = app.interpretHomeSearchQuery(query);
        assert.equal(result.region, region, query);
        assert.equal(result.country, country, query);
        assert.equal(result.term, 'cars', query);
    }
});

test('an explicit country selects the matching city record without importing a foreign region', () => {
    const { app } = fixture();
    app.marketplaceItems = [{city:'London',region:'Ontario',country:'Canada'}, {city:'London',country:'United Kingdom'}];
    const uk = app.interpretHomeSearchQuery('cars in London UK');
    assert.equal(uk.country, 'United Kingdom');
    assert.equal(uk.city, 'London');
    assert.equal(uk.region, '');
    const canada = app.interpretHomeSearchQuery('cars in London Canada');
    assert.equal(canada.country, 'Canada');
    assert.equal(canada.region, 'Ontario');
});

test('A city qualifier and "for sale" do not become required car keywords', () => {
    const { app } = fixture();
    app.marketplaceItems.push({city:'City of Toronto', region:'Ontario', country:'Canada'});
    for (const query of ['cars in Toronto', 'cars for sale in Toronto', 'cars in City of Toronto']) {
        const parsed = app.interpretHomeSearchQuery(query);
        assert.equal(parsed.term, 'cars', query);
        assert.equal(parsed.category, 'vehicles', query);
        assert.equal(parsed.country, 'Canada', query);
    }
});

test('Proximity is a device request and does not resolve to Kissimmee or Maine', () => {
    const { app } = fixture();
    app.marketplaceItems.push({city:'Kissimmee',country:'United States'});
    for (const query of ['cars near me','cars nearby','cars around me','cars close by']) {
        const result = app.interpretHomeSearchQuery(query);
        assert.deepEqual([result.term,result.nearMe,result.city,result.region,result.country],['cars',true,'','','']);
    }
});

test('Vehicle models retain their names, locations accept accents and prices do not persist', async () => {
    const {app,controls} = fixture();
    app.vehicleListings = [{make:'Hyundai',model:'Tucson',city:'Tucson',country:'United States'},
        {make:'Ford',model:'Crown Victoria',city:'Victoria',country:'Canada'},
        {make:'Lexus',model:'ES',city:'City of Montréal',country:'Canada'}];
    for (const name of ['Hyundai Tucson','Ford Crown Victoria']) {
        const search = app.interpretHomeSearchQuery(name + ' in Canada');
        assert.deepEqual([search.term,search.city,search.country],[name.toLowerCase(),'','Canada']);
    }
    assert.equal(app.interpretHomeSearchQuery('cars in Montreal').city,'Montréal');
    assert.equal(app.parseVehicleSmartQuery('cars in United Arab Emirates').model,'');
    controls.set('home-filter-price-min',{value:''});
    controls.set('home-filter-price-max',{value:''});
    for(const query of ['cars under $10000 in Toronto','cars between 5000 and 15000 in Canada','cars in Kenya']) {
        controls.get('home-search-what').value=query;
        await app.submitHomeSearch();
        assert.equal(controls.get('home-filter-price-min').value,'');
        assert.equal(controls.get('home-filter-price-max').value,'');
    }
});
