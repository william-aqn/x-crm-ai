import io
import os
import tempfile
import unittest
import zipfile
from xml.sax.saxutils import escape

os.environ.setdefault('WORKSPACE_DATA', tempfile.mkdtemp(prefix='price-workbook-tests-'))
from workspace import price_workbook


def worksheet(rows, merges=()):
    body = []
    for i, row in enumerate(rows, 1):
        cells = []
        for column, value in row.items():
            ref = f'{column}{i}'
            if isinstance(value, str):
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>')
            elif isinstance(value, tuple):
                cells.append(f'<c r="{ref}" t="str"><f>{escape(value[0])}</f><v>{escape(value[1])}</v></c>')
            else:
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
        body.append(f'<row r="{i}">{"".join(cells)}</row>')
    merged = ''.join(f'<mergeCell ref="{m}"/>' for m in merges)
    return f'<worksheet xmlns="{price_workbook.NS[1:-1]}"><sheetData>{"".join(body)}</sheetData><mergeCells>{merged}</mergeCells></worksheet>'


def workbook(parts, *, large=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        sheets, links = [], []
        for i, (name, state, content) in enumerate(parts, 1):
            sheets.append(f'<sheet name="{name}" state="{state}" r:id="rId{i}"/>')
            links.append(f'<Relationship Id="rId{i}" Type="{price_workbook.REL[1:-1]}/worksheet" Target="worksheets/sheet{i}.xml"/>')
            z.writestr(f'xl/worksheets/sheet{i}.xml', content)
        z.writestr('xl/workbook.xml', f'<workbook xmlns="{price_workbook.NS[1:-1]}" xmlns:r="{price_workbook.REL[1:-1]}"><sheets>{"".join(sheets)}</sheets></workbook>')
        z.writestr('xl/_rels/workbook.xml.rels', '<Relationships>' + ''.join(links) + '</Relationships>')
        if large:
            z.writestr('xl/media/image1.jpg', bytes(8 * 1024 * 1024), zipfile.ZIP_STORED)
    return buf.getvalue()


class WorkbookTests(unittest.TestCase):
    def test_selected_sheets_merged_prices_duplicate_conflicts_and_cached_set(self):
        rows = [{'D': 'РРЦ, руб.', 'E': 'Оптовая цена, руб.', 'F': 'Розничная цена, USD'},
                {'A': 'Модель', 'B': 'Комплект'}, {'A': 'Indoor and outdoor units'},
                {'A': 'IN-1', 'B': ('CONCAT(A4,A5)', 'IN-1 / OUT-1'), 'D': 12000, 'E': 4500},
                {'A': 'OUT-1', 'D': 999, 'F': 8},
                {'A': 'AC-2', 'D': '3 000,50'}, {'A': 'AC-2', 'D': 3000.50},
                {'A': 'ACC', 'D': 200}, {'A': 'ACC', 'D': 250}, {'A': 'AC-3', 'E': 500},
                {'A': 'IN-4', 'B': ('CONCAT(A11,A12)', ''), 'D': 12000}, {'A': 'OUT-4', 'F': 600}]
        winter = [{'A': 'Модель', 'B': 'Комплементарные внутренние блоки', 'K': 'РРЦ, ₽'},
                  {'A': 'OUT-5 WS-RAC-73', 'B': 'IN-5…24', 'K': 13500}]
        file = io.BytesIO(workbook([('RAC', 'visible', worksheet(rows, ['B4:B5', 'D4:D5', 'B11:B12', 'D11:D12'])),
            ('Winter', 'visible', worksheet(winter)), ('Cover', 'visible', worksheet([{'A': 'Contents'}])),
            ('Ignored', 'visible', 'not XML'), ('Private', 'hidden', 'not XML')]))
        self.assertEqual(price_workbook.read(file), ['RAC', 'Winter', 'Cover', 'Ignored'])
        products, issues = price_workbook.read(file, ['RAC', 'Winter', 'Cover'])
        self.assertEqual([(r['sku'], r['price'], r['row']) for r in products],
                         [('IN-1 / OUT-1', '12000.00', 4), ('AC-2', '3000.50', 6), ('OUT-5 WS-RAC-73', '13500.00', 2)])
        self.assertCountEqual([(i['code'], i['row']) for i in issues],
                              [('duplicate', 8), ('duplicate', 9), ('price', 10), ('kit', 11), ('headers', 0)])
        for selection in ([], ['Winter', 'Winter'], ['Private'], ['Missing']):
            with self.assertRaisesRegex(price_workbook.WorkbookError, 'workbook_sheets'):
                price_workbook.read(file, selection)

    def test_mixed_currency_wholesale_or_missing_formulas_do_not_supply_a_price(self):
        def parse(header, amount):
            rows = [{'A': 'SKU', 'B': header}, {'A': 'M-1', 'B': amount}]
            return price_workbook.read(io.BytesIO(workbook([('List', 'visible', worksheet(rows))])), ['List'])
        for col in ('РРЦ, руб./USD', 'Розничная цена, USD', 'Оптовая цена, руб.', 'РРЦ со скидкой, руб.'):
            self.assertEqual(parse(col, 123)[1][0]['code'], 'headers')
        for amount in (('A3+B3', ''), 0, 'по запросу', '-10', '1.234'):
            self.assertEqual(parse('РРЦ, руб.', amount)[1][0]['code'], 'price')
