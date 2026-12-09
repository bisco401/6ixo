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
