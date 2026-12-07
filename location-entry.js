(function setupLocationEntry() {
    'use strict';

    if (window.SIXO_APP_VARIANT === 'marketplace-native' || window.SIXO_LOCATION_ENTRY) return;

    const preferenceKey = 'sixo_location_onboarding_v1';
    const validChoices = new Set(['seen', 'requested', 'allowed', 'denied', 'dismissed']);
    const readPreference = () => {
        let saved = '';
        try { saved = window.localStorage?.getItem(preferenceKey) || ''; } catch {}
        if (!validChoices.has(saved)) {
            try {
                saved = String(document.cookie || '').split(';').map(part => part.trim())
                    .find(part => part.startsWith(`${preferenceKey}=`))?.split('=')[1] || '';
            } catch {}
        }
        return validChoices.has(saved) ? saved : '';
    };
    let choice = readPreference();
    const remember = (value) => {
        if (choice === value) return;
        choice = value;
        try { window.localStorage?.setItem(preferenceKey, value); } catch {}
        try {
            document.cookie = `${preferenceKey}=${value}; Path=/; Max-Age=31536000; SameSite=Lax${window.location?.protocol === 'https:' ? '; Secure' : ''}`;
        } catch {}
    };
    // Older manual city searches also persisted a dismissed location prompt.
    // Retire that paired state so a new homepage visit can ask the browser for
    // its current position. An explicit denial or standalone Not now stays intact.
    try {
        const area = JSON.parse(window.localStorage?.getItem('sixo_browsing_area_v1') || 'null');
        if (choice === 'dismissed' && area?.mode === 'manual'
            && typeof area.country === 'string' && area.country.trim()) remember('seen');
    } catch {}
    // Remember the visit immediately, even if the visitor reloads without
    // answering. Store only the onboarding choice, never device coordinates.
    if (!choice) remember('seen');

    let pending = null;
    let pendingUserInitiated = false;
    let resolvePending = null;
    let latestResult = null;
    let resultHandler = null;
    let attempt = 0;
    let requestTimer = null;
    let cancelDesktopWatch = null;
    let observedPermission = 'unknown';
    // Only visitors who explicitly opted into device location resume it.
    let pauseAutomaticRequests = choice !== 'allowed';

    let requestHandler = null;
    let dismissHandler = null;
    let manualLocationHandler = null;
    let manualLocationRequested = false;
    let fallbackTimer = null;
    let panel = null;
    let dismissed = choice === 'dismissed';
    let entryPromptAnswered = false;
    let confirmed = false;
    // Direct property links must be usable before the main app has loaded.
    let promptSuppressed = /^#(?:realestate|shortstays)(?:[/?]|$)/i.test(window.location?.hash || '');

    // Desktop location services can report POSITION_UNAVAILABLE before their
    // Wi-Fi scan completes. Keep one fresh, low-power subscription alive while
    // the ordinary request runs; callers bound its lifetime and own the result.
    const watchForDesktopPosition = (onPosition, onDenied) => {
        if (!window.matchMedia?.('(hover: hover) and (pointer: fine)').matches
            || typeof navigator.geolocation?.watchPosition !== 'function') return null;
        let id = null;
        let active = true;
        const watch = {
            cancel() {
                active = false;
                if (id != null) {
                    try { navigator.geolocation.clearWatch(id); } catch {}
                    id = null;
                }
            }
        };
        try {
            id = navigator.geolocation.watchPosition(
                position => {
                    const timestamp = Number(position?.timestamp);
                    const lat = position?.coords?.latitude;
                    const lng = position?.coords?.longitude;
                    if (active && Number.isFinite(timestamp) && timestamp > 0
                        && Date.now() - timestamp < 90000 && timestamp <= Date.now() + 5000
                        && typeof lat === 'number' && Number.isFinite(lat) && Math.abs(lat) <= 90
                        && typeof lng === 'number' && Number.isFinite(lng) && Math.abs(lng) <= 180) onPosition(position);
                },
                error => { if (active && Number(error?.code) === 1) onDenied(error); },
                { enableHighAccuracy: false, timeout: 60000, maximumAge: 0 }
            );
            // A platform callback may run synchronously before returning its id.
            if (!active) watch.cancel();
            return watch;
        } catch {
            watch.cancel();
            return null;
        }
    };

    const hidePrompt = () => {
        if (fallbackTimer != null) window.clearTimeout(fallbackTimer);
        fallbackTimer = null;
        if (panel) panel.hidden = true;
    };
    const dismiss = ({ persist = true } = {}) => {
        entryPromptAnswered = true;
        dismissed = true;
        pauseAutomaticRequests = true;
        if (persist) remember('dismissed');
        // Retire both the early entry request and an app-owned request/watch.
        // A delayed GPS callback must not replace a deliberate city selection.
        latestResult = null;
        window.SIXO_LOCATION_ENTRY?.cancel();
        dismissHandler?.();
        hidePrompt();
    };
    const showPrompt = (error = null, { force = false, pendingRetry = false } = {}) => {
        // The browser owns the permission dialog. Never follow it with a
        // site-owned error/retry modal; the homepage has inline recovery.
        if (error || pendingRetry) {
            hidePrompt();
            return false;
        }
        if (promptSuppressed && !force) return false;
        if (force) {
            dismissed = false;
            pauseAutomaticRequests = true;
            if (!error) entryPromptAnswered = false;
        }
        if (dismissed || (!error && confirmed) || document.visibilityState === 'hidden') return false;
        const wasVisible = Boolean(panel && !panel.hidden);
        if (!panel) {
            panel = document.createElement('section');
            panel.className = 'location-entry-prompt';
            panel.setAttribute('role', 'dialog');
            panel.setAttribute('aria-labelledby', 'location-entry-title');
            panel.innerHTML = `
                <h2 id="location-entry-title">“6ixo.com” Would Like to Use Your Location</h2>
                <p data-location-entry-message role="status"></p>
                <p data-location-entry-browser class="location-entry-browser-help" hidden>If this link opened inside another app, open 6ixo.com directly in Safari or Chrome to use device location.</p>
                <p data-location-entry-check hidden><a href="/location-check/" target="_blank" rel="noopener noreferrer">Check browser location</a></p>
                <p data-location-entry-provider class="location-provider-disclosure">Your coordinates may be sent to BigDataCloud to name your city. It also uses GPS/IP data to improve its service. <a href="/privacy/#sharing" target="_blank" rel="noopener noreferrer">Privacy details</a></p>
                <div class="location-entry-actions">
                    <button type="button" data-location-entry-dismiss>Don’t Allow</button>
                    <button type="button" data-location-entry-allow>Allow</button>
                </div>
                <button type="button" class="location-entry-manual" data-location-entry-manual>Choose city instead</button>`;
            panel.querySelector('[data-location-entry-allow]').addEventListener('click', () => {
                entryPromptAnswered = true;
                dismissed = false;
                pauseAutomaticRequests = false;
                remember('requested');
                // A new tap must not reuse a request suppressed by an embedded
                // browser. Retire it before asking during this user gesture.
                window.SIXO_LOCATION_ENTRY?.cancel();
                hidePrompt();
                // Invoke the device API synchronously during this tap. Some
                // browsers will not open permission UI from a background request.
                void (requestHandler ? requestHandler() : request({ userInitiated: true }));
            });
            panel.querySelector('[data-location-entry-dismiss]').addEventListener('click', dismiss);
            panel.querySelector('[data-location-entry-manual]').addEventListener('click', () => {
                dismiss({ persist: false });
                manualLocationRequested = true;
                if (manualLocationHandler) {
                    manualLocationRequested = false;
                    manualLocationHandler();
                }
            });
            document.body.appendChild(panel);
        }
        const unsupported = !navigator.geolocation || window.isSecureContext === false;
        const blocked = Number(error?.code) === 1;
        panel.setAttribute('data-location-state', blocked ? 'blocked' : error ? 'unavailable' : 'prompt');
        panel.querySelector('#location-entry-title').textContent = blocked
            ? 'Location access is blocked'
            : '“6ixo.com” Would Like to Use Your Location';
        panel.querySelector('[data-location-entry-dismiss]').textContent = blocked ? 'Not now' : 'Don’t Allow';
        const isMacSafari = /Macintosh/i.test(navigator.userAgent || '')
            && /Version\/[^ ]+.*Safari\//i.test(navigator.userAgent || '')
            && Number(navigator.maxTouchPoints || 0) === 0;
        const macHelp = isMacSafari
            ? ' On your Mac, enable Safari in System Settings → Privacy & Security → Location Services. In Safari Settings → Websites → Location, allow 6ixo.com.'
            : ' Check your browser’s location permission and your device’s Location Services.';
        panel.querySelector('[data-location-entry-message]').textContent = unsupported
            ? 'Open https://6ixo.com in Safari or Chrome to use your device location.'
            : blocked
                ? 'Your browser is blocking location. Retrying cannot turn permission on. Choose a city to browse now, or enable location in your browser and device settings before retrying.'
                : error
                    ? `Your browser has not provided a device location.${macHelp} Then try again, or choose your city in the search bar.`
                    : '“6ixo.com” uses your device location to show nearby listings. Would you like to allow access to your location?';
        const button = panel.querySelector('[data-location-entry-allow]');
        panel.querySelector('[data-location-entry-check]').hidden = !error && !unsupported;
        panel.querySelector('[data-location-entry-browser]').hidden = !error && !unsupported;
        button.disabled = unsupported;
        button.textContent = blocked ? 'Retry after enabling' : error ? 'Try again' : 'Allow';
        if (pendingRetry && pending) {
            panel.querySelector('#location-entry-title').textContent = 'Finding your device location';
            panel.querySelector('[data-location-entry-message]').textContent = 'Your location will update automatically when your browser provides it. If no browser permission prompt appeared, you can retry below.';
            button.textContent = 'Retry location';
        }
        // Explicit requests need visible recovery; background failures stay quiet.
        // The panel is dismissible and never disables browsing underneath it.
        panel.hidden = Boolean((pending && !pendingRetry) || (error && !force && !wasVisible));
        if (error) entryPromptAnswered = true;
        return !panel.hidden;
    };

    function recordPermission(state) {
        if (state === 'granted') {
            observedPermission = 'granted';
            confirmed = true;
            if (!dismissed && (!pauseAutomaticRequests || (entryPromptAnswered && choice === 'denied'))) {
                pauseAutomaticRequests = false;
                remember('allowed');
            }
            hidePrompt();
        } else if (state === 'denied') {
            observedPermission = 'denied';
            confirmed = false;
            if (!dismissed) remember('denied');
            pauseAutomaticRequests = true;
            if (panel && !panel.hidden) showPrompt({ code: 1 }, { force: true });
            else hidePrompt();
        }
    }

    function canRequestAutomatically(state = observedPermission) {
        if (promptSuppressed && state !== 'granted') return false;
        // A visitor who requested location can enable it in phone/browser
        // settings after a denial. Honor that new grant without a reload,
        // while still respecting Not now and a deliberate manual city choice.
        if (pauseAutomaticRequests && !(state === 'granted' && entryPromptAnswered
            && !dismissed && choice === 'denied')) return false;
        if (state === 'granted') return true;
        // The browser owns permission, including permission expiry and Settings
        // changes. Saved onboarding choices must never suppress a fresh device
        // request on a later visit (Safari may not expose Permissions.query).
        // A denial received on this page still stops automatic retries.
        return state !== 'denied' && !pauseAutomaticRequests;
    }

    function request({ userInitiated = false } = {}) {
        if (pending && (!userInitiated || pendingUserInitiated)) return pending;
        if (!userInitiated && !canRequestAutomatically()) return Promise.resolve({ skipped: true });
        if (userInitiated) {
            entryPromptAnswered = true;
            dismissed = false;
            pauseAutomaticRequests = false;
            remember('requested');
        }
        pendingUserInitiated = userInitiated;
        if (!pending) pending = new Promise((resolve) => { resolvePending = resolve; });
        const requestPromise = pending;
        const requestAttempt = ++attempt;
        let desktopWatch = null;
        let lastError = null;
        if (requestTimer != null) window.clearTimeout(requestTimer);
        hidePrompt();

        const finish = (result) => {
            // An older automatic request must not overwrite a newer button retry.
            if (requestAttempt !== attempt) return;
            attempt += 1;
            if (requestTimer != null) window.clearTimeout(requestTimer);
            requestTimer = null;
            desktopWatch?.cancel();
            cancelDesktopWatch = null;
            latestResult = { ...result, userInitiated };
            const resolve = resolvePending;
            pending = null;
            pendingUserInitiated = false;
            resolvePending = null;
            hidePrompt();
            if (result.position) recordPermission('granted');
            else if (Number(result.error?.code) === 1) recordPermission('denied');
            try {
                if (resultHandler) resultHandler(latestResult);
            } catch (error) {
                console.warn('Unable to apply entry location:', error);
            } finally {
                resolve(latestResult);
            }
            if (result.error) showPrompt(result.error, { force: userInitiated || !dismissed });
        };

        if (!navigator.geolocation || window.isSecureContext === false) {
            finish({ error: { code: 1, message: 'Location requires a supported browser and HTTPS.' } });
            return requestPromise;
        }
        // A browser that suppresses a request can omit both callbacks. Settle
        // it so app recovery and a later tap can acquire a fresh device fix.
        desktopWatch = watchForDesktopPosition(
            position => finish({ position }),
            error => finish({ error })
        );
        if (!pending || requestAttempt !== attempt) {
            desktopWatch?.cancel();
            return requestPromise;
        }
        // Retiring an early entry request also retires its temporary watch.
        cancelDesktopWatch = () => desktopWatch?.cancel();
        requestTimer = window.setTimeout(() => {
            finish({ error: lastError || { code: 3, message: 'Device location timed out.' } });
        }, desktopWatch ? 62000 : 22000);
        try {
            navigator.geolocation.getCurrentPosition(
                (position) => finish({ position }),
                (error) => {
                    if (desktopWatch && [2, 3].includes(Number(error?.code))) lastError = error;
                    else finish({ error });
                },
                { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
            );
        } catch (error) {
            finish({ error });
        }
        if (pending && !desktopWatch) fallbackTimer = window.setTimeout(() => {
            fallbackTimer = null;
            const offerRetry = (state) => {
                if (requestAttempt !== attempt || !pending || state === 'granted') return;
                showPrompt(null, { pendingRetry: true });
            };
            // A granted permission can still be waiting for GPS. Never ask for
            // another Allow while that original request is obtaining a fix.
            try {
                if (navigator.permissions?.query) {
                    navigator.permissions.query({ name: 'geolocation' })
                        .then(status => offerRetry(status.state), () => offerRetry());
                } else offerRetry();
            } catch { offerRetry(); }
        }, 8000);
        return requestPromise;
    }

    window.SIXO_LOCATION_ENTRY = {
        request,
        get pendingRequest() { return pending; },
        setRequestHandler(handler) { requestHandler = handler; },
        setDismissHandler(handler) { dismissHandler = handler; },
        setManualLocationHandler(handler) {
            manualLocationHandler = handler;
            if (manualLocationRequested && handler) {
                manualLocationRequested = false;
                handler();
            }
        },
        dismiss,
        hidePrompt,
        showPrompt,
        setPromptSuppressed(value) {
            promptSuppressed = Boolean(value);
            if (promptSuppressed) hidePrompt();
        },
        watchForDesktopPosition,
        recordPermission,
        beginUserRequest() {
            entryPromptAnswered = true;
            dismissed = false;
            pauseAutomaticRequests = false;
            remember('requested');
        },
        canRequestAutomatically,
        cancel() {
            if (!pending) return;
            attempt += 1;
            if (requestTimer != null) window.clearTimeout(requestTimer);
            requestTimer = null;
            cancelDesktopWatch?.();
            cancelDesktopWatch = null;
            const resolve = resolvePending;
            pending = null;
            pendingUserInitiated = false;
            resolvePending = null;
            hidePrompt();
            resolve({ cancelled: true });
        },
        connect(handler) {
            resultHandler = handler;
            if (latestResult) handler(latestResult);
        }
    };

    // Start the native permission request directly. Its Allow response supplies
    // coordinates to the app without a preliminary site dialog or another tap.
    // Preserve deliberate dismissal/manual browsing and direct property links.
    const startEntryLocation = () => {
        if (document.visibilityState === 'hidden' || promptSuppressed || dismissed
            || pending || latestResult) return;
        // A saved error is not the browser's current permission. Make one
        // fresh native request even after a denial on an earlier visit.
        pauseAutomaticRequests = false;
        void request();
    };
    startEntryLocation();
    document.addEventListener('visibilitychange', startEntryLocation);
})();
