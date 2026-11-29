"""The XCRM operator's own legal entities and the parties to a commercial document."""
import re
import unicodedata

from workspace import paseo_access as access


def settings(state=None):
    if state is not None and 'companies' in state.get('paseo', {}):
        return state['paseo']['companies']
    return {'revision': 0, 'companies': [
        {'name': 'ООО «ТОПКЛИМАТ58»', 'inn': '', 'aliases': [
            'ТопКлимат', 'ТопКлимат58', 'ООО «ТопКлимат»', 'TopClimat', 'TopClimat58']},
        {'name': 'ИП Борисов', 'inn': '', 'aliases': []},
    ]}


def words(value):
    if not isinstance(value, str):
        return []
    value = unicodedata.normalize('NFKC', value).casefold().replace('ё', 'е')
    return re.findall(r'[^\W_]+', value)


def party_key(value):
    name = ' '.join(words(value))
    for long, short in (('общество с ограниченной ответственностью', 'ооо'),
                        ('индивидуальный предприниматель', 'ип')):
        if name.startswith(long+' '):
            name = short+' '+name[len(long)+1:]
    parts = name.split()
    if len(parts)>1 and parts[-1] in ('ооо','ип','пао','ао','зао','оао'):
        name = ' '.join([parts[-1], *parts[:-1]])
    return name.replace(' ', '')


def entrepreneur(value):
    parts = words(value)
    if parts[:2] == ['индивидуальный','предприниматель']:
        parts = ['ип', *parts[2:]]
    return parts[1:] if parts[:1] == ['ип'] else []


def save(state, data):
    current = settings(state)
    if not isinstance(data, dict) or type(data.get('revision')) is not int:
        access.fail(400, 'invalid_revision')
    if data['revision'] != current['revision']:
        access.fail(409, 'companies_changed')
    values = data.get('companies')
    if not isinstance(values, list) or len(values) > 64:
        access.fail(400, 'invalid_companies')
    companies, names, inns = [], set(), set()
    for row in values:
        if not isinstance(row, dict):
            access.fail(400, 'invalid_company')
        name = access.clean(row.get('name'), 160)
        key, inn, aliases = party_key(name), row.get('inn', ''), row.get('aliases', [])
        if not key or not isinstance(inn, str) or inn and not re.fullmatch(r'[0-9]{10}(?:[0-9]{2})?', inn):
            access.fail(400, 'invalid_company')
        if (key, inn) in names or inn and inn in inns:
            access.fail(400, 'duplicate_company')
        names.add((key, inn))
        inns.add(inn)
        if not isinstance(aliases, list) or len(aliases) > 24:
            access.fail(400, 'invalid_company')
        aliases = list(dict.fromkeys(access.clean(alias, 160) for alias in aliases))
        if any(not party_key(alias) for alias in aliases):
            access.fail(400, 'invalid_company')
        companies.append({'name': name, 'inn': inn, 'aliases': aliases})
    result = {'revision': current['revision'] + int(companies != current['companies']), 'companies': companies}
    access.registry(state)['companies'] = result
    return result


FORMATS = set('pdf xls xlsx xlsm doc docx docm dwg dxf dwf csv tsv rtf odt ods ppt pptx zip rar 7z '
              'xml html txt json png jpg jpeg svg tiff webp bim rvt ifc excel word autocad пдф эксель эксэль'.split())
FILE_WORDS = {'файл', 'файлы', 'файла', 'документ', 'документы', 'формат', 'таблица', 'версия', 'file',
              'в', 'и', 'формате', 'копия', 'оригинал', 'кп', 'смета', 'архив', 'проект', 'счет', 'реестр',
              'заказчик', 'клиент', 'покупатель', 'приложение', 'договор', 'чертеж'}
FILENAME = re.compile(r'\.(?:'+'|'.join(sorted(FORMATS))+r')(?=$|[\s»"\])])', re.I)


def possible_name(name):
    parts = words(name)
    if not parts or not any(c.isalpha() for c in ''.join(parts)):
        return False
    label = ' '.join(parts)
    if FILENAME.search(name) or re.fullmatch(
            r'(?:(?:клиент|заказчик|имя|покупатель) )?(?:не (?:указан\w*|установлен\w*|определ[её]н\w*|раскрыт\w*)|'
            r'неизвест\w*|без имени|уточняется|не применимо|unknown|not specified|n a|tbd)',label):
        return False
    if parts[0] in ('ооо', 'ао', 'пао', 'оао', 'зао', 'ип', 'мбу', 'гбу', 'фгбу', 'ано'):
        return len(parts) > 1
    if set(parts) & FORMATS:
        return False
    return not set(parts) <= FILE_WORDS


class Group:
    def __init__(self, config=None):
        self.names = {}
        self.inns = set()
        self.short_ips = {}
        for company in (config if config is not None else settings())['companies']:
            inn = company['inn']
            if inn:
                self.inns.add(inn)
            for name in [company['name'], *company['aliases']]:
                self.names.setdefault(party_key(name), set()).add(inn)
                ip = entrepreneur(name)
                if len(ip) == 1:
                    self.short_ips.setdefault(ip[0], set()).add(inn)

    def identify(self, name, inn=''):
        ident = str(inn or '').strip()
        known = self.names.get(party_key(name), set())
        if ident and ident in self.inns:
            return True
        if known:
            return not ident or '' in known or ident in known
        ip = entrepreneur(name)
        if len(ip) > 1 and ip[0] in self.short_ips and (not ident or '' in self.short_ips[ip[0]]):
            return None
        return False

    def own(self, name, inn=''):
        return self.identify(name, inn) is True


ROLE_FIELDS = {
    'buyer': ('buyer', 'customer', 'client', 'покупатель', 'заказчик', 'клиент'),
    'seller': ('supplier', 'seller', 'vendor', 'contractor', 'executor', 'поставщик', 'продавец', 'исполнитель', 'подрядчик'),
}
LABEL_NAMES = '|'.join(v for values in ROLE_FIELDS.values() for v in values)
ROLE_LABEL = re.compile(r'(?:^|[\n;,|]|\.\s+)\s*('+LABEL_NAMES+r')\s*[:–—]\s*', re.I)
INN = re.compile(r'\b(?:ИНН|INN)\s*[:№]?\s*([0-9]{12}|[0-9]{10})(?![0-9])', re.I)


def document_parties(metadata, text):
    """Use party fields and explicit labels. An INN belongs only to the party on its line."""
    result = {'buyer': set(), 'seller': set()}
    fields = {k.casefold(): v for k,v in (metadata or {}).items()}
    for side, labels in ROLE_FIELDS.items():
        for label in labels:
            name = fields.get(label)
            inn = fields.get(label+'_inn') or fields.get('inn_'+label) or ''
            if isinstance(name, str) or inn:
                result[side].add((name.strip() if isinstance(name,str) else '', str(inn).strip()))
    labels = list(ROLE_LABEL.finditer(text or ''))
    for i, match in enumerate(labels):
        stop = labels[i+1].start() if i+1 < len(labels) else len(text)
        value = re.split(r'[\n;|]', text[match.end():min(stop, match.end()+190)], maxsplit=1)[0].strip()
        label = match[1].casefold()
        inn = INN.search(value)
        name = re.split(r'[,;]|\s+\b(?:ИНН|КПП|ОГРН|адрес)\b', value, maxsplit=1, flags=re.I)[0]
        name = re.split(r'(?<=[»”"])\s|[.!?](?:\s|$)', name, maxsplit=1)[0].strip(' .')
        side = 'buyer' if label in ROLE_FIELDS['buyer'] else 'seller'
        if name or inn:
            result[side].add((name, inn[1] if inn else ''))
    for side, entries in result.items():
        entries = {(name,inn) for name,inn in entries if possible_name(name) or re.fullmatch(r'[0-9]{10}(?:[0-9]{2})?',inn)}
        known = {party_key(name) for name,inn in entries if name and inn}
        result[side] = {(name,inn) for name,inn in entries if inn or party_key(name) not in known}
    return result


# Commercial records also name parties in prose, e.g. "X — клиент Y" or
# "для X получен счёт поставщика". Capture a complete name before checking group membership.
LEGAL = r'(?:ООО|ПАО|АО|ОАО|ЗАО|ИП|индивидуальный предприниматель|общество с ограниченной ответственностью)'
QUOTED_NAME = r'(?:«[^»\n]{1,150}»|„[^“”\n]{1,150}[“”]|“[^”\n]{1,150}”|"[^"\n]{1,150}")'
NAME_WORD = r'[\w-]+'
PARTY = r'(?P<party>(?:'+LEGAL+r'[ \t]+)?(?:'+QUOTED_NAME+r'|'+NAME_WORD+r'(?:[ \t]+'+NAME_WORD+r'){0,6}))'
END_NAME = r'(?=[ \t]*(?:$|[,;:)|!?]|\.(?!\w)))'
START_CLAUSE = r'(?:^|[.,;:(|])[ \t]*'
RELATION = r'[ \t]+(?:[—–-][ \t]*|является[ \t]+)'
MODIFIERS = r'(?:(?:ключев\w*|повторн\w*|постоянн\w*|основн\w*|наш\w*|давн\w*)[ \t]+)*'
BUYING = r'(?:заказчик(?:ом)?|покупател(?:ь|ем)|клиент(?:ом)?)'
SELLING = r'(?:поставщик(?:ом)?|исполнител(?:ь|ем)|продав(?:ец|цом)|подрядчик(?:ом)?)'


def prose_patterns(role, opposite):
    return [START_CLAUSE+role+r'[ \t]+'+PARTY+END_NAME,
            START_CLAUSE+PARTY+RELATION+MODIFIERS+role+r'\b',
            RELATION+MODIFIERS+opposite+r'[ \t]+(?:компании[ \t]+)?'+PARTY+END_NAME]


PROSE_ROLES = [(side, re.compile(pattern, re.I | re.M)) for side, patterns in (
    ('sale', prose_patterns(SELLING, BUYING) + [
        r'\b(?:КП|коммерческое предложение|сч[её]т)[ \t]+от[ \t]+'+PARTY+END_NAME]),
    ('purchase', prose_patterns(BUYING, SELLING) + [
        r'\bдля[ \t]+'+PARTY+r'[ \t]+получен[ \t]+(?:и[ \t]+проверен[ \t]+)?сч[её]т[ \t]+(?:поставщика|от)\b']),
) for pattern in patterns]


def direction(group, parties, text=''):
    roles = {}
    for side, entries in parties.items():
        roles[side] = {group.identify(name, inn) for name, inn in entries}
    # Several different parties may be described in a single note.
    if any(len(flags) > 1 or None in flags for flags in roles.values()):
        return 'unknown'
    buyer, seller = roles['buyer'], roles['seller']
    if buyer == seller == {True}:
        return 'internal'
    hints = set()
    if buyer == {True}:
        hints.add('purchase')
    if seller == {True}:
        hints.add('sale')
    for side, pattern in PROSE_ROLES:
        for match in pattern.finditer(text):
            if re.search(r'\bне\s*$', text[max(0,match.start()-12):match.start()], re.I):
                continue
            following = text[match.end('party'):match.end('party')+30].lstrip(' ,\t')
            inn = INN.match(following)
            if group.own(match['party'], inn[1] if inn else ''):
                hints.add(side)
    if len(hints) > 1:
        return 'unknown'
    if hints:
        side = hints.pop()
        own_role = buyer if side == 'purchase' else seller
        return 'unknown' if own_role == {False} else side
    return 'other' if seller == {False} and buyer == {False} else 'unknown'
