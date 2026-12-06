"""Import a collector export, select one variant, and preserve its evidence."""

import hashlib
import io
import ipaddress
import json
import re
import socket
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from .storage import write_bytes
from .tracing import timing_span


_MAX_BYTES = 24 * 1024 * 1024
_MAX_PIXELS = 36_000_000
_FORMATS = {'JPEG': 'jpg', 'PNG': 'png', 'WEBP': 'webp', 'GIF': 'gif', 'AVIF': 'avif'}
_SKU_IDS = ('_skuId', 'skuId', 'id', 'specId')


def _text(value):
    if value is None or isinstance(value, bool):
        return ''
    return str(value).strip() if isinstance(value, (str, int)) else ''


def _required(value, label):
    value = _text(value)
    if not value:
        raise ValueError(f'Missing {label}')
    return value


def _rows(value, label):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError(f'{label} must be an array of objects')
    return value


def _select_sku(rows, selector):
    selector = _required(selector, 'SKU selector')
    matches = [row for row in rows if any(_text(row.get(k)) == selector for k in (*_SKU_IDS, 'name'))]
    if len(matches) != 1:
        raise ValueError(f'SKU {selector!r} matched {len(matches)} variants; supply one unique ID or name')
    return matches[0]


def _web_url(value):
    url = _required(value, 'source URL')
    parts = urlsplit(url)
    if (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None
            or parts.password is not None or '\\' in url or any(c.isspace() or ord(c) < 32 for c in url)):
        raise ValueError(f'Expected an HTTP(S) source URL: {url!r}')
    return url


@timing_span("product.download")
def _download(url, source_url):
    origin = httpx.URL(source_url)
    current = httpx.URL(_web_url(url))
    deadline = time.monotonic() + 45
    with httpx.Client(timeout=httpx.Timeout(12.0), follow_redirects=False, trust_env=False) as client:
        for _ in range(5):
            host = current.host
            same_origin = (current.scheme, host, current.port) == (origin.scheme, origin.host, origin.port)
            collector_cdn = host.endswith('.alicdn.com') or host == 'itemcdn.tmall.com'
            if not same_origin and not (collector_cdn and current.port is None):
                raise ValueError(f'Image host outside the product origin or collector CDN: {host}')
            port = current.port or (443 if current.scheme == 'https' else 80)
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            public_ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
            if not public_ips or any(not addr.is_global or addr.is_multicast for addr in public_ips):
                raise ValueError(f'Image host must resolve to public addresses: {host}')
            # Connect to the checked address, retaining the original HTTP and TLS identity.
            target = current.copy_with(host=str(public_ips[0]))
            headers = {'Host': current.netloc.decode('ascii'), 'Accept-Encoding': 'identity'}
            with client.stream('GET', target, headers=headers,
                               extensions={'sni_hostname': host}) as response:
                if response.is_redirect:
                    location = response.headers.get('location')
                    if not location:
                        raise ValueError('Image redirect omitted its location')
                    current = httpx.URL(_web_url(urljoin(str(current), location)))
                    continue
                response.raise_for_status()
                if int(response.headers.get('content-length', '0')) > _MAX_BYTES:
                    raise ValueError(f'Image exceeds size limit: {url}')
                if response.headers.get('content-encoding', 'identity').lower() != 'identity':
                    raise ValueError(f'Image server ignored the requested identity encoding: {url}')
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > _MAX_BYTES or time.monotonic() > deadline:
                        raise ValueError(f'Image download exceeded its size or time limit: {url}')
                    data.extend(chunk)
                return bytes(data)
    raise ValueError(f'Too many redirects fetching {url}')


@timing_span("product.decode_store")
def _store_image(data, asset_dir, asset_id):
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in _FORMATS or image.width * image.height > _MAX_PIXELS:
                raise ValueError(f'Unsupported or oversized image: {asset_id}')
            suffix = _FORMATS[image.format]
            image.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
    except (UnidentifiedImageError, OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(f'Cannot decode asset {asset_id}') from exc
    digest = hashlib.sha256(data).hexdigest()[:16]
    target = asset_dir / f'{asset_id}-{digest}.{suffix}'
    write_bytes(target, data)
    return str(target.relative_to(asset_dir.parent))


def _collector_images(product, sku, variants):
    def sku_image(row):
        return _text(row.get('_skuImage')) or _text(row.get('imageUrl'))

    selected = sku_image(sku)
    excluded = {sku_image(row) for row in variants if row is not sku}
    images = []
    if selected:
        images.append({'id': 'sku-image', 'role': 'sku', 'source': _web_url(selected)})
    seen = excluded | {selected}
    for field, role, limit in [('images', 'gallery', 20), ('detailImages', 'evidence', 30)]:
        urls = product.get(field) or []
        if not isinstance(urls, list) or len(urls) > limit:
            raise ValueError(f'{field} must be a list with at most {limit} URLs')
        for index, url in enumerate(urls, start=1):
            url = _web_url(url)
            if url not in seen:
                image_role = 'product' if field == 'images' and len(variants) == 1 and not images else role
                images.append({'id': f'{role}-{index}', 'role': image_role, 'source': url})
                seen.add(url)
    return images


def _local_images(entries, source_dir, variants, sku, original_images):
    source_dir = source_dir.resolve()
    assets = []
    used_ids = set()
    used_files = set()
    selected_url = sku.get('_skuImage') or sku.get('imageUrl')
    other_urls = {row.get('_skuImage') or row.get('imageUrl') for row in variants if row is not sku}
    other_urls.discard(selected_url)
    original_urls = {image['source'] for image in original_images}
    for entry in entries:
        asset_id = _required(entry.get('id'), 'asset id')
        role = entry.get('role')
        if not re.fullmatch(r'[\w-][\w.-]{0,119}', asset_id) or asset_id.casefold() in used_ids:
            raise ValueError(f'Invalid or duplicate asset id: {asset_id}')
        if role not in ('sku', 'product', 'detail', 'scene', 'evidence'):
            raise ValueError(f'Unknown evidence asset role: {role}')
        rel = Path(_required(entry.get('file'), 'asset file'))
        file = (source_dir / rel).resolve()
        if rel.is_absolute() or '..' in rel.parts or not file.is_relative_to(source_dir) or not file.is_file():
            raise ValueError(f'Invalid local evidence file: {rel}')
        if file in used_files or file.stat().st_size > _MAX_BYTES:
            raise ValueError(f'Duplicate or oversized local evidence file: {rel}')
        original = _web_url(entry.get('source_url'))
        if original in other_urls or (role == 'sku' and selected_url and original != selected_url):
            raise ValueError(f'{asset_id} does not cite the selected SKU photograph')
        note = _text(entry.get('provenance_note'))
        if original not in original_urls and not note:
            raise ValueError(f'{asset_id} source URL is absent from the collector; supply a provenance_note')
        used_ids.add(asset_id.casefold())
        used_files.add(file)
        assets.append({'id': asset_id, 'role': role, 'source': original, 'file': file,
                       'caption': _text(entry.get('caption')), 'provenance_note': note})
    return assets


def _sources(product, sku, assets, observations):
    specs = list(dict.fromkeys(filter(None, (_text(sku.get('name')), _text(sku.get('specDesc'))))))
    sources = [{'id': 'sku', 'kind': 'text', 'text': ' / '.join(specs)},
               {'id': 'title', 'kind': 'text', 'text': _required(product.get('productName'), 'productName')}]
    if description := _text(product.get('description')):
        sources.append({'id': 'description', 'kind': 'text', 'text': description})
    for owner, fields, prefix in [(product, ('packageSize', 'packageDimensions', 'weight_g'), 'offer'),
                                  (sku, ('_dimensions', '_weight_g', '_weight_kg'), 'sku')]:
        for field in fields:
            value = owner.get(field)
            if value is not None and value != '':
                value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                sources.append({'id': f'{prefix}-{field}', 'kind': 'packaging', 'text': f'{field}: {value}'})
    for asset in assets:
        sources.append({'id': f'image-{asset["id"]}', 'kind': 'image', 'asset_id': asset['id'],
                        'text': asset.get('caption') or f'{asset["role"]} image: {asset["source"]}'})
    source_ids = {item['id'] for item in sources}
    asset_ids = {asset['id'] for asset in assets}
    for observation in observations:
        source_id = _required(observation.get('id'), 'observation id')
        kind = observation.get('kind')
        asset_id = observation.get('asset_id')
        if source_id in source_ids or kind not in ('text', 'image', 'packaging'):
            raise ValueError(f'Duplicate observation id or unknown kind: {source_id}')
        if (asset_id is not None or kind == 'image') and asset_id not in asset_ids:
            raise ValueError(f'Observation {source_id} needs a valid asset_id')
        row = {'id': source_id, 'kind': kind, 'text': _required(observation.get('text'), 'observation text')}
        for key in ('asset_id', 'ru', 'fact_kind', 'key'):
            if value := _text(observation.get(key)):
                row[key] = value
        sources.append(row)
        source_ids.add(source_id)
    return sources


def prepare_product(raw, sku, source_dir: Path, asset_dir: Path, *, offer=None, evidence=None):
    """Select an exact collector offer/SKU and cache decodable images for downstream steps."""
    products = _rows(raw if isinstance(raw, list) else [raw], 'collector export')
    if offer is not None:
        products = [p for p in products if _text(p.get('offerId')) == _text(offer)]
    if len(products) != 1:
        raise ValueError('Supply one unique offer ID for a batch export')
    product = products[0]
    offer_id = _required(product.get('offerId'), 'offerId')
    source_url = _web_url(product.get('sourceUrl'))
    original = urlsplit(source_url)
    if original.hostname == 'detail.1688.com' and original.path != f'/offer/{offer_id}.html':
        raise ValueError('1688 source URL must identify the selected offer')
    variants = _rows(product.get('skuList'), 'skuList')
    chosen = _select_sku(variants, sku)
    name = _required(chosen.get('name'), 'SKU name')
    sku_id = next((_text(chosen[key]) for key in _SKU_IDS if _text(chosen.get(key))), name)
    if evidence is not None:
        if not isinstance(evidence, dict) or _text(evidence.get('offer_id')) != offer_id:
            raise ValueError('Evidence offer_id must match the selected product')
        if _select_sku(variants, evidence.get('sku')) is not chosen:
            raise ValueError('Evidence SKU must match the selected variant')
    evidence = evidence or {}
    local = _rows(evidence.get('assets', []), 'evidence assets')
    images = _collector_images(product, chosen, variants)
    if local:
        images = _local_images(local, Path(source_dir), variants, chosen, images)
    sources = _sources(product, chosen, images, _rows(evidence.get('observations', []), 'observations'))
    assets = []
    for image in images:
        if 'file' in image:
            data = image['file'].read_bytes()
        else:
            try:
                data = _download(image['source'], source_url)
            except (OSError, httpx.HTTPError) as exc:
                raise ValueError(f'Unable to fetch image {image["source"]}: {exc}') from exc
        path = _store_image(data, Path(asset_dir), image['id'])
        asset = {'id': image['id'], 'role': image['role'], 'source': image['source'], 'path': path}
        if image.get('provenance_note'):
            asset['provenance_note'] = image['provenance_note']
        assets.append(asset)
    return {'offer_id': offer_id, 'source_url': source_url, 'title': _text(product.get('productName')),
            'sku': {'id': sku_id, 'name': name},
            'selection_reason': _text(evidence.get('selection_reason')) or f'按输入的规格精确匹配 SKU {sku_id}（{name}）。',
            'assets': assets, 'sources': sources}
