#!/usr/bin/env python3
"""Refresh Ghana marketplace listings from Oxglow without replacing other countries."""

from __future__ import annotations

import argparse
import json
import re
import sys
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable

from apify_import import merge_rows, normalize_item, read_existing_csv, write_csv
from oxglow_scrape import (
    Listing,
    download_listing_images,
    enrich_from_detail,
    fetch_live_listing_cards,
    fetch_html,
    full_size_image_url,
)


CONFIRMED_UNAVAILABLE = {"sold", "unavailable", "gone"}


@dataclass(frozen=True)
class GhanaSource:
    name: str
    url: str
    target_surface: str
    app_category: str
    app_subcategory: str


SOURCES = (
    GhanaSource("vehicles", "https://oxglow.com.gh/vehicles", "vehicles", "vehicles", "vehicles"),
    GhanaSource("electronics", "https://oxglow.com.gh/electronics", "marketplace", "electronics", "other"),
    GhanaSource("real-estate", "https://oxglow.com.gh/real-estate", "marketplace", "real_estate", "for_sale"),
    GhanaSource("auto-parts", "https://oxglow.com.gh/auto-parts-accessories", "vehicles", "vehicles", "auto_parts"),
)


def clean(value: object = "") -> str:
    return " ".join(str(value or "").split()).strip()


def parse_timestamp(value: str) -> float:
    text = clean(value)
    if not text:
        return 0.0
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def row_attributes(row: dict[str, str]) -> dict:
    try:
        attributes = json.loads(row.get("attributes") or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return attributes if isinstance(attributes, dict) else {}


def source_posted_at(row: dict[str, str]) -> str:
    for value in (
        row.get("source_posted_at"),
        row.get("posted_at"),
        row.get("published_at"),
        row_attributes(row).get("sourcePostedAt"),
    ):
        if parse_timestamp(clean(value)):
            return clean(value)
    return ""


def row_timestamp(row: dict[str, str]) -> float:
    return parse_timestamp(source_posted_at(row) or clean(row.get("scraped_at")))


def preserve_listing_date(row: dict[str, str], current: dict[str, str]) -> dict[str, str]:
    """Keep checks from promoting an existing ad above genuinely new listings.

    The site uses scraped_at as its posting/sort date. Without a source date,
    its existing value is the first known import date, not the latest check.
    Availability and source_last_seen_at remain free to advance on every run.
    """
    posted_at = source_posted_at(row) or source_posted_at(current)
    first_seen_at = clean(current.get("scraped_at"))
    date = posted_at or (first_seen_at if parse_timestamp(first_seen_at) else "")
    if not date:
        return row
    row = {**row, "scraped_at": date}
    if posted_at and not source_posted_at(row):
        attributes = {**row_attributes(row), "sourcePostedAt": posted_at}
        row["attributes"] = json.dumps(attributes, ensure_ascii=False, separators=(",", ":"))
    return row


def vehicle_source_specifications(title: str, source_attributes: dict[str, str]) -> list[dict[str, str]]:
    """Keep explicit seller attributes; never display prices as vehicle years."""
    label_aliases = {
        "brand": "Make", "make": "Make", "model": "Model", "trim": "Trim",
        "condition": "Condition", "type": "Body type", "body type": "Body type",
        "year": "Year", "year of manufacture": "Year", "transmission": "Transmission",
        "fuel": "Fuel", "fuel type": "Fuel", "color": "Color", "colour": "Color",
        "engine": "Engine", "engine capacity": "Engine capacity", "mileage": "Mileage",
        "seats": "Seats", "doors": "Doors", "drive type": "Drive type",
        "drivetrain": "Drivetrain", "registration": "Registration",
        "registered": "Registered", "vin": "VIN",
    }
    specifications = {}
    for key, raw_value in source_attributes.items():
        label = label_aliases.get(clean(key).lower())
        value = clean(raw_value)
        if not label or not value:
            continue
        if label == "Year" and not (re.fullmatch(r"\d{4}", value) and 1900 <= int(value) <= datetime.now(timezone.utc).year + 2):
            continue
        specifications[label] = value
    if "Year" not in specifications:
        title_year = re.search(r"\b(?:19|20)\d{2}\b", title)
        if title_year and int(title_year[0]) <= datetime.now(timezone.utc).year + 2:
            specifications["Year"] = title_year[0]
    return [{"label": label, "value": value} for label, value in specifications.items()]


def normalize_listing(listing: Listing, source: GhanaSource, checked_at: str) -> dict[str, str] | None:
    args = SimpleNamespace(
        base_url="https://oxglow.com.gh",
        source_site="Oxglow",
        seller="",
        city=clean(listing.location),
        country="Ghana",
        status="published",
        max_images=4,
        target_surface=source.target_surface,
        category=source.app_category,
        subcategory=source.app_subcategory,
        condition="good",
        dataset_id="",
    )
    row = normalize_item(asdict(listing), args)
    if not row or not clean(row.get("phone")) or not clean(row.get("image_urls")):
        return None

    row["image_urls"] = "|".join(
        full_size_image_url(row["source_url"], image)
        for image in str(row["image_urls"]).split("|")
        if clean(image)
    )

    source_posted_at = clean(listing.published_at) if parse_timestamp(clean(listing.published_at)) else ""
    attributes = json.loads(row.get("attributes") or "{}")
    attributes.update(
        {
            "parser": "ghana_marketplace_sync",
            "sourceCategory": source.name,
            "sourcePostedAt": source_posted_at,
        }
    )
    if source.name == "vehicles":
        attributes["sourceSpecifications"] = vehicle_source_specifications(listing.title, listing.attributes)
    row.update(
        {
            "status": "published",
            "scraped_at": source_posted_at or checked_at,
            "attributes": json.dumps(attributes, ensure_ascii=False, separators=(",", ":")),
            "source_availability": "active",
            "source_availability_checked_at": checked_at,
            "source_http_status": "200",
            "source_unavailable_reason": "",
            "source_last_seen_at": checked_at,
            "source_resolved_url": row["source_url"],
            "source_miss_count": "0",
            "source_miss_recorded_at": "",
            "sync_visibility": "visible",
            "sync_visibility_reason": "",
        }
    )
    local_images = [clean(value) for value in str(listing.image_files or "").split("|") if clean(value)]
    if local_images:
        row["image_urls"] = "|".join(local_images[:4])
    return row


def has_managed_local_images(row: dict[str, str], repository_root: Path) -> bool:
    images = [clean(value) for value in str(row.get("image_urls") or "").split("|") if clean(value)]
    return bool(images) and all(
        image.startswith("data/oxglow-") and (repository_root / image).is_file()
        for image in images
    )


def apply_ghana_cap(rows: list[dict[str, str]], maximum: int) -> dict[str, int]:
    candidates = []
    for row in rows:
        if clean(row.get("country")).lower() != "ghana":
            continue
        availability = clean(row.get("source_availability")).lower()
        if availability in CONFIRMED_UNAVAILABLE:
            continue
        policy_managed = clean(row.get("sync_visibility")).lower() in {"visible", "capped"}
        if clean(row.get("status")).lower() != "published" and not policy_managed:
            continue
        candidates.append(row)

    candidates.sort(key=lambda row: (row_timestamp(row), clean(row.get("source_url"))), reverse=True)
    effective_maximum = maximum if maximum > 0 else len(candidates)
    for index, row in enumerate(candidates):
        if index < effective_maximum:
            row["status"] = "published"
            row["sync_visibility"] = "visible"
            row["sync_visibility_reason"] = ""
        else:
            row["status"] = "rejected"
            row["sync_visibility"] = "capped"
            row["sync_visibility_reason"] = f"Outside the {maximum} newest listings for Ghana."
    return {"eligible": len(candidates), "published": min(len(candidates), effective_maximum), "capped": max(0, len(candidates) - effective_maximum)}


def merge_ghana_listings(
    existing: list[dict[str, str]],
    incoming: Iterable[dict[str, str]],
    repository_root: Path,
    maximum: int = 0,
) -> tuple[list[dict[str, str]], dict[str, int]]:
    existing_by_url = {clean(row.get("source_url")): row for row in existing if clean(row.get("source_url"))}
    prepared = []
    for row in incoming:
        current = existing_by_url.get(clean(row.get("source_url")))
        if current and current.get("sync_visibility") in {"reviewed_image_mismatch", "source_identity_mismatch", "foreign_contact", "foreign_seller", "foreign_location"}:
            continue
        row = preserve_listing_date(row, current or {})
        if current and has_managed_local_images(current, repository_root) and not row_attributes(row).get("listingIdentity"):
            row = {**row, "image_urls": current["image_urls"]}
        prepared.append(row)

    merged = merge_rows(existing, prepared)
    stats = apply_ghana_cap(merged, maximum)
    stats["incoming"] = len(prepared)
    stats["totalRows"] = len(merged)
    return merged, stats


def localize_published_ghana_images(
    rows: list[dict[str, str]],
    repository_root: Path,
    delay: float = 0.0,
) -> dict[str, int]:
    """Store published Ghana photos in the repo and drop broken remote URLs."""
    localized_listings = 0
    localized_images = 0
    unresolved: list[str] = []
    image_dir = repository_root / "data/oxglow-listing-images"

    for row in rows:
        if clean(row.get("country")).lower() != "ghana" or clean(row.get("status")).lower() != "published":
            continue
        current_images = [clean(value) for value in str(row.get("image_urls") or "").split("|") if clean(value)]
        valid_local = [
            image for image in current_images
            if not image.startswith(("http://", "https://")) and (repository_root / image).is_file()
        ]
        remote_images = [image for image in current_images if image.startswith(("http://", "https://"))]

        downloaded: list[str] = []
        if remote_images:
            listing = Listing(
                title=clean(row.get("title")),
                price=clean(row.get("price_text")),
                url=clean(row.get("source_url")),
                image_url=remote_images[0],
                image_urls=" | ".join(remote_images[:4]),
                image_files="",
                description=clean(row.get("description")),
                location=clean(row.get("city")),
                published_at=clean(row.get("scraped_at")),
                sku=clean(row.get("id")),
            )
            listing = download_listing_images(listing, image_dir, delay=delay)
            for saved in str(listing.image_files or "").split("|"):
                saved_value = clean(saved)
                if not saved_value:
                    continue
                saved_path = Path(saved_value)
                try:
                    downloaded.append(saved_path.relative_to(repository_root).as_posix())
                except ValueError:
                    downloaded.append(saved_path.as_posix())

        final_images = list(dict.fromkeys([*valid_local, *downloaded]))[:4]
        if not final_images:
            unresolved.append(clean(row.get("id")) or clean(row.get("title")) or "unknown")
            continue
        if remote_images or final_images != current_images:
            row["image_urls"] = "|".join(final_images)
            attributes = row_attributes(row)
            if attributes.get("listingIdentity"):
                attributes["listingIdentity"] = {**attributes["listingIdentity"], "images": final_images}
                row["attributes"] = json.dumps(attributes, ensure_ascii=False, separators=(",", ":"))
            localized_listings += 1
            localized_images += len(downloaded)

    if unresolved:
        raise RuntimeError(f"Could not recover images for published Ghana listings: {', '.join(unresolved)}")
    return {"localizedListings": localized_listings, "localizedImages": localized_images}


def scrape_source(
    source: GhanaSource,
    limit: int,
    delay: float,
    checked_at: str,
    localize_vehicles: int = 0,
    exclude_urls: set[str] | None = None,
) -> list[dict[str, str]]:
    cards = fetch_live_listing_cards(source.url, limit, delay)
    if not cards:
        raise RuntimeError(f"Oxglow returned no listing cards for {source.name}")
    if exclude_urls is not None:
        cards = [card for card in cards if card.url.rstrip("/") not in exclude_urls]
        if not cards:
            return []
    candidates = []
    gated = 0
    for card in cards:
        try:
            body = fetch_html(card.url, delay=delay)
            listing = enrich_from_detail(card, delay=delay, source_html=body)
            if not listing.phone_numbers and re.search(
                r"""<a\b[^>]*href=["']/login\?redirect=[^"']*show_phone""", body, re.I
            ):
                gated += 1
                continue
            row = normalize_listing(listing, source, checked_at)
            if row:
                candidates.append({"row": row, "html": body})
        except Exception as error:  # One removed detail page must not abort the whole country refresh.
            print(f"warning: {source.name} detail failed for {card.url}: {error}", file=sys.stderr)
    if gated:
        print(f"{source.name}: skipped {gated} of {len(cards)} ads requiring login for seller contact", file=sys.stderr)
    if exclude_urls is not None and gated == len(cards):
        return []
    # Verify the displayed gallery and seller together. Original media links can
    # expire, and a cached local gallery must never replace a newly verified one.
    verification = subprocess.run(
        ["node", str(Path(__file__).parent / "scripts/verify-ghana-listings.cjs")],
        input=json.dumps({"checkedAt": checked_at, "candidates": candidates}),
        text=True, capture_output=True, check=True,
    )
    result = json.loads(verification.stdout)
    rows = result["rows"]
    for held in result["held"]:
        print(f"warning: Ghana source verification: {held['url']}: {held['reason']}", file=sys.stderr)
    if not rows:
        raise RuntimeError(f"Oxglow returned no publishable {source.name} listings; refusing a partial refresh.")
    return rows


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh and merge current Ghana marketplace listings.")
    parser.add_argument("--output", type=Path, default=Path("data/scraped-listings.csv"))
    parser.add_argument("--limit-per-source", type=int, default=25)
    parser.add_argument("--max-published", type=int, default=0, help="Maximum published Ghana listings; 0 keeps all eligible listings")
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--min-total", type=int, default=8)
    parser.add_argument("--localize-vehicles", type=int, default=0)
    parser.add_argument("--localize-published", action="store_true")
    parser.add_argument("--new-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report", type=Path, default=Path('output/ghana-marketplace-refresh-report.json'))
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.limit_per_source < 1 or args.max_published < 0 or args.min_total < 1 or args.localize_vehicles < 0:
        raise SystemExit("Source and minimum totals must be positive; publication and localization limits cannot be negative.")

    checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    columns, existing = read_existing_csv(args.output)
    exclude_urls = {r.get("source_url", "").rstrip("/") for r in existing} if args.new_only else None
    incoming = []
    source_counts = {}
    failures = []
    for source in SOURCES:
        try:
            rows = scrape_source(source, args.limit_per_source, args.delay, checked_at, args.localize_vehicles, exclude_urls)
            incoming.extend(rows)
            source_counts[source.name] = len(rows)
        except Exception as error:
            source_counts[source.name] = 0
            failures.append({'source':source.name,'url':source.url,'reason':str(error)})
            print(f'warning: {source.name} deferred: {error}',file=sys.stderr)
    if not incoming and (failures or args.new_only):
        summary={'sources':source_counts,'sourceFailures':failures,'incoming':0,'existingPreserved':True,'output':str(args.output)}
        args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps(summary,indent=2)+'\n')
        print(json.dumps(summary, indent=2))
        return 1 if failures else 0
    if len(incoming) < args.min_total and not args.new_only and not failures:
        raise RuntimeError(f"Only {len(incoming)} Ghana listings were collected; refusing to update the CSV.")

    columns, existing = read_existing_csv(args.output)
    merged, stats = merge_ghana_listings(existing, incoming, Path.cwd(), args.max_published)
    if args.localize_published:
        stats.update(localize_published_ghana_images(merged, Path.cwd(), delay=args.delay))
    summary = {"sources": source_counts, "sourceFailures":failures, **stats, "output": str(args.output)}
    if not args.dry_run:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        write_csv(args.output, columns, merged)
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    args.report.parent.mkdir(parents=True,exist_ok=True);args.report.write_text(json.dumps(summary,indent=2)+'\n')
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
