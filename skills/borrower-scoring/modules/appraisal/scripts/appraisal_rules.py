"""Rule-resolved adjustments for the documented appraisal method."""
from decimal import Decimal, InvalidOperation
from hashlib import file_digest, sha256
import json
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
FACTORS_SOURCE = HERE.parent / 'references/sources/factors-original.txt'
PROMPT = HERE.parent / 'references/sources/prompt-original.txt'
PERCENT = 'percent'
RUB = 'rub'
BARE_LAND = 'bare_land_unit_price'
METHOD_VERSION = 'comparable-adjustments-2'


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def versions():
    return {
        'method': METHOD_VERSION,
        'method_sha256': digest(FACTORS_SOURCE),
        'prompt_sha256': digest(PROMPT),
        'rules_sha256': digest(Path(__file__)),
        'calculator_sha256': digest(HERE / 'calculate.py'),
        'approval_code_sha256': digest(HERE.parents[2] / 'scripts/report_acceptance.py'),
    }


def snapshot_path(root, reference, output, label):
    if not isinstance(reference, dict) or set(reference) != {'path', 'sha256'}:
        raise ValueError(f'{label}: требуются путь и SHA-256 сохранённого файла')
    name, expected = reference['path'], reference['sha256']
    if not isinstance(name, str) or not name.strip() or Path(name).is_absolute():
        raise ValueError(f'{label}: требуется путь внутри комплекта')
    if (not isinstance(expected, str) or len(expected) != 64
            or any(character not in '0123456789abcdef' for character in expected)):
        raise ValueError(f'{label}: неверный SHA-256')
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f'{label}: сохранённый файл не найден в комплекте')
    if output is not None and (path == output or output.is_file() and path.samefile(output)):
        raise ValueError(f'{label}: исходный файл и результат должны различаться')
    return path


def capture_context(data, root, output=None):
    root = root.resolve()
    if not isinstance(data.get('property_id'), str) or not data['property_id'].strip():
        raise ValueError('property_id: нужен стабильный идентификатор оцениваемого объекта')
    captured, revisions = {}, {}
    for entity in [data['subject'], *data['comparables']]:
        evidence = entity.get('evidence')
        if 'local_record' in entity:
            record = entity['local_record']
            local = {'path': record.get('path'), 'sha256': str(record.get('sha256')).lower()}
            if evidence is not None and evidence != local:
                raise ValueError('Локальная запись и свидетельство должны ссылаться на один файл')
            evidence = local
        supplements = entity.get('supplemental_evidence', {})
        if not isinstance(supplements, dict):
            raise ValueError('supplemental_evidence: требуется реестр дополнительных источников')
        for source_id, reference in [(entity.get('source_id'), evidence), *supplements.items()]:
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError('source_id: нужен идентификатор источника для отчёта')
            path = snapshot_path(root, reference, output, source_id)
            if path not in captured:
                captured[path] = digest(path)
            if captured[path] != reference['sha256']:
                raise ValueError(f'{source_id}: изменился сохранённый файл аналога или объекта')
            if revisions.setdefault(source_id, captured[path]) != captured[path]:
                raise ValueError(f'{source_id}: один ID относится к разным редакциям источника')
    approved = {}
    if 'accepted_inputs' in data:
        reference = data['accepted_inputs']
        path = snapshot_path(root, reference, output, 'Согласованные параметры оценки')
        content = path.read_bytes()
        if sha256(content).hexdigest() != reference['sha256']:
            raise ValueError('Изменился файл согласованных параметров оценки')
        agreement = json.loads(content, parse_float=Decimal)
        verify = runpy.run_path(str(HERE.parents[2] / 'scripts/report_acceptance.py'))['verify']
        verify(data, agreement, root)
        approved = {check['path']: check['decision'] for check in agreement['checks']}
        if any(not isinstance(value, str) or not value.strip() for value in approved.values()):
            raise ValueError('Принятое решение должно содержать текстовое основание')
        require_accepted(approved, ('/property_id', '/as_of'), 'Принятое решение')
    return approved


def require_accepted(approvals, pointers, label):
    if any(not isinstance(approvals.get(path), str) or not approvals[path].strip() for path in pointers):
        raise ValueError(f'{label}: нет отдельного принятого решения для этих исходных данных')


RULES = {
    'bargaining': ('Торг', 'Дом A2:D2, ЗУ A2:D2, Квартиры A2:D2',
                   'ЗУ −10%, квартира −7,5%. Дом −5%, −15% или −10% по данным о семейной ипотеке.'),
    'house_area': ('Площадь дома', 'Дом A3:D3',
                   'Аналог меньше: минус, больше: плюс. Диапазон −10%…+10%.'),
    'apartment_area': ('Площадь квартиры', 'Квартиры A4:D4',
                       'Аналог меньше: минус, больше: плюс. Диапазон −7%…+6%.'),
    'finish': ('Отделка и износ', 'Дом A4:D4, Квартиры A3:D3',
               'Диапазоны доплат зависят от вида отделки. Расчёт амортизации требует отдельного правила.'),
    'gas': ('Газ', 'Дом A5:D5, ЗУ A3:D3', '350 000 ₽ при подтверждённой региональной применимости.'),
    'electricity': ('Электричество', 'Дом A5:D5',
                    'При сопоставимом наличии отдельной поправки нет.'),
    'plot_area': ('Обеспеченность землёй', 'Дом A6:D6',
                  'Половина цены сотки голой земли на разницу площадей участка в сотках.'),
    'land_area': ('Площадь участка', 'Правила подбора аналогов B6',
                  'Площадь учитывается при подборе сопоставимых участков. Формулы поправки нет.'),
    'walls': ('Материал стен', 'Дом A7:D7',
              'Коэффициенты относятся к тёплому контуру. Правило пересчёта пары не установлено.'),
    'land_use': ('ВРИ', 'ЗУ A4:D4',
                 'Разница ИЖС и не-ИЖС даёт 30% для постоянного проживания или 10% для дачи.'),
    'landscaping': ('Озеленение и ландшафт', 'ЗУ A5:D5', '20% за подтверждённое различие в благоустройстве.'),
    'internet': ('Проводной интернет', 'ЗУ A6:D6', 'Учитывается при сравнении. Числовой ставки нет.'),
    'construction': ('Незавершённое строительство', 'Промпт по задаче',
                     'Ориентир +5% для подтверждённой постройки у участка, когда у аналога её нет.'),
    'floor': ('Этаж', 'Квартиры A5:D5', 'Разница среднего и первого этажа 15%, среднего и последнего 7,5%.'),
    'furniture': ('Мебель', 'Промпт по задаче', 'Сравнение по составу. Числовой ставки нет.'),
    'building_year': ('Год постройки', 'Промпт по задаче', 'Сравнение по данным источников. Числовой ставки нет.'),
    'kind_rules': ('Методика корректировок', 'Справочник факторов ИЖС',
                   'Нет закреплённого расчёта для данного типа недвижимости.'),
}


def bound_source(entity, record, label, value):
    primary = entity['source_id']
    supplements = entity.get('supplemental_evidence', {})
    available = {primary, *supplements}
    if value is None:
        return None
    source = record.get('source')
    ref = record.get('source_id')
    if ref is None:
        ref = primary if source == entity['source'] else source
    if not isinstance(ref, str) or ref not in available:
        raise ValueError(f'{label}: источник не связан с сохранённым документом')
    if label == BARE_LAND and ref not in supplements:
        raise ValueError(f'{label}: нужен отдельный сохранённый источник цены голой земли')
    return ref


def observation(entity, key, allowed=None, *, nonnegative=False):
    characteristics = entity.get('characteristics', {})
    if not isinstance(characteristics, dict):
        raise ValueError('characteristics: требуется объект с характеристиками')
    raw = characteristics.get(key, {'value': None})
    if not isinstance(raw, dict) or 'value' not in raw:
        raise ValueError(f'{key}: требуется факт с value и источником')
    value = raw['value']
    source = raw.get('source', entity.get('source') if value is None else None)
    if not isinstance(source, str) or not source.strip():
        raise ValueError(f'{key}: нужен источник характеристики')
    if value is not None:
        if allowed is bool:
            if type(value) is not bool:
                raise ValueError(f'{key}: требуется true, false или null')
        elif allowed is Decimal:
            value = exact(value, key)
            if nonnegative and value < 0:
                raise ValueError(f'{key}: требуется неотрицательное значение')
        elif allowed is str:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'{key}: требуется описание или null')
        elif not isinstance(value, str) or value not in allowed:
            raise ValueError(f'{key}: неподдерживаемая характеристика')
    result = {'value': value, 'source': source}
    ref = bound_source(entity, raw, key, value)
    if ref is not None:
        result['source_id'] = ref
    if 'description' in raw:
        result['description'] = raw['description']
    return result


def exact(value, label):
    try:
        if value is None or isinstance(value, bool):
            raise InvalidOperation()
        value = Decimal(str(value))
        if not value.is_finite():
            raise InvalidOperation()
    except InvalidOperation:
        raise ValueError(f'{label}: требуется конечное десятичное число') from None
    return value


def trace(factor, subject, comparable, reason, *, status='missing', value=None, unit=PERCENT, decision=None):
    label, pointer, rule = RULES[factor]
    result = {
        'factor': factor, 'label': label, 'subject': subject, 'comparable': comparable,
        'rule': {'source': PROMPT.name if pointer == 'Промпт по задаче' else FACTORS_SOURCE.name,
                 'locator': pointer, 'text': rule},
        'status': status, 'reason': reason, 'value': value, 'unit': unit,
    }
    if decision is not None:
        result['decision'] = decision
    return result


class Comparison:
    def __init__(self, subject, item, index, approvals):
        self.subject = subject
        self.item = item
        self.index = index
        self.approvals = approvals
        self.used = set()

    def pair(self, key, allowed, **kwargs):
        return (observation(self.subject, key, allowed, **kwargs),
                observation(self.item, key, allowed, **kwargs))

    def decision(self, factor, unit):
        decisions = self.item.get('factor_decisions', {})
        if not isinstance(decisions, dict):
            raise ValueError('factor_decisions: требуется объект')
        if factor not in decisions:
            return None
        raw = decisions[factor]
        pointer = f'/comparables/{self.index}/factor_decisions/{factor}'
        name = 'percent' if unit == PERCENT else 'amount'
        field = {'house_area': 'area', 'apartment_area': 'area', 'gas': 'characteristics/gas',
                 'construction': 'characteristics/unfinished_construction'}[factor]
        subject = '/subject/' + field
        comparable = f'/comparables/{self.index}'
        require_accepted(self.approvals, (pointer, subject, comparable + '/id', comparable + '/' + field),
                         f'{self.item["id"]}, {factor}')
        approval = self.approvals[pointer]
        if not isinstance(raw, dict) or set(raw) != {name, 'source', 'reason'}:
            raise ValueError(f'{factor}: требуется принятое значение, источник и основание')
        if not all(isinstance(raw[key], str) and raw[key].strip() for key in ('source', 'reason')):
            raise ValueError(f'{factor}: нужны источник и основание принятого значения')
        self.used.add(factor)
        return {**raw, name: exact(raw[name], factor), 'approval': approval}

    def market_area(self, factor, lower, upper):
        subject = {'value': self.subject.get('area'), 'source': self.subject['source']}
        analog = {'value': self.item.get('area'), 'source': self.item['source']}
        decision = self.decision(factor, PERCENT)
        if subject['value'] is None or analog['value'] is None:
            return trace(factor, subject, analog, 'Не установлена площадь объекта или аналога.')
        delta = exact(analog['value'], factor) - exact(subject['value'], factor)
        if decision is None:
            if delta == 0:
                return trace(factor, subject, analog, 'Площади совпадают.', status='equal')
            return trace(factor, subject, analog, 'Справочник даёт диапазон. Нужна согласованная ставка или основание неприменения.')
        rate = decision['percent']
        if not lower <= rate <= upper or rate != 0 and rate * delta <= 0:
            raise ValueError(f'{factor}: принятое значение вне диапазона или с неверным знаком')
        return trace(factor, subject, analog, decision['reason'], status='adjusted' if rate else 'not_applied',
                     value=rate if rate else None, decision=decision)

    def binary(self, factor, key, amount=None, unit=PERCENT):
        subject, analog = self.pair(key, bool)
        a, b = subject['value'], analog['value']
        if a is None or b is None:
            return trace(factor, subject, analog, 'Характеристика объекта или аналога не подтверждена.', unit=unit)
        if a == b:
            return trace(factor, subject, analog, 'Характеристики совпадают по источникам.', status='equal', unit=unit)
        if amount is None:
            return trace(factor, subject, analog, 'Различие подтверждено. Нужна применимая ставка.', unit=unit)
        return trace(factor, subject, analog, 'Подтверждено различие по источникам.', status='adjusted',
                     value=Decimal(amount if a else -amount), unit=unit)

    def comparable_category(self, factor, allowed, explanation):
        subject, analog = self.pair(factor, allowed)
        a, b = subject['value'], analog['value']
        if a is None or b is None:
            return trace(factor, subject, analog, 'Характеристика объекта или аналога не подтверждена.')
        if a == b:
            return trace(factor, subject, analog, 'Характеристики совпадают по источникам.', status='equal')
        return trace(factor, subject, analog, explanation)

    def bargaining(self, kind):
        loan = observation(self.item, 'family_mortgage', bool) if kind == 'house' else None
        rate = {
            'land': Decimal('-10'), 'apartment': Decimal('-7.5'),
            'house': {True: Decimal('-5'), False: Decimal('-15'), None: Decimal('-10')}.get(
                loan['value'] if loan else None),
        }[kind]
        return trace('bargaining', None, loan, 'Ставка торга определена справочником.', status='adjusted', value=rate)

    def gas(self):
        result = self.binary('gas', 'gas', unit=RUB)
        decision = self.decision('gas', RUB)
        if decision is not None:
            if decision['amount'] != 350000:
                raise ValueError('gas: методика предусматривает ориентир 350 000 ₽')
            wanted, found = result['subject']['value'], result['comparable']['value']
            if wanted is not None and found is not None and wanted != found:
                return trace('gas', result['subject'], result['comparable'], decision['reason'],
                             status='adjusted', value=decision['amount'] if wanted else -decision['amount'],
                             unit=RUB, decision=decision)
            if wanted == found and wanted is not None:
                raise ValueError('gas: решение неприменимо при равной обеспеченности')
        return result

    def plot_area(self):
        subject, analog = self.pair('plot_area_sotka', Decimal, nonnegative=True)
        a, b = subject['value'], analog['value']
        if a is None or b is None:
            return trace('plot_area', subject, analog, 'Не подтверждена площадь участка объекта или аналога.', unit=RUB)
        if a <= 0 or b <= 0:
            raise ValueError('plot_area_sotka: площадь должна быть положительной')
        if a == b:
            return trace('plot_area', subject, analog, 'Площади участков совпадают.', status='equal', unit=RUB)
        price = observation(self.subject, BARE_LAND, Decimal, nonnegative=True)
        subject['bare_land_unit_price'] = price
        if price['value'] is None:
            return trace('plot_area', subject, analog, 'Нужна подтверждённая цена сотки голой земли в локации.', unit=RUB)
        if price['value'] <= 0:
            raise ValueError('bare_land_unit_price: цена должна быть положительной')
        return trace('plot_area', subject, analog, 'Применена формула из справочника.',
                     status='adjusted', value=Decimal('0.5') * price['value'] * (a - b), unit=RUB)

    def finish(self):
        stages = {'shell', 'white_box', 'turnkey'}
        subject, analog = self.pair('finish', stages)
        if subject['value'] == analog['value'] == 'shell':
            return trace('finish', subject, analog, 'У объекта и аналога состояние без отделки.', status='equal')
        for entity, record in ((self.subject, subject), (self.item, analog)):
            record['segment'] = observation(entity, 'finish_segment', str)
            record['occupied_years'] = observation(entity, 'occupied_years', Decimal, nonnegative=True)
        keys = ('value', 'segment', 'occupied_years')
        a, b = [[entry[key]['value'] if isinstance(entry[key], dict) else entry[key] for key in keys]
                for entry in (subject, analog)]
        if None in a or None in b:
            return trace('finish', subject, analog, 'Нужны состояние, сегмент отделки и срок проживания.')
        if a == b:
            return trace('finish', subject, analog, 'Состояние, сегмент и срок проживания совпадают по источникам.', status='equal')
        return trace('finish', subject, analog, 'Для различия нужен однозначный размер доплаты и применимый способ учёта износа.')

    def land_use(self):
        subject, analog = self.pair('land_use', {'izhs', 'non_izhs'})
        a, b = subject['value'], analog['value']
        if a is None or b is None:
            return trace('land_use', subject, analog, 'Не подтверждён ВРИ объекта или аналога.')
        if a == b:
            return trace('land_use', subject, analog, 'Группы ВРИ по справочнику совпадают.', status='equal')
        purpose = observation(self.subject, 'residence_purpose', {'permanent', 'seasonal'})
        subject['residence_purpose'] = purpose
        if purpose['value'] is None:
            return trace('land_use', subject, analog, 'Нужно установить цель проживания для ставки ВРИ.')
        rate = Decimal(30 if purpose['value'] == 'permanent' else 10)
        return trace('land_use', subject, analog, 'Ставка определена по подтверждённой цели проживания.',
                     status='adjusted', value=rate if a == 'izhs' else -rate)

    def construction(self):
        result = self.binary('construction', 'unfinished_construction')
        decision = self.decision('construction', PERCENT)
        if decision is not None:
            if (decision['percent'] != 5 or result['subject']['value'] is not True
                    or result['comparable']['value'] is not False):
                raise ValueError('construction: +5% применимо только при подтверждённой постройке у объекта')
            return trace('construction', result['subject'], result['comparable'], decision['reason'],
                         status='adjusted', value=decision['percent'], decision=decision)
        return result

    def floor(self):
        def floor_category(entity):
            floor = observation(entity, 'floor_number', Decimal)
            total = observation(entity, 'building_floors', Decimal)
            current, floors = floor['value'], total['value']
            result = {'floor': floor, 'building_floors': total, 'category': None}
            if current is None or floors is None:
                return result
            if current != current.to_integral_value() or floors != floors.to_integral_value() or not 1 <= current <= floors:
                raise ValueError('Этаж и этажность должны быть положительными целыми числами. Этаж выше этажности недопустим.')
            if floors > 1:
                result['category'] = 'first' if current == 1 else 'last' if current == floors else 'middle'
            return result

        subject, analog = (floor_category(entity) for entity in (self.subject, self.item))
        a, b = subject['category'], analog['category']
        if a is None or b is None:
            return trace('floor', subject, analog, 'Не подтверждена категория этажа.')
        if a == b:
            return trace('floor', subject, analog, 'Категории этажей совпадают.', status='equal')
        if 'middle' not in {a, b}:
            return trace('floor', subject, analog, 'Справочник не задаёт однозначный пересчёт первого и последнего этажей.')
        rate = Decimal('15') if 'first' in {a, b} else Decimal('7.5')
        return trace('floor', subject, analog, 'Подтверждено сравнение среднего и крайнего этажа.',
                     status='adjusted', value=rate if a == 'middle' else -rate)

    def assess(self, kind, water):
        if kind not in {'house', 'land', 'apartment'}:
            if self.item.get('factor_decisions'):
                raise ValueError('Без методики нельзя принять отдельные числовые поправки')
            return [trace('kind_rules', None, None, 'Нужна закреплённая методика для типа объекта.')]
        rows = [self.bargaining(kind)]
        if kind == 'house':
            rows += [self.market_area('house_area', -10, 10), self.finish(), self.gas(), water,
                     self.binary('electricity', 'electricity'), self.plot_area(),
                     self.comparable_category('walls', str, 'Для разных материалов нет установленного пересчёта.')]
        elif kind == 'land':
            subject = {'value': self.subject.get('area'), 'source': self.subject['source']}
            analog = {'value': self.item.get('area'), 'source': self.item['source']}
            rows += [trace('land_area', subject, analog, 'Размер участка учтён при подборе аналогов.',
                           status='not_applied') if subject['value'] is not None and analog['value'] is not None else
                     trace('land_area', subject, analog, 'Не подтверждена площадь участка.'),
                     self.gas(), water, self.land_use(), self.binary('landscaping', 'landscaping', 20),
                     self.binary('internet', 'wired_internet'), self.construction()]
        else:
            rows += [self.market_area('apartment_area', -7, 6), self.finish(), self.floor(),
                     self.comparable_category('furniture', str, 'Для разницы в мебели нет ставки.'),
                     self.comparable_category('building_year', Decimal, 'Для разницы в возрасте дома нет ставки.')]
        if set(self.item.get('factor_decisions', {})) != self.used:
            raise ValueError(f'{self.item["id"]}: решение относится к неприменимому или неизвестному фактору')
        return rows
