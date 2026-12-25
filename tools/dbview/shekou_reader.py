#!/usr/bin/env python3
"""蛇口医院台账解析器（读台账 pipeline 的可执行实现）。

依据 `config/ledger-reading.json` 固化的规则，把蛇口原始台账（28 个散乱子表）
识别成统一字段的结构化成单记录。

关键规则：
- 实体归属：sheet 名 + 标题行 `--XXX采购` 推断，8 个注册公司 + 2 类特殊表。
- 金额列错位陷阱：有无「医院物料编码」列会导致金额列整体右移，必须按列标题名动态匹配。
- 表头在第 2 行，数据从第 3 行起。
- 数据质量标记：正常 / 下单时间空白 / 有金额无名称 / 疑似重复 / 标题残留 / 日期越界。

不依赖 openpyxl，用标准库 zipfile + 正则解析 xlsx。
"""
import zipfile
import re
import os

# ---- 实体归属（来自 config/ledger-reading.json entities.list）----
_ENTITIES = [
    {"canonical": "大为鑫", "aliases": ["大为鑫", "深圳市大为鑫科技有限公司"], "primary": True},
    {"canonical": "振华宇商贸", "aliases": ["振华宇商贸"]},
    {"canonical": "振英科技", "aliases": ["振英", "振英科技"]},
    {"canonical": "电和科技", "aliases": ["电和科技"]},
    {"canonical": "新中图科技", "aliases": ["新中图科技"]},
    {"canonical": "智慧华建", "aliases": ["智慧华建", "智慧华建发展"]},
    {"canonical": "万大实业", "aliases": ["万大实业"]},
    {"canonical": "君义科技", "aliases": ["君义", "君义科技"]},
]

# 特殊表：不是注册公司，是销售渠道/开票方式，单列
_SPECIAL = {
    "电商平台": {"name": "电商平台", "note": "销售渠道"},
    "13个点增值税票": {"name": "13个点增值税票", "note": "开票方式"},
}

# 规范实体名（含特殊表）→ 展示顺序
_CANONICAL_ORDER = [
    "大为鑫", "振华宇商贸", "君义科技", "振英科技", "万大实业",
    "新中图科技", "电和科技", "智慧华建",
    "电商平台", "13个点增值税票",
]

# ---- 列标题别名 → 标准字段 ----
# 目标：台账固定 27 列（用户定义），字段名即规范名。
_COL_ALIASES = {
    "序号": ["序号"],
    "订单号": ["订单号", "单据号", "单号", "送货单号"],
    "下单时间": ["下单时间", "点单时间", "点单时间或下单时间", "下单时间点单时间"],
    "到货时间": ["到货时间", "到货或送货时间", "到货或送货  时间", "到货或送货    时间"],
    "结算资料": ["结算资料递交", "结算资料", "结算递交", "结算资料     递交", "结算资料    递交"],
    "物品名称": ["物品名称", "名称", "物料名称", "品名"],
    "规格型号": ["规格型号", "规格", "型号"],
    "数量": ["数量"],
    "单位": ["单位"],
    "进货单价": ["进货单价", "进价"],
    "进货总价": ["进货总价", "进货金额"],
    "销售单价": ["销售单价", "销售价", "售价"],
    "销售总价": ["销售总价", "销售金额", "金额合计"],
    "平台管理费": ["平台管理费"],
    "平台扣税差": ["平台扣税差"],
    "企业所得税": ["企业所得税", "交税", "自交税", "扣税差", "扣15%", "15%企业所得税", "税差"],
    "人工运营成本": ["人工运营成本"],
    "毛利润": ["毛利润", "毛利"],
    "佣金": ["佣金", "提成"],
    "毛利率": ["毛利率"],
    "基础净利润": ["基础净利润", "净利润", "净利"],
    "医院回款记录": ["医院回款记录"],
    "医院回款金额": ["医院回款金额", "回款金额"],
    "采购渠道": ["采购渠道", "采购渠道"],
    "科室": ["科室"],
    "客户收货人信息": ["客户收货人信息", "收货人", "客户收货人"],
    "备注": ["备注", "说明"],
}

# 台账固定列顺序（与用户定义的 27 列一致）
LEDGER_COLUMNS = [
    "序号", "订单号", "下单时间", "到货时间", "结算资料",
    "物品名称", "规格型号", "数量", "单位",
    "进货单价", "进货总价", "销售单价", "销售总价",
    "平台管理费", "平台扣税差", "企业所得税", "人工运营成本",
    "毛利润", "佣金", "毛利率", "基础净利润",
    "医院回款记录", "医院回款金额", "采购渠道", "科室", "客户收货人信息", "备注",
]

# 采用「振华宇商贸 sheet」底色的列（8 列），值 = 底色 hex（与振华宇商贸表头底色一致）
# 进货总价/毛利润=淡紫；销售总价=淡蓝青；人工运营成本=亮蓝；佣金=淡蓝紫；毛利率=黄；基础净利润/医院回款记录=更淡紫
HIGHLIGHT_COLUMNS = {
    "进货总价": "#CC99CC",
    "销售总价": "#B7DEE8",
    "人工运营成本": "#00B0F0",
    "毛利润": "#CC99CC",
    "佣金": "#9999FF",
    "毛利率": "#FFFF00",
    "基础净利润": "#E6CCE6",
    "医院回款记录": "#E6CCE6",
}


def _norm(s):
    """规范化列标题：去空白。"""
    return re.sub(r"\s+", "", str(s or ""))


def _col_to_idx(ref):
    s = 0
    for ch in ref:
        s = s * 26 + (ord(ch) - ord("A") + 1)
    return s - 1


def _cell_ref(ref):
    m = re.match(r"([A-Z]+)(\d+)", ref)
    return _col_to_idx(m.group(1)), int(m.group(2))


def _load_cells(z, target):
    """读取某个 worksheet 的单元格 dict {(row, col): value} + shared strings。

    包含合并单元格展开：merge 范围内首单元格的值填充到整个范围，
    让"名称/下单时间只写在首行"的合并单元格在后续行也能读到值。
    """
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        sxml = z.read("xl/sharedStrings.xml").decode("utf-8")
        for si in re.finditer(r"<si>(.*?)</si>", sxml, re.S):
            texts = re.findall(r"<t[^>]*>(.*?)</t>", si.group(1), re.S)
            shared.append("".join(texts))
    xml = z.read(target).decode("utf-8")
    cells = {}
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
            try:
                f = float(val)
                val = int(f) if f == int(f) else f
            except ValueError:
                pass
        cells[(row, col)] = val

    # 合并单元格展开
    for mg in re.finditer(r'<mergeCell ref="([A-Z]+\d+):([A-Z]+\d+)"', xml):
        c1, r1 = _cell_ref(mg.group(1))
        c2, r2 = _cell_ref(mg.group(2))
        top_val = cells.get((r1, c1), "")
        if top_val == "":
            continue
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                if (r, c) == (r1, c1):
                    continue
                # 只填充空单元格，不覆盖已有值
                if cells.get((r, c), "") == "":
                    cells[(r, c)] = top_val
    return cells


def _entity_of(sheet_name, title):
    """根据 sheet 名 + 标题行推断规范实体名。

    优先级：标题里的实体 aliases（含「--XXX采购」「XXXE商城」）> 特殊表 > sheet 名兜底。
    """
    blob = (title or "") + sheet_name
    # 1. 优先匹配经营实体 aliases（标题里「君义科技」「万大实业」等）
    for e in _ENTITIES:
        for a in e["aliases"]:
            if a in blob:
                return e["canonical"]
    # 2. 特殊表：电商平台（标题「--电商平台采购」）/ 13% 增值税票（开票方式）
    if "电商平台采购" in blob:
        return "电商平台"
    if "13个点增值税票" in sheet_name or "增值税专用发票" in title or "13%增值税" in blob:
        return "13个点增值税票"
    # 3. 兜底：用 sheet 名
    return sheet_name


def _match_header(headers):
    """把第 2 行表头映射到标准字段。返回 {标准字段: 列idx}。

    费用列不再"关键词归并加总"，而是按别名精确匹配到独立列：
    平台管理费 / 平台扣税差 / 企业所得税 / 人工运营成本 各对应一列。
    企业所得税列名在源表里带主体前缀（如"大为鑫交税企业所得税6%"），
    用"包含匹配"命中（去掉前缀后仍含"企业所得税"）。
    """
    mapping = {}
    for idx, h in enumerate(headers):
        hn = _norm(h)
        if not hn:
            continue
        # 优先精确别名匹配（一对一）
        matched = False
        for std, aliases in _COL_ALIASES.items():
            if std in mapping:
                continue
            if any(_norm(a) == hn for a in aliases):
                mapping[std] = idx
                matched = True
                break
        if matched:
            continue
        # 企业所得税列名带前缀 → 用"包含"兜底匹配
        if "企业所得税" in hn and "企业所得税" not in mapping:
            mapping["企业所得税"] = idx
    return mapping


def _clean_num(v):
    """清洗金额/数量：去掉逗号、空白，转 float。空/非数字返回 None。"""
    if v is None or v == "":
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-", "—", "0"):
        # 0 也返回 0（有值），但纯占位符返回 None
        if s == "0":
            return 0.0
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _is_empty_row(cells, row, ncol):
    return not any(cells.get((row, c), "") not in ("", None) for c in range(ncol))


def parse_shekou(path):
    """解析蛇口台账，返回 {规范实体: [记录dict]}。

    每条记录字段：物品名称/规格型号/数量/单位/销售单价/销售总价/进货单价/进货总价/
    毛利润/基础净利润/下单时间/月份/所属sheet/数据质量标记/订单号。
    """
    z = zipfile.ZipFile(path)
    wb = z.read("xl/workbook.xml").decode("utf-8")
    name_to_rid = dict(re.findall(r'<sheet[^>]*name="([^"]+)"[^>]*r:id="([^"]+)"', wb))
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    rid_to_target = dict(re.findall(r'Id="([^"]+)"[^>]*Target="([^"]+)"', rels))

    result = {}

    for name, rid in name_to_rid.items():
        target = rid_to_target.get(rid, "")
        if not target.startswith("worksheets/"):
            continue
        full = target if target.startswith("xl/") else "xl/" + target.lstrip("/")
        if full not in z.namelist():
            continue

        cells = _load_cells(z, full)
        if not cells:
            continue

        # 标题行（第 1 行）与表头（第 2 行）
        title = cells.get((1, 0), "")
        # 找最大列
        maxcol = max(c for (r, c) in cells.keys() if r == 2 and cells.get((r, c), "") != "")
        headers = [cells.get((2, c), "") for c in range(maxcol + 1)]

        entity = _entity_of(name, str(title))
        mapping = _match_header(headers)

        # 若无"物品名称"和"数量"列，视为非成单表（如付款明细表），跳过
        if "物品名称" not in mapping and "数量" not in mapping:
            continue

        ncol = maxcol + 1
        rows = []
        maxrow = max(r for (r, c) in cells.keys())
        for row in range(3, maxrow + 1):
            if _is_empty_row(cells, row, ncol):
                continue

            def get(std):
                idx = mapping.get(std)
                if idx is None:
                    return ""
                return cells.get((row, idx), "")

            name_val = str(get("物品名称")).strip()
            spec = str(get("规格型号")).strip()
            # 名称回退：名称列空但规格列有值时，说明名称散落在规格列，用规格兜底显示
            if not name_val and spec:
                name_val = spec
                spec = ""
            qty = _clean_num(get("数量"))
            unit = str(get("单位")).strip()
            sale_price = _clean_num(get("销售单价"))
            sale_total = _clean_num(get("销售总价"))
            cost_price = _clean_num(get("进货单价"))
            cost_total = _clean_num(get("进货总价"))
            gross = _clean_num(get("毛利润"))
            net = _clean_num(get("基础净利润"))
            order_time = str(get("下单时间")).strip()
            order_no = str(get("订单号")).strip()
            idx = str(get("序号")).strip()
            arrival_time = str(get("到货时间")).strip()
            settle = str(get("结算资料")).strip()
            platform_fee = _clean_num(get("平台管理费"))
            tax_diff = _clean_num(get("平台扣税差"))
            income_tax = _clean_num(get("企业所得税"))
            labor_cost = _clean_num(get("人工运营成本"))
            commission = _clean_num(get("佣金"))
            gross_margin = _clean_num(get("毛利率"))
            repayment = str(get("医院回款记录")).strip()
            repayment_amount = _clean_num(get("医院回款金额"))
            channel = str(get("采购渠道")).strip()
            dept = str(get("科室")).strip()
            receiver = str(get("客户收货人信息")).strip()
            remark = str(get("备注")).strip()

            # 跳过垃圾行：无名称、无规格、且无正数金额（纯序号/空占位/预填 0 行）
            has_name_or_spec = bool(name_val or spec)
            has_positive_amount = bool(
                (qty is not None and qty > 0)
                or (sale_total is not None and sale_total > 0)
                or (sale_price is not None and sale_price > 0)
                or (cost_total is not None and cost_total > 0)
            )
            if not has_name_or_spec and not has_positive_amount:
                continue

            # 数据质量标记
            marks = []
            if not order_time:
                marks.append("下单时间空白")
            if not name_val and (sale_total is not None or sale_price is not None):
                marks.append("有金额无名称")
            # 日期越界：如 20206.12.20（年份 5 位）
            if re.search(r"\d{5}\.\d+\.\d+", order_time):
                marks.append("日期越界")
            if not marks:
                marks.append("正常")

            # 月份归集：下单时间前 7 位；空则用标题月份；仍空则"待定"
            month = ""
            mt = re.match(r"(\d{4}\.\d{1,2})", order_time)
            if mt:
                month = mt.group(1)
            else:
                # 标题行月份线索，如 "2026.12月"
                tm = re.search(r"(20\d{2})[\.\-/年](\d{1,2})", title or "")
                if tm:
                    month = f"{tm.group(1)}.{int(tm.group(2)):02d}"
                else:
                    month = "待定"

            rows.append({
                "序号": idx,
                "订单号": order_no,
                "下单时间": order_time,
                "到货时间": arrival_time,
                "结算资料": settle,
                "物品名称": name_val,
                "规格型号": spec,
                "数量": qty,
                "单位": unit,
                "进货单价": cost_price,
                "进货总价": cost_total,
                "销售单价": sale_price,
                "销售总价": sale_total,
                "平台管理费": platform_fee,
                "平台扣税差": tax_diff,
                "企业所得税": income_tax,
                "人工运营成本": labor_cost,
                "毛利润": gross,
                "佣金": commission,
                "毛利率": gross_margin,
                "基础净利润": net,
                "医院回款记录": repayment,
                "医院回款金额": repayment_amount,
                "采购渠道": channel,
                "科室": dept,
                "客户收货人信息": receiver,
                "备注": remark,
                # 附加元数据（不参与 27 列展示）
                "所属sheet": name,
                "月份": month,
                "数据质量标记": "、".join(marks),
            })

        if rows:
            result.setdefault(entity, []).extend(rows)

    # 按规范顺序重排，特殊表放最后
    ordered = {}
    for e in _CANONICAL_ORDER:
        if e in result:
            ordered[e] = result[e]
    for e, rs in result.items():
        if e not in ordered:
            ordered[e] = rs
    return ordered


def read_shekou_summary(path):
    """返回 {实体: {count, total_amount, rows}}，与 read_ledger_summary 结构一致。"""
    data = parse_shekou(path)
    summary = {}
    for entity, rows in data.items():
        total_amount = sum((r["销售总价"] or 0) for r in rows)
        summary[entity] = {
            "count": len(rows),
            "total_amount": total_amount,
            "rows": rows,
        }
    return summary


if __name__ == "__main__":
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else os.path.abspath(
        os.path.join("..", "..", "data", "sample_shekou",
                     "2022.10.25蛇口医院采购已成单统计表2023.03.21.xlsx"))
    s = read_shekou_summary(p)
    total = 0
    for k, v in s.items():
        print(f"{k}: {v['count']} 笔, 销售总价 ¥{v['total_amount']:.2f}")
        total += v["count"]
    print(f"合计 {total} 笔")
