"""Synthetic coverage for the gallery and transaction parties."""
from copy import deepcopy
from io import BytesIO
import unittest

import test_investor_pdf as sample

if sample.HAS_PDF:
    from PIL import Image
    from pypdf import PdfReader
    from investor_gallery import expected_links, expected_photos, render, template, validate
    from investor_pdf import InvestorPages, content_image
    from render_report import ReportError, load_assets, validate_images


@unittest.skipUnless(sample.HAS_PDF, 'PDF dependencies are not installed')
class GalleryTests(unittest.TestCase):
    def setUp(self):
        self.case = sample.InvestorPdfTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.data = self.case.prepare()
        self.review = template()
        self.gallery = self.review['gallery']
        self.parties = self.review['parties']
        prop = self.data['properties'][0]
        prop['name'] = 'Учебное помещение'
        prop['fields'].update(area=self.case.fact(100, 'м²'), pledge_value=self.case.fact(3000000, '₽'))
        prop['photos'] = []
        self.data['sources'][0]['url'] = 'https://yandex.ru/maps/'
        for index, dims in enumerate(((710, 235), (400,300), (300,400), (300,400), (400,300), (300,400), (300,400))):
            name = f'synthetic-{index}.png'
            Image.new('RGB', dims, (index*30, 120, 10)).save(self.case.base/name)
            prop['photos'].append({'path':name, 'kind':'render' if index == 0 else 'photo',
                                   'caption':'Проверочное изображение', 'sources':['D01']})
        self.gallery.update(address='Учебный адрес', subtitle='Площадь и залоговая стоимость',
                            rights='Права установлены по выписке.', note='Нужен ремонт.',
                            map={'property_id': prop['id'], 'photo_index': 0, 'source_id': 'D01'},
                            groups=[{'title': f'Помещение {i}', 'photos':[
                                {'property_id': prop['id'], 'photo_index': index} for index in range(i*3-2, i*3+1)]}
                                for i in (1, 2)])
        from investor_gallery import CHECKS
        self.parties.update(activity='Учебная сделка.', related_note='Связь подтверждена.',
                            related_bfo=[dict(name='ООО Учебное',inn='0000000000',relation='Связь подтверждена',
                                              year=int(self.data['as_of'][:4])-1,source_id='D01',revenue=0,
                                              net_profit=-40000,assets=5000000,equity=None)],
                            checks={key:dict(result='Учебный результат.',source='D01',status='clear',label='Нет совпадений')
                                    for key in CHECKS})
        validate_images(self.data, self.case.base)

    def pages(self):
        p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        p.report24 = True
        p.gaps = []
        render(p, self.review)
        p.end()
        self.assertEqual([entry['key'] for entry in p.pages], ['album','parties'])
        return [PdfReader(BytesIO(entry['data'])).pages[0] for entry in p.pages]

    def test_map_photo_and_parties(self):
        self.assertEqual(validate(self.review, self.data), [])
        album, parties = self.pages()
        a, b = [sample.words(page.extract_text()) for page in (album, parties)]
        self.assertIn('Учебный адрес', a)
        self.assertIn('3 млн ₽', a)
        self.assertIn('Права установлены', a)
        self.assertIn('© Яндекс', a)
        self.assertIn('Проверочное изображение', a)
        self.assertEqual(len(album.images), 7)
        self.assertEqual(len(expected_photos(self.data,self.review)), 7)
        self.assertEqual(expected_links(self.data,self.review), [self.data['sources'][0]['url']])
        self.assertEqual(album['/Annots'][0].get_object()['/A']['/URI'], self.data['sources'][0]['url'])
        self.assertIn('Кто отвечает по займам', b)
        self.assertIn('ООО Учебное', b)
        self.assertNotIn('Не указан', b)
        self.assertIn('Нет совпадений', b)
        self.assertIn('0', b)

    def test_alternate_objects_and_missing_map(self):
        original = self.data['properties'][0]
        second = deepcopy(original)
        second.update(id='another-object', name='Другое помещение', photos=[])
        self.data['properties'].append(second)
        self.gallery['map'] = None
        self.gallery['groups'] = self.gallery['groups'][:1]
        album, _ = self.pages()
        self.assertIn('Другое помещение', sample.words(album.extract_text()))
        self.assertEqual(len(album.images), 3)
        self.assertIsNone(album.get('/Annots'))

    def test_photo_rows_have_exact_margins_and_aspects(self):
        from unittest.mock import patch
        from render_report import L, R
        p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        p.report24 = True
        p.gaps = []
        with patch.object(p, 'picture', wraps=p.picture) as pictures:
            render(p, self.review)
        frames = [call.args[1:] for call in pictures.call_args_list[1:]]
        for row in (frames[:3], frames[3:]):
            self.assertAlmostEqual(row[0][0], L)
            self.assertAlmostEqual(row[-1][0]+row[-1][2], R)
            for frame, ratio in zip(row, (4/3, 3/4, 3/4)):
                self.assertAlmostEqual(frame[2]/frame[3], ratio)

    def test_map_only_uses_text_width_without_cropping(self):
        from unittest.mock import patch
        from render_report import A, L
        prop = self.data['properties'][0]
        prop['photos'] = prop['photos'][:1]
        prop['photos'][0]['inspection_bounds'] = (10, 10, 700, 225)
        self.gallery['groups'] = []
        p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        p.report24 = True
        p.gaps = []
        with patch.object(p, 'picture', wraps=p.picture) as pictures:
            render(p, self.review)
        self.assertEqual(pictures.call_count, 1)
        call = pictures.call_args
        self.assertNotIn('inspection_bounds', call.args[0])
        self.assertFalse(call.kwargs['contain'])
        self.assertAlmostEqual(call.args[1], L)
        self.assertAlmostEqual(call.args[3], A)
        self.assertAlmostEqual(call.args[4], A*235/710)
        self.assertGreater(call.args[4], 123)
        album, _ = self.pages()
        self.assertEqual(len(album.images), 1)
        self.assertIn('© Яндекс', album.extract_text())
        self.assertEqual(album['/Annots'][0].get_object()['/A']['/URI'], self.data['sources'][0]['url'])

    def test_map_extends_to_text_margins_with_photo_rows(self):
        from unittest.mock import patch
        from render_report import A, L, R
        p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        p.report24 = True
        p.gaps = []
        with patch.object(p, 'picture', wraps=p.picture) as pictures:
            render(p, self.review)
        map_frame = pictures.call_args_list[0]
        self.assertEqual(map_frame.args[1], L)
        self.assertAlmostEqual(map_frame.args[3], A)
        self.assertLess(map_frame.args[4], A * 235 / 710)
        self.assertFalse(map_frame.kwargs['contain'])
        album, _ = self.pages()
        annotation = album['/Annots'][0].get_object()
        self.assertEqual(annotation['/A']['/URI'], self.data['sources'][0]['url'])
        self.assertAlmostEqual(annotation['/Rect'][0], L)
        self.assertAlmostEqual(annotation['/Rect'][2], R)
        text = album.extract_text()
        self.assertIn('© Яндекс', text)
        self.assertIn('Проверочное изображение', text)

    def test_single_object_uses_remaining_width_and_paired_objects_keep_columns(self):
        from investor_gallery import _area_layout
        from render_report import A
        p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        name = 'Учебный дом с участком, первая очередь · 123,45 м² · лот А-001'
        rows = list(_area_layout(p, {'Объект 1': [name], 'Два объекта': [name, name]}))
        self.assertEqual(rows[0][0], ['Объект 1', name])
        self.assertEqual(rows[0][1], (138, A-138))
        self.assertEqual(rows[0][2], 17)
        self.assertEqual(rows[1][0], ['Два объекта', name, name])
        self.assertEqual(rows[1][1], (138, 211, A-349))
        self.assertGreater(rows[1][2], rows[0][2])

    def test_missing_map_is_reported_in_working_checks(self):
        self.data['demo'] = False
        self.gallery['map'] = None
        self.assertIn('Нет выбранной карты при известном адресе: gallery.map', validate(self.review,self.data))
        self.data['properties'][0]['photos'][0]['caption'] = 'Готовая карта района'
        self.assertIn('Готовая карта не выбрана: gallery.map', validate(self.review,self.data))
        self.gallery['map'] = {'property_id':self.data['properties'][0]['id'], 'photo_index':0, 'source_id':'D01'}
        self.data['sources'][0].pop('url')
        self.assertIn('Нет публичной ссылки на карту: gallery.map', validate(self.review,self.data))

    def test_crowded_gallery_keeps_all_six_images_and_native_aspects(self):
        from unittest.mock import patch
        from render_report import A
        prop = self.data['properties'][0]
        for index, image in enumerate(prop['photos'][1:], 1):
            dims = (1650, 741) if index in (1, 4) else (741, 1650)
            Image.new('RGB', dims, (index*30, 120, 10)).save(image['path'])
        prop['fields']['address'] = self.case.fact('Учебный адрес')
        for field in ('rights', 'note'):
            self.gallery[field] = ' '.join(['Подтверждённое описание объекта.'] * 12)
        validate_images(self.data, self.case.base)
        p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        p.report24 = True
        p.gaps = []
        with patch.object(p, 'picture', wraps=p.picture) as pictures:
            render(p, self.review)
        self.assertEqual(pictures.call_count, 7)
        self.assertGreaterEqual(pictures.call_args_list[0].args[4], 123)
        for call in pictures.call_args_list[1:]:
            photo, _, _, width, height = call.args
            self.assertGreaterEqual(height, 85)
            native_ratio = photo['pixel_size'][0] / photo['pixel_size'][1]
            if call.kwargs['contain']:
                self.assertAlmostEqual(width / height, native_ratio)
            else:
                self.assertGreaterEqual(width / height + .001, native_ratio)
                self.assertLessEqual(width / height, native_ratio / .83 + .001)
            self.assertLessEqual(width, A)
        album, _ = self.pages()
        self.assertEqual(len(album.images), 7)
        self.assertEqual(album['/Annots'][0].get_object()['/A']['/URI'], self.data['sources'][0]['url'])

    def test_map_link_requires_trusted_provider_and_check_source(self):
        self.data['sources'][0]['url'] = 'https://example.org/maps/'
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.data['sources'][0]['url'] = 'https://yandex.ru/maps/?token=private'
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.data['sources'][0]['url'] = 'https://yandex.ru/maps/'
        self.parties['checks']['credit']['source'] = 'missing-source'
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.parties['checks']['credit'].update(source='D01', status='unknown', label='Не завершена')
        self.assertIn('Не завершена проверка: Кредитная история', validate(self.review,self.data))
        _, parties = self.pages()
        self.assertIn('Не завершена', parties.extract_text())

    def test_working_report_requires_confirmed_inn_for_every_participant(self):
        self.data['demo'] = False
        gaps = validate(self.review,self.data)
        self.assertEqual(sum('Нет подтверждённого ИНН' in gap for gap in gaps), len(self.data['persons']))
        from investor_layout08 import build_current
        with self.assertRaisesRegex(ReportError, 'Нет подтверждённого ИНН участника'):
            build_current(self.data,self.case.base,final=True,review=self.review)
        for person in self.data['persons']:
            digits = '0'*(10 if person['kind']=='legal' else 12)
            person['identifier'] = self.case.fact('ИНН '+digits)
        self.assertFalse(any('ИНН' in gap for gap in validate(self.review,self.data)))
        self.data['persons'][0]['identifier']['status'] = 'unverified'
        self.assertTrue(any('Нет подтверждённого ИНН' in gap for gap in validate(self.review,self.data)))

    def test_strict_reference_and_flags(self):
        self.gallery['map']['source_id'] = 'unrelated'
        with self.assertRaises(ReportError):
            validate(self.review,self.data)
        self.gallery['map']['source_id'] = 'D01'
        self.parties['checks']['credit']['status'] = 'green'
        with self.assertRaises(ReportError):
            validate(self.review,self.data)

    def test_no_fabricated_missing_checks(self):
        self.review = template()
        album, parties = self.pages()
        self.assertFalse(album.get('/Annots'))
        self.assertNotIn('Нет совпадений', parties.extract_text())
        self.assertTrue(validate(self.review,self.data))
