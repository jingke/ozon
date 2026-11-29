import copy
import io
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image

from pipeline.product import prepare_product


class ProductTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'input'
        self.source.mkdir()
        self.assets = self.root / 'run' / 'materials'
        png = io.BytesIO()
        Image.new('RGB', (12, 9), 'blue').save(png, 'PNG')
        self.png = png.getvalue()
        (self.source / 'blue.png').write_bytes(self.png)
        self.offer = 'https://detail.1688.com/offer/123.html'
        self.cdn = 'https://cbu01.alicdn.com/images/'
        self.raw = {
            'offerId': '123', 'sourceUrl': self.offer, 'productName': '双规格桌面收纳盒',
            'description': '材质：ABS', 'packageDimensions': {'width_cm': 25},
            'packageSize': '25×14×5 cm',
            'skuList': [
                {'_skuId': '100', 'name': '蓝色', 'specDesc': '颜色：蓝色',
                 'specId': 'spec-blue', '_skuImage': self.cdn + 'blue.png',
                 '_dimensions': {'height_cm': 3}},
                {'_skuId': '200', 'name': '红色', '_skuImage': self.cdn + 'red.png'},
            ],
            'images': [self.cdn + item for item in ('red.png', 'gallery.png', 'blue.png')],
            'detailImages': [self.cdn + 'size.png'],
        }
        self.sidecar = {
            'offer_id': '123', 'sku': '100', 'selection_reason': '已复核蓝色实物图',
            'assets': [{'id': 'blue', 'file': 'blue.png', 'role': 'sku',
                        'source_url': self.cdn + 'blue.png', 'caption': '蓝色实物'}],
            'observations': [{'id': 'color', 'kind': 'image', 'asset_id': 'blue',
                              'text': '蓝色', 'ru': 'Синий', 'fact_kind': 'appearance', 'key': 'color'}],
        }

    def ingest(self, raw=None, sku='100', **kwargs):
        return prepare_product(self.raw if raw is None else raw, sku, self.source, self.assets, **kwargs)

    def test_offline_sidecar_preserves_identity_sources_and_relative_decodable_asset(self):
        with patch('socket.getaddrinfo', side_effect=AssertionError('Offline replay used the network')):
            product = self.ingest(sku='spec-blue', evidence=self.sidecar)
        self.assertEqual(product['sku'], {'id': '100', 'name': '蓝色'})
        self.assertEqual(product['source_url'], self.offer)
        self.assertEqual(product['selection_reason'], '已复核蓝色实物图')
        self.assertEqual(len(product['assets']), 1)
        asset = product['assets'][0]
        self.assertEqual((asset['id'], asset['role'], asset['source']), ('blue', 'sku', self.cdn + 'blue.png'))
        self.assertFalse(Path(asset['path']).is_absolute())
        with Image.open(self.assets.parent / asset['path']) as img:
            img.load()
            self.assertEqual(img.size, (12, 9))
        by_id = {s['id']: s for s in product['sources']}
        self.assertEqual(by_id['color'], self.sidecar['observations'][0])
        self.assertIn('蓝色', by_id['sku']['text'])
        self.assertEqual(by_id['description']['text'], '材质：ABS')
        for token in ['25', 'height_cm']:
            self.assertTrue(any(token in item['text'] and item['kind'] == 'packaging' for item in by_id.values()))
        self.assertTrue(any(item.get('asset_id') == 'blue' and item['text'] == '蓝色实物' for item in by_id.values()))

    def test_batch_and_aliases_require_unique_selection(self):
        other = dict(self.raw, offerId='456')
        with self.assertRaises(ValueError):
            self.ingest([self.raw, other], evidence=self.sidecar)
        for selector in ('100', 'spec-blue', '蓝色'):
            with self.subTest(selector=selector):
                product = self.ingest([other, self.raw], selector, offer=123, evidence=self.sidecar)
                self.assertEqual(product['offer_id'], '123')
        for wrong in ('蓝', 'unknown', ''):
            with self.assertRaises(ValueError):
                self.ingest(sku=wrong, evidence=self.sidecar)
        self.raw['skuList'][1]['name'] = '蓝色'
        with self.assertRaises(ValueError):
            self.ingest(sku='蓝色', evidence=self.sidecar)
        with self.assertRaises(ValueError):
            self.ingest([self.raw, self.raw], offer='123', evidence=self.sidecar)

    def test_rejects_cross_offer_or_cross_sku_evidence(self):
        for updates in ({'offer_id': '456'}, {'sku': '200'}, {'sku': ''}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                self.ingest(evidence=dict(self.sidecar, **updates))

    def test_rejects_unsafe_sidecar_paths_ids_medias_and_unlinked_observations(self):
        (self.root / 'escaped.png').write_bytes(self.png)
        (self.source / 'link.png').symlink_to(self.root / 'escaped.png')
        (self.source / 'corrupt.png').write_bytes(b'<html>login</html>')
        for change in ({'file': '../escaped.png'}, {'file': 'link.png'}, {'file': 'corrupt.png'},
                       {'id': '../escape'}, {'role': 'hero'}, {'source_url': 'file:///private/image.png'}):
            sidecar = copy.deepcopy(self.sidecar)
            sidecar['assets'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.ingest(evidence=sidecar)
        for section in ('observations', 'assets'):
            sidecar = copy.deepcopy(self.sidecar)
            sidecar[section] *= 2
            with self.subTest(section=section), self.assertRaises(ValueError):
                self.ingest(evidence=sidecar)
        for change in ({'asset_id': 'unknown'}, {'id': 'sku'}):
            sidecar = copy.deepcopy(self.sidecar)
            sidecar['observations'][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.ingest(evidence=sidecar)

    def with_network(self, handler):
        transport = httpx.MockTransport(handler)
        client_class = httpx.Client
        self.enterContext(patch('httpx.Client', side_effect=lambda **kw: client_class(transport=transport, **kw)))
        self.enterContext(patch('socket.getaddrinfo', return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8', 443))]))

    def test_collector_images_keep_roles_and_exclude_known_other_variant_images(self):
        self.with_network(lambda request: httpx.Response(200, content=self.png))
        product = self.ingest()
        self.assertEqual([(a['role'], a['source']) for a in product['assets']], [
            ('sku', self.cdn + 'blue.png'), ('gallery', self.cdn + 'gallery.png'),
            ('evidence', self.cdn + 'size.png')])
        self.assertIn('蓝色', product['selection_reason'])
        for asset in product['assets']:
            with Image.open(self.assets.parent / asset['path']) as img:
                self.assertEqual(img.size, (12, 9))

    def test_rejects_unrelated_redirect_host_before_sending_second_request(self):
        urls = []
        def redirect(request):
            urls.append(str(request.url))
            return httpx.Response(302, headers={'location': 'https://unrelated.example/other'})
        self.with_network(redirect)
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual(len(urls), 1)

    def test_rejects_private_addresses_and_bad_media_before_persisting(self):
        self.with_network(lambda request: httpx.Response(200, content=b'not an image'))
        with self.assertRaises(ValueError):
            self.ingest()
        with patch('socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('127.0.0.1', 443))]):
            with self.assertRaisesRegex(ValueError, 'public|private'):
                self.ingest()
        self.assertFalse(list(self.assets.rglob('*.*')))

    def test_external_reference_preserves_genuine_source(self):
        self.raw['sourceUrl'] = 'https://example.org/items/box'
        self.raw['offerId'] = 'local-box'
        product = self.ingest(evidence=dict(self.sidecar, offer_id='local-box'))
        self.assertEqual(product['source_url'], 'https://example.org/items/box')
        del self.raw['sourceUrl']
        with self.assertRaises(ValueError):
            self.ingest(evidence=dict(self.sidecar, offer_id='local-box'))

    def test_a_1688_offer_url_must_identify_the_selected_offer(self):
        self.raw['sourceUrl'] = 'https://detail.1688.com/offer/456.html'
        with self.assertRaises(ValueError):
            self.ingest(evidence=self.sidecar)

    def test_download_checks_declared_size_and_public_unicast(self):
        self.with_network(lambda request: httpx.Response(200, content=self.png,
                                                         headers={'Content-Length': str(100 * 1024 * 1024)}))
        with self.assertRaisesRegex(ValueError, 'size'):
            self.ingest()
        with patch('socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('224.0.1.1', 443))]):
            with self.assertRaisesRegex(ValueError, 'public'):
                self.ingest()

    def test_genuine_export_without_description_or_sidecar_can_select_id_alias(self):
        self.with_network(lambda request: httpx.Response(200, content=self.png))
        for field in ('skuId', 'id', 'specId'):
            with self.subTest(field=field):
                raw = dict(self.raw, skuList=[{field: 77, 'name': 'Blue', '_skuImage': self.cdn + 'blue.png'}])
                del raw['description']
                product = self.ingest(raw, sku='77')
                self.assertEqual(product['sku'], {'id': '77', 'name': 'Blue'})
                self.assertFalse(any(s['id'] == 'description' for s in product['sources']))

    def test_single_variant_primary_gallery_can_supply_a_product_photo(self):
        self.with_network(lambda request: httpx.Response(200, content=self.png))
        self.raw.update(skuList=[{'name': '蓝色', 'id': '100'}], images=[self.cdn + 'main.png', self.cdn + 'extra.png'])
        product = self.ingest()
        self.assertEqual([a['role'] for a in product['assets']], ['product', 'gallery', 'evidence'])
        self.assertEqual(product['assets'][0]['source'], self.cdn + 'main.png')

    def test_local_specs_sheet_can_be_retained_for_evidence(self):
        self.sidecar['assets'][0]['role'] = 'evidence'
        product = self.ingest(evidence=self.sidecar)
        self.assertEqual(product['assets'][0]['role'], 'evidence')

    def test_selected_sku_role_cannot_use_a_generic_image_even_with_an_explanation(self):
        self.sidecar['assets'][0].update(source_url=self.cdn + 'gallery.png', provenance_note='Supplier screenshot')
        with self.assertRaisesRegex(ValueError, 'SKU'):
            self.ingest(evidence=self.sidecar)

    def test_supplemental_image_needs_retraceable_external_provenance(self):
        self.sidecar['assets'][0].update(role='detail', source_url='https://example.org/reviewed-crop.png')
        with self.assertRaisesRegex(ValueError, 'provenance'):
            self.ingest(evidence=self.sidecar)
        note = 'Supplier supplement, page 2 of the Blue variant product sheet, reviewed 2026-11-29.'
        self.sidecar['assets'][0]['provenance_note'] = note
        product = self.ingest(evidence=self.sidecar)
        self.assertEqual(product['assets'][0]['provenance_note'], note)
