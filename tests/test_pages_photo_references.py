import csv
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('pages', Path(__file__).resolve().parents[1] / 'scripts/build-pages.py')
pages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pages)


class PublicPhotoReferences(unittest.TestCase):
    def test_photo_previews_handle_only_known_primary_jpegs(self):
        entries = [{'Attribute': {'MPType': kind}} for kind in ['Baseline MP Primary Image', 'Undefined']]
        image = SimpleNamespace(format='MPO', is_animated=True, mpinfo={0xB002: entries})
        self.assertTrue(pages.supports_listing_preview(image, '.jpg'))
        self.assertFalse(pages.supports_listing_preview(image, '.mpo'))
        entries[1]['Attribute']['MPType'] = 'Multi-Frame Disparity'
        self.assertFalse(pages.supports_listing_preview(image, '.jpg'))
        self.assertFalse(pages.supports_listing_preview(SimpleNamespace(format='WEBP', is_animated=True), '.webp'))

    def test_inventory_legacy_previews_and_static_galleries_keep_their_photos(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'data').mkdir()
            mapping = {'https://seller.example/stock.jpg': '/data/listing-image-cache/active.jpg',
                       'https://seller.example/legacy.jpg': '/data/listing-image-cache/legacy.jpg',
                       'https://seller.example/unused.jpg': '/data/listing-image-cache/unused.jpg'}
            (root / 'data/listing-image-cache.json').write_text(json.dumps(mapping))
            (root / 'data/marketplace-inventory.json').write_text(json.dumps({'normalizedRows': [{'item': {'images': ['https://seller.example/stock.jpg']}}]}))
            (root / 'data/marketplace-start.json').write_text(json.dumps({'previews': {'https://seller.example/stock.jpg': '/data/listing-image-cache/preview.webp'}}))
            with (root / 'data/kijiji-gta-recent-with-phones.csv').open('w', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=['image_urls'])
                writer.writeheader()
                writer.writerow({'image_urls': 'https://seller.example/legacy.jpg|https://remote.example/no-local-copy.jpg'})
            (root / 'index.html').write_text('<img src="https://6ixo.com/data/listing-image-cache/static.png">')
            required = pages.referenced_photo_paths(root, ['index.html'])
            self.assertEqual(required, {'data/listing-image-cache/active.jpg', 'data/listing-image-cache/legacy.jpg',
                                        'data/listing-image-cache/preview.webp', 'data/listing-image-cache/static.png'})
            self.assertNotIn('data/listing-image-cache/unused.jpg', required)


if __name__ == '__main__':
    unittest.main()
