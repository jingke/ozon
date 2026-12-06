"""Typeset exact reviewed Russian copy over source or generated product photography."""

from functools import lru_cache
import io
import os
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .storage import write_bytes
from .tracing import annotate, timing_span


WIDTH, HEIGHT = 900, 1200
MARGIN = 58
# Caption position, paper, headline, secondary text and rule.
STYLES = {
    'hero':       ('bottom', '#172D34', '#FFF9EC', '#DEAFA1', '#DE8E76'),
    'detail':     ('top',    '#F8F4EA', '#1D3236', '#36565B', '#B4453E'),
    'benefit':    ('bottom', '#174C50', '#FFF9EC', '#D1E6DC', '#EDBFA0'),
    'function':   ('top',    '#E8F0EA', '#162F34', '#234E50', '#267669'),
    'dimensions': ('bottom', '#F5F1E7', '#263941', '#8B3939', '#A84541'),
    'scene':      ('bottom', '#3B292B', '#FFF6EA', '#E7CBC1', '#D9A085'),
}


def _font_path(style):
    override = os.environ.get('OZON_FONT')
    if override:
        if Path(override).is_file():
            return override
        raise ValueError(f'OZON_FONT file does not exist: {override}')
    mac = Path('/System/Library/Fonts/Supplemental')
    linux = Path('/usr/share/fonts/truetype')
    windows = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts'
    options = {
        'display': (mac / 'Georgia Bold.ttf', linux / 'dejavu/DejaVuSerif-Bold.ttf',
                    linux / 'liberation2/LiberationSerif-Bold.ttf', windows / 'georgiab.ttf'),
        'bold': (mac / 'Arial Bold.ttf', linux / 'dejavu/DejaVuSans-Bold.ttf',
                 linux / 'liberation2/LiberationSans-Bold.ttf', windows / 'arialbd.ttf'),
        'regular': (mac / 'Arial.ttf', linux / 'dejavu/DejaVuSans.ttf',
                    linux / 'liberation2/LiberationSans-Regular.ttf', windows / 'arial.ttf'),
    }
    for path in options[style]:
        if path.is_file():
            return str(path)
    if style == 'display':
        return _font_path('bold')
    raise ValueError('Install a Cyrillic TrueType font or specify its path in OZON_FONT')


@lru_cache(maxsize=96)
def _font(path, size):
    try:
        font = ImageFont.truetype(path, size=size)
    except OSError as exc:
        raise ValueError(f'Cannot load font {path}; check OZON_FONT') from exc
    if bytes(font.getmask('Ж')) == bytes(font.getmask('Я')):
        raise ValueError(f'Font lacks Cyrillic glyphs: {path}; check OZON_FONT')
    return font


def _wrapped(text, font, width):
    """Wrap at word boundaries and split a single overlong token losslessly."""
    lines = []
    current = ''
    number = r'\d+(?:[.,]\d+)?'
    measurement = rf'{number}(?:\s*[×хx]\s*{number})*\s+(?:мм|см|м|кг|г|мл|л)\b'
    for word in re.findall(rf'{measurement}|\S+', text):
        proposal = f'{current} {word}' if current else word
        if font.getlength(proposal) <= width:
            current = proposal
            continue
        if current:
            lines.append(current)
        current = ''
        for char in word:
            if current and font.getlength(current + char) > width:
                lines.append(current)
                current = ''
            current += char
    if current:
        lines.append(current)
    return lines


def _typography(title, lines, kind, max_width):
    heading = _font_path('display' if kind == 'hero' else 'bold')
    body = _font_path('bold' if kind == 'dimensions' else 'regular')
    start = 66 if kind == 'hero' else 60
    body_start = 43 if kind == 'dimensions' else 37
    # Keep a short title and its final brand on one line when a small size adjustment suffices.
    natural_width = _font(heading, start).getlength(title)
    if max_width < natural_width <= max_width * 1.22:
        start = int(start * max_width / natural_width)
    for step in range(21):
        heading_font = _font(heading, max(38, start - 2 * step))
        body_font = _font(body, max(25, body_start - step))
        runs = []
        y = 0
        for index, paragraph in enumerate([title, *lines]):
            font = body_font if index else heading_font
            if index == 1:
                y += 12
            for row in _wrapped(paragraph, font, max_width):
                runs.append((row, font, y, index))
                y += round(font.size * 1.23)
            if index:
                y += 5
        if y <= 420:
            return runs, y
    raise ValueError('Russian copy does not fit at a readable size. Shorten the card copy.')


def _card_measurement(lines):
    for line in lines:
        match = re.search(r'\bразмер(?:ы)?\s+(?:одной\s+)?карты\s*[—–:-]?\s*'
                          r'(\d+(?:[.,]\d+)?)\s*[×хx]\s*(\d+(?:[.,]\d+)?)\s*(мм|см)\b', line, re.I)
        if match:
            short, long = sorted(match.group(1, 2), key=lambda value: float(value.replace(',', '.')))
            a, b = (float(value.replace(',', '.')) for value in (short, long))
            if a > 0 and b > 0 and 0.4 <= a / b <= 1:
                return short, long, match[3], a / b
    return None


def _draw_measurement(draw, measurement, panel_y, panel_height, ink):
    short, long, unit, ratio = measurement
    width_label, height_label = f'{short} {unit}', f'{long} {unit}'
    font = _font(_font_path('regular'), 24)
    height = 158
    # Reserve room for the vertical scale's label in the same panel.
    x0 = 615
    y0 = panel_y + (panel_height - height - 55) // 2
    x1, y1 = x0 + round(height * ratio), y0 + height
    if x1 + 24 + font.getlength(height_label) >= WIDTH - 8:
        return None
    draw.rounded_rectangle((x0, y0, x1, y1), radius=8, outline=ink, width=3)
    draw.line((x0, y1 + 14, x1, y1 + 14), fill=ink, width=2)
    draw.line((x1 + 14, y0, x1 + 14, y1), fill=ink, width=2)
    for x in (x0, x1):
        draw.line((x, y1 + 8, x, y1 + 20), fill=ink, width=2)
    for y in (y0, y1):
        draw.line((x1 + 8, y, x1 + 20, y), fill=ink, width=2)
    draw.text(((x0 + x1)//2, y1 + 24), width_label, font=font, fill=ink, anchor='mt')
    draw.text((x1 + 24, (y0 + y1)//2), height_label, font=font, fill=ink, anchor='lm')
    return {'outline_box': [x0, y0, x1, y1], 'width_label': width_label, 'height_label': height_label}


def _photo(source, size):
    with Image.open(source) as opened:
        image = ImageOps.exif_transpose(opened).convert('RGBA')
    # A median edge sample extends the backdrop on unusually wide or tall assets.
    corners = [image.getpixel((x, y)) for x in (0, image.width - 1) for y in (0, image.height - 1)]
    opaque = [pixel for pixel in corners if pixel[3] == 255]
    color = tuple(sorted(px[i] for px in opaque)[len(opaque)//2] for i in range(3)) if opaque else '#F6F4EE'
    return ImageOps.contain(image, size, Image.Resampling.LANCZOS), color


@timing_span("render.typeset")
def render_card(card: dict, image_path: Path, target: Path, *, cloud=False, review_layout=False) -> dict:
    """Render one 3:4 PNG and report its image bounds and measured glyph bounds in pixels."""
    kind = card.get('kind')
    annotate(metadata={"kind": kind, "card_kind": kind})
    if kind not in STYLES:
        raise ValueError(f'Unknown card kind: {kind}')
    title, lines = card.get('title'), card.get('lines', [])
    if not isinstance(title, str) or not title.strip() or not isinstance(lines, list):
        raise ValueError('Card requires a title and a list of copy lines')
    if any(not isinstance(line, str) or not line.strip() for line in lines):
        raise ValueError('Each copy line must contain text')
    if sum(map(len, [title, *lines])) > 1600:
        raise ValueError('Copy is too long for one product card')
    measurement = _card_measurement(lines) if kind == 'dimensions' else None
    text_width = 510 if measurement else WIDTH - 2 * MARGIN - 4
    runs, text_height = _typography(title, lines, kind, text_width)
    position, paper, ink, secondary, accent = STYLES[kind]
    if review_layout:
        position, paper, ink, secondary, accent = 'bottom', '#FFFFFF', '#101820', '#253139', '#101820'
    panel_height = max(325 if measurement else 250, text_height + 100)
    bottom = cloud or position == 'bottom'
    panel_y = HEIGHT - panel_height if bottom else 0
    picture_size = WIDTH, HEIGHT - panel_height
    picture_y = 0 if bottom else panel_height
    inset = MARGIN if review_layout else 0
    photo, matte = _photo(image_path, (picture_size[0] - 2 * inset, picture_size[1] - 2 * inset))
    canvas = Image.new('RGB', (WIDTH, HEIGHT), matte)
    px = (WIDTH - photo.width) // 2
    py = picture_y + (picture_size[1] - photo.height) // 2
    canvas.paste(photo, (px, py), photo)
    photo_box = [px, py, px + photo.width, py + photo.height]
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, panel_y, WIDTH, panel_y + panel_height - 1), fill=paper)
    text_y = panel_y + (panel_height - text_height) // 2 + 8
    rule_y = text_y - 21
    draw.rectangle((MARGIN, rule_y, MARGIN + 62, rule_y + 4), fill=accent)
    report = []
    for row, font, offset, index in runs:
        xy = MARGIN, text_y + offset
        draw.text(xy, row, font=font, fill=secondary if index else ink, anchor='lt')
        box = list(draw.textbbox(xy, row, font=font, anchor='lt'))
        report.append({'text': row, 'font_size': font.size, 'box': box})
    fits = all(0 <= a < c <= WIDTH and panel_y <= b < d <= panel_y + panel_height
               for a, b, c, d in (run['box'] for run in report))
    if not fits:
        raise ValueError('Rendered text does not fit the caption area')
    schematic = _draw_measurement(draw, measurement, panel_y, panel_height, ink) if measurement else None
    png = io.BytesIO()
    canvas.save(png, format='PNG', compress_level=7)
    write_bytes(Path(target), png.getvalue())
    return {'width': WIDTH, 'height': HEIGHT, 'text_fits': fits, 'photo_box': photo_box,
            'panel_box': [0, panel_y, WIDTH, panel_y + panel_height], 'text_runs': report,
            'schematic': schematic}
