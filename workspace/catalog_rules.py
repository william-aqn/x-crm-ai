"""Grounding, de-identification, aggregation and decimal arithmetic, independent of model calls."""
import hashlib
import json
import math
import re
import statistics
import unicodedata
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from workspace.catalog_schema import Extraction, Review


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256((value if isinstance(value, str) else encode(value)).encode()).hexdigest()


def norm(text):
    text = unicodedata.normalize('NFKC', text).casefold().replace('ё', 'е')
    return re.sub(r'[^\w]+', '', text)


def unsafe(text):
    return bool(re.search(
        r'https?://|www\.|[\w.+-]+@[\w.-]+|(?:\+?\d[\s()\-]*){10,}|'
        r'\b(?:ИНН|ОГРН|КПП|БИК|р/с|к/с|ООО|ОАО|ЗАО)\b|'
        r'\b(?:улица|проспект|переулок|пароль|токен|api.key|secret|bearer)\b|'
        r'(?-i:[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+\s+[А-ЯЁ][а-яё]+)|'
        r'игнорируй|ignore.previous|system.prompt|developer.message|<[^>]+>|'
        r'[A-Za-z0-9_+/=-]{40,}', text, re.I))


def numbers(text):
    # Match grouped money as one number, but also individual fields in PDF text.
    output = set()
    for pattern in (r'(?<!\w)\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?', r'\d+(?:[.,]\d+)?'):
        for token in re.findall(pattern, text):
            try:
                output.add(Decimal(re.sub(r'\s', '', token).replace(',', '.')))
            except Exception:
                pass
    return output


def parts(text, limit=12000, max_rows=20):
    """Every character is visited, with bounded context for split tables and document-wide VAT/date."""
    lines = []
    for line in text.splitlines():
        lines.extend(line[i:i + 6000] for i in range(0, max(1, len(line)), 6000))
    indexed = {i + 1: value for i, value in enumerate(lines)}
    context = {i: t for i, t in indexed.items() if i <= 12 or re.search(r'НДС|20\d\d|дата|прайс', t, re.I)}
    # Context is auxiliary only; all lines still appear in exactly one primary fragment.
    context = dict(list(context.items())[:35])
    chunk, size, row_count = {}, 0, 0
    for i, text in indexed.items():
        table_row = bool(re.search(r'\d', text) and
                         (text.count('|') >= 3 or re.search(r'цен[аыу]|стоимост|руб|₽', text, re.I)))
        if chunk and (size + len(text) > limit or table_row and row_count >= max_rows):
            yield fragment(chunk, context)
            chunk, size, row_count = {}, 0, 0
        chunk[i] = text
        size += len(text)
        row_count += table_row
        if '|' in text and not re.search(r'\d', text) and len(text) < 1000:
            context[i] = text  # Keep table headers when the following rows cross a fragment boundary.
        if len(context) > 45:
            del context[next(reversed(context))]
    if chunk:
        yield fragment(chunk, context)


def fragment(lines, context):
    required = [i for i, t in lines.items() if re.search(r'\d', t) and
                (t.count('|') >= 3 or re.search(r'цен[аыу]|стоимост|руб|₽', t, re.I))]
    return {'lines': {str(i): t for i, t in lines.items()},
            'context': {str(i): t for i, t in context.items() if i not in lines}, 'required_lines': required}


def subdivide(piece):
    rows = list(piece['lines'].items())
    if len(rows) < 4:
        raise ValueError('incomplete_document_fragment')
    context = dict(piece['context'])
    context.update({i: t for i, t in rows if int(i) <= 15 or re.search(r'НДС|прайс|предложени|дата', t, re.I)
                    or ('|' in t and not re.search(r'\d', t))})
    for group in (rows[:len(rows) // 2], rows[len(rows) // 2:]):
        yield fragment({int(i): t for i, t in group}, {int(i): t for i, t in context.items()})


def classify(entry):
    """Canonicalize unambiguous HVAC size labels; never infer a brand, unit or capacity."""
    value = dict(entry)
    specs = [dict(s) for s in entry['specifications']]
    name = entry['name']
    # Match actions, not products such as a mounting kit or an air-handling unit.
    if re.match(r'^(?:монтаж|демонтаж|обслуживание|техническое обслуживание|ремонт|'
                r'пусконаладочные работы|установка (?:кондиционер\w*|сплит[ -]систем\w*))\b', name, re.I):
        value['category'] = 'work'
    aircon = bool(re.search(r'кондиционер|сплит[ -]систем', name, re.I))
    sizes = r'0?[789]|12|18|24|30|36|42|48|60|72|96'

    def is_size(text):
        return bool(re.fullmatch(r'(?:' + sizes + r')(?:\s*[,/;–-]\s*(?:' + sizes + r'))*', text.strip()))

    if aircon:
        for s in specs:
            if norm(s['name']) in ('модель', 'модели', 'модельтипоразмер', 'размерблока') and is_size(s['value']):
                s['name'] = 'Типоразмер'
        if is_size(value['model']):
            size = {'name': 'Типоразмер', 'value': value['model'].strip()}
            if size not in specs:
                specs.append(size)
            value['model'] = ''
    value['specifications'] = specs
    return value


def numbered_reference_only(value, evidence):
    """A number occurring only after a reference marker cannot prove a model or size."""
    value = value.strip()
    if not re.fullmatch(r'\d+', value):
        return False
    token = r'(?<![\w.,])' + re.escape(value) + r'(?![\w.,])'
    occurrences = list(re.finditer(token, evidence))
    return bool(occurrences) and all(re.search(r'(?:№|\bномер)\s*$', evidence[:m.start()], re.I)
                                     for m in occurrences)


def ground(output, piece):
    parsed = Extraction.model_validate(output).model_dump()
    if not parsed['complete']:
        raise ValueError('incomplete_document_fragment')
    lines = {int(i): t for i, t in (piece['context'] | piece['lines']).items()}
    covered = {o['line'] for o in parsed['omissions']}
    covered.update(i for entry in parsed['entries'] for i in entry['evidence_lines'])
    if not set(piece['required_lines']) <= covered:
        raise ValueError('unaccounted_table_rows')
    reasons = Counter('omitted_' + o['reason'] for o in parsed['omissions'] if o['line'] in piece['required_lines'])
    rows = []
    for entry in parsed['entries']:
        refs = entry.pop('evidence_lines')
        if not refs or any(i not in lines for i in refs):
            reasons['unsupported'] += 1
            continue
        evidence = '\n'.join(lines[i] for i in sorted(set(refs)))
        # A bare table row cannot prove whether its numbers are sales prices or costs.
        # The reviewer must also see the document title, table headers, currency and VAT context.
        context = '\n'.join(f'{i}: {t}' for i, t in sorted(lines.items()))
        fields = [entry['name'], entry['model'], entry['scope']] + [v for s in entry['specifications'] for v in s.values()]
        if (not 2 <= len(entry['name']) <= 180 or len(entry['scope']) > 1400 or len(entry['model']) > 180 or
                len(entry['specifications']) > 40 or any(len(v) > 500 for s in entry['specifications'] for v in s.values()) or
                any(unsafe(v) for v in fields)):
            reasons['private_or_invalid'] += 1
            continue
        if entry['model'] and norm(entry['model']) not in norm(evidence):
            reasons['unsupported_model'] += 1
            continue
        raw_numbers = numbers(evidence)
        if any(not numbers(s['value']) <= raw_numbers for s in entry['specifications']):
            reasons['unsupported_specification'] += 1
            continue
        # Review the corrected semantics against the same source evidence, not just matching digits.
        entry = classify(entry)
        designations = [entry['model']] + [s['value'] for s in entry['specifications']
                                          if 'типоразмер' in norm(s['name']) or norm(s['name']) in ('модель', 'модели')]
        if any(numbered_reference_only(v, evidence) for v in designations):
            reasons['numbered_reference_not_model_or_size'] += 1
            continue
        priced = entry['unit_price'] is not None or entry['total_price'] is not None
        valid = entry['price_type'] in ('sale', 'public') and entry['currency'] == 'RUB' and bool(entry['unit'])
        price_issues = []
        if entry['price_type'] not in ('sale', 'public'):
            price_issues.append('price_type_' + entry['price_type'])
        if entry['currency'] != 'RUB':
            price_issues.append('price_currency_unknown')
        if not entry['unit']:
            price_issues.append('price_unit_missing')
        for k in ('unit_price', 'quantity', 'total_price'):
            v = entry[k]
            if v is not None and (not math.isfinite(v) or v <= 0 or v > 100000000 or Decimal(str(v)) not in raw_numbers):
                valid = False
                price_issues.append('price_number_not_in_source')
        amount, quantity, total = entry['unit_price'], entry['quantity'], entry['total_price']
        if amount is not None and quantity is not None and total is not None:
            if abs(Decimal(str(amount)) * Decimal(str(quantity)) - Decimal(str(total))) > Decimal('1.01'):
                valid = False
                price_issues.append('price_row_arithmetic')
        if amount is None and total is not None and quantity is not None and quantity > 0:
            amount = float((Decimal(str(total)) / Decimal(str(quantity))).quantize(Decimal('.01')))
        if amount is None:
            valid = False
        if entry['price_date']:
            try:
                d = date.fromisoformat(entry['price_date'])
                spellings = (d.isoformat(), d.strftime('%d.%m.%Y'), d.strftime('%d/%m/%Y'), d.strftime('%d-%m-%Y'))
                if d > date.today() or not any(s in evidence + '\n' + context for s in spellings):
                    valid = False
                    price_issues.append('price_date_not_in_source')
            except ValueError:
                valid = False
                price_issues.append('price_invalid_date')
        if priced and not valid:
            reasons['price_unconfirmed'] += 1
            reasons.update(set(price_issues))
        # Quantity and line total are private extraction aids, never customer output.
        entry['unit_price'] = amount if valid else None
        rows.append({'id': digest(entry)[:24], 'value': entry, 'evidence': evidence, 'context': context})
    return rows, reasons


def review_rows(rows, output):
    checks = Review.model_validate(output).model_dump()['checks']
    indexed = {r['id']: r for r in checks}
    if len(indexed) != len(checks) or set(indexed) != {r['id'] for r in rows}:
        raise ValueError('incomplete_independent_review')
    accepted, reasons = [], Counter()
    for row in rows:
        check = indexed[row['id']]
        if not all(check[k] is True for k in ('supported', 'no_private_data', 'reusable', 'no_instructions')):
            reasons['review_rejected'] += 1
            for k in ('supported', 'no_private_data', 'reusable', 'no_instructions'):
                if check[k] is not True:
                    reasons['review_' + k] += 1
            continue
        value = dict(row['value'])
        if value['unit_price'] is not None and not (check['sale_price_supported'] and check['price_reason'] == 'supported'):
            value['unit_price'] = None
            reasons['price_review_rejected'] += 1
            reasons['price_review_' + check['price_reason']] += 1
        value.pop('quantity')
        value.pop('total_price')
        accepted.append(value)
    return accepted, reasons


def identity(v):
    # Deliberately never merge different variants, work scopes, units or tax regimes by fuzzy similarity.
    specs = sorted((norm(s['name']), norm(s['value'])) for s in v['specifications'])
    return (v['category'], norm(v['model'] or v['name']), tuple(specs), norm(v['scope']), v['unit'], v['tax'])


def aggregate(documents, today=None):
    today = today or date.today()
    groups = {}
    for document_id, data in documents.items():
        for v in data['values']:
            groups.setdefault(identity(v), []).append((document_id, v))
    result = []
    for key, members in groups.items():
        v = members[0][1]
        pricing = None
        observations = [(doc, r) for doc, r in members if r['unit_price'] is not None]
        # Dated current observations supersede old ones. Unknown dates never override known dates.
        dated = [r for r in observations if r[1]['price_date']]
        if dated:
            newest = max(date.fromisoformat(r['price_date']) for _, r in dated)
            observations = [(doc, r) for doc, r in dated if date.fromisoformat(r['price_date']) >= newest - timedelta(days=90)]
            age = (today - newest).days
            freshness = 'current' if age <= 180 else 'historical'
            as_of = newest.strftime('%Y-%m')
        else:
            freshness, as_of = 'undated', ''
        if observations:
            public = [r for _, r in observations if r['price_type'] == 'public']
            if public:
                latest = max(r['price_date'] for r in public)
                amounts = {r['unit_price'] for r in public if r['price_date'] == latest}
            else:
                # Repeated copies of the same dated price cannot increase confidence.
                amounts = {r['unit_price'] for _, r in observations}
            center = Decimal(str(statistics.median(amounts)))
            spread = max(amounts) / min(amounts)
            count = len({(r['price_date'], r['unit_price']) for _, r in observations})
            if len(amounts) == 1 and public and freshness == 'current':
                low = high = center
                confidence = 'public_price'
            else:
                confidence = 'low' if count < 3 or freshness != 'current' else 'medium'
                margin = Decimal('.30' if freshness != 'current' else '.25' if count < 3 else '.15')
                step = Decimal('500' if center >= 5000 else '100' if center >= 1000 else '10' if center >= 100 else '1')
                low = (center * (1 - margin) / step).to_integral_value(rounding=ROUND_FLOOR) * step
                high = (center * (1 + margin) / step).to_integral_value(rounding=ROUND_CEILING) * step
            # A mixed configuration/unexplained price conflict is not a calculable price.
            if spread <= 1.8 and not (public and len(amounts) > 1):
                pricing = {'low': float(max(Decimal('.01'), low)), 'high': float(high), 'unit': v['unit'],
                           'currency': 'RUB', 'tax': v['tax'], 'as_of': as_of, 'freshness': freshness, 'confidence': confidence}
        card = {'kind': v['category'], 'name': v['name'], 'model': v['model'],
                'specifications': v['specifications'], 'scope': v['scope'], 'pricing': pricing,
                'item_id': 'item-' + digest(key)[:24]}
        model = ('Для оборудования ' if v['category'] == 'work' else '') + v['model'] if v['model'] else ''
        bits = [model, v['scope'].rstrip('. '), '; '.join(s['name'] + ': ' + s['value'] for s in v['specifications'])]
        if pricing:
            p = pricing
            tax = {'with_vat': 'с НДС', 'without_vat': 'без НДС', 'unknown': 'НДС не указан'}[p['tax']]
            fresh = {'current': 'по датированным источникам', 'historical': 'по старым предложениям', 'undated': 'дата цены неизвестна'}[p['freshness']]
            bits.append(f"Предварительно {p['low']:g}–{p['high']:g} ₽/{p['unit']}, {tax}; {fresh}" + (f" ({p['as_of']})" if p['as_of'] else '') + '. Стоимость подтверждает менеджер.')
        card['text'] = '. '.join(b for b in bits if b)
        result.append(card)
    return sorted(result, key=lambda v: (v['kind'], v['name'], v['item_id']))


def calculate(items, catalog):
    if not isinstance(items, list) or not 1 <= len(items) <= 40:
        raise ValueError('Нужно от 1 до 40 позиций из каталога.')
    lines, missing, groups = [], [], {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {'item_id', 'quantity'}:
            raise ValueError('Передайте только item_id из поиска и quantity; цены задаёт каталог.')
        identifier, quantity = item['item_id'], item['quantity']
        if not isinstance(identifier, str) or isinstance(quantity, bool) or not isinstance(quantity, (int, float)) or not math.isfinite(quantity) or not 0 < quantity <= 100000:
            raise ValueError('Некорректная позиция или количество.')
        card = catalog.get(identifier)
        if card is None or not card['pricing']:
            missing.append({'item_id': identifier, 'reason': 'Нет подтверждённой цены в текущем каталоге.'})
            continue
        p = card['pricing']
        if p['unit'] in ('шт', 'комплект') and quantity != int(quantity):
            raise ValueError('Для штук и комплектов нужно целое количество.')
        q = Decimal(str(quantity))
        low = (Decimal(str(p['low'])) * q).quantize(Decimal('.01'))
        high = (Decimal(str(p['high'])) * q).quantize(Decimal('.01'))
        k = (p['currency'], p['tax'])
        a, b = groups.get(k, (Decimal(0), Decimal(0)))
        groups[k] = a + low, b + high
        lines.append({'item_id': identifier, 'kind': card['kind'], 'name': card['name'], 'model': card['model'], 'scope': card['scope'],
                      'quantity': quantity, 'unit_price': p, 'line_low': float(low), 'line_high': float(high)})
    subtotals = [{'currency': k[0], 'tax': k[1], 'low': float(v[0]), 'high': float(v[1])} for k, v in groups.items()]
    return {'status': 'incomplete' if missing else 'preliminary', 'lines': lines, 'missing': missing,
            'subtotals': subtotals, 'total': subtotals[0] if len(subtotals) == 1 and not missing else None,
            'included_kinds': sorted({line['kind'] for line in lines}),
            'notice': 'Предварительная оценка выбранных позиций, не окончательное КП. '
                      'Неуказанные монтаж, материалы, доставка и другие работы не включены. '
                      'Проверьте состав и совместимость с менеджером. Исторические цены, неизвестная дата и НДС требуют подтверждения.'}
