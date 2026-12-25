#!/usr/bin/env python3
"""用标准库解析 xlsx（台账），提取各实体 sheet 的成单数据行。

不依赖 openpyxl。xlsx = zip，工作表在 xl/worksheets/sheetN.xml，
字符串在 xl/sharedStrings.xml（共享字符串表）。
"""
import zipfile
import re
import os

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _col_to_idx(ref):
    """列引用（如 'A', 'S', 'AA'）→ 0-based 列索引。"""
    s = 0
    for ch in ref:
        s = s * 26 + (ord(ch) - ord("A") + 1)
    return s - 1


def _cell_ref(ref):
    """'S4' -> (col_idx, row)（row 1-based）。"""
    m = re.match(r"([A-Z]+)(\d+)", ref)
    col = _col_to_idx(m.group(1))
    row = int(m.group(2))
    return col, row


def read_ledger(path):
    """读取台账 xlsx，返回 {sheet名: [行数据列表]}。

    每个实体 sheet 的第 3 行是表头（19 列），第 4 行起是数据行。
    数据行里"唯一编码"列为空的行（预填空模板行）会被跳过。
    返回每行是 dict {列名: 值}。
    """
    z = zipfile.ZipFile(path)

    # 1. 共享字符串表
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        sxml = z.read("xl/sharedStrings.xml").decode("utf-8")
        for si in re.finditer(r"<si>(.*?)</si>", sxml, re.S):
            # 一个 si 可能含多个 <t>，拼接
            texts = re.findall(r"<t[^>]*>(.*?)</t>", si.group(1), re.S)
            shared.append("".join(texts))

    # 2. workbook.xml：sheet 名 → r:id
    wb = z.read("xl/workbook.xml").decode("utf-8")
    name_to_rid = dict(re.findall(r'<sheet[^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wb))

    # 3. rels：r:id → target
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    rid_to_target = dict(re.findall(r'Id="([^"]+)"[^>]*Target="([^"]+)"', rels))

    result = {}
    for name, rid in name_to_rid.items():
        target = rid_to_target.get(rid, "")
        if not target.startswith("worksheets/"):
            continue
        # target 可能是 "worksheets/sheet2.xml" 或 "/xl/worksheets/sheet2.xml"
        full = target if target.startswith("xl/") else "xl/" + target.lstrip("/")
        if full not in z.namelist():
            continue
        xml = z.read(full).decode("utf-8")

        # 解析 header 行（第 3 行）
        header = {}
        # 先收集所有单元格
        cells = {}  # (row, col) -> value
        for cm in re.finditer(r'<c r="([A-Z]+\d+)"([^>]*)>(.*?)</c>', xml, re.S):
            ref, attrs, body = cm.group(1), cm.group(2), cm.group(3)
            col, row = _cell_ref(ref)
            t = re.search(r't="(\w+)"', attrs)
            v = re.search(r"<v>(.*?)</v>", body, re.S)
            if v is None:
                cells[(row, col)] = ""
                continue
            val = v.group(1)
            if t and t.group(1) == "s":
                val = shared[int(val)] if int(val) < len(shared) else ""
            else:
                # 数字
                try:
                    val = float(val)
                    if val == int(val):
                        val = int(val)
                except ValueError:
                    pass
            cells[(row, col)] = val

        # 表头 = 第 3 行（动态识别列数：第 3 行所有非空单元格）
        header_cells = [col for (r, col) in cells.keys() if r == 3 and cells.get((r, col), "") != ""]
        if not header_cells:
            continue
        ncol = max(header_cells) + 1
        headers = [cells.get((3, col), "") for col in range(ncol)]

        # 跳过非实体 sheet（如"目录"）：首列表头不是"唯一编码"的 sheet 不是成单数据表
        if headers and headers[0] != "唯一编码":
            continue

        # 数据行 = 第 4 行起，直到"唯一编码"为空
        rows = []
        row = 4
        while True:
            uid = cells.get((row, 0), "")
            # 停止条件：没有这一行（全空）
            if not any((row, c) in cells for c in range(ncol)):
                break
            if uid == "":
                break
            rec = {}
            for col in range(ncol):
                rec[headers[col]] = cells.get((row, col), "")
            rows.append(rec)
            row += 1

        result[name] = rows

    return result


def read_ledger_summary(path):
    """读取台账，返回 {实体: {行数, 销售总价合计, 明细}}。"""
    data = read_ledger(path)
    summary = {}
    for sheet, rows in data.items():
        if not rows:
            summary[sheet] = {"count": 0, "total_amount": 0, "rows": []}
            continue
        total_amount = sum(float(r.get("销售总价") or 0) for r in rows)
        summary[sheet] = {
            "count": len(rows),
            "total_amount": total_amount,
            "rows": rows,
        }
    return summary
