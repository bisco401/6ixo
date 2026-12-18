"""Stage public files for Pages without changing the original listing photos."""
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
from pathlib import Path
import os
import csv
import json
import re
import shutil
import subprocess
import sys

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = {'.github', 'automations', 'docs', 'scripts', 'supabase', 'tests', 'test-results'}
BUILD_DATA = {'data/generated-listing-pages.json', 'data/seo-page-state.json'}
REQUIRED = ('index.html', 'styles.css', 'styles.min.css', 'app.js', 'app.min.js',
            'supabase-config.js', 'data/marketplace-inventory.json')



def referenced_photo_paths(root, files):
    """Keep galleries used by public inventory, legacy feeds and public pages."""
    pattern = re.compile(r'(?:https://6ixo\.com)?/?(data/listing-image-cache/[A-Za-z0-9._-]+)')
    cache_file = root / 'data/listing-image-cache.json'
    cache = json.loads(cache_file.read_text()) if cache_file.exists() else {}
    referenced = set()

    def remember(value):
        if isinstance(value, dict):
            for key, child in value.items():
                remember(key)
                remember(child)
        elif isinstance(value, list):
            for child in value:
                remember(child)
        elif isinstance(value, str):
            referenced.update(pattern.findall(value))
            for candidate in value.split('|'):
                mapped = cache.get(candidate.strip())
                if isinstance(mapped, str):
                    referenced.update(pattern.findall(mapped))

    for name in ('data/marketplace-inventory.json', 'data/marketplace-start.json'):
        file = root / name
        if file.exists():
            remember(json.loads(file.read_text()))
    for name in ('kijiji-gta-recent-with-phones.csv', 'oxglow-auto-parts-accessories-recent.csv',
                 'oxglow-electronics-recent.csv', 'oxglow-real-estate-recent.csv'):
        file = root / 'data' / name
        if file.exists():
            with file.open(newline='', encoding='utf-8-sig') as handle:
                for row in csv.DictReader(handle):
                    remember(row)
    for name in files:
        if name.endswith('.html') and Path(name).parts[0] not in PRIVATE:
            referenced.update(pattern.findall((root / name).read_text(errors='replace')))
    return referenced


def unused_legacy_photos(root, files):
    """Keep each legacy gallery if any tracked file refers to one of its photo names."""
    gallery = re.compile(r'data/oxglow-(?:listing|vehicles)-images/(apify-[0-9a-f]{12})-[a-zA-Z0-9_-]+[.](?:jpg|jpeg)')
    candidates = {name: match[1] for name in files if (match := gallery.fullmatch(name))}
    if not candidates:
        return set()
    referenced = set()
    photo_name = re.compile(rb'(apify-[0-9a-f]{12})-[a-zA-Z0-9_-]+[.](?:jpg|jpeg)', re.I)
    for name in files:
        if not name or name.lower().endswith(('.jpg', '.jpeg', '.webp', '.png', '.gif', '.woff2', '.mp4')):
            continue
        data = (root / name).read_bytes()
        referenced.update(key.decode().lower() for key in photo_name.findall(data))
    return {name for name, key in candidates.items() if key not in referenced}


def supports_listing_preview(image, suffix):
    if image.format == 'MPO':
        # Phone JPEGs can contain auxiliary images. Only the primary view
        # belongs in a listing thumbnail. Leave other multi-view files intact.
        entries = (getattr(image, 'mpinfo', None) or {}).get(0xB002) or []
        return bool(suffix.lower() in {'.jpg', '.jpeg'} and entries
                    and entries[0].get('Attribute', {}).get('MPType') == 'Baseline MP Primary Image'
                    and all(entry.get('Attribute', {}).get('MPType') == 'Undefined' for entry in entries[1:]))
    return image.format in ('JPEG', 'WEBP', 'PNG') and not getattr(image, 'is_animated', False)


def publish_photo(paths):
    source, target = paths
    # Retain URLs, file formats and orientation for galleries and search pages.
    try:
        with Image.open(source) as image:
            if not supports_listing_preview(image, source.suffix):
                return shutil.copyfile(source, target)
            image.thumbnail((540, 540))
            photo = ImageOps.exif_transpose(image)
            buffer = BytesIO()
            if image.format == 'PNG':
                photo.quantize(colors=256).save(buffer, 'PNG')
            elif image.format == 'WEBP':
                photo.save(buffer, 'WEBP', quality=63, method=6)
            else:
                photo.convert('RGB').save(buffer, 'JPEG', quality=63, optimize=True, progressive=True)
            if buffer.tell() < source.stat().st_size:
                target.write_bytes(buffer.getvalue())
                return
    except (OSError, ValueError) as exc:
        print(f'Keeping original {source.name}: {exc}', flush=True)
    shutil.copyfile(source, target)


def main(destination):
    destination.mkdir(parents=True, exist_ok=False)
    files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
    referenced = referenced_photo_paths(ROOT, files)
    missing = [name for name in referenced if not (ROOT / name).is_file()]
    if missing:
        raise SystemExit(f'Missing referenced listing photos: {missing[:5]}')
    photos = []
    unused_legacy = unused_legacy_photos(ROOT, files)
    omitted = 0
    for name in files:
        if not name or name in BUILD_DATA:
            continue
        rel = Path(name)
        if name in unused_legacy or (name.startswith('data/listing-image-cache/') and name not in referenced):
            omitted += 1
            continue
        if rel.parts[0] in PRIVATE or (len(rel.parts) == 1 and rel.suffix not in {
            '.html', '.js', '.css', '.txt', '.webmanifest', '.png', '.ico', '.xml', '.json'
        } and name not in ('CNAME', '.nojekyll')):
            continue
        if name in ('package.json', 'package-lock.json'):
            continue
        source, target = ROOT / rel, destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if rel.parts[0] == 'data' and rel.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp') and source.stat().st_size > 20000:
            photos.append((source, target))
        else:
            shutil.copyfile(source, target)
    print(f'Preparing {len(photos)} listing photos; omitted {omitted} unused cached originals', flush=True)
    with ProcessPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
        for i, _ in enumerate(pool.map(publish_photo, photos, chunksize=12), 1):
            if i % 2000 == 0:
                print(f'Processed {i} photos', flush=True)
    for name in referenced:
        if not (destination / name).is_file():
            raise SystemExit(f'Referenced gallery photo was not deployed: {name}')
    for name in REQUIRED:
        path = destination / name
        if not path.stat().st_size or path.read_bytes() != (ROOT / name).read_bytes():
            raise SystemExit(f'Missing or incomplete site file: {name}')
    size = sum(p.stat().st_size for p in destination.rglob('*') if p.is_file())
    print(f'Published file size: {size:,} bytes')
    if size > 970_000_000:
        raise SystemExit('Site exceeds the Pages deployment budget. Keeping the previous release.')


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
