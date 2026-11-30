import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from pipeline.render import render_card


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / 'photo.png'
        im = Image.new('RGBA', (300, 180), (0, 0, 0, 0))
        draw = ImageDraw.Draw(im)
        draw.rectangle((20, 15, 279, 164), fill='#238696')
        draw.rectangle((30, 25, 43, 38), fill='#ec0000')
        draw.rectangle((250, 140, 263, 153), fill='#0000ec')
        im.save(self.source)
        self.target = self.root / 'nested' / 'card.png'
        self.card = {'kind': 'hero', 'title': 'Игральные карты', 'lines': ['Красная рубашка', 'Одна колода']}

    def test_local_photo_is_complete_proportional_and_not_tinted(self):
        qa = render_card(self.card, self.source, self.target)
        self.assertEqual((qa['width'], qa['height'], qa['text_fits']), (900, 1200, True))
        with Image.open(self.target) as result:
            result.load()
            self.assertEqual((result.format, result.mode, result.size), ('PNG', 'RGB', (900, 1200)))
            x0, y0, x1, y1 = qa['photo_box']
            self.assertAlmostEqual((x1 - x0) / (y1 - y0), 300 / 180, places=2)
            for sx, sy, color in [(36, 31, (236, 0, 0)), (256, 146, (0, 0, 236))]:
                self.assertEqual(result.getpixel((x0 + (x1-x0)*sx//300, y0 + (y1-y0)*sy//180)), color)
            self.assertNotEqual(result.getpixel((x0+4, y0+4)), (0, 0, 0))

    def test_six_roles_use_all_requested_copy_and_each_line_contains_visible_glyphs(self):
        images = set()
        for kind in ('hero', 'detail', 'benefit', 'function', 'dimensions', 'scene'):
            with self.subTest(kind=kind):
                card = dict(self.card, kind=kind, title='Размеры' if kind == 'dimensions' else 'Детали',
                            lines=['Размер карты — 88 × 63 мм'] if kind == 'dimensions' else ['Красная рубашка'])
                qa = render_card(card, self.source, self.target)
                self.assertEqual(' '.join(r['text'] for r in qa['text_runs']), ' '.join([card['title'], *card['lines']]))
                with Image.open(self.target) as result:
                    images.add(result.tobytes())
                    for run in qa['text_runs']:
                        box = run['box']
                        self.assertTrue(0 <= box[0] < box[2] <= 900 and 0 <= box[1] < box[3] <= 1200)
                        extrema = result.crop(box).getextrema()
                        self.assertGreater(max(high-low for low, high in extrema), 60)
        self.assertGreaterEqual(len(images), 4)

    def test_long_cyrillic_copy_and_unbroken_word_wrap_without_truncation(self):
        token = 'сверхпродолжительноевыразительноесловосочетание'
        card = dict(self.card, title='Игральные карты с красной рубашкой для домашней коллекции',
                    lines=[token, 'Покрытие с мягкой матовой фактурой и крупными символами'])
        qa = render_card(card, self.source, self.target)
        found = ''.join(r['text'].replace(' ', '') for r in qa['text_runs'])
        self.assertEqual(found, ''.join([card['title'], *card['lines']]).replace(' ', ''))
        self.assertTrue(qa['text_fits'])
        self.assertGreater(len(qa['text_runs']), 3)
        self.assertGreaterEqual(min(r['font_size'] for r in qa['text_runs']), 24)
        before = self.target.read_bytes()
        render_card(card, self.source, self.target)
        self.assertEqual(self.target.read_bytes(), before)

    def test_cloud_photo_stays_visible_and_lower_panel_carries_cyrillic(self):
        self.source = self.root / 'scene.png'
        Image.new('RGB', (900, 1200), '#365693').save(self.source)
        qa = render_card(self.card, self.source, self.target, cloud=True)
        with Image.open(self.target) as result:
            self.assertEqual(result.getpixel((15, 30)), (54, 86, 147))
            self.assertTrue(all(r['box'][1] > 600 for r in qa['text_runs']))
            self.assertTrue(qa['text_fits'])
            self.assertNotEqual(result.getpixel((10, 1190)), (54, 86, 147))

    def test_excessive_copy_and_invalid_explicit_font_fail_visibly(self):
        with self.assertRaisesRegex(ValueError, 'fit|long'):
            render_card(dict(self.card, lines=['Много подробного описания ' * 160]), self.source, self.target)
        self.assertFalse(self.target.exists())
        with patch.dict(os.environ, {'OZON_FONT': str(self.root / 'missing.ttf')}):
            with self.assertRaisesRegex(ValueError, 'OZON_FONT'):
                render_card(self.card, self.source, self.target)

    def test_card_schematic_scales_to_quoted_sides_and_stays_separate_from_product_photo(self):
        card = dict(self.card, kind='dimensions', title='Размеры', lines=['Размер одной карты — 88 × 63 мм'])
        qa = render_card(card, self.source, self.target)
        diagram = qa.get('schematic')
        self.assertIsNotNone(diagram)
        self.assertEqual((diagram['width_label'], diagram['height_label']), ('63 мм', '88 мм'))
        x1, y1, x2, y2 = diagram['outline_box']
        self.assertAlmostEqual((x2-x1)/(y2-y1), 63/88, delta=0.01)
        self.assertGreater(y1, qa['photo_box'][3])
        with Image.open(self.target) as result:
            self.assertNotEqual(result.getpixel((x1, (y1+y2)//2)), result.getpixel(((x1+x2)//2, (y1+y2)//2)))
        for other in ['Диаметр мяча — 88 мм', 'Размер коробки — 88 × 63 мм']:
            self.assertIsNone(render_card(dict(card, lines=[other]), self.source, self.target).get('schematic'))

    def test_short_hero_title_can_use_one_line_without_stranding_its_brand(self):
        qa = render_card(dict(self.card, title='Игральные карты WPT'), self.source, self.target)
        self.assertEqual(qa['text_runs'][0]['text'], 'Игральные карты WPT')

    def test_dimension_values_keep_both_axes_and_unit_together(self):
        card = dict(self.card, kind='dimensions', title='Размеры', lines=['Размер карты — 88 × 63 мм'])
        qa = render_card(card, self.source, self.target)
        self.assertTrue(any('88 × 63 мм' in row['text'] for row in qa['text_runs']))

    def test_cloud_dimension_photo_keeps_its_bottom_edge_above_the_caption(self):
        photo = Image.new('RGB', (900, 1200), '#327689')
        ImageDraw.Draw(photo).rectangle((290, 1120, 600, 1180), fill='#c83228')
        photo.save(self.source)
        card = dict(self.card, kind='dimensions', title='Размеры', lines=['Размер карты — 88 × 63 мм'])
        qa = render_card(card, self.source, self.target, cloud=True)
        x0, y0, x1, y1 = qa['photo_box']
        self.assertLessEqual(y1, qa['panel_box'][1])
        self.assertTrue(any('88 × 63 мм' in row['text'] for row in qa['text_runs']))
        with Image.open(self.target) as result:
            self.assertEqual(result.getpixel(((x0 + x1)//2, y0 + (y1-y0)*1150//1200)), (200, 50, 40))

    def test_review_layout_insets_the_whole_photo_and_preserves_dimension_copy(self):
        card = dict(self.card, kind='dimensions', title='Размеры', lines=['Размер карты — 88 × 63 мм'])
        render_card(card, self.source, self.target)
        original = self.target.read_bytes()
        qa = render_card(card, self.source, self.target, review_layout=True)
        corrected = self.target.read_bytes()
        self.assertNotEqual(original, corrected)
        x0, y0, x1, y1 = qa['photo_box']
        self.assertTrue(0 < x0 < x1 < 900 and 0 < y0 < y1 < qa['panel_box'][1])
        self.assertAlmostEqual((x1-x0)/(y1-y0), 300/180, places=2)
        self.assertTrue(qa['text_fits'])
        self.assertEqual(' '.join(r['text'] for r in qa['text_runs']), 'Размеры Размер карты — 88 × 63 мм')
        self.assertEqual(qa['schematic']['width_label'], '63 мм')
        self.assertEqual(qa['schematic']['height_label'], '88 мм')
        with Image.open(self.target) as result:
            for sx, sy, color in [(36, 31, (236, 0, 0)), (256, 146, (0, 0, 236))]:
                self.assertEqual(result.getpixel((x0 + (x1-x0)*sx//300, y0 + (y1-y0)*sy//180)), color)
            for run in qa['text_runs']:
                darkest, lightest = result.crop(run['box']).convert('L').getextrema()
                self.assertGreater(lightest - darkest, 180)
        render_card(card, self.source, self.target, review_layout=True)
        self.assertEqual(self.target.read_bytes(), corrected)
