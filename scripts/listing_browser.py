"""Optional local rendering for public marketplace HTML. Never decides availability."""
import hashlib
import json
import os
import threading
import time
from functools import wraps
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit


class Browser:
    def __init__(self, endpoint=None, cache=None):
        self.endpoint = (endpoint if endpoint is not None else os.getenv("CRAWL4AI_URL", "")).strip()
        self.cache = cache
        self.slots = threading.BoundedSemaphore(2)
        self.lock = threading.Lock()
        self.paused_until = 0
        self.consecutive_failures = 0
        self.stats = {"requested": 0, "rendered": 0, "failedBatches": 0}

    def render(self, urls, script=None):
        pages = {}
        if not self.endpoint:
            return pages
        import requests
        urls = list(dict.fromkeys(url for url in urls if url.startswith("https://")))
        for i in range(0, len(urls), 6):
            batch = urls[i:i + 6]
            params = {"stream": False, "cache_mode": "bypass", "page_timeout": 25000,
                      "wait_until": "domcontentloaded"}
            if script:
                params["js_code"] = script
            with self.slots:
                if time.monotonic() < self.paused_until:
                    break
                with self.lock:
                    self.stats["requested"] += len(batch)
                try:
                    response = requests.post(self.endpoint, json={
                        "urls": batch,
                        "browser_config": {"type": "BrowserConfig", "params": {"headless": True, "text_mode": True}},
                        "crawler_config": {"type": "CrawlerRunConfig", "params": params},
                    }, timeout=(4, 75))
                    response.raise_for_status()
                    items = response.json()["results"]
                    if not isinstance(items, list):
                        raise ValueError("No crawl results")
                except (requests.RequestException, KeyError, ValueError, TypeError):
                    with self.lock:
                        self.stats["failedBatches"] += 1
                        self.consecutive_failures += 1
                        self.paused_until = time.monotonic() + 60
                    continue
            for item in items:
                if not isinstance(item, dict) or not item.get("success"):
                    continue
                url = item.get("url")
                if url not in batch or str(item.get("status_code")) != "200":
                    continue
                final = item.get("redirected_url") or url
                body = item.get("html")
                if not isinstance(body, str) or not body.strip() or not isinstance(final, str):
                    continue
                # Allow Kijiji to canonicalize a search region but never a different ad.
                try:
                    source, target = urlsplit(url), urlsplit(final)
                except ValueError:
                    continue
                catalogue = source.hostname == "www.kijiji.ca" and source.path.startswith("/b-")
                if (target.scheme, target.netloc) != ("https", source.netloc):
                    continue
                if final != url and not (catalogue and target.path.startswith("/b-")
                                         and target.path.rsplit("/", 1)[-1] == source.path.rsplit("/", 1)[-1]):
                    continue
                pages[url] = body
                if self.cache:
                    stem = self.cache / hashlib.sha256(url.encode()).hexdigest()
                    stem.with_suffix(".html").write_text(body)
                    stem.with_suffix(".json").write_text(json.dumps({
                        "url": url, "status": 200, "resolvedUrl": final, "method": "crawl4ai"
                    }))
            with self.lock:
                rendered = sum(url in pages for url in batch)
                self.stats["rendered"] += rendered
                if rendered:
                    self.consecutive_failures = 0
        return pages

    def get(self, url, **kwargs):
        """For configured catalogues and their own detail links, retain native responses on misses."""
        import requests
        try:
            response = requests.get(url, **kwargs)
        except (requests.Timeout, requests.ConnectionError):
            body = self.render([url]).get(url)
            if not body:
                raise
        else:
            kijiji = url.startswith(("https://www.kijiji.ca/", "https://kijiji.ca/"))
            if response.status_code not in (403, 502, 503, 504) and not (kijiji and response.status_code == 429):
                return response
            body = self.render([url]).get(url)
            if not body:
                return response
        rendered = requests.Response()
        rendered.rendered = True
        rendered.status_code = 200
        rendered.url = url
        rendered.encoding = "utf-8"
        rendered._content = body.encode()
        return rendered

def public_html_fallback(*hosts):
    """Opt in legacy urllib HTML importers without changing their binary or API downloads."""
    def decorate(fetch):
        browser = Browser()

        @wraps(fetch)
        def wrapped(url, *args, **kwargs):
            try:
                return fetch(url, *args, **kwargs)
            except (URLError, TimeoutError, RuntimeError) as error:
                cause = error.__cause__ or error
                if not isinstance(cause, (URLError, TimeoutError)):
                    raise
                if isinstance(cause, HTTPError) and cause.code not in (403, 502, 503, 504):
                    raise
                target = urlsplit(url)
                if (not browser.endpoint or target.netloc not in hosts or target.scheme != "https"
                        or target.path.endswith((".xml", ".json", ".txt", ".gz"))):
                    raise
                page = browser.render([url]).get(url)
                if not page:
                    raise
                return page

        return wrapped
    return decorate
