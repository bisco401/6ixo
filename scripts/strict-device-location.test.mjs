import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
const source = readFileSync(new URL('../app.js', import.meta.url), 'utf8');
const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const css = readFileSync(new URL('../assets/location-entry.css', import.meta.url), 'utf8');
const displayedSections = [{ inert: false }];
const elements = {
 'home-search-location': { value: '', dataset: {} },
 'home-device-location-status': { textContent: '' },
 'home-location-progress': { hidden: false },
 'home-location-progress-title': { textContent: '' },
 'home-location-progress-detail': { textContent: '' },
 'home-location-recovery': { hidden: true },
 'site-device-location-status': { textContent: '' },
 'site-device-location-help': { hidden: false },
 'main-app': { dataset: {}, querySelectorAll: () => displayedSections }
};
let featured = [];
let timerId = 0;
const timers = new Map();
const document = {
 visibilityState: 'visible',
 getElementById(id) { return elements[id] || null; },
 querySelector() { return null; },
 querySelectorAll(selector) { return selector === '#main-app .featured-ad-card' ? featured : []; }
};
const window = { setTimeout(fn, ms) { timers.set(++timerId, {fn,ms}); return timerId; }, clearTimeout(id) { timers.delete(id); } };
const context = {document, window, console, navigator:{geolocation:{clearWatch(){}}}, URL, URLSearchParams};
vm.runInNewContext(source.slice(0, source.indexOf('// Initialize the app when the page loads'))+'\nglobalThis.App=DatingApp;',context);
const App = context.App;
const local = {city:'Oakville',country:'Canada',source:'fixture_boundary',cityVerified:true,boundaryClearanceMeters:5000};
const foreign = {city:'Nairobi',country:'Kenya',source:'fixture_boundary',cityVerified:true,boundaryClearanceMeters:5000};
const fix = (lat=43.4675,lng=-79.6877,accuracy=20) => ({coords:{latitude:lat,longitude:lng,accuracy},timestamp:Date.now()});
function makeApp() {
 elements['home-search-location'].value='Saved city, Saved country';
 elements['home-search-location'].dataset={};
 const app = Object.assign(Object.create(App.prototype),{
  strictDeviceLocation:true, deviceLocationFeedsReady:false, didApplyEntryLocationDefaults:false,
  currentUser:{location:{city:'Saved city',country:'Saved country'}}, currentUserLocationSource:'profile',
  hasBrowserGeolocation:false, userLocation:null, cityLocationMaxAccuracyMeters:1000,
  googleListingLocationScope:{}, servicesFeedFilters:{}, companionshipFilters:{}, marketplaceQuickFilters:{},
  updateUserDistances(){}, scheduleLocationAwareResultsRefresh(){}, scheduleLocationFreshnessCheck(){},
  startLocationTracking(){}, showNotification(){}, populateHomeCityDropdown(){},
  getHomeSearchLocationSelection(){return {text:elements['home-search-location'].value};},
  isHomeLocationClearedByUser(){return false;},
  resetScreenLocationsForBrowserRefresh({city,country,label}){this.setHomeLocationControls({city,country,text:label,auto:true});},
  applyVehicleGeoLocationDefaults(){}, applyHomeFilters(){}, renderHomePersonalizedRows(){}, renderHomeTodayDeals(){},
  renderServicesFeed(){}, filterCommunityPosts(){}, applyDatingLocationFeed(){},
  applyVisitorLocalFeedDefaults(){}, syncCompanionshipMiniLocationFromFilters(){}, applyActiveScreenLocationDefaults(){},
  reverseGeocodeLatLng:async()=>local
 });
 return app;
}
const app=makeApp();
app.updateHomeCurrentLocationDisplay();
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
assert.equal(elements['main-app'].dataset.deviceLocationRefreshing,'false', 'Initial GPS acquisition is separate from refreshing an existing location');
assert.equal(elements['home-location-progress'].hidden,false,'Show progress on first acquisition');
assert.equal(displayedSections[0].inert,false, 'Browsing must remain interactive without GPS');
for(const options of [{},{useDefaultCountry:false},{useGoogleFallback:true}]) {
 const scope=app.getEffectiveListingLocationScope(options);
 assert.equal(Boolean(scope.pending),false);
 assert.equal(scope.active,false, 'No GPS means worldwide browsing, not a guessed profile location');
 assert.equal(app.matchesListingLocationScope({city:'Saved city',country:'Saved country'},scope),true);
}
app.applyPreciseBrowserLocation(fix());
await app.locationDefaultsPromise;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');
assert.equal(elements['home-search-location'].value,'Oakville, Canada');
assert.equal(elements['site-device-location-status'].textContent,'Device location: Oakville, Canada');
assert.equal(elements['site-device-location-help'].hidden,true);
const scope=app.getDefaultListingCountryScope();
assert.equal(scope.city,'');
assert.equal(app.matchesListingLocationScope(local,scope),true);
assert.equal(app.matchesListingLocationScope({city:'Toronto',country:'Canada'},scope),true,'Other cities in the detected country remain visible');
assert.equal(app.matchesListingLocationScope(foreign,scope),false);
assert.equal(app.matchesListingLocationScope({city:'Oakville East',country:'Canada'},scope),true,'Country browsing includes all cities without changing the detected city label');
assert.equal(app.matchesListingLocationScope({city:'Oakville',country:'United States'},scope),false,'A same-named city in another country is excluded');
assert.equal(app.matchesListingLocationScope({label:'Oakville, Ontario, Canada'},scope),true);
assert.equal(app.matchesOtherLocation({location:local},{}),true);
assert.equal(app.matchesOtherLocation({location:foreign},{}),false);
assert.equal(app.matchesListingLocationScope(foreign,app.getEffectiveListingLocationScope(foreign)),true,'A deliberate different-area search remains supported after device entry');
const card=(location)=>({dataset:{adLocation:location},excluded:false,classList:{toggle(_,excluded){this.owner.excluded=excluded;}}});
featured=[card('Oakville, Canada'),card('Toronto, Canada'),card('Nairobi, Kenya'),card('')];
featured.forEach(c=>c.classList.owner=c);
app.filterFeaturedCardsForDeviceLocation();
assert.deepEqual(featured.map(c=>c.excluded),[false,false,true,true]);
app.marketplaceItems=[local,foreign,{city:'Toronto',country:'Canada'}].map((location,i)=>({...location,id:i+1,title:'Discount deal',price:10,postedDate:new Date()}));
app.isRealMarketplaceListing=()=>true;
assert.equal(app.getHomeTodayDeals().length,1, 'Home deals stay in the device city');
const homeScope = app.getHomeListingLocationScope();
assert.equal(homeScope.city, 'oakville');
assert.equal(app.matchesListingLocationScope(local, homeScope), true);
assert.equal(app.matchesListingLocationScope({ city: 'Toronto', country: 'Canada' }, homeScope), false, 'Other cities must not pad the automatic Home results');
let finishLookup;
app.reverseGeocodeLatLng=()=>new Promise(resolve=>{finishLookup=resolve;});
app.applyPreciseBrowserLocation(fix(-1.2921,36.8219));
const moving=app.locationDefaultsPromise;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
assert.match(elements['site-device-location-status'].textContent,/Last confirmed: Oakville/);
finishLookup(foreign); await moving;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');
assert.equal(elements['home-search-location'].value,'Nairobi, Kenya');
assert.deepEqual(featured.map(c=>c.excluded),[true,true,false,true]);
app.lastDeviceLocationSampleAt=Date.now()-90001;
app.handleLocationError({code:2});
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
assert.equal(elements['main-app'].dataset.deviceLocationRefreshing,'true', 'Temporary GPS loss must retain the already displayed listings');
assert.equal(displayedSections[0].inert,false);
assert.equal(app.getEffectiveListingLocationScope(foreign).source,'user', 'Explicit country/city searches work without GPS');
assert.match(elements['site-device-location-status'].textContent,/Last confirmed: Nairobi/);
app.handleLocationError({code:1});
assert.equal(app.lastConfirmedDeviceLocation,null);
assert.equal(elements['home-location-recovery'].hidden,false,'Permission denial still offers recovery');
assert.equal(elements['main-app'].dataset.deviceLocationRefreshing,'false', 'Revoking GPS must end the previous display state');
assert.equal(displayedSections[0].inert,false, 'Browsing must remain interactive without GPS');
assert.match(elements['site-device-location-status'].textContent,/Location access is off/);
app.reverseGeocodeLatLng=async()=>local;
app.applyPreciseBrowserLocation(fix()); await app.locationDefaultsPromise;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');
assert.equal(elements['home-search-location'].value,'Oakville, Canada');
const rendering=makeApp();
let finishRender;
rendering.applyHomeFilters=()=>new Promise(resolve=>{finishRender=resolve;});
rendering.applyPreciseBrowserLocation(fix());
const awaitingRender=rendering.locationDefaultsPromise;
await new Promise(setImmediate);
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false','Do not reveal old results while local results are rendering');
finishRender(); await awaitingRender;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');
assert.match(html,/id="main-app"[^>]*data-device-location-ready="false"/);
assert.ok(!html.includes('id="site-device-location-status"'));
assert.doesNotMatch(css,/data-device-location-ready="false"/, 'CSS must never gate inventory on location');
assert.match(css,/device-location-excluded/);
console.log('Strict device location passed: first paint, stored-profile isolation, country-wide filters/deals/featured cards, movement, render ordering, expiration, denial and recovery.');

app.otherFilters={country:'Saved country',city:'Saved city'};
app.restoreOtherLocationFilter();
assert.equal(app.otherFilters.city,'');
assert.equal(app.otherFilters.country,'Canada');
assert.match(source,/this.strictDeviceLocation = true/);
const failedRender=makeApp();
failedRender.refreshDeviceLocationFeeds=async()=>{throw new Error('Temporary feed failure');};
failedRender.applyPreciseBrowserLocation(fix()); await failedRender.locationDefaultsPromise;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
assert.ok(failedRender.locationLabelRetryTimer,'A feed failure must schedule recovery instead of leaving the gate stuck');
failedRender.refreshDeviceLocationFeeds=async()=>{};
await failedRender.applyEntryLocationDefaults();
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');

// GPS refreshes within the same city must preserve the existing listing DOM,
// pagination and carousel position while still validating the fresh coordinate.
const scrolling=makeApp();
let feedRefreshes=0;
let prematureRefreshes=0;
scrolling.refreshDeviceLocationFeeds=async()=>{feedRefreshes++;};
scrolling.scheduleLocationAwareResultsRefresh=()=>{prematureRefreshes++;};
scrolling.applyPreciseBrowserLocation(fix());
await scrolling.locationDefaultsPromise;
assert.equal(feedRefreshes,1);
assert.equal(elements['main-app'].dataset.deviceLocationInitialized,'true');
let finishSameCity;
scrolling.reverseGeocodeLatLng=()=>new Promise(resolve=>{finishSameCity=resolve;});
const exclusionsBefore=featured.map(c=>c.excluded);
scrolling.applyPreciseBrowserLocation(fix(43.4705,-79.6877));
const sameCityLookup=scrolling.locationDefaultsPromise;
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
assert.equal(elements['main-app'].dataset.deviceLocationInitialized,'true');
assert.equal(elements['main-app'].dataset.deviceLocationRefreshing,'true', 'Vehicle movement must retain the displayed page while its next city resolves');
assert.equal(elements['home-location-progress'].hidden,true,'Do not insert the loading panel above the feed on each GPS update');
assert.equal(displayedSections[0].inert,false, 'A background GPS lookup must not disable the displayed listings');
assert.equal(scrolling.getDeviceListingLocationScope().source,'worldwide', 'An old city must not be presented as a current GPS scope');
assert.deepEqual(featured.map(c=>c.excluded),exclusionsBefore,'Pending GPS must not collapse featured card layout');
assert.equal(prematureRefreshes,0,'Pending GPS must not empty results against an unresolved city');
finishSameCity(local);
await sameCityLookup;
assert.equal(feedRefreshes,1,'A confirmed unchanged city must keep the existing listing DOM');
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');
assert.equal(elements['main-app'].dataset.deviceLocationRefreshing,'false');
assert.equal(elements['home-search-location'].value,'Oakville, Canada');
scrolling.reverseGeocodeLatLng=async()=>null;
scrolling.applyPreciseBrowserLocation(fix(43.4715,-79.6877));
await scrolling.locationDefaultsPromise;
assert.equal(elements['home-location-recovery'].hidden,true,'A transient lookup failure must not shift the feed while the nearby label is retained');
assert.equal(elements['home-location-progress'].hidden,true);
scrolling.lastConfirmedDeviceLocation.confirmedAt=Date.now()-91000;
scrolling.updateDeviceLocationUi();
assert.equal(elements['home-location-recovery'].hidden,false,'Offer recovery once the nearby label expires');
scrolling.applyPreciseBrowserLocation(fix(43.4725,-79.6877));
assert.equal(elements['home-location-recovery'].hidden,false,'Keep recovery visible between retries during a longer outage');
await scrolling.locationDefaultsPromise;
scrolling.reverseGeocodeLatLng=async()=>foreign;
scrolling.applyPreciseBrowserLocation(fix(-1.2921,36.8219));
await scrolling.locationDefaultsPromise;
assert.equal(elements['home-location-recovery'].hidden,true,'Dismiss recovery when location returns');
assert.equal(feedRefreshes,2,'Moving to a different city must still refresh results');
await scrolling.applyEntryLocationDefaults({forceBrowserLocation:true});
assert.equal(feedRefreshes,3,'An explicit location refresh must still rebuild the feed');
assert.doesNotMatch(source,/scrollBy\(\{ left: event\.deltaY/,'Vertical wheel input must not be diverted into carousels');
console.log('Scroll stability passed: unchanged-city refreshes preserve feeds, pending GPS preserves cards, and vertical wheel input stays native.');

// Home is an explicit return to GPS, including while already on the Home screen.
elements['home-search-what']={value:'listings in Nairobi, Kenya'};
const home=makeApp();
home.applyPreciseBrowserLocation(fix());
await home.locationDefaultsPromise;
let requests=0;
let requestOptions;
let finishRequest;
home.requestLocationPermission=(options)=>{
 requests++; requestOptions=options;
 return new Promise(resolve=>{finishRequest=resolve;});
};
const navigations=[];
home.switchScreen=(screen)=>{
 home.activeScreen=screen;
 home.updateDeviceLocationUi();
 navigations.push({screen,location:elements['home-search-location'].value,query:elements['home-search-what'].value});
};
for(const screen of ['home','vehicles','other']) {
 home.activeScreen=screen;
 home.setHomeLocationControls({city:'Nairobi',country:'Kenya'});
 elements['home-search-what'].value='listings in Nairobi, Kenya';
 home.homeSearchRequestId=50;
 assert.equal(await home.returnHomeToDeviceLocation(),true);
 assert.equal(home.homeSearchRequestId,51,'A pending foreign search must be invalidated');
 assert.equal(home.activeScreen,'home');
 assert.equal(elements['home-search-location'].value,'Oakville, Canada');
 assert.equal(elements['home-search-location'].dataset.autoLocationDefault,'1');
 assert.equal(elements['home-search-what'].value,'','A query country must not override the device scope');
 assert.deepEqual(navigations.at(-1),{screen:'home',location:'Oakville, Canada',query:''},'Reset before loading the Home feed');
}
assert.equal(requests,0,'A fresh fix restores Home immediately without waiting for another GPS prompt');
home.lastDeviceLocationSampleAt=Date.now()-90001;
home.userLocation.timestamp=home.lastDeviceLocationSampleAt;
home.setHomeLocationControls({city:'Nairobi',country:'Kenya'});
const expiredHome=home.returnHomeToDeviceLocation();
assert.equal(requests,1,'An expired fix must request new device coordinates during the tap');
assert.equal(requestOptions.announce,true);
assert.equal(requestOptions.forceBrowserLocation,true);
assert.equal(home.activeScreen,'home','Navigation must not wait for permission');
assert.equal(elements['home-search-location'].value,'','Neither the foreign search nor expired GPS can be shown as current');
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
home.applyPreciseBrowserLocation(fix(),{forceBrowserLocation:true});
await home.locationDefaultsPromise;
finishRequest(true); await expiredHome;
assert.equal(elements['home-search-location'].value,'Oakville, Canada');
assert.equal(elements['main-app'].dataset.deviceLocationReady,'true');
home.handleLocationError({code:1});
const deniedHome=home.returnHomeToDeviceLocation();
assert.equal(home.activeScreen,'home');
assert.equal(elements['home-search-location'].value,'');
assert.equal(elements['main-app'].dataset.deviceLocationReady,'false');
finishRequest(false);
assert.equal(await deniedHome,false);

// Exercise the shared click/keyboard wiring, including duplicate setup calls.
const control=(screen,role=null)=>({
 dataset:screen?{screen}:{},events:{},
 getAttribute(name){return name==='role'?role:null;},
 addEventListener(event,handler){(this.events[event] ||= []).push(handler);}
});
const controls=[control('home'),control(),control(null,'button'),control('vehicles')];
const originalQueryAll=document.querySelectorAll;
document.querySelectorAll=()=>controls;
let homeReturns=0;
let otherScreen='';
const navigation=Object.assign(Object.create(App.prototype),{
 returnHomeToDeviceLocation(){homeReturns++;},
 switchScreen(screen){otherScreen=screen;}
});
navigation.bindPrimaryNavigation(); navigation.bindPrimaryNavigation();
controls.forEach(button=>{
 assert.equal(button.events.click.length,1);
 button.events.click[0]();
});
assert.equal(homeReturns,3,'Home nav, Return to Home and logo must all reset location');
assert.equal(otherScreen,'vehicles','Other navigation remains unchanged');
let prevented=0;
for(const key of ['Enter',' ','Escape']) controls[2].events.keydown[0]({key,preventDefault(){prevented++;}});
assert.equal(homeReturns,5);
assert.equal(prevented,2);
assert.equal(controls[0].events.keydown,undefined,'Native buttons must not activate twice on keyboard input');
document.querySelectorAll=originalQueryAll;
console.log('Home GPS reset passed: foreign searches, pending search invalidation, immediate local return, expiration/recovery, denial, and all Home click/keyboard controls.');

// Follow the actual entry callback through local geocoding into the toolbar.
// Previously a persisted denial skipped getCurrentPosition entirely on Safari.
Object.assign(context, {
 AbortController, setTimeout, clearTimeout,
 fetch: async (url) => ({ ok: true, json: async () => JSON.parse(readFileSync(new URL(`..${String(url).split('?')[0]}`, import.meta.url), 'utf8')) })
});
vm.runInNewContext(readFileSync(new URL('../local-geography.js', import.meta.url), 'utf8'), context);
let entryPanel;
const entryElement = () => ({ hidden: false, children: new Map(), events: {}, setAttribute() {},
 addEventListener(name, handler) { this.events[name] = handler; },
 querySelector(selector) { if (!this.children.has(selector)) this.children.set(selector, entryElement()); return this.children.get(selector); }
});
document.createElement = entryElement;
document.body = { appendChild(panel) { entryPanel = panel; } };
document.addEventListener = () => {};
const entrySource = readFileSync(new URL('../location-entry.js', import.meta.url), 'utf8');
for (const savedChoice of ['', 'denied', 'dismissed', 'allowed']) {
 for (const permissionState of ['unknown', 'prompt', 'granted']) {
  delete window.SIXO_LOCATION_ENTRY;
  entryPanel = null;
  document.cookie = "";
  timers.clear();
  const storage = new Map([['sixo_location_onboarding_v1', savedChoice]]);
  window.localStorage = { getItem:key=>storage.get(key), setItem:(key,value)=>storage.set(key,value) };
  const requests = [];
  context.navigator.geolocation.getCurrentPosition = (success,error) => requests.push({success,error});
  if (permissionState === 'unknown') delete context.navigator.permissions;
  else context.navigator.permissions = { query:async()=>({state:permissionState}) };
  vm.runInNewContext(entrySource, context);
  const entered = makeApp();
  entered.reverseGeocodeCache = new Map();
  entered.reverseGeocodeInFlight = new Map();
  entered.reverseGeocodeLatLng = App.prototype.reverseGeocodeLatLng;
  await entered.requestLocationPermissionOnLoad();
  const resumes = savedChoice !== 'dismissed';
  assert.equal(requests.length, resumes ? 1 : 0, 'Fresh visits and returning opt-ins request location without a preliminary site dialog');
  if (!resumes) {
   if (savedChoice === 'dismissed') {
    assert.equal(entryPanel, null, 'A remembered dismissal stays quiet until an explicit location action');
    window.SIXO_LOCATION_ENTRY.showPrompt(null, { force: true });
   }
   assert.equal(entryPanel.hidden, false);
   entryPanel.querySelector('[data-location-entry-allow]').events.click();
  }
  assert.equal(requests.length, 1, `Saved ${savedChoice || 'empty'} / browser ${permissionState}: request device permission on entry`);
  requests[0].success(fix());
  await entered.locationDefaultsPromise;
  assert.equal(elements['home-search-location'].value, 'Canada', 'Without a verified city boundary Allow must show only the country');
  assert.equal(elements['home-search-location'].dataset.autoLocationDefault, '1');
  assert.equal(elements['main-app'].dataset.deviceLocationReady, 'true');
  assert.equal(storage.get('sixo_location_onboarding_v1'), 'allowed');
  assert.equal(requests.length, 1, 'Applying the location must not request permission twice');
 }
}
console.log('Browser Allow → local GeoNames lookup → search toolbar passed for fresh and returning visitors, with and without Permissions API.');

// Use the real geography through the real app defaults and toolbar, then cross
// the Scarborough/North York boundary within one former 100 m cache cell.
delete window.SIXO_LOCATION_ENTRY;
const boundaryApp = makeApp();
boundaryApp.reverseGeocodeCache = new Map();
boundaryApp.reverseGeocodeInFlight = new Map();
boundaryApp.reverseGeocodeLatLng = App.prototype.reverseGeocodeLatLng;
const scarboroughFix = fix(43.76,-79.3159,5);
boundaryApp.applyPreciseBrowserLocation(scarboroughFix);
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value, 'Scarborough, Ontario, Canada');
assert.equal(boundaryApp.resolvedDeviceLocation.city, 'Scarborough');
assert.equal(boundaryApp.userLocation.lat, scarboroughFix.coords.latitude);
assert.equal(boundaryApp.userLocation.lng, scarboroughFix.coords.longitude, 'Labels cannot move the device to a district centre');
assert.equal(boundaryApp.getDeviceListingLocationScope().city, '');
assert.equal(boundaryApp.resolvedDeviceLocation.city, 'Scarborough');
const scarboroughKey = boundaryApp.normalizeLocationKey(43.76,-79.3159);
const northYorkKey = boundaryApp.normalizeLocationKey(43.76,-79.31645);
assert.notEqual(scarboroughKey, northYorkKey, 'Opposite sides of the boundary cannot share an old 100 m cache cell');
const requestCount = boundaryApp.reverseGeocodeCache.size;
await boundaryApp.reverseGeocodeLatLng(43.76,-79.3159);
assert.equal(boundaryApp.reverseGeocodeCache.size, requestCount, 'Boundary results are cached');
boundaryApp.applyPreciseBrowserLocation(fix(43.76,-79.31645,5));
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value, 'North York, Ontario, Canada');
assert.equal(boundaryApp.getDeviceListingLocationScope().city, '');
assert.equal(boundaryApp.resolvedDeviceLocation.city, 'North York');
assert.equal(boundaryApp.lastConfirmedDeviceLocation.label, 'North York, Ontario, Canada');
assert.equal(boundaryApp.getAccuracySupportedDeviceLocation(boundaryApp.resolvedDeviceLocation, fix(43.76,-79.31645,25000)).approximate, true, 'Boundaries do not make an inaccurate device reading precise');
console.log('Scarborough toolbar integration passed: full province label, exact GPS preservation, matching filters, boundary movement, cache and accuracy disclosure.');

boundaryApp.applyPreciseBrowserLocation(fix(5.6354803,-0.1617155));
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value, 'East Legon, Ghana');
assert.equal(boundaryApp.userLocation.lat, 5.6354803);
assert.equal(boundaryApp.userLocation.lng, -0.1617155);
assert.equal(boundaryApp.getDeviceListingLocationScope().country, 'ghana');
boundaryApp.applyPreciseBrowserLocation(fix(5.6658,-0.16307));
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value, 'Ghana', 'Moving outside a covered boundary must clear the previous city');
console.log('East Legon toolbar integration passed: correct label, GPS preservation, Ghana scope and movement to Medina.');

// Full live-location path with real NYC data, not a renamed Inwood fixture.
const inwoodFix=fix(40.8677,-73.9212,15);
boundaryApp.applyPreciseBrowserLocation(inwoodFix);
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value,'New York, United States');
assert.equal(boundaryApp.userLocation.lat,inwoodFix.coords.latitude);
assert.equal(boundaryApp.userLocation.lng,inwoodFix.coords.longitude);
const nyMapped=await boundaryApp.reverseGeocodeLatLng(inwoodFix.coords.latitude,inwoodFix.coords.longitude);
assert.equal(nyMapped.cityVerified,true);
assert.ok(nyMapped.boundaryClearanceMeters>30);
for(const accuracy of [null,undefined,NaN,Infinity,1500,25000]) {
  const supported=boundaryApp.getAccuracySupportedDeviceLocation(nyMapped,{accuracy});
  assert.equal(supported.city,'','Unknown or weak GPS must never claim a city');
  assert.equal(supported.country,'United States');
}
const uncertain=boundaryApp.getAccuracySupportedDeviceLocation(nyMapped,{accuracy:nyMapped.boundaryClearanceMeters});
assert.equal(uncertain.city,'','A fix straddling the city boundary must stay unverified');
assert.equal(uncertain.cityUnavailableReason,'boundary_uncertain');
assert.equal(boundaryApp.getAccuracySupportedDeviceLocation({city:'Inwood',country:'United States',source:'local_geonames'},inwoodFix).city,'','Exact GPS cannot make a nearest-town label verified');
// A country result must never be promoted by missing clearance metadata.
assert.equal(boundaryApp.getAccuracySupportedDeviceLocation({...nyMapped,boundaryClearanceMeters:null},inwoodFix).city,'');
// Replace an aged precise fix with a weak same-coordinate update: no stale city.
boundaryApp.userLocation.timestamp=Date.now()-61000;
boundaryApp.lastDeviceLocationSampleAt=boundaryApp.userLocation.timestamp;
boundaryApp.applyPreciseBrowserLocation(fix(40.8677,-73.9212,3000));
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value,'United States');
assert.match(boundaryApp.getDeviceLocationStatusText(),/City unverified.*Precise Location/);
boundaryApp.applyPreciseBrowserLocation(fix(40.8677,-73.9212,15));
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value,'New York, United States','Improved GPS must restore the city without a reload');
for(const timestamp of [undefined,0,Date.now()-90001,Date.now()+60000]) {
  assert.equal(boundaryApp.isValidBrowserLocationSample({...inwoodFix,timestamp}),false);
}
boundaryApp.applyPreciseBrowserLocation(fix(40.622,-73.7468));
await boundaryApp.locationDefaultsPromise;
assert.equal(elements['home-search-location'].value,'United States','Inwood in Nassau County must not be relabelled as New York City');
boundaryApp.lastDeviceLocationSampleAt=Date.now()-90001;
boundaryApp.userLocation.timestamp=boundaryApp.lastDeviceLocationSampleAt;
assert.equal(boundaryApp.getCurrentLocationDisplayText(),'','Expired GPS cannot remain the current location');
console.log('Strict NYC toolbar passed: real Inwood→New York, exact coordinates, accuracy circle, weak-fix clearing/recovery, missing timestamps, expiry and outside-city isolation.');

// A new GPS sample inside an already-loaded polygon must never publish an
// empty city or hide the page, even while the async refresh is unresolved.
for (const [lat,lng,nextLat,nextLng,label] of [
  [40.8677,-73.9212,40.8683,-73.9212,'New York, United States'],
  [5.6354803,-.1617155,5.6360803,-.1617155,'East Legon, Ghana'],
  [43.7731,-79.2578,43.7737,-79.2578,'Scarborough, Ontario, Canada']
]) {
  boundaryApp.applyPreciseBrowserLocation(fix(lat,lng,10));
  await boundaryApp.locationDefaultsPromise;
  const originalLookup=boundaryApp.reverseGeocodeLatLng;
  let finishRefresh;
  boundaryApp.reverseGeocodeLatLng=()=>new Promise(resolve=>{finishRefresh=resolve;});
  assert.equal(boundaryApp.applyPreciseBrowserLocation(fix(nextLat,nextLng,10)),true);
  const pendingRefresh=boundaryApp.locationDefaultsPromise;
  assert.equal(elements['home-search-location'].value,label,'Do not blank the toolbar during a same-city refresh');
  assert.equal(elements['main-app'].dataset.deviceLocationReady,'true','Do not hide listings during a verified same-city refresh');
  assert.equal(boundaryApp.getCurrentLocationDisplayText(),label);
  assert.equal(boundaryApp.userLocation.lat,nextLat,'Use the new GPS sample, not the previous coordinate');
  finishRefresh(await window.SIXO_GEOGRAPHY.lookup(nextLat,nextLng));
  await pendingRefresh;
  boundaryApp.reverseGeocodeLatLng=originalLookup;
}
console.log('GPS refresh stability passed: NYC, East Legon and Toronto remain visible during pending same-city refreshes.');
