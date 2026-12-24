"""Fixed seven-page investor report, assembled from verified inputs."""
from copy import deepcopy
from io import BytesIO

from pypdf import PdfReader, PdfWriter
from pypdf.annotations import Link
from pypdf.generic import ArrayObject, NumberObject

import investor_cover
import investor_end
import investor_middle
import investor_project
from investor_seven import reconcile
from investor_pdf import InvestorPages, check_rendered_pdf, content_image, day, verify_sequence
from render_report import BLUE, GRAY, H, L, PAGE_LINK_RESERVE, R, W, ReportError, load_assets, validate_images


KEYS = ('cover', 'project', 'collateral', 'album', 'parties', 'financial', 'conclusion')
DESTINATIONS = {key: i for i, key in enumerate(KEYS)}


def footer(p, index):
    buf = BytesIO()
    p.c = p.Canvas(buf, pagesize=(W, H), invariant=1)
    for target, x, top in p.numbered_links.get(index, []):
        suffix = ' · стр. '+str(DESTINATIONS[target]+1)
        width = p.stringWidth(suffix, 'Body', 9.7)
        if width > PAGE_LINK_RESERVE:
            raise ReportError('Номер страницы не помещается в ссылку')
        p.lab(suffix, x, top, 9.7, color=BLUE)
        p.rule(x, top+2, x+width, BLUE, .35)
    p.rule(L, 797, R)
    p.lab(day(p.data['as_of']), L, 811, 8, color=GRAY)
    p.lab(f'стр. {index+1} / 7', R, 811, 8, True, right=True)
    p.c.save()
    buf.seek(0)
    return PdfReader(buf).pages[0]


def build(data, base_dir, *, final=False, seven=None):
    data = deepcopy(data)
    validate_images(data, base_dir)
    p = InvestorPages(data, load_assets(), image_reader=content_image)
    p.native_ip_pages = data.get('native_ip_pages')
    p.seven = seven or {}
    p.gaps = []
    for validate in (investor_project.validate_start, investor_middle.validate_middle):
        p.gaps.extend(validate(p.seven) or [])
    p.gaps.extend(investor_end.validate_layout_end(data, p.seven))
    reconcile(data, p.seven)
    if not seven:
        p.gaps.append('Заполните investor-fields.json')
    p.layout08 = True
    if not final:
        data.setdefault('working_copy', {})
    investor_cover.cover(p)
    investor_project.draw_project(p)
    investor_middle.draw_collateral(p)
    investor_middle.draw_album(p)
    investor_middle.draw_parties(p)
    investor_end.draw_finance(p, base_dir)
    investor_end.draw_conclusion(p)
    p.end()
    if tuple(entry['key'] for entry in p.pages) != KEYS or any(entry['joined'] for entry in p.pages):
        raise ReportError('Форма 0.8 требует семь страниц в установленном порядке')
    titles = (data['title'], 'На что привлекают деньги', investor_middle.collateral_title(data),
              'Фототаблица объекта залога', 'Стороны сделки', investor_end.finance_title(data, p.seven),
              'Заключение и обязательства')
    sections = [(key, title, '') for key, title in zip(KEYS, titles)]
    bookmarks = verify_sequence(p.pages, sections)
    if [(i, target) for i, _, target in p.links] != [(0, key) for key in ('album', 'financial', 'conclusion')]:
        raise ReportError('Обложка должна вести на страницы 4, 6 и 7')
    if final and p.gaps:
        raise ReportError('Форма 0.8 не заполнена. '+'; '.join(p.gaps))
    writer = PdfWriter()
    for i, entry in enumerate(p.pages):
        page = writer.add_page(PdfReader(BytesIO(entry['data'])).pages[0])
        page.merge_page(footer(p, i))
        writer.add_outline_item(bookmarks[i], i)
    for origin, rect, target in p.links:
        index = DESTINATIONS[target]
        annotation = writer.add_annotation(origin, Link(rect=rect, target_page_index=index,
                                           border=ArrayObject([NumberObject(0)]*3)))
        annotation['/Dest'][0] = writer.pages[index].indirect_reference
    writer.add_metadata({'/Title': data['title'], '/Author': 'ВБетон',
                         '/ReviewStatus': 'final' if final else 'draft'})
    out = BytesIO()
    writer.write(out)
    content = out.getvalue()
    check_rendered_pdf(content, data, p.pages, sections, bookmarks, p.links, DESTINATIONS,
                       targets=investor_cover.TARGETS, seven=p.seven)
    return content, p.gaps


def current_footer(p, index):
    from render_report import INK
    buf = BytesIO()
    p.c = p.Canvas(buf, pagesize=(W, H), invariant=1)
    for target, x, top in p.numbered_links.get(index, []):
        suffix = ' · стр. ' + str(DESTINATIONS[target] + 1)
        width = p.stringWidth(suffix, 'Body', 9.7)
        if width > PAGE_LINK_RESERVE:
            raise ReportError('Номер страницы не помещается в ссылку')
        p.lab(suffix, x, top, 9.7, color=BLUE)
        p.rule(x, top+2, x+width, BLUE, .35)
    p.rule(L, 798, R)
    line = day(p.data['as_of']) + '    /    ' + p.data['title']
    size = 9 if p.stringWidth(line, 'Body', 9) < R-L-75 else 7
    if p.stringWidth(line, 'Body', size) > R-L-75:
        raise ReportError('Название сделки не помещается в колонтитуле')
    p.lab(line, L, 817, size, color=GRAY)
    p.lab(f'стр. {index+1} / 7', R, 817, 9, True, INK, right=True)
    p.c.save()
    buf.seek(0)
    return PdfReader(buf).pages[0]


def build_current(data, base_dir, *, final=False, review=None):
    """Compose and verify the current version using the same full report input."""
    import investor_exposure
    import investor_gallery
    import investor_start24
    import investor_summary
    from investor_review24 import LAYOUT_VERSION, empty

    data = deepcopy(data)
    validate_images(data, base_dir)
    from investor_review24 import prepare
    review, term_gaps = prepare(review or empty())
    p = InvestorPages(data, load_assets(), image_reader=content_image)
    p.report24 = p.layout08 = True
    p.seven = review
    p.gaps = term_gaps
    for module in (investor_start24, investor_exposure, investor_gallery, investor_summary):
        p.gaps.extend(module.validate(review, data) or [])
    if final and p.gaps:
        raise ReportError('Форма 0.8 не заполнена. ' + '; '.join(dict.fromkeys(p.gaps)))
    if not final:
        data.setdefault('working_copy', {})
    investor_start24.cover(p, review)
    investor_start24.project(p, review)
    investor_exposure.render(p, review)
    investor_gallery.render(p, review)
    investor_summary.render(p, review)
    p.end()
    if tuple(entry['key'] for entry in p.pages) != KEYS or any(entry['joined'] for entry in p.pages):
        raise ReportError('Форма 0.8 требует семь страниц в установленном порядке')
    titles = (data['title'], investor_start24.project_title(review), 'Долг и стоимость залога',
              investor_gallery.gallery_title(data, review), 'Кто отвечает по займам',
              *investor_summary.titles(data, review))
    sections = [(key, title, '') for key, title in zip(KEYS, titles)]
    bookmarks = verify_sequence(p.pages, sections)
    target_map = {0: investor_start24.TARGETS, 2: [(investor_exposure.gallery_link_title(review), 'album')]}
    expected = [(origin, key) for origin, pairs in target_map.items() for _, key in pairs]
    if [(i, target) for i, _, target in p.links] != expected:
        raise ReportError('Проверьте переходы с обложки и страницы залога')
    if final and p.gaps:
        raise ReportError('Форма 0.8 не заполнена. ' + '; '.join(dict.fromkeys(p.gaps)))
    writer = PdfWriter()
    for i, entry in enumerate(p.pages):
        page = writer.add_page(PdfReader(BytesIO(entry['data'])).pages[0])
        page.merge_page(current_footer(p, i))
        writer.add_outline_item(bookmarks[i], i)
    for origin, rect, target in p.links:
        index = DESTINATIONS[target]
        annotation = writer.add_annotation(origin, Link(rect=rect, target_page_index=index,
                                           border=ArrayObject([NumberObject(0)]*3)))
        annotation['/Dest'][0] = writer.pages[index].indirect_reference
    writer.add_metadata({'/Title': data['title'], '/Author': 'ВБетон', '/LayoutVersion': LAYOUT_VERSION,
                         '/ReviewStatus': 'final' if final else 'draft'})
    out = BytesIO()
    writer.write(out)
    content = out.getvalue()
    check_rendered_pdf(content, data, p.pages, sections, bookmarks, p.links, DESTINATIONS,
                       targets=investor_start24.TARGETS, seven=review, page_targets=target_map,
                       album_photos=investor_gallery.expected_photos(data, review),
                       external_links=[(3, url) for url in investor_gallery.expected_links(data, review)])
    return content, list(dict.fromkeys(p.gaps))
