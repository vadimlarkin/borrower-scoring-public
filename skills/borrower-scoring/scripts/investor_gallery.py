"""Pages four and five of the investor report dated 24 December."""
from collections import defaultdict
from decimal import Decimal
from urllib.parse import urlsplit, parse_qsl, unquote
import re

from investor_middle import bfo_value
from investor_middle_inputs import BFO_METRICS, mapping, related_bfo, string
from investor_pdf import day, known, public_name, public_role, show
from render_report import A, BLUE, GRAY, H, INK, L, LIMIT, R, ReportError, number

CHECKS = {
    'registration': 'Счета и налоги',
    'bankruptcy': 'Банкротство',
    'enforcement': 'ФССП',
    'arbitration': 'Арбитраж',
    'civil': 'Суды общей юрисдикции',
    'registries': 'Реестры и справки',
    'credit': 'Кредитная история',
}
STATUS_COLORS = {'clear': '#147352', 'issue': '#A25B08', 'unknown': GRAY}
GRID = '#CBDCEC'
HEADER = '#EDF3F7'


def template():
    return {
        'gallery': {'address': None, 'subtitle': None, 'map': None, 'objects': [],
                    'rights': None, 'groups': [], 'note': None},
        'parties': {'activity': None, 'related_note': None, 'related_bfo': [],
                    'checks': {}, 'roles': {}},
    }


def _list(obj, field, path):
    value = obj.get(field, [])
    if not isinstance(value, list):
        raise ReportError(f'{path}.{field}: нужен список')
    return value


def _text(obj, field, path):
    value = string(obj.get(field), f'{path}.{field}')
    if value is None:
        raise ReportError(f'{path}.{field}: нужен текст')
    return value


def _ref(obj, path, *, is_map=False):
    keys = ('property_id', 'photo_index', 'source_id') if is_map else ('property_id', 'photo_index')
    mapping(obj, keys, path)
    _text(obj, 'property_id', path)
    index = obj.get('photo_index')
    if type(index) is not int or index < 0:
        raise ReportError(f'{path}.photo_index: нужен неотрицательный целый индекс')
    if is_map:
        string(obj.get('source_id'), f'{path}.source_id')
    return obj['property_id'], index


def _photo(data, ref, is_map=False):
    prop = next((p for p in data['properties'] if p['id'] == ref['property_id']), None)
    if prop is None or ref['photo_index'] >= len(prop['photos']):
        raise ReportError('Фототаблица: изображение не найдено в указанном объекте')
    image = prop['photos'][ref['photo_index']]
    if (image['kind'] == 'photo') == is_map:
        raise ReportError('Фототаблица: неверный тип изображения')
    return image


def _map_url(data, reference):
    if not reference or not reference.get('source_id'):
        return None
    image = _photo(data, reference, True)
    source_id = reference['source_id']
    if source_id not in image['sources']:
        raise ReportError('Карта: ссылка не относится к источнику изображения')
    source = next((s for s in data['sources'] if s['id'] == source_id), None)
    if source is None:
        raise ReportError('Карта: источник отсутствует в отчёте')
    url = source.get('url')
    if not url:
        return None
    try:
        parts = urlsplit(url)
        keys = [key for key, _ in parse_qsl(parts.query) + parse_qsl(parts.fragment)]
        host = parts.hostname
        trusted = ((host in ('yandex.ru', 'www.yandex.ru', 'yandex.com', 'www.yandex.com')
                    and (parts.path == '/maps' or parts.path.startswith('/maps/')))
                   or (host in ('google.com', 'www.google.com') and parts.path.startswith('/maps/'))
                   or (host == 'maps.google.com' and parts.path in ('', '/')))
        if (parts.scheme != 'https' or not trusted or parts.username or parts.password
                or parts.port not in (None, 443) or '%' in parts.netloc
                or any(re.search(r'token|pass|cookie|secret|signature|session|credential|api.?key|^key$|^auth$|^sig$|^t$',
                                 key, re.I) for key in keys)
                or re.search(r';[^/]*(?:token|key|auth|sig|credential|session)=', unquote(parts.path), re.I)):
            raise ValueError()
    except ValueError as exc:
        raise ReportError('Карта: непригодная ссылка на источник') from exc
    return url


def _participant_inn(person):
    fact = person.get('identifier', {})
    if fact.get('status') != 'confirmed' or not known(fact):
        return None
    text = str(fact['value']).strip()
    size = 10 if person['kind']=='legal' else 12
    if re.fullmatch(r'[0-9]{'+str(size)+'}', text):
        return text
    identifiers = set(re.findall(r'(?<!\w)ИНН\s*[:№]?\s*([0-9]{'+str(size)+'})(?![0-9])', text, re.I))
    return next(iter(identifiers)) if len(identifiers)==1 else None


def validate(review, data=None):
    """Check selected report-native content. Missing fields are returned as working gaps."""
    gallery = mapping(review.get('gallery', {}), template()['gallery'], 'gallery')
    parties = mapping(review.get('parties', {}), template()['parties'], 'parties')
    gaps = []
    for field in ('address', 'subtitle', 'rights', 'note'):
        if string(gallery.get(field), 'gallery.' + field) is None:
            gaps.append('Нет сведений: gallery.' + field)
    for field in ('activity', 'related_note'):
        string(parties.get(field), 'parties.' + field)
    if not parties.get('activity'):
        gaps.append('Нет сведений: parties.activity')
    map_ref = gallery.get('map')
    if map_ref is not None:
        _ref(map_ref, 'gallery.map', is_map=True)
        if data is not None:
            _photo(data, map_ref, True)
            if not _map_url(data, map_ref):
                gaps.append('Нет публичной ссылки на карту: gallery.map')
    elif data is not None and not data.get('demo'):
        has_address = gallery.get('address') or any(
            known(prop['fields'].get('address', {})) for prop in data['properties'])
        map_sources = {source['id'] for source in data['sources']
                       if re.search(r'\b(?:карта|map)\b', source['title'], re.I)}
        has_map = any(image['kind'] != 'photo' and (map_sources.intersection(image['sources'])
                      or re.search(r'\b(?:карта|map)\b', image['caption'], re.I))
                      for prop in data['properties'] for image in prop['photos'])
        if has_map:
            gaps.append('Готовая карта не выбрана: gallery.map')
        elif data['properties'] and has_address:
            gaps.append('Нет выбранной карты при известном адресе: gallery.map')
    objects = set()
    for i, entry in enumerate(_list(gallery, 'objects', 'gallery')):
        path = f'gallery.objects[{i}]'
        mapping(entry, ('property_id', 'group'), path)
        prop_id = _text(entry, 'property_id', path)
        _text(entry, 'group', path)
        if prop_id in objects:
            raise ReportError('gallery.objects: объект указан повторно')
        objects.add(prop_id)
    if data is not None and objects and objects != {p['id'] for p in data['properties']}:
        raise ReportError('gallery.objects: список должен охватывать все объекты отчёта')
    section_sources = review.get('_sources')
    if section_sources is not None and map_ref and map_ref.get('source_id') and map_ref['source_id'] not in section_sources.get('gallery', []):
        raise ReportError('Карта: источник не включён в раздел gallery')
    seen = set()
    groups = _list(gallery, 'groups', 'gallery')
    for i, group in enumerate(groups):
        path = f'gallery.groups[{i}]'
        mapping(group, ('title', 'photos'), path)
        _text(group, 'title', path)
        photos = _list(group, 'photos', path)
        if not photos:
            raise ReportError(f'{path}.photos: нужен хотя бы один снимок')
        for j, photo in enumerate(photos):
            ref = _ref(photo, f'{path}.photos[{j}]')
            if ref in seen:
                raise ReportError('Фототаблица: фотография указана повторно')
            seen.add(ref)
            if data is not None:
                _photo(data, photo)
    if data is not None and data['properties'] and not groups:
        gaps.append('Нет выбранных фотографий объекта')
    statements = related_bfo(parties, data)
    if section_sources is not None and any(row['source_id'] not in section_sources.get('parties', []) for row in statements):
        raise ReportError('БФО: источник не включён в раздел parties')
    roles = parties.get('roles', {})
    if not isinstance(roles, dict):
        raise ReportError('parties.roles: нужен объект')
    for person_id, role in roles.items():
        string(person_id, 'parties.roles.id')
        string(role, 'parties.roles.' + person_id)
    if data is not None:
        if set(roles) - {p['id'] for p in data['persons']}:
            raise ReportError('parties.roles: неизвестный участник')
        if not data['persons']:
            gaps.append('Нет сведений об участниках сделки')
        if not data.get('demo'):
            for person in data['persons']:
                if not _participant_inn(person):
                    gaps.append('Нет подтверждённого ИНН участника: '+person['id'])
                if not person['roles'] and not roles.get(person['id']):
                    gaps.append('Не указана роль участника: '+person['id'])
    checks = mapping(parties.get('checks', {}), CHECKS, 'parties.checks')
    for key, entry in checks.items():
        path = f'parties.checks.{key}'
        mapping(entry, ('result', 'source', 'status', 'label'), path)
        for field in ('result', 'source', 'label'):
            _text(entry, field, path)
        refs = [ref.strip() for ref in entry['source'].split(',')]
        if data is not None and any(ref not in {source['id'] for source in data['sources']} for ref in refs):
            raise ReportError(f'{path}.source: неизвестный источник проверки')
        if section_sources is not None and any(ref not in section_sources.get('parties', []) for ref in refs):
            raise ReportError(f'{path}.source: источник не включён в раздел parties')
        if entry.get('status') not in STATUS_COLORS:
            raise ReportError(f'{path}.status: нужен clear, issue или unknown')
        if entry['status'] == 'unknown':
            gaps.append('Не завершена проверка: ' + CHECKS[key])
    for key in CHECKS:
        if key in checks:
            continue
        gaps.append('Нет сведений: parties.checks.' + key)
    return gaps


def gallery_title(data, review):
    gallery = review.get('gallery', {})
    addresses = dict.fromkeys(show(item['fields'].get('address', {})) for item in data['properties'])
    return gallery.get('address') or ' · '.join(address for address in addresses if address) or 'Обеспечение займа'


def expected_photos(data, review):
    """The caption used by the layout is the group title for the whole row."""
    gallery = review.get('gallery', {})
    images = [{**_photo(data, ref), 'caption': group['title']}
              for group in gallery.get('groups', []) for ref in group['photos']]
    if gallery.get('map'):
        images.insert(0, _photo(data, gallery['map'], True))
    return images


def expected_links(data, review):
    url = _map_url(data, review.get('gallery', {}).get('map'))
    return [url] if url else []


def _height(p, text, width=A, size=11, bold=False):
    return p.para(text, 0, None, width, size, bold, justify=False)


def _paragraph(p, text, x, top, width, size=11, bold=False, color=INK, right=False):
    return p.para(text, x, top, width, size, bold, color, justify=False, right=right)


def _bound(top, label):
    if top > LIMIT:
        raise ReportError(f'{label}: сведения не помещаются на одной странице')


def _rule(p, top):
    p.rule(L, top, R, GRID, .65)


def _money(fact):
    if not known(fact) or fact.get('unit') != '₽' or not isinstance(fact['value'], (int, float)):
        return show(fact)
    value = Decimal(str(fact['value']))
    return bfo_value(value) + ' млн ₽' if value else '0 ₽'


def _areas(data, gallery):
    by_id = {prop['id']: prop for prop in data['properties']}
    grouped = defaultdict(list)
    selection = gallery.get('objects') or [
        {'property_id': prop['id'], 'group': show(prop['fields'].get('type', {})) or 'Объект'}
        for prop in data['properties']]
    for obj in selection:
        prop = by_id[obj['property_id']]
        fields = prop['fields']
        parts = [prop['name'], show(fields.get('area', {})), _money(fields.get('pledge_value', {}))]
        grouped[obj['group']].append(' · '.join(filter(None, parts)))
    return grouped


def _area_layout(p, groups):
    for group, items in groups.items():
        # Multiple objects retain separate cells. A single object uses the
        # remaining width for its name, area and value.
        for start in range(0, len(items), 2):
            selected = items[start:start+2]
            widths = (138, 211, A-349) if len(selected) == 2 else (138, A-138)
            row = [group if not start else '', *selected]
            height = max(_height(p, value, width-6, 10.5, i == 0)
                         for i, (value, width) in enumerate(zip(row, widths)))
            yield row, widths, max(height, 17)


def _area_rows(p, rows, top):
    for row, widths, height in rows:
        _bound(top+height, 'Объекты обеспечения')
        x = L
        for i, (value, width) in enumerate(zip(row, widths)):
            _paragraph(p, value, x, top, width-6, 10.5, i == 0)
            x += width
        top += height
    return top


def _photo_rows(data, groups, *, preserve=False):
    for group in groups:
        pics = [_photo(data, ref) for ref in group['photos']]
        # The approved row has three images. Balance longer selections over rows.
        count = (len(pics)+2)//3
        start = 0
        for row in range(count):
            size = len(pics)//count + int(row < len(pics)%count)
            chunk = pics[start:start+size]
            start += size
            if preserve:
                ratios = [img['pixel_size'][0] / img['pixel_size'][1] for img in chunk]
            else:
                ratios = [4/3 if img['pixel_size'][0] >= img['pixel_size'][1] else 3/4 for img in chunk]
            height = (A - 8 * (size - 1)) / sum(ratios)
            yield group['title'] if row == 0 else group['title'] + ' · продолжение', chunk, ratios, height


def draw_gallery(p, review):
    gallery = review.get('gallery', {})
    title = gallery_title(p.data, review)
    p.new('album', title, subtitle='', category='Обеспечение')
    top = p.t
    subtitle = gallery.get('subtitle') or ''
    map_ref = gallery.get('map')
    url = _map_url(p.data, map_ref)
    hint = ''
    if url:
        provider = '© Яндекс' if 'yandex.' in urlsplit(url).hostname else '© Google'
        hint = provider + ' · Открыть карту'
    map_image = _photo(p.data, map_ref, True) if map_ref else None
    map_caption = map_image['caption'] if map_image else ''
    caption_width = A-140 if hint else A
    caption_height = max(_height(p, map_caption, caption_width, 10.5, True), 12) if map_image else 0
    rows = list(_photo_rows(p.data, gallery.get('groups', []), preserve=map_image is not None))
    note = gallery.get('note')
    note_height = _height(p, note, A, 10.7) if note else 0
    rights = gallery.get('rights')
    rights_height = _height(p, rights, A, 11) if rights else 0
    areas = list(_area_layout(p, _areas(p.data, gallery)))
    area_height = sum(height for _, _, height in areas)
    photo_overhead = sum(_height(p, title, A, 12, True) for title, _, _, _ in rows)
    subtitle_height = _height(p, subtitle, A, 11.5, True) if subtitle else 0
    photo_heights = [min(height, 220) if len(pictures) == 1 else height
                     for _, pictures, _, height in rows]
    content_height = (top + subtitle_height + caption_height + area_height
                      + rights_height + photo_overhead + note_height)
    subtitle_gap, map_gap = 5, 7
    rights_before, rights_after = 9, 7
    photo_before, photo_after, note_before = 3, 8, 11
    note_reserve = 17

    def space():
        gaps = (subtitle_gap * bool(subtitle) + map_gap * bool(map_image)
                + (rights_before + rights_after) * bool(rights)
                + (photo_before + photo_after) * len(rows) + note_reserve * bool(note))
        return LIMIT - content_height - gaps

    available = space()
    crop_rows = False
    if map_image:
        iw, ih = map_image['pixel_size']
        natural_map_height = A * ih / iw
        map_height = min(natural_map_height, 123) if rows else natural_map_height
        if rows and map_height + sum(photo_heights) > available:
            # Reduce vertical whitespace first. This retains the full-width
            # reference rows when there is room for a readable map.
            subtitle_gap, map_gap = 3, 4
            rights_before, rights_after = 5, 3
            photo_before, photo_after, note_before = 2, 4, 8
            note_reserve = note_before + 2
            available = space()
            if available - sum(photo_heights) >= min(natural_map_height, 100):
                map_height = min(map_height, available - sum(photo_heights))
            elif all(len(pictures) > 1 for _, pictures, _, _ in rows):
                # A shallow vertical trim keeps each row aligned to both
                # page margins, with at least 83% of each photo's height.
                preferred_map = min(natural_map_height, 145)
                scale = max(.83, min(1, (available - preferred_map) / sum(photo_heights)))
                if scale < 1:
                    rows = [(title, pictures, [ratio / scale for ratio in ratios], height * scale)
                            for title, pictures, ratios, height in rows]
                    photo_heights = [height * scale for height in photo_heights]
                    crop_rows = True
                map_height = min(preferred_map, available - sum(photo_heights))
        if map_height + sum(photo_heights) > available or map_height < min(natural_map_height, 100):
            # If full-width rows cannot fit, use centered rows without further
            # cropping. Preserve all selected images and minimum reading sizes.
            minima = [min(height, 85) for height in photo_heights]
            map_height = min(natural_map_height, 145, available - sum(minima)) if rows else available
            if map_height < min(natural_map_height, 65):
                raise ReportError('Фототаблица: карта и фотографии не помещаются на одной странице')
            flexible = sum(photo_heights) - sum(minima)
            if flexible > 0:
                scale = min(1, (available - map_height - sum(minima)) / flexible)
                photo_heights = [minimum + (height - minimum) * scale
                                 for height, minimum in zip(photo_heights, minima)]
        available -= map_height
    else:
        fixed_height = sum(height for height, (_, pictures, _, _) in zip(photo_heights, rows)
                           if len(pictures) > 1)
        singles = sum(len(pictures) == 1 for _, pictures, _, _ in rows)
        if singles:
            single_limit = min(220, (available - fixed_height) / singles)
            if single_limit < 65:
                raise ReportError('Фототаблица: полные строки не помещаются на одной странице')
            photo_heights = [min(height, single_limit) if len(pictures) == 1 else height
                             for height, (_, pictures, _, _) in zip(photo_heights, rows)]
    if sum(photo_heights) > available + .01:
        raise ReportError('Фототаблица: полные строки не помещаются на одной странице')
    if subtitle:
        top += _paragraph(p, subtitle, L, top, A, 11.5, True, GRAY) + subtitle_gap
    if map_image:
        caption_top = top
        _paragraph(p, map_caption, L, top, caption_width, 10.5, True, GRAY)
        if hint:
            p.lab(hint, R, top+10.5, 10, True, BLUE, right=True)
        top += caption_height + map_gap - 4
        # Keep the original map scale and fill the text width. When the
        # height is limited, trim the viewport vertically, favoring its upper
        # central area where the saved map markers and labels are displayed.
        image = {key: value for key, value in map_image.items() if key != 'inspection_bounds'}
        p.picture(image, L, top, A, map_height, contain=False, focus=.7)
        if url:
            p.c.linkURL(url, (L, H-top-map_height, R, H-caption_top), relative=0, thickness=0)
        top += map_height+4
    top = _area_rows(p, areas, top)
    if rights:
        _rule(p, top+2)
        top += rights_before
        _bound(top+_height(p, rights, A, 11), 'Права и обременения')
        top += _paragraph(p, rights, L, top, A, 11) + rights_after
    if rows:
        for (title, photos, ratios, _), height in zip(rows, photo_heights):
            top += _paragraph(p, title, L, top, A, 12, True) + photo_before
            width = sum(r*height for r in ratios)+8*(len(ratios)-1)
            x = L+(A-width)/2
            for photo, ratio in zip(photos, ratios):
                focus = photo.get('album_focus', .5)
                if photo['pixel_size'][0]/photo['pixel_size'][1] < ratio:
                    focus = 1-focus
                p.picture(photo, x, top, height*ratio, height,
                          contain=map_image is not None and not crop_rows, focus=focus)
                x += height*ratio+8
            top += height + photo_after
    if note:
        _rule(p, top+3)
        top += note_before
        _bound(top+_height(p, note, A, 10.7), 'Состояние объекта')
        top += _paragraph(p, note, L, top, A, 10.7)
    _bound(top, 'Фототаблица')
    p.t = top


def _section(p, title, top, hint=None):
    p.lab(title, L, top+15, 16, True)
    if hint:
        if p.stringWidth(hint, 'Body', 10) + p.stringWidth(title, 'BodyBold', 16)+12 > A:
            raise ReportError('Заголовок раздела участников слишком длинный')
        p.lab(hint, R, top+15, 10, color=GRAY, right=True)
    return top+23


def _party_rows(p, parties, top, size, minimum):
    sources = {source['id']: source for source in p.data['sources']}
    score_sources = set()
    for person in p.data['persons']:
        override = parties.get('roles', {}).get(person['id'])
        role = public_role(override) if override else ', '.join(public_role(item) for item in person['roles'])
        name = public_name(person)
        inn_number = _participant_inn(person)
        inn = 'ИНН '+inn_number if inn_number else (show(person['identifier']) if p.data.get('demo') else '')
        role_height = _height(p, role, 102, size, True)
        name_height = _height(p, name, A-212, size+1, True)
        inn_height = _height(p, inn, A-212, size-1) if inn else 0
        score = person['score']
        height = max(minimum, role_height+10, name_height+inn_height+10)
        _bound(top+height, 'Участники сделки')
        _rule(p, top)
        _paragraph(p, role, L, top+(height-role_height)/2, 102, size, True, GRAY)
        text_top = top+(height-name_height-inn_height)/2
        _paragraph(p, name, L+107, text_top, A-212, size+1, True)
        if inn:
            _paragraph(p, inn, L+107, text_top+name_height, A-212, size-1, color=GRAY)
        if known(score):
            p.score({**score, 'maximum': person['score_max']}, R-36, top+height/2)
            source = sources.get(score['sources'][0], {})
            bureau = source.get('credit_report', {}).get('bureau')
            stamp = score.get('as_of') or source.get('document_date')
            if bureau or stamp:
                score_sources.add(' '.join(filter(None, [bureau, 'на '+day(stamp) if stamp else None])))
        elif (score.get('bureau_without_score') or any(
                person_id == person['id'] for person_id, *_ in p.data.get('archive_tables', {}).get('credit', []))):
            p.lab('Балл не присвоен', R-5, top+height/2+3, size-1, color=GRAY, right=True)
        top += height
    if score_sources:
        hint = 'Рейтинги '+', '.join(sorted(score_sources))
        top += 5
        top += _paragraph(p, hint, L, top, A, size-1, color=GRAY, right=True)+5
    return top


def _related(p, parties, top, size):
    records = related_bfo(parties, p.data)
    if not records:
        return top
    top = _section(p, 'Связанные общества', top+4, f'БФО за {records[0]["year"]} год, млн ₽')
    note = parties.get('related_note')
    if note:
        top += _paragraph(p, note, L, top, A, size)+8
    widths = [A-326, 77, 108, 80, 61]
    headers = ('Общество и ИНН', *BFO_METRICS.values())
    hh = max(_height(p, value, width-10, size-1, True) for value, width in zip(headers, widths))+10
    p.rect(L, top, A, hh, HEADER)
    x = L
    for i, (value, width) in enumerate(zip(headers, widths)):
        _paragraph(p, value, x+5, top+5, width-10, size-1, True, GRAY, right=bool(i))
        x += width
    top += hh
    for record in records:
        name = record['name']
        inn = 'ИНН '+record['inn']
        if not note:
            inn += ' · '+record['relation']
        parts = []
        for key in BFO_METRICS:
            value = record.get(key)
            if value is None:
                parts.append('')
            elif value == 0:
                parts.append('0')
            elif abs(value) >= 1000:
                parts.append(number(Decimal(str(value))/1000000, 3).replace('-', '−'))
            else:
                parts.append(bfo_value(value).replace('-', '−'))
        name_h = _height(p, name, widths[0]-10, size, True)
        inn_h = _height(p, inn, widths[0]-10, size-1)
        height = max(name_h+inn_h+3, *(_height(p, value, width-10, size) for value, width in zip(parts, widths[1:])))
        _bound(top+height, 'БФО')
        _paragraph(p, name, L+5, top+1, widths[0]-10, size, True)
        _paragraph(p, inn, L+5, top+1+name_h, widths[0]-10, size-1, color=GRAY)
        x = L+widths[0]
        for value, width in zip(parts, widths[1:]):
            _paragraph(p, value, x+5, top+(height-_height(p, value, width-10, size))/2, width-10, size, right=True)
            x += width
        top += height
        _rule(p, top)
    return top+7


def _checks(p, parties, top, size, minimum):
    checks = parties.get('checks', {})
    if not checks:
        return top
    top = _section(p, 'Что показали проверки', top+1)+7
    for key, title in CHECKS.items():
        if key not in checks:
            continue
        entry = checks[key]
        label, result, color = entry['label'], entry['result'], STATUS_COLORS[entry['status']]
        title_size = size-.8 if key == 'civil' else size
        h1 = _height(p, title, 119, title_size, True)
        h2 = _height(p, result, A-221, size-.2)
        h3 = _height(p, label, 72, size-1.6, True)
        height = max(minimum, h1+9, h2+9, h3+9)
        _bound(top+height, 'Проверки участников')
        _rule(p, top)
        _paragraph(p, title, L, top+5, 119, title_size, True)
        _paragraph(p, result, L+122, top+5, A-221, size-.2)
        p.c.setFillColor(p.HexColor(color))
        p.c.circle(R-81, H-top-12, 3.6, stroke=0, fill=1)
        _paragraph(p, label, R-72, top+5, 72, size-1.6, True, color)
        top += height
    return top


def _parties_content(p, parties, size, minimum):
    top = p.t
    activity = parties.get('activity')
    if activity:
        top += _paragraph(p, activity, L, top, A, size+1)+15
    top = _party_rows(p, parties, top, size, minimum)
    top = _related(p, parties, top, size-.2)
    top = _checks(p, parties, top, size-.2, minimum-8)
    _bound(top, 'Участники сделки')
    return top


def draw_parties(p, review):
    from investor_pdf import InvestorPages
    p.new('parties', 'Кто отвечает по займам', subtitle='', category='Участники сделки')
    parties = review.get('parties', {})
    for size, minimum in ((11, 46), (10.5, 42), (10, 38), (9.5, 35), (9, 33)):
        probe = InvestorPages(p.data, p.logo, image_reader=p.image_reader)
        probe.new('measure', '')
        probe.t = p.t
        try:
            _parties_content(probe, parties, size, minimum)
        except ReportError:
            continue
        p.t = _parties_content(p, parties, size, minimum)
        return
    raise ReportError('Участники сделки: сведения не помещаются на одной странице')


def render(p, review):
    gaps = validate(review, p.data)
    if hasattr(p, 'gaps'):
        p.gaps.extend(gaps)
    draw_gallery(p, review)
    draw_parties(p, review)
