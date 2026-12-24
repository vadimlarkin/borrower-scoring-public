"""Interior pages of the fixed seven-page form, using synthetic data only."""
from copy import deepcopy
from io import BytesIO
import unittest

import test_investor_pdf as sample

if sample.HAS_PDF:
    from PIL import Image
    from pypdf import PdfReader
    from investor_middle import draw_album, draw_collateral, draw_parties
    from investor_project import draw_project
    from investor_pdf import InvestorPages, content_image, load_assets, validate_images


@unittest.skipUnless(sample.HAS_PDF, 'PDF dependencies are not installed')
class InsideLayoutTests(unittest.TestCase):
    def setUp(self):
        self.case = sample.InvestorPdfTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.data = self.case.prepare()
        self.p = InvestorPages(self.data, load_assets(), image_reader=content_image)
        self.p.gaps = []

    def pages(self):
        self.p.end()
        return [PdfReader(BytesIO(page['data'])).pages[0] for page in self.p.pages]

    def test_twelve_images_and_checked_facts_keep_four_pages(self):
        template = self.data['properties'][0]
        self.data['properties'] = []
        for i in range(4):
            item = deepcopy(template)
            item.update(name=f'Помещение {i}', id=f'unit{i}', photos=[])
            item['fields']['pledge_value'] = self.case.fact(1000000, '₽')
            for j in range(3):
                path = f'{i}-{j}.png'
                Image.new('RGB', (160, 90) if j else (90, 160), (10*i, 45*j, 120)).save(self.case.base/path)
                item['photos'].append(dict(path=path, kind='photo', caption=f'Кадр {i}-{j}', sources=['D01']))
            self.data['properties'].append(item)
        validate_images(self.data, self.case.base)
        for draw in (draw_project, draw_collateral, draw_album, draw_parties):
            draw(self.p)
        project, collateral, album, parties = self.pages()
        self.assertTrue(self.p.gaps)
        self.assertIn('На что привлекают деньги', project.extract_text())
        self.assertIn('4,00 млн ₽', sample.words(collateral.extract_text()))
        self.assertEqual(album.extract_text().count('Кадр'), 6)
        self.assertEqual(len(album.images), 6)
        frames = []
        for operands, operator in album.get_contents().operations:
            if operator == b're':
                rectangle = operands
            if operator in (b'W', b'W*'):
                frames.append(round(float(rectangle[2])/float(rectangle[3]), 4))
        self.assertEqual(frames.count(.75), 4)
        self.assertEqual(frames.count(1.3333), 2)
        text = sample.words(parties.extract_text())
        for person in self.data['persons']:
            self.assertIn(person['name'], text)
        for fact in ('По ИНН', '0 ₽', '.'.join(reversed(self.data['as_of'].split('-')))):
            self.assertIn(fact, text)

    def test_confirmed_schedule_and_valuation_share_one_page(self):
        fact = self.case.fact
        self.data['sections']['cover']['fields']['term'] = fact(2, 'мес.')
        self.data['sections']['project']['coverage'] = [
            dict(month=fact(i), before=fact(before, '₽'), plan=fact(plan, '₽'), late=fact(late, '₽'))
            for i, (before, plan, late) in enumerate([
                (0, 12000000, 12000000), (12100000, 12000000, 12000000),
                (12200000, 0, 12200000), (0, 0, 12500000)])]
        draw_collateral(self.p)
        page, = self.pages()
        self.assertFalse(self.p.gaps)
        text = sample.words(page.extract_text())
        for fact in ('140,0%', 'Долг и стоимость залога', 'При просрочке', '12,5 млн ₽'):
            self.assertIn(fact, text)

    def test_check_overflow_is_recorded_without_a_fifth_interior_sheet(self):
        first = next(iter(self.data['investor_view']['persons'].values()))
        first['checks'][0]['display'] = 'Запись о взыскании. '*1000
        draw_parties(self.p)
        self.assertEqual(len(self.pages()), 1)
        self.assertTrue(any('проверок' in gap for gap in self.p.gaps))

    def test_absence_does_not_create_collateral_or_a_stock_photo(self):
        self.data['properties'] = []
        draw_collateral(self.p)
        draw_album(self.p)
        collateral, album = self.pages()
        self.assertIn('Нет данных', collateral.extract_text())
        self.assertFalse(album.images)
        self.assertIn('Нет фотографий залога для всех шести позиций', self.p.gaps)
        self.assertEqual(album.extract_text().splitlines().count('ОБРАЗЕЦ'),6)
