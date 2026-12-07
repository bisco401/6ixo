import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
const appSource = fs.readFileSync(new URL('../app.js', import.meta.url), 'utf8');
const chapterSource = fs.readFileSync(new URL('../assets/posting-accordion.js', import.meta.url), 'utf8');
function fixture() {
    const fields = {};
    const context = { console, URL, URLSearchParams,
        window: { addEventListener() {}, localStorage: { getItem: () => null } },
        document: { getElementById: id => fields[id] || null }
    };
    vm.runInNewContext(appSource.slice(0, appSource.indexOf('// Initialize the app when the page loads')) + '\nglobalThis.App = DatingApp;', context);
    const app = Object.assign(Object.create(context.App.prototype), {
        marketplaceUploads: [], getCurrentLocationDisplayText: () => '', hasUsableCurrentLocation: () => false,
        hasPendingDeviceLocationRequest: () => false
    });
    return { app, context, fields };
}

test('Progress follows actual location stages and disappears for denial or manual browsing', () => {
    const { app } = fixture();
    assert.match(app.getHomeLocationProgress().title, /Getting your device/);
    app.hasUsableCurrentLocation = () => true;
    assert.match(app.getHomeLocationProgress().title, /Finding your city/);
    app.getCurrentLocationDisplayText = () => 'Toronto';
    assert.match(app.getHomeLocationProgress().title, /Loading local listings/);
    app.deviceLocationFeedsReady = true;
    assert.equal(app.getHomeLocationProgress(), null);
    app.deviceLocationFeedsReady = false;
    app.locationPermissionState = 'denied';
    assert.equal(app.getHomeLocationProgress(), null);
    app.locationPermissionState = 'granted';
    app.manualDiscoveryLocation = { city: 'London' };
    assert.equal(app.getHomeLocationProgress(), null);
});

test('Seller evidence never upgrades local reviews or listing claims into verification', () => {
    const { app } = fixture();
    const data = app.getSellerProfileEvidence({ verified: true, responseTime: '1 hour', created_at: '2020-01-01' }, [
        { rating: 5, text: 'Great', verifiedPurchase: true }
    ]);
    assert.equal(data.verified, false);
    assert.equal(data.responseLabel, 'Not yet measured');
    assert.match(data.reviewEvidence, /saved on this browser/);
    assert.match(data.reviews[0].evidenceLabel, /purchase not verified/);
    assert.match(app.renderSellerEvidence(data), /Seller profile since<\/dt><dd>Not available/);
    assert.doesNotMatch(app.renderSellerEvidence(data), /January 2020/);
});

test('Seller profile age uses the public profile date and rejects future or malformed dates', () => {
    const { app } = fixture();
    const data = app.applyPublicSellerProfile({}, { display_name: 'Seller', created_at: '2024-02-01T00:00:00Z' });
    assert.match(app.renderSellerEvidence(data), /February 2024/);
    for (const date of ['invalid', '2999-01-01', '']) {
        assert.match(app.renderSellerEvidence({ sellerProfileCreatedAt: date }), /Seller profile since<\/dt><dd>Not available/);
    }
    assert.match(app.renderSellerEvidence({ reviewEvidence: '<script>bad</script>' }), /&lt;script&gt;/);
});

test('Checklist reflects actual fields, accepts a free price, and adapts to the listing category', () => {
    const { app, context, fields } = fixture();
    fields['post-item-form'] = { querySelector: () => null };
    fields['post-item-modal'] = {};
    vm.runInNewContext(chapterSource, context);
    const chapters = context.window.SixoPostingAccordion.attach(app);
    const set = (id, value) => { fields[id] = { value }; };
    set('item-category', 'electronics');
    assert.equal(chapters.getQualityChecklist().filter(check => check.complete).length, 0);
    for (const [id, value] of Object.entries({
        'item-title': 'Camera with original lens', 'item-description': 'Used camera with a lens and charger. Minor scratches are visible on the base.',
        'item-price': '0', 'item-city': 'Toronto', 'item-country': 'Canada', 'item-condition': 'good', 'item-delivery': 'meetup'
    })) set(id, value);
    app.marketplaceUploads = [{}, {}, {}];
    assert.equal(chapters.getQualityChecklist().every(check => check.complete), true);
    set('item-category', 'jobs');
    const jobs = chapters.getQualityChecklist();
    assert.equal(jobs.some(check => check.label === 'Item condition'), false);
    assert.equal(jobs.some(check => check.label === 'Pickup or delivery'), false);
    assert.equal(jobs.some(check => check.label === 'Company and job type' && !check.complete), true);
    chapters.community = true;
    assert.equal(chapters.getQualityChecklist().some(check => check.label === 'Photo (optional)'), true);
});


test('Short stay checklist matches its five-photo requirement', () => {
    const { app, context, fields } = fixture();
    fields['post-item-form'] = { querySelector: () => null };
    fields['post-item-modal'] = {};
    fields['item-category'] = { value: 'real_estate' };
    fields['realestate-listing-type'] = { value: 'for_rent_short' };
    vm.runInNewContext(chapterSource, context);
    const chapters = context.window.SixoPostingAccordion.attach(app);
    app.marketplaceUploads = [{}, {}, {}];
    assert.equal(chapters.getQualityChecklist()[2].complete, false);
    assert.match(chapters.getQualityChecklist()[2].detail, /at least 5/);
    app.marketplaceUploads.push({}, {});
    assert.equal(chapters.getQualityChecklist()[2].complete, true);
});
