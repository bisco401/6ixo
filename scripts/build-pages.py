"""Stage public files for Pages without changing the original listing photos."""
from concurrent.futures import ProcessPoolExecutor
from io import BytesIO
from pathlib import Path
import os
import shutil
import subprocess
import sys

from PIL import Image, ImageOps

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = {'.github', 'automations', 'docs', 'scripts', 'supabase', 'tests', 'test-results'}
BUILD_DATA = {'data/generated-listing-pages.json', 'data/seo-page-state.json'}
REQUIRED = ('index.html', 'styles.css', 'styles.min.css', 'app.js', 'app.min.js',
            'supabase-config.js', 'data/marketplace-inventory.json')


def publish_photo(paths):
    source, target = paths
    # Retain URLs, file formats and orientation for galleries and search pages.
    try:
        with Image.open(source) as image:
            if image.format not in ('JPEG', 'WEBP', 'PNG') or getattr(image, 'is_animated', False):
                return shutil.copyfile(source, target)
            image.thumbnail((540, 540))
            photo = ImageOps.exif_transpose(image)
            buffer = BytesIO()
            if image.format == 'PNG':
                photo.quantize(colors=256).save(buffer, 'PNG')
            elif image.format == 'WEBP':
                photo.save(buffer, 'WEBP', quality=65, method=2)
            else:
                photo.convert('RGB').save(buffer, 'JPEG', quality=65, optimize=True)
            if buffer.tell() < source.stat().st_size:
                target.write_bytes(buffer.getvalue())
                return
    except (OSError, ValueError) as exc:
        print(f'Keeping original {source.name}: {exc}', flush=True)
    shutil.copyfile(source, target)


def main(destination):
    destination.mkdir(parents=True, exist_ok=False)
    files = subprocess.check_output(['git', 'ls-files', '-z'], cwd=ROOT).decode().split('\0')
    photos = []
    for name in files:
        if not name or name in BUILD_DATA:
            continue
        rel = Path(name)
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
    print(f'Preparing {len(photos)} listing photos', flush=True)
    with ProcessPoolExecutor(max_workers=min(6, os.cpu_count() or 1)) as pool:
        for i, _ in enumerate(pool.map(publish_photo, photos, chunksize=12), 1):
            if i % 2000 == 0:
                print(f'Processed {i} photos', flush=True)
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
