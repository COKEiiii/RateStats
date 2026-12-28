"""Write the SGD promotion worksheet without an Excel process."""
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import re
import xml.etree.ElementTree as ET

from .report_format import fitted_height, set_columns, width_map
from .report_xml import Book, M, StyleMap, address, pos


def group_description(detail, manual_note=None):
    short={"rhb-sgd-promo":"定存促销","cimb-sgd-online":"普通在线","cimb-wwfd-online":"Why Wait",
           "cimb-preferred-welcome":"Preferred迎新","hlf-branch-promo":"普通促销","hlf-digital-promo":"定存促销",
           "boc-sgd-welcome":"新客户促销","singapura-sgd-online":"Vivid在线定存","maybank-sgd-bundle":"存款组合促销"}.get(detail.get("product_id"),"定存促销")
    short=detail.get('product_name') or short
    channels={"online":"在线","branch":"分行","branch_or_online":"分行/在线","online_banking|sc_mobile":"网银/SC Mobile",
              "branch_or_mobile":"分行/手机","branch_or_instruction":"分行/指令表单","staff_instruction":"分行/客户经理指令","hlf_digital":"HLF Digital"}
    audience={"premier_elite":"Premier Elite","premier_wealth":"Premier(财富/FX)","premier_standard":"Premier(无财富持仓)"}.get(detail.get("audience"),detail.get("audience","待核"))
    minimum=detail.get("amount_min");maximum=detail.get("amount_max")
    amount="金额待核" if minimum is None else "S$"+format(Decimal(str(minimum)),",.2f").rstrip("0").rstrip(".")
    if maximum is not None:amount+=" - "+("" if detail.get("max_inclusive") else "<")+format(Decimal(str(maximum)),",.2f").rstrip("0").rstrip(".")
    else:amount+="起"
    extra=";新资金" if detail.get("fresh_funds")=="yes" else ""
    if detail.get("rate_basis")=="unknown":extra+=";计息口径待核"
    if detail.get("bank")=="HLF" and detail.get("tenor_value")==8:extra+=";实际8个月"
    if detail.get("bank")=="CITI":extra+=";客户资格见明细"
    if detail.get("product_id")=="singapura-sgd-online":extra+=";须有Vivid储蓄账户"
    if detail.get("product_id")=="singapura-sgd-promo":extra+=";须有储蓄账户(新开S$200)"
    if detail.get("reference_quote") or (detail.get("bank")=="BOC" and detail.get("valid_from") and detail.get("valid_to")):
        extra+=f"\n公告期 {detail.get('valid_from')}–{detail.get('valid_to')}"
    if detail.get("product_id")=="maybank-sgd-bundle":
        terms=detail.get("conditions","")
        for pattern, replacement in ((r"组合有效年利率：([\d.]+)%",r"\n组合有效年利率\1%"),(r"附加存款比例：([\d.]+)%",r";须另存\1%并锁定")):
            terms=re.sub(pattern,replacement,terms)
        extra+=terms
    note=f"\n{manual_note}" if manual_note else ""
    rate=Decimal(str(detail.get("rate_pct",0)))
    return f"{short} / {audience} / {rate:.2f}%\n{detail.get('tenor_value')}{detail.get('tenor_unit')}; {amount}; {channels.get(detail.get('channel'),detail.get('channel','渠道待核'))}{extra}{note}"


def append_input_sheet(book, input_path, name):
    source_book = Book(input_path)
    if list(source_book.sheets) != [name]:
        raise ValueError('SGD input sheet name does not match the frozen plan')
    source = source_book.sheets[name]
    target = book.add_sheet(name)
    target.root[:] = [deepcopy(element) for element in source.root]
    target.root.attrib.update(source.root.attrib)
    target.data = target.root.find(M + 'sheetData')
    target.refresh()
    styles = StyleMap(book, source_book)
    for (row, column), cell in target.cells.items():
        if cell.get('s') is not None:
            cell.set('s', str(styles.get(cell.get('s'))))
        if cell.get('t') == 's':
            target.put(row, column, source.value(row, column))
    def date1904(workbook):
        properties = workbook.find(M + 'workbookPr')
        return properties is not None and properties.get('date1904') in ('1', 'true')
    shift = 1462 * (date1904(source_book.workbook) - date1904(book.workbook))
    if shift:
        for (row, column), node in target.cells.items():
            if row >= 4 and column in (10, 11) and node.get('t', 'n') == 'n':
                value = target.value(row, column)
                if isinstance(value, Decimal):
                    target.put(row, column, value + shift)
    return target


def rebuild_promotions(sheet, styles, inputs, plan):
    old_styles = {rc: int(c.get('s', '0')) for rc, c in sheet.cells.items()}
    template_last_row, template_last_col = sheet.maxrow, sheet.maxcol
    widths = width_map(sheet)
    cell_styles, fills = (styles.root.find(M + name) for name in ('cellXfs', 'fills'))
    merges = sheet.root.find(M + 'mergeCells')
    groups = {group['id']: group for group in plan['groups']}
    expected = {}
    added_groups = []
    if merges is None:
        merges = ET.Element(M + 'mergeCells')
        sheet.insert_element(merges)
    for group in plan['rainbow_groups']:
        col = int(group['col'])
        columns = range(col, col + 3)
        last_row = int(group['last_row'])
        new = col > 21
        if new:
            added_groups.append((col, last_row))
            for c, width in zip(columns, (19.83203125, 22.83203125, 50.83203125)):
                widths[c] = {'width': str(width), 'customWidth': '1'}
        fill_style = old_styles.get((3, col + 1)) if col <= template_last_col else None
        if fill_style is not None:
            pattern = fills[int(cell_styles[fill_style].get('fillId', '0'))].find(M + 'patternFill')
            color = pattern.find(M + 'fgColor') if pattern is not None and pattern.get('patternType') == 'solid' else None
            if color is None or not color.get('rgb'):
                fill_style = None
        for item in list(merges):
            ends = item.get('ref').split(':')
            r1, c1 = pos(ends[0])
            r2, c2 = pos(ends[-1])
            if r2 >= 3 and c1 <= col + 2 and c2 >= col:
                if r1 < 3 or c1 < col or c2 > col + 2:
                    raise ValueError(f'SGD tenor group intersects a merged area: {item.get("ref")}')
                merges.remove(item)
        for (r, c) in list(sheet.cells):
            if r >= 3 and c in columns and r <= max(last_row, template_last_row):
                sheet.put(r, c, None)
        for offset, title in enumerate((group['tenor'], 'Promo Rate', 'Condition')):
            c = col + offset
            sheet.put(2, c, title, old_styles.get((2, 1 + offset), 0) if new else None)
        for block in group['blocks']:
            start = int(block['target_start'])
            group_ref = block.get('group')
            if group_ref:
                detail_group = groups[group_ref] if isinstance(group_ref, str) else group_ref
                for offset, detail in enumerate(detail_group['details']):
                    r = start + offset
                    input_row = int(detail['input_row'])
                    value = inputs.value(input_row, 8)
                    if not isinstance(value, Decimal) or abs(value - Decimal(str(detail['rate_pct'])) / 100) > Decimal('1e-12'):
                        raise ValueError(f'SGD input rate does not match the frozen plan at H{input_row}')
                    formula = "'" + inputs.name.replace("'", "''") + f"'!H{input_row}"
                    base_style = old_styles.get((3, 2), 0) if new else old_styles.get((r, col + 1), 0)
                    style = styles.customize(base_style, format_code='0.00%', wrap=True if new else None,
                                             fill_style=fill_style)
                    sheet.put(r, col + 1, value, style, formula)
                    sheet.put(r, col + 2, group_description(detail))
                    sheet.height(r, 72 if detail.get('reference_quote') or detail.get('bank') == 'BOC' else 42)
                    expected[r, col + 1] = value, formula
            else:
                for offset, values in enumerate(block['rows']):
                    r = start + offset
                    prior = block.get('source_start')
                    for c, value in zip(columns, values):
                        style = old_styles.get((int(prior) + offset, c), 0) if prior and not new else None
                        sheet.put(r, c, value, style)
        labels = group.get('bank_labels')
        if not labels:
            labels = [{'bank': block['bank'], 'start': block['target_start'],
                       'end': int(block['target_start']) + len(block['rows']) - 1} for block in group['blocks']]
        for label in labels:
            start, end = int(label['start']), int(label['end'])
            for row in range(start, end + 1):
                sheet.put(row, col, label['bank'] if row == start else None)
            if start != end:
                ET.SubElement(merges, M + 'mergeCell', ref=f'{address(start, col)}:{address(end, col)}')
    if added_groups:
        set_columns(sheet, widths)
    for col, last_row in added_groups:
        for r in range(3, last_row + 1):
            for offset in (0, 2):
                style = styles.customize(old_styles.get((3, offset + 1), 0), wrap=True)
                sheet.cell(r, col + offset).set('s', str(style))
            if (r, col + 1) not in expected:
                style = styles.customize(old_styles.get((3, 2), 0), wrap=True)
                sheet.cell(r, col + 1).set('s', str(style))
            old = float(sheet.rows[r].get('ht', '0'))
            sheet.height(r, max(old, fitted_height([sheet.value(r, col + 2)], [50], 72)))
    if len(merges):
        merges.set('count', str(len(merges)))
    else:
        sheet.root.remove(merges)
    sheet.put(1, 1, f"{plan['as_of']} {plan['collection_label']}（待复核；各银行证据日见明细；其余保留底稿；改值后重新生成排序）")
    return expected


def write_sgd_rainbow(plan, input_path):
    target = Path(plan['rainbow_output'])
    if target.exists() or target.is_symlink():
        raise FileExistsError(f'SGD rainbow output exists: {target}')
    book = Book(plan['rainbow_template'])
    sheet = book.sheets['SGD Promotional Rate']
    # Preserve untouched worksheet and relationship parts byte for byte.
    for other in book.sheets.values():
        if other is not sheet:
            book.roots.pop(other.path, None)
    book.roots.pop('xl/sharedStrings.xml', None)
    inputs = append_input_sheet(book, input_path, plan['input_sheet'])
    expected = rebuild_promotions(sheet, StyleMap(book, book), inputs, plan)
    # Only the old calculation order becomes stale when formula cells move.
    for rel in list(book.rels):
        if rel.get('Type', '').endswith('/calcChain'):
            part = book.resolve('xl/workbook.xml', rel.get('Target'))
            book.parts.pop(part, None)
            book.rels.remove(rel)
            types = book.xml('[Content_Types].xml')
            for item in list(types):
                if item.get('PartName') == '/' + part:
                    types.remove(item)
    calc = book.workbook.find(M + 'calcPr')
    if calc is None:
        calc = ET.Element(M + 'calcPr')
        sheets = book.workbook.find(M + 'sheets')
        defined_names = book.workbook.find(M + 'definedNames')
        book.workbook.insert(list(book.workbook).index(defined_names if defined_names is not None else sheets) + 1, calc)
    calc.set('calcMode', 'auto')
    calc.set('fullCalcOnLoad', '1')
    with TemporaryDirectory(prefix='.sgd-rainbow-', dir=target.parent) as directory:
        staged = Path(directory) / 'rainbow.xlsx'
        book.save(staged)
        result = Book(staged).sheets[sheet.name]
        for (r, c), (value, formula) in expected.items():
            if result.value(r, c) != value or result.cells[r, c].findtext(M + 'f') != formula:
                raise ValueError(f'SGD rainbow formula or saved rate failed validation: {address(r, c)}')
        os.replace(staged, target)
