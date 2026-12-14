const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { normalizeSource } = require('../assets/listing-image-recovery.js');
test('listing cards and galleries request the highest supported CDN rendition', () => {
    const kijiji = 'https://media.kijiji.ca/api/v1/images/own?rule=kijijica-640-webp';
    assert.equal(new URL(normalizeSource(kijiji)).searchParams.get('rule'), 'kijijica-1600-webp');
    const craigslist = 'https://images.craigslist.org/own_600x450.jpg';
    assert.equal(normalizeSource(craigslist), 'https://images.craigslist.org/own_1200x900.jpg');
    assert.equal(normalizeSource(normalizeSource(craigslist)), normalizeSource(craigslist));
    assert.equal(normalizeSource('https://images.craigslist.org.evil.test/own_600x450.jpg'), 'https://images.craigslist.org.evil.test/own_600x450.jpg');
});
test('dealer originals use bounded, iOS-compatible renditions', () => {
    for (const query of ['', '?format=auto', '?width=6000&format=avif']) {
        const result = new URL(normalizeSource('https://storage.albacars.ae/vehicles/drafts/2332/1.jpg' + query));
        assert.equal(result.pathname, '/vehicles/drafts/2332/1.jpg');
        assert.equal(result.searchParams.get('width'), '1600');
        assert.equal(result.searchParams.get('format'), 'jpeg');
        assert.equal(normalizeSource(result.href), result.href);
    }
});
test('every Nigeria dealer gallery photo has a same-origin copy', () => {
    const root = path.resolve(__dirname, '..');
    const { parseCsv } = require('./listing-sync-policy.cjs');
    const cache = JSON.parse(fs.readFileSync(path.join(root, 'data/listing-image-cache.json')));
    const { rows } = parseCsv(fs.readFileSync(path.join(root, 'data/scraped-listings.csv'), 'utf8'));
    for (const row of rows.filter(row => row.country === 'Nigeria' && row.status === 'published')) {
        for (const source of row.image_urls.split('|').filter(url => url.startsWith('https://www.korrectcars.com/uploads/cars/'))) {
            assert.ok(cache[source], `${row.title} is missing a cached gallery photo: ${source}`);
            assert.ok(fs.statSync(path.join(root, cache[source])).size > 1024);
        }
    }
});
test('unrelated providers, signed query strings and local photos retain their identity', () => {
    const signed = 'https://example.com/image.jpg?token=a%2Bb&width=50';
    assert.equal(normalizeSource(signed), signed);
    assert.equal(normalizeSource('/data/real-photo.jpg', 'https://6ixo.com/listing/item/'), 'https://6ixo.com/data/real-photo.jpg');
    assert.equal(normalizeSource('https://via.placeholder.com/600?text=Listing'), 'https://6ixo.com/assets/listing-photo-unavailable.svg');
});
test('photo mappings use shipped files or exact original renditions', () => {
    const root = path.resolve(__dirname, '..');
    const cache = JSON.parse(fs.readFileSync(path.join(root, 'data/listing-image-cache.json')));
    assert.ok(Object.keys(cache).length >= 46);
    for (const [source, local] of Object.entries(cache)) {
        assert.match(source, /^https:\/\//);
        if (local.startsWith('https://')) {
            // Large originals stay at the provider to keep publication small.
            // Every URL must identify a rendition of the exact same photo.
            const original = new URL(source);
            const target = new URL(local);
            assert.equal(target.origin, original.origin);
            assert.equal(target.search, original.search);
            let expected = original.pathname;
            if (original.hostname === 'oxglow.com.gh') expected = expected.replace('/uploads/medium/', '/uploads/original/').replace('-medium.', '.');
            else if (expected.includes('/wp-content/uploads/')) expected = expected.replace(/-\d{2,4}x\d{2,4}(?=\.[^.]+$)/, '');
            else if (expected.includes('/cdn/shop/')) expected = expected.replace(/_\d+x\d*(?=\.[^.]+$)/, '');
            assert.equal(target.pathname, expected);
            assert.notEqual(local, source);
            continue;
        }
        assert.match(local, /^\/data\/listing-image-cache\/[a-f0-9]+\.(jpg|png|webp)$/);
        const bytes = fs.readFileSync(path.join(root, local));
        assert.ok(bytes.length > 1024);
        assert.ok(bytes[0] === 0xff || bytes[0] === 0x89 || (bytes.toString('ascii', 0, 4) === 'RIFF' && bytes.toString('ascii', 8, 12) === 'WEBP'));
    }
});

test('a missing local thumbnail falls back to its original even without a gallery', () => {
    const vm = require('node:vm');
    const window = {};
    let onError;
    const document = {
        baseURI: 'https://6ixo.com/',
        addEventListener(type, callback) { if (type === 'error') onError = callback; }
    };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../assets/listing-image-recovery.js'), 'utf8'), {
        window, document, URL, location: new URL(document.baseURI),
        MutationObserver: class { observe() {} }, fetch: async () => ({ ok: false })
    });
    const original = 'https://example.org/item.jpg';
    const local = '/data/listing-image-cache/abc123.jpg';
    window.ListingImageQuality.prime({ [original]: local });
    const image = {
        src: window.ListingImageQuality.cached(original), tagName: 'IMG',
        matches: () => true, closest: () => null, removeAttribute() {},
        getAttribute(name) { return this[name]; }
    };
    assert.equal(image.src, local);
    const event = { target: image, stopImmediatePropagation() {} };
    onError(event);
    assert.equal(image.src, original);
    onError(event);
    onError(event);
    assert.equal(image.src, 'https://6ixo.com/assets/listing-photo-unavailable.svg');
});
