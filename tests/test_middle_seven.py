"""Synthetic inputs and rendering of investor pages 3–5."""
from copy import deepcopy
from io import BytesIO
import unittest

import test_investor_pdf as sample

if sample.HAS_PDF:
    from PIL import Image
    from pypdf import PdfReader
    from investor_middle import (draw_album, draw_collateral, draw_parties,
                                 selected_album_photos, validate_middle)
    from investor_middle_inputs import CHECKS, RIGHTS
    from investor_pdf import InvestorPages, content_image, load_assets, validate_images
    from render_report import ReportError


@unittest.skipUnless(sample.HAS_PDF,'PDF dependencies are not installed')
class MiddleSevenTests(unittest.TestCase):
    def setUp(self):
        self.case=sample.InvestorPdfTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.data=self.case.prepare()
        self.p=InvestorPages(self.data,load_assets(),image_reader=content_image)
        self.p.gaps=[]
        self.property=self.data['properties'][0]
        self.property['photos']=[]
        for i in range(8):
            path=f'picture-{i}.png'
            Image.new('RGB',(140,70) if i%2 else (70,140),(20*i,55,120)).save(self.case.base/path)
            self.property['photos'].append(dict(path=path,kind='photo',caption=f'Оригинал {i}',sources=['D01']))
        validate_images(self.data,self.case.base)
        self.p.seven={
            'collateral':{
                'address':'Учебный адрес','price':{'kind':'target','label':'Целевая цена продажи','value':24000000,
                    'note':'После ремонта','chart_label':'Целевая цена'},'pledge':{'value':16800000,'note':'Весь залог'},
                'debt':{'kind':'principal','scope':'loan','points':[
                    {'date':'2026-03-01','principal':12000000},{'date':'2026-08-01','principal':6000000},
                    {'date':'2026-09-01','principal':0}]},
                'rights':{key:'Учебные сведения '+str(i) for i,key in enumerate(RIGHTS)},
                'comment':'Плановая продажа после ремонта.'},
            'album':{'address':'Учебный адрес','details':'Два помещения',
                'groups':[{'title':f'Объект {n+1}','photos':[{'property_id':self.property['id'],
                     'photo_index':i,'caption':f'Кадр {i+1}'} for i in range(n*3,n*3+3)]} for n in range(2)],
                'note_title':'Осмотр','note':'Учебное описание помещения.'},
            'parties':{'check_period':'01–08.02.2026','score_date':'2026-11-10',
                'roles':{person['id']:'Подтверждённая роль' for person in self.data['persons']},
                'activity':'Заёмщик ремонтирует помещения.',
                'checks':{key:{'result':'Учебный результат '+str(i),'source':'Учебный источник'} for i,key in enumerate(CHECKS)}}}

    def pages(self):
        self.p.end()
        return [PdfReader(BytesIO(page['data'])).pages[0] for page in self.p.pages]

    def test_close_values_keep_labels_above_plot(self):
        from investor_middle import draw_graph, H
        from unittest.mock import patch
        p=self.p
        p.new('collateral','Обеспечение')
        fields=p.seven['collateral']
        with patch.object(p,'lab',wraps=p.lab) as lab, patch.object(p.c,'line',wraps=p.c.line) as line:
            draw_graph(p, dict(value=12400000,label='Цена'),dict(value=12200000),fields['debt'],None)
        labels=[c.args[2] for c in lab.call_args_list if c.args[0].startswith(('Долг 12', 'Цена ', 'Залоговая стоимость '))]
        self.assertEqual(len(labels),3)
        plot=[H-c.args[1] for c in line.call_args_list if c.args[2]-c.args[0]>300]
        self.assertLess(max(labels)+5,min(plot))

    def test_graph_photos_participants_use_three_pages(self):
        self.assertEqual(validate_middle(self.p.seven),[])
        for draw in (draw_collateral,draw_album,draw_parties):
            draw(self.p)
        collateral,album,parties=self.pages()
        self.assertFalse(self.p.gaps)
        text=sample.words(collateral.extract_text())
        for field in ('Целевая цена','24,00 млн ₽','16,80 млн ₽','12,00 млн ₽','140,0%','01.09.26'):
            self.assertIn(field,text)
        self.assertEqual(len(album.images),6)
        self.assertEqual(len(selected_album_photos(self.data,self.p.seven)),6)
        self.assertEqual(album.extract_text().count('Кадр'),6)
        self.assertNotIn('Кадр 7',album.extract_text())
        frames=[]
        for operands,operation in album.get_contents().operations:
            if operation==b're':
                rectangle=operands
            if operation in (b'W',b'W*'):
                frames.append(round(float(rectangle[2])/float(rectangle[3]),4))
        self.assertEqual(frames,[1.3333,.75,.75]*2)
        text=sample.words(parties.extract_text())
        for label in CHECKS.values():
            self.assertIn(label,text)
        for person in self.data['persons']:
            self.assertIn(person['name'],text)

    def test_unavailable_photos_display_six_red_sample_frames(self):
        self.p.seven['album']['groups']=[]
        draw_album(self.p)
        album,=self.pages()
        self.assertEqual(album.extract_text().splitlines().count('ОБРАЗЕЦ'),6)
        self.assertFalse(album.images)
        self.assertTrue(validate_middle(self.p.seven))
        self.assertTrue(self.p.gaps)
        # The marker is painted red, and there is no stock image.
        colors=[tuple(float(v) for v in operands) for operands,op in album.get_contents().operations if op==b'rg']
        self.assertTrue(any(r>.7 and g<.25 and b<.25 for r,g,b in colors))

    def test_invalid_debt_values_and_unknown_keys_are_rejected(self):
        for edit in ('date','value','kind','unrecognized','end'):
            with self.subTest(edit=edit):
                fields=deepcopy(self.p.seven)
                debt=fields['collateral']['debt']
                if edit=='date': debt['points'][1]['date']=debt['points'][0]['date']
                if edit=='value': debt['points'][1]['principal']=1.001
                if edit=='kind': debt['kind']='unknown'
                if edit=='unrecognized': debt['unknown']=0
                if edit=='end': debt['points'][-1]['principal']=100
                with self.assertRaises(ReportError):
                    validate_middle(fields)

    def test_pledge_and_loan_cannot_conflict_with_known_report_values(self):
        self.p.seven['collateral']['pledge']['value']=1
        with self.assertRaisesRegex(ReportError,'Залоговая стоимость'):
            draw_collateral(self.p)

    def test_confirmed_interest_scenario_reconciles_due_and_late(self):
        debt=self.p.seven['collateral']['debt']
        debt.update(kind='interest',points=[{'date':'2026-03-01','principal':12000000},
                    {'date':'2026-05-01','principal':0}],due_amount=12200000,
                    late={'date':'2026-05-31','amount':12500000})
        fact=self.case.fact
        self.data['sections']['cover']['fields']['term']=fact(2,'мес.')
        self.data['sections']['project']['coverage']=[
            dict(month=fact(i),before=fact(before,'₽'),plan=fact(plan,'₽'),late=fact(late,'₽'))
            for i,(before,plan,late) in enumerate([(0,12000000,12000000),
                (12100000,12000000,12000000),(12200000,0,12200000),(0,0,12500000)])]
        wrong=deepcopy(self.p.seven)
        wrong['collateral']['debt']['late']['amount']=12600000
        self.p.seven=wrong
        with self.assertRaisesRegex(ReportError,'Долг при просрочке'):
            draw_collateral(self.p)
        self.p.seven['collateral']['debt']['late']['amount']=12500000
        self.p.end()
        self.p.pages=[]
        draw_collateral(self.p)
        page,=self.pages()
        text=sample.words(page.extract_text())
        self.assertIn('К погашению 12,20 млн ₽',text)
        self.assertIn('Через 30 дней просрочки 12,50 млн ₽',text)

    def test_check_row_overflow_does_not_create_new_page(self):
        self.p.seven['parties']['checks']['enforcement']['result']='Судебный акт. '*2000
        draw_parties(self.p)
        self.assertEqual(len(self.pages()),1)
        self.assertTrue(self.p.gaps)

    def test_markup_gaps_for_missing_sections(self):
        self.assertTrue(validate_middle({}))
