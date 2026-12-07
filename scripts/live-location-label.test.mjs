import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
assert.ok(!html.includes('id="home-current-location"'), 'Live location must not appear outside the search toolbar');
assert.match(html, /type="hidden" id="home-search-location"/, 'Keep the canonical location for existing GPS and search consumers');
assert.match(html, /id="home-location-country"[^>]*placeholder="Choose country"/);
assert.match(html, /id="home-location-city"[^>]*placeholder="All cities"/);
const timers = new Map();
let timerId = 0;
const input = { value: '', dataset: {} };
const deviceStatus = { textContent: '' };
const countryInput = { value: '', dataset: {} };
const cityInput = { value: '', dataset: {} };
assert.ok(!html.includes('id="market-location-status"'), 'Marketplace location belongs in its fields');
const document = {
  visibilityState: 'visible',
  getElementById(id) {
    return { 'home-search-location': input, 'country-filter': countryInput, 'city-filter': cityInput, 'home-device-location-status': deviceStatus }[id] || null;
  },
  querySelector() { return null; }
};
const window = {
  setTimeout(fn, delay) { const id = ++timerId; timers.set(id, { fn, delay }); return id; },
  clearTimeout(id) { timers.delete(id); }
};
const context = { window, document, navigator: { geolocation: { clearWatch() {} } }, console, URL, URLSearchParams,
  fetch: async () => { throw new Error('Unexpected network request in lifecycle test'); }
};
vm.runInNewContext(`${source.slice(0, source.indexOf('// Initialize the app when the page loads'))}\nglobalThis.App = DatingApp;`, context);

// Synthetic verified boundary results isolate lifecycle behavior from coverage.
const oakville = { cityVerified: true, boundaryClearanceMeters: 5000, city: 'Oakville', region: 'Ontario', country: 'Canada' };
const nairobi = { cityVerified: true, boundaryClearanceMeters: 5000, city: 'Nairobi', region: 'Nairobi County', country: 'Kenya' };
const position = (latitude = 43.4675, longitude = -79.6877, accuracy = 20) => ({ coords: { latitude, longitude, accuracy }, timestamp: Date.now() });
function app() {
  timers.clear();
  input.value = '';
  input.dataset = {};
  const instance = Object.create(context.App.prototype);
  Object.assign(instance, {
    cityLocationMaxAccuracyMeters: 1000,
    userLocation: null,
    hasBrowserGeolocation: false,
    currentUser: { location: { city: 'Saved city', country: 'Canada' } },
    currentUserLocationSource: 'profile',
    deviceLocationStatus: 'Detecting...',
    googleListingLocationScope: {},
    googleApiKey: 'test-key',
    reverseGeocodeCache: new Map(), reverseGeocodeInFlight: new Map(),
    servicesFeedFilters: {}, companionshipFilters: {},
    marketplaceQuickFilters: { nearMe: true, locationScope: 'near_me' },
    updateUserDistances() {}, scheduleLocationAwareResultsRefresh() {}, scheduleLocationFreshnessCheck() {},
    startLocationTracking() {}, showNotification() {}, populateHomeCityDropdown() {},
    getHomeSearchLocationSelection() { return { text: input.value }; },
    isHomeLocationClearedByUser() { return false; },
    applyHomeFilters() {}, renderServicesFeed() {}, filterCommunityPosts() {}, applyDatingLocationFeed() {},
    applyVisitorLocalFeedDefaults() {}, syncCompanionshipMiniLocationFromFilters() {}, applyActiveScreenLocationDefaults() {},
    reverseGeocodeLatLng: async () => oakville
  });
  return instance;
}

const saved = app();
saved.updateHomeCurrentLocationDisplay();
assert.equal(saved.getCurrentLocationDisplayText(), '');
assert.equal(input.placeholder, 'Finding your location…');
assert.equal(input.value, '');
assert.equal(saved.getCurrentLocationDefaultParts().country, '');

for (const metres of [20, 1500, 25000]) {
  const live = app();
  live.applyPreciseBrowserLocation(position(43.4675, -79.6877, metres));
  await live.locationDefaultsPromise;
  const expected = metres <= 1000 ? 'Oakville, Canada' : 'Canada';
  assert.equal(live.getCurrentLocationDisplayText(), expected);
  assert.equal(input.value, expected, 'Weak GPS must suppress the city, even with mapped boundaries');
  assert.equal(input.dataset.locationAccuracy, metres > 1000 ? 'approximate' : 'precise');
  assert.equal(input.placeholder, 'City, Country');
  assert.equal(countryInput.value, 'Canada');
  assert.equal(cityInput.value, metres <= 1000 ? 'Oakville' : '', 'Only an accepted current city can fill the Marketplace field');
}

const failed = app();
failed.reverseGeocodeLatLng = async () => null;
failed.inferLocationFromCoords = () => { throw new Error('Catalog guesses must never be used for live labels'); };
failed.applyPreciseBrowserLocation(position());
await failed.locationDefaultsPromise;
assert.equal(failed.getCurrentLocationDisplayText(), '');
assert.equal(input.placeholder, 'Area unavailable · Select city');
assert.equal(input.value, '');
assert.ok(failed.locationLabelRetryTimer);
failed.reverseGeocodeLatLng = async () => oakville;
const retry = timers.get(failed.locationLabelRetryTimer);
assert.equal(retry.delay, 2000);
retry.fn();
await new Promise(setImmediate);
assert.equal(failed.getCurrentLocationDisplayText(), 'Oakville, Canada', 'Stationary users recover without another GPS movement');

const moving = app();
moving.applyPreciseBrowserLocation(position(43.46751, -79.68769));
await moving.locationDefaultsPromise;
moving.applyPreciseBrowserLocation(position(43.46751, -79.68701));
await moving.locationDefaultsPromise;
assert.equal(input.value, 'Oakville, Canada', 'An accepted movement under 100m must not erase the city');
let finishNearbyLookup;
moving.reverseGeocodeLatLng = () => new Promise(resolve => { finishNearbyLookup = resolve; });
moving.applyPreciseBrowserLocation(position(43.469, -79.68701));
const nearbyLookup = moving.locationDefaultsPromise;
assert.equal(input.value, 'Oakville, Canada', 'Keep one visible label while a moving-device lookup is pending');
assert.equal(input.placeholder, 'City, Country', 'Movement must not alternate the toolbar with loading text');
assert.equal(input.dataset.locationRefreshing, '1');
assert.equal(moving.getCurrentLocationDisplayText(), '', 'Retaining the display must not certify an old city for the new coordinates');
const beforeRequest = moving.homeSearchRequestId || 0;
moving.strictDeviceLocation = true;
await context.App.prototype.applyHomeFilters.call(moving);
moving.strictDeviceLocation = false;
assert.equal(moving.homeSearchRequestId, beforeRequest + 1, 'Pending GPS retires an older search without clearing its cards');
assert.equal(moving.homeDeviceSearchPending, true, 'Queue the latest search for the next confirmed device area');
finishNearbyLookup(oakville); await nearbyLookup;
assert.equal(input.value, 'Oakville, Canada');
assert.equal(input.dataset.locationRefreshing, undefined);
moving.homeDeviceSearchPending = false;
moving.reverseGeocodeLatLng = async () => nairobi;
moving.applyPreciseBrowserLocation(position(-1.2921, 36.8219, 1500));
await moving.locationDefaultsPromise;
assert.equal(input.value, 'Kenya', 'A weaker reading after travel must show the new country without guessing a city');

const racing = app();
let finishOld;
racing.reverseGeocodeLatLng = () => new Promise(resolve => { finishOld = resolve; });
racing.applyPreciseBrowserLocation(position());
const oldRequest = racing.locationDefaultsPromise;
racing.reverseGeocodeLatLng = async () => nairobi;
racing.applyPreciseBrowserLocation(position(-1.2921, 36.8219));
finishOld(oakville); await Promise.all([racing.locationDefaultsPromise, oldRequest]);
assert.equal(input.value, 'Nairobi, Kenya');

const revoked = app();
let finishRevoked;
revoked.reverseGeocodeLatLng = () => new Promise(resolve => { finishRevoked = resolve; });
revoked.applyPreciseBrowserLocation(position());
const revokedRequest = revoked.locationDefaultsPromise;
revoked.handleLocationError({ code: 1 });
finishRevoked(oakville); await revokedRequest;
assert.equal(revoked.getCurrentLocationDisplayText(), '');
assert.equal(input.placeholder, 'Select city, country');
assert.equal(input.value, '');
assert.equal(revoked.googleListingLocationScope.enabled, false);

const manual = app();
input.value = 'Paris, France'; input.dataset.autoLocationDefault = '0';
manual.applyPreciseBrowserLocation(position());
await manual.locationDefaultsPromise;
assert.equal(input.value, 'Paris, France');
assert.equal(manual.getCurrentLocationDisplayText(), 'Oakville, Canada', 'Manual search must not change the device coordinates');
assert.equal(input.title, 'Search a city and country.');
assert.equal(input.dataset.locationAccuracy, undefined);

manual.handleLocationError({ code: 1 });
assert.equal(input.value, 'Paris, France', 'Denied GPS must preserve a manually entered search city');
assert.equal(input.placeholder, 'City, Country');
assert.equal(input.dataset.locationAccuracy, undefined);

const unavailable = app();
unavailable.handleLocationError({ code: 2 });
assert.equal(input.placeholder, 'Location unavailable · Tap pin', 'Unavailable GPS must show recovery inside the toolbar');
assert.equal(input.value, '');

const initialWatchWinner = app();
initialWatchWinner.didApplyEntryLocationDefaults = false;
input.value = 'Old city, Old country'; input.dataset.autoLocationDefault = '0';
let firstEntryReset = false;
initialWatchWinner.resetScreenLocationsForBrowserRefresh = ({ city, country, label }) => {
  firstEntryReset = true;
  initialWatchWinner.setHomeLocationControls({ city, country, text: label, auto: true });
};
initialWatchWinner.applyVehicleGeoLocationDefaults = () => {};
initialWatchWinner.applyPreciseBrowserLocation(position(), { forceBrowserLocation: false });
await initialWatchWinner.locationDefaultsPromise;
assert.equal(firstEntryReset, true, 'The initial watch winner must align restored home filters, even without the original force flag');
assert.equal(input.value, 'Oakville, Canada');
assert.equal(initialWatchWinner.didApplyEntryLocationDefaults, true);

const suspendedLabel = app();
let finishSuspended;
suspendedLabel.reverseGeocodeLatLng = () => new Promise(resolve => { finishSuspended = resolve; });
suspendedLabel.applyPreciseBrowserLocation(position());
const suspendedLookup = suspendedLabel.locationDefaultsPromise;
document.visibilityState = 'hidden'; suspendedLabel.stopLocationTracking();
document.visibilityState = 'visible';
finishSuspended(oakville); await suspendedLookup;
assert.equal(suspendedLabel.getCurrentLocationDisplayText(), '', 'A lookup from the previous foreground session cannot restore an old label');

const refreshingFix = app();
let finishWhileRefreshing;
refreshingFix.reverseGeocodeLatLng = () => new Promise(resolve => { finishWhileRefreshing = resolve; });
refreshingFix.applyPreciseBrowserLocation(position());
const refreshingLookup = refreshingFix.locationDefaultsPromise;
refreshingFix.locationRequestGeneration = 1;
finishWhileRefreshing(oakville); await refreshingLookup;
assert.equal(input.value, 'Oakville, Canada', 'Starting another GPS request must not discard the current coordinate’s valid city lookup');

const internationalHome = app();
delete internationalHome.getHomeSearchLocationSelection;
internationalHome.reverseGeocodeLatLng = async () => nairobi;
internationalHome.applyPreciseBrowserLocation(position(-1.2865, 36.8218));
await internationalHome.locationDefaultsPromise;
internationalHome.parseHomeLocationText = () => { throw new Error('A resolved live label must not depend on the local country catalog'); };
const internationalSelection = internationalHome.getHomeSearchLocationSelection();
assert.equal(internationalSelection.city, 'Nairobi');
assert.equal(internationalSelection.country, 'Kenya');
const internationalScope = internationalHome.getHomeListingLocationScope({
  text: internationalSelection.text,
  interpretedCity: internationalSelection.city,
  interpretedCountry: internationalSelection.country
});
assert.equal(internationalScope.city, 'nairobi', 'Automatic Home browsing uses the detected city');
assert.equal(internationalScope.country, 'kenya', 'Home results must retain the actual country, not just the displayed city');

const freshness = app();
const acceptedAt = Date.now() - 45000;
freshness.applyPreciseBrowserLocation({ ...position(), timestamp: acceptedAt });
await freshness.locationDefaultsPromise;
freshness.applyPreciseBrowserLocation(position(43.4675, -79.6777, 10000));
assert.equal(freshness.lastDeviceLocationSampleAt, acceptedAt, 'Rejecting a weak update must not renew an older precise fix');
assert.equal(freshness.userLocation.accuracy, 20);
freshness.userLocation.timestamp = Date.now() - 61000;
freshness.lastDeviceLocationSampleAt = freshness.userLocation.timestamp;
assert.equal(freshness.applyPreciseBrowserLocation(position(43.4675, -79.6777, 10000)), true, 'A fresh device fix must eventually replace an old precise fix');
await freshness.locationDefaultsPromise;
assert.equal(input.dataset.locationAccuracy, 'approximate');

let heartbeatRequests = 0;
freshness.requestLocationPermission = () => { heartbeatRequests++; return Promise.resolve(false); };
context.App.prototype.scheduleLocationFreshnessCheck.call(freshness);
const heartbeat = timers.get(freshness.locationFreshnessTimer);
assert.equal(heartbeat.delay, 30000, 'The active page must check location freshness every 30 seconds');
const heartbeatId = freshness.locationFreshnessTimer;
context.App.prototype.scheduleLocationFreshnessCheck.call(freshness);
assert.equal(freshness.locationFreshnessTimer, heartbeatId, 'Watch callbacks must not postpone the heartbeat');
freshness.userLocation.timestamp = Date.now() - 90001;
freshness.lastDeviceLocationSampleAt = freshness.userLocation.timestamp;
heartbeat.fn();
assert.equal(heartbeatRequests, 1);
assert.equal(freshness.hasBrowserGeolocation, false);
assert.equal(input.value, '', 'The heartbeat must clear expired automatic city text');
assert.equal(freshness.currentUser.location.city, '', 'An expired device city must not survive as a profile fallback');
assert.equal(freshness.currentUser.location.lat, null);

const invalidTime = app();
assert.equal(invalidTime.isValidBrowserLocationSample({ ...position(), timestamp: Date.now() + 60000 }), false);
assert.equal(invalidTime.isValidBrowserLocationSample({ ...position(), timestamp: Date.now() - 90001 }), false);

console.log('Freshness tests passed: rejected samples do not renew old fixes, stale precision expires, and visible pages refresh every 30 seconds.');

const latePermission = app();
let finishPermissionQuery;
context.navigator.permissions = { query: () => new Promise(resolve => { finishPermissionQuery = resolve; }) };
const oldPermissionQuery = latePermission.refreshLocationPermissionState();
latePermission.applyPreciseBrowserLocation(position());
await latePermission.locationDefaultsPromise;
finishPermissionQuery({ state: 'denied' });
await oldPermissionQuery;
assert.equal(latePermission.locationPermissionState, 'granted', 'An older permission query cannot revoke a newer successful device callback');
assert.equal(input.value, 'Oakville, Canada');
delete context.navigator.permissions;

// The device label must stay visible independently of the editable search field.
const visible = app();
visible.applyPreciseBrowserLocation(position());
await visible.locationDefaultsPromise;
assert.equal(deviceStatus.textContent, 'Device location: Oakville, Canada');
input.value = 'Paris, France'; input.dataset.autoLocationDefault = '0';
visible.updateHomeCurrentLocationDisplay();
assert.equal(deviceStatus.textContent, 'Device location: Oakville, Canada');
let finishTravelLookup;
visible.reverseGeocodeLatLng = () => new Promise(resolve => { finishTravelLookup = resolve; });
visible.applyPreciseBrowserLocation(position(-1.2921, 36.8219));
const travelLookup = visible.locationDefaultsPromise;
assert.match(deviceStatus.textContent, /Last confirmed: Oakville, Canada.*Updating location/);
assert.equal(visible.getCurrentLocationDisplayText(), '', 'Last-confirmed text cannot become a current location or filter');
finishTravelLookup(null); await travelLookup;
assert.match(deviceStatus.textContent, /Last confirmed: Oakville, Canada/);
visible.reverseGeocodeLatLng = async () => nairobi;
await visible.applyEntryLocationDefaults();
assert.equal(deviceStatus.textContent, 'Device location: Nairobi, Kenya');
assert.equal(input.value, 'Paris, France', 'Live updates preserve a manual search area');
visible.lastDeviceLocationSampleAt = Date.now() - 90001;
visible.handleLocationError({ code: 2 });
assert.match(deviceStatus.textContent, /Last confirmed: Nairobi, Kenya.*Updating location/);
assert.equal(visible.hasUsableCurrentLocation(), false);
visible.handleLocationError({ code: 1 });
assert.match(deviceStatus.textContent, /Location access is off/);
assert.doesNotMatch(deviceStatus.textContent, /Nairobi|Oakville/);
assert.equal(visible.lastConfirmedDeviceLocation, null);
const neverLocated = app();
neverLocated.updateHomeCurrentLocationDisplay();
assert.ok(deviceStatus.textContent);
neverLocated.handleLocationError({ code: 2 });
assert.match(deviceStatus.textContent, /unavailable.*retrying/);
neverLocated.reverseGeocodeLatLng = async () => null;
neverLocated.applyPreciseBrowserLocation(position());
await neverLocated.locationDefaultsPromise;
assert.match(deviceStatus.textContent, /Device location detected.*Select City, country/);
assert.ok(html.includes('id="home-device-location-status"'));
console.log('Always-visible device status passed: manual search, travel, lookup failure, expired GPS, recovery and revocation.');

// A resolved fix must populate a fresh/unmarked toolbar even when other UI
// defaults have not run, and must not wait for listing rendering to finish.
const emptyResolved = app();
emptyResolved.hasBrowserGeolocation = true;
emptyResolved.userLocation = { lat: 43.4675, lng: -79.6877, accuracy: 20, timestamp: Date.now() };
emptyResolved.resolvedDeviceLocation = { ...oakville, key: emptyResolved.normalizeLocationKey(43.4675, -79.6877) };
emptyResolved.updateHomeCurrentLocationDisplay();
assert.equal(input.value, 'Oakville, Canada', 'A confirmed device city must fill an initially empty toolbar');

const delayedFeed = app();
delayedFeed.applyResolvedLocationDefaults = () => {};
let releaseFeed;
delayedFeed.refreshDeviceLocationFeeds = () => new Promise(resolve => { releaseFeed = resolve; });
delayedFeed.applyPreciseBrowserLocation(position());
await new Promise(setImmediate);
assert.equal(input.value, 'Oakville, Canada', 'The location label must be visible while listings are still loading');
releaseFeed();
await delayedFeed.locationDefaultsPromise;
console.log('Resolved location display passed: empty toolbar and delayed listing refresh.');

// The real mobile page has no separate status bar: pending/error text must be
// visible in the toolbar itself, and must never become a listing filter.
const toolbarRefresh = app();
toolbarRefresh.applyPreciseBrowserLocation(position());
await toolbarRefresh.locationDefaultsPromise;
let finishToolbarLookup;
toolbarRefresh.reverseGeocodeLatLng = () => new Promise(resolve => { finishToolbarLookup = resolve; });
toolbarRefresh.applyPreciseBrowserLocation(position(-1.2921, 36.8219));
const toolbarLookup = toolbarRefresh.locationDefaultsPromise;
assert.equal(input.value, '');
assert.equal(input.placeholder, 'Last: Oakville, Canada · Updating…');
assert.equal(toolbarRefresh.getCurrentLocationDisplayText(), '');
finishToolbarLookup(nairobi); await toolbarLookup;
assert.equal(input.value, 'Nairobi, Kenya');
assert.equal(input.placeholder, 'City, Country');

const partial = app();
delete partial.reverseGeocodeLatLng;
let lookupCalls = 0;
window.SIXO_GEOGRAPHY = { lookup: async () => {
  lookupCalls++;
  return lookupCalls === 1
    ? { city: '', country: 'Canada', source: 'local_geonames', needsCityRetry: true }
    : { ...oakville, source: 'local_geonames' };
} };
partial.applyPreciseBrowserLocation(position());
await partial.locationDefaultsPromise;
assert.equal(input.value, 'Canada', 'A verified country survives a failed city download');
assert.equal(partial.reverseGeocodeCache.size, 0, 'Partial labels must not become permanent cache hits');
assert.ok(partial.locationLabelRetryTimer);
timers.get(partial.locationLabelRetryTimer).fn();
await new Promise(setImmediate);
assert.equal(input.value, 'Oakville, Canada', 'A stationary user gets the city automatically when the download recovers');
assert.equal(lookupCalls, 2);
assert.equal(partial.locationLabelRetryTimer, null);
delete window.SIXO_GEOGRAPHY;
console.log('Toolbar recovery passed: visible pending states, country fallback and automatic city refinement.');
