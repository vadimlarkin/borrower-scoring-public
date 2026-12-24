"""Page sharing, image framing and omission of absent facts in the full report."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_investor_pdf as sample

if sample.HAS_PDF:
    from PIL import Image, ImageDraw
    from investor_pdf import build, check_rendered_pdf
    from report_schema import ReportError


@unittest.skipUnless(sample.HAS_PDF, 'PDF dependencies are not installed')
class CompactLayoutTests(unittest.TestCase):
    def setUp(self):
        self.case = sample.InvestorPdfTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.base = self.case.base

    def test_sparse_project_keeps_zero_and_case_but_not_empty_sections_or_columns(self):
        data = self.case.prepare()
        for section in ('project','cover'):
            for fact in data['sections'][section]['fields'].values():
                fact.update(value=None, status='missing')
        project = data['sections']['project']
        project.update(budget=[], milestones=[])
        project['fields']['own_funds'] = self.case.fact(0, '₽')
        data['sections']['cover']['fields']['rate'] = self.case.fact(0)
        data['persons'][0]['roles'] = ['директор ООО «АБВ»']
        for person in data['persons']:
            person['score'] = {'value':None}
            data['investor_view']['persons'][person['id']]['checks'] = []
        pdf = self.case.pdf(data)
        text = ' '.join(sample.words(page.extract_text()) for page in pdf.pages)
        for label in ('Директор ООО «АБВ»', '0 % годовых', 'Собственные средства: 0 ₽.'):
            self.assertIn(label, text)
        for label in ('Цель займа и порядок', 'Условия финансирования', 'Рейтинг БКИ',
                      'Результаты проверки', 'Описание проекта', ' — '):
            self.assertNotIn(label, text)
        self.assertEqual(len(pdf.pages[0]['/Annots']), 1)
        self.assertIn('Предмет залога', pdf.pages[1].extract_text())

    def test_check_without_date_preserves_actual_scope_without_empty_column(self):
        data = self.case.prepare()
        for person in data['investor_view']['persons'].values():
            person['checks'][0].update(date=None, scope='По ИНН')
        page = self.case.pdf(data).pages[-1]
        text = sample.words(page.extract_text())
        self.assertIn('По ИНН', text)
        self.assertNotIn('Охват Дата', text)
        self.assertNotIn('—', text)

    def test_check_labels_wrap_between_words_and_keep_every_amount(self):
        data = self.case.prepare()
        card, unused = data['investor_view']['persons'].values()
        unused['checks'] = []
        card['checks'] = [
            dict(key='disqualified', label='Реестр дисквалифицированных лиц',
                 display='Не выявлено', date=data['as_of'], scope='По ИНН'),
            *[dict(key='fssp', label='ФССП: исполнительные производства',
                   display=f'Производство № {n} на сумму {n} ₽', date=data['as_of'], scope='По ИНН')
              for n in range(1, 6)]]
        text = sample.words(self.case.pdf(data).pages[-1].extract_text())
        self.assertIn('Реестр дисквалифицированных лиц', text)
        self.assertEqual(text.count('ФССП'), 5)
        self.assertNotIn('исполнительные производства', text)
        for n in range(1, 6):
            self.assertIn(f'Производство № {n} на сумму {n} ₽', text)

    def picture(self, name, size, color):
        image = Image.new('RGB', size, color)
        ImageDraw.Draw(image).line((0,0,*size), fill='black', width=3)
        image.save(self.base/name)
        return {'path':name, 'kind':'photo', 'sources':['D01'], 'caption':'Снимок '+name}

    def test_shared_address_keeps_all_premises_and_image_on_cover(self):
        data = self.case.prepare()
        cover = data['sections']['cover']
        cover['image'] = self.picture('facade.png', (640,360), 'red')
        cover['image']['kind'] = 'render'
        prefix = 'город Учебный, Центральный муниципальный округ, улица Примерная, дом 10'
        template = data['properties'][0]
        data['properties'] = []
        for n in range(1, 5):
            item = deepcopy(template)
            item.update(id=f'unit{n}', name=f'Объект {n}')
            item['fields'].update(address=self.case.fact(f'{prefix}, помещение 1{n}'),
                                  area=self.case.fact(20+n, 'м²'),
                                  pledge_value=self.case.fact(1000000*n, '₽'))
            data['properties'].append(item)
        pdf = self.case.pdf(data)
        text = sample.words(pdf.pages[0].extract_text())
        self.assertEqual(text.count(prefix), 1)
        for n in range(1, 5):
            self.assertIn(f'помещение 1{n} · {20+n}', text)
            self.assertIn(f'{n} 000 000 ₽', text)
        self.assertIn('10 000 000 ₽', text)
        self.assertIn('Снимок facade.png', text)
        self.assertIn('Участники сделки', text)
        self.assertIn('Финансирование проекта', pdf.pages[1].extract_text())

    def test_actual_clip_rectangles_cover_and_grid(self):
        data = self.case.prepare()
        wide = self.picture('wide.jpg', (640,300), 'red')
        tall = self.picture('tall.png', (300,640), 'blue')
        data['sections']['cover']['image'] = wide
        data['properties'][0]['photos'] = [wide, tall]
        pdf = self.case.pdf(data)
        frames = []
        for page in pdf.pages:
            for operands, operator in page.get_contents().operations:
                if operator == b're':
                    rectangle = operands
                if operator in (b'W', b'W*'):
                    frames.append(round(float(rectangle[2])/float(rectangle[3]), 4))
        self.assertEqual([ratio for ratio in frames if ratio in (1.3333, .75)], [1.3333, 1.3333, .75])

    def test_equal_size_photographs_cannot_be_exchanged_between_objects(self):
        data = self.case.prepare()
        first = data['properties'][0]
        second = deepcopy(first)
        second.update(id='another', name='Другой объект')
        data['properties'].append(second)
        first['photos'] = [self.picture('a.png', (300,240), 'red')]
        second['photos'] = [self.picture('b.png', (300,240), 'blue')]
        with patch('investor_pdf.check_rendered_pdf', wraps=check_rendered_pdf) as checked:
            build(data, self.base)
        args = checked.call_args.args
        a, b = [item['photos'][0] for item in args[1]['properties']]
        a['path'], b['path'] = b['path'], a['path']
        with self.assertRaisesRegex(ReportError, 'фотография объекта'):
            check_rendered_pdf(*args)
