"""Read public retail prices from selected XLSX worksheets, including merged kits."""
import posixpath
import re
import zlib
from collections import defaultdict
from decimal import Decimal
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from defusedxml import ElementTree as xml
from defusedxml.common import DefusedXmlException

from workspace.site_catalog import norm_sku

MAX_BYTES = 32 * 1024 * 1024
MAX_PRODUCTS = 1000
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
REL = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
CELL = re.compile(r'([A-Z]{1,3})([1-9][0-9]{0,6})')


class WorkbookError(ValueError):
    pass


def part(archive, path):
    info = archive.getinfo(path)
    if info.file_size > 8 * 1024 * 1024:
        raise WorkbookError('workbook_large')
    return xml.fromstring(archive.read(info), forbid_dtd=True)


def sheets(archive):
    entries = archive.infolist()
    if (len(entries) > 4000 or len({i.filename for i in entries}) != len(entries)
            or sum(i.file_size for i in entries) > 160 * 1024 * 1024):
        raise WorkbookError('workbook_large')
    paths = {}
    for link in part(archive, 'xl/_rels/workbook.xml.rels'):
        if link.get('Type', '').endswith('/worksheet') and link.get('TargetMode', 'Internal') == 'Internal':
            path = posixpath.normpath(posixpath.join('xl', link.get('Target', ''))).lstrip('/')
            if path.startswith('xl/worksheets/'):
                paths[link.get('Id')] = path
    result = {}
    for sheet in part(archive, 'xl/workbook.xml').iter(NS + 'sheet'):
        if sheet.get('state', 'visible') == 'visible' and sheet.get(REL + 'id') in paths:
            name = sheet.get('name', '')
            if not 1 <= len(name) <= 31 or name in result:
                raise WorkbookError('workbook_invalid')
            result[name] = paths[sheet.get(REL + 'id')]
    if not result or len(result) > 128:
        raise WorkbookError('workbook_invalid')
    return result


def cell_text(element):
    # Phonetic annotations and formatting runs are not part of the displayed text.
    return ''.join(t.text or '' for t in element.findall(NS + 't') +
                   element.findall(NS + 'r/' + NS + 't'))


def cell_value(cell, strings):
    kind = cell.get('t', 'n')
    raw = cell.findtext(NS + 'v', '')
    if kind == 's':
        if not raw.isdigit() or int(raw) >= len(strings):
            raise WorkbookError('workbook_invalid')
        return strings[int(raw)]
    if kind == 'inlineStr':
        inline = cell.find(NS + 'is')
        return cell_text(inline) if inline is not None else ''
    return raw if kind in ('n', 'str') else ''


def label(value):
    return ' '.join(value.casefold().replace('ё', 'е').split())


def rubles(value):
    value = re.sub(r'[\s\u00a0]', '', value).replace(',', '.')
    if not re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,2})?', value) or Decimal(value) <= 0:
        return None
    return format(Decimal(value), '.2f')


def worksheet_rows(sheet, strings):
    for row in sheet.iter(NS + 'row'):
        cells = {}
        n = int(row.get('r', '0'))
        for cell in row.iter(NS + 'c'):
            ref = CELL.fullmatch(cell.get('r', ''))
            if not ref or int(ref[2]) != n:
                raise WorkbookError('workbook_invalid')
            value = cell_value(cell, strings).strip()
            if value or cell.find(NS + 'f') is not None:
                cells[ref[1]] = value
        if cells:
            yield n, cells


def headers(rows):
    columns = {}
    for n, cells in rows:
        if n > 40:
            break
        for col, value in cells.items():
            title = label(value)
            if title in ('модель', 'артикул', 'sku', 'model'):
                columns['model'] = col
            elif title in ('комплект', 'kit'):
                columns['kit'] = col
            elif title in ('наименование', 'название', 'product name'):
                columns['name'] = col
            elif (re.search(r'ррц|рекомендованная розничная цена|\brrp\b', title) and re.search(r'руб|₽|\brub\b', title)
                  and not re.search(r'usd|eur|[$€]|опт|скидк|закуп|wholesale|discount', title)):
                if 'price' in columns and columns['price'] != col:
                    raise WorkbookError('workbook_headers')
                columns['price'] = col
        if 'price' in columns and 'model' in columns:
            return columns
    return None


def merged_cells(sheet, model, price, kit):
    # Covered cells can contain stale values in XML even though Excel displays only the anchor.
    covered, kit_spans, headings = set(), set(), set()
    span_cells = 0
    for merge in sheet.iter(NS + 'mergeCell'):
        bounds = [CELL.fullmatch(p) for p in merge.get('ref', '').split(':')]
        if len(bounds) != 2 or not all(bounds):
            raise WorkbookError('workbook_invalid')
        left, right = bounds
        a, first, b, last = left[1], int(left[2]), right[1], int(right[2])
        if last > 100000 or first > last:
            raise WorkbookError('workbook_large')
        if a == model and b != model and first == last:
            headings.add(first)
        for col in (price, model, kit):
            # Column names sort first by length, then alphabetically.
            if col and (len(a), a) <= (len(col), col) <= (len(b), b):
                if col == kit and a == kit and first != last:
                    kit_spans.add(first)
                if col in (model, price):
                    span_cells += last-first+1
                    if span_cells > 100000:
                        raise WorkbookError('workbook_large')
                    covered.update((col, n) for n in range(first + (a == col), last + 1))
    return covered, kit_spans, headings


def read_sheet(archive, path, name, strings, records, issues):
    sheet = part(archive, path)
    rows = worksheet_rows(sheet, strings)
    columns = headers(rows)
    if not columns:
        issues.append({'sheet': name, 'row': 0, 'code': 'headers'})
        return
    model, price, kit = columns['model'], columns['price'], columns.get('kit')
    covered, kit_spans, headings = merged_cells(sheet, model, price, kit)
    section = name
    for n, cells in rows:
        if len(records) + len(issues) > MAX_PRODUCTS * 4:
            raise WorkbookError('workbook_large')
        if (model, n) in covered:
            continue
        sku = ' '.join(cells.get(model, '').split())
        if (price, n) in covered:
            # Horizontal section headings often span the price column.
            if n in headings and sku and len(cells) == 1 and not re.search(r'[●•\n]', cells[model]):
                section = sku[:200]
            continue
        raw_price = cells.get(price, '')
        if label(sku).rstrip(':') in ('итого', 'всего', 'total', 'subtotal'):
            continue
        if not raw_price:
            if (sku and (price in cells or re.fullmatch(r'[A-Za-z0-9_()./+-]*\d[A-Za-z0-9_()./+-]*', sku)
                         or len(cells) > 1 and re.fullmatch(r'[\w()./+ -]{2,80}', sku)
                         and re.search(r'[A-Za-z].*\d|\d.*[A-Za-z]', sku))):
                issues.append({'sheet': name, 'row': n, 'sku': sku, 'code': 'price'})
            elif sku and len(cells) == 1 and not re.search(r'[●•\n]', cells[model]):
                section = sku[:200]
            continue
        pair = ' '.join(cells.get(kit, '').split())
        if kit and (n in kit_spans or kit in cells and not pair or re.search(r'\s[/+]\s', pair)
                    or pair and sku and re.match(re.escape(sku) + r'\s*[/+]', pair, re.I)):
            # A merged set with a missing formula cache cannot be priced as its first component.
            if not sku or not re.match(re.escape(sku) + r'\s*[/+]\s*\S', pair, re.I):
                issues.append({'sheet': name, 'row': n, 'sku': sku[:80], 'code': 'kit'})
                continue
            sku = pair
        amount = rubles(raw_price)
        if not sku or len(sku) > 80 or not norm_sku(sku) or not amount:
            issues.append({'sheet': name, 'row': n, 'sku': sku[:80], 'code': 'price' if not amount else 'sku'})
            continue
        records.append({'sku': sku, 'price': amount, 'sheet': name, 'row': n, 'section': section,
                        'name': ' '.join(cells.get(columns.get('name'), '').split())[:200]})


def read(file, selected=None):
    try:
        with ZipFile(file) as archive:
            visible = sheets(archive)
            if selected is None:
                return list(visible)
            if not selected or len(set(selected)) != len(selected) or set(selected) - visible.keys():
                raise WorkbookError('workbook_sheets')
            strings = []
            if 'xl/sharedStrings.xml' in archive.namelist():
                strings = [cell_text(si) for si in part(archive, 'xl/sharedStrings.xml').iter(NS + 'si')]
            records, issues = [], []
            for name in selected:
                read_sheet(archive, visible[name], name, strings, records, issues)
    except WorkbookError:
        raise
    except (BadZipFile, KeyError, ValueError, ParseError, DefusedXmlException, RuntimeError, OSError, EOFError, zlib.error):
        raise WorkbookError('workbook_invalid') from None
    grouped = defaultdict(list)
    for record in records:
        grouped[norm_sku(record['sku'])].append(record)
    unique = []
    for matches in grouped.values():
        if len({(r['sku'], r['price']) for r in matches}) > 1:
            issues.extend({k: r[k] for k in ('sheet', 'row', 'sku', 'price')} | {'code': 'duplicate'} for r in matches)
        else:
            unique.append(matches[0])
    if len(unique) > MAX_PRODUCTS or len(issues) > MAX_PRODUCTS * 4:
        raise WorkbookError('workbook_large')
    return unique, issues
