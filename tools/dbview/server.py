#!/usr/bin/env python3
"""流程数据库可视化看板后端 —— 实时读 db/flow.db，提供 JSON API 与静态页面。

v0.2.0：在看板基础上新增概览指标、商品项完整链路、数据一致性校验、交付/台账聚合。
"""
import sqlite3
import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler

from ledger_reader import read_ledger_summary
from shekou_reader import read_shekou_summary, LEDGER_COLUMNS, HIGHLIGHT_COLUMNS

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "db", "flow.db")
DB_PATH = os.path.abspath(DB_PATH)
LEDGER_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "templates", "规范台账模板_客户名.xlsx")
LEDGER_PATH = os.path.abspath(LEDGER_PATH)
SHEKOU_PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", "data", "sample_shekou",
    "2022.10.25蛇口医院采购已成单统计表2023.03.21.xlsx")
SHEKOU_PATH = os.path.abspath(SHEKOU_PATH)

# 可切换的台账数据源：key → (显示名, 绝对路径, 解析器)
LEDGER_SOURCES = {
    "template": ("规范台账模板", LEDGER_PATH, "template"),
    "shekou": ("蛇口医院台账", SHEKOU_PATH, "shekou"),
}

TABLES = ["request", "item", "sourcing", "quote_version", "approval",
          "delivery", "ledger_ref", "event"]

# 8 个表名中英对照（使用者不懂英语，表名需双语）
TABLE_NAMES = {
    "request": "客户申请",
    "item": "商品项",
    "sourcing": "寻货记录",
    "quote_version": "报价版本",
    "approval": "审批记录",
    "delivery": "送货记录",
    "ledger_ref": "台账更新引用",
    "event": "流程事件",
}

# 字段名中英对照（列名需双语，值仍保留原始内容）
COLUMN_NAMES = {
    # 通用
    "id": "内部主键",
    "item_id": "商品项ID",
    "request_id": "申请ID",
    "version": "版本号",
    "status": "状态",
    "at": "时间",
    "source": "来源",
    "created_at": "创建时间",
    "updated_at": "更新时间",
    # request
    "customer": "客户名",
    "received_at": "收到时间",
    "raw_ref": "原始资料引用",
    # item
    "product_id": "产品ID",
    "raw_desc": "原始描述",
    "std_name": "标准化名称",
    "brand": "品牌",
    "spec": "规格",
    "unit": "单位",
    "qty": "数量",
    "evidence_ref": "证据引用",
    "info_status": "信息确认状态",
    "current_status": "当前状态",
    # sourcing
    "candidate": "候选商品",
    "supplier": "供应商/平台",
    "match_basis": "匹配依据",
    "collected_at": "采集时间",
    "confirmed": "确认状态",
    # quote_version
    "quote_id": "报价单ID",
    "unit_price": "单价",
    "amount": "金额",
    "valid_until": "有效期",
    # approval
    "quote_version_id": "报价版本ID",
    "decision": "审批决定",
    "comment": "意见",
    "operator": "操作人",
    # delivery
    "delivery_id": "送货单ID",
    "approved_quote": "关联已批准报价",
    "delivered_qty": "本次交付数量",
    # ledger_ref
    "ledger_ref_code": "台账唯一编码",
    "error": "错误说明",
    # event
    "from_state": "变化前状态",
    "to_state": "变化后状态",
    "actor": "操作者/来源",
    "summary": "变更摘要",
}


def query(sql, args=()):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(sql, args)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def build_payload(ledger_key="template"):
    payload = {}

    # 各表记录数
    counts = {}
    for t in TABLES:
        try:
            counts[t] = query(f"SELECT COUNT(*) AS c FROM {t}")[0]["c"]
        except Exception:
            counts[t] = 0
    payload["counts"] = counts

    # item 状态分布
    payload["status_dist"] = query(
        "SELECT current_status AS s, COUNT(*) AS c FROM item GROUP BY current_status ORDER BY c DESC"
    )

    # item 列表（含客户）
    payload["items"] = query(
        """SELECT i.item_id, i.std_name, i.spec, i.qty, i.unit, i.current_status,
                  r.customer, r.request_id
           FROM item i LEFT JOIN request r ON i.request_id = r.request_id
           ORDER BY i.item_id"""
    )

    # event 时间线（按 item 分组）
    payload["events"] = query(
        """SELECT e.item_id, e.from_state, e.to_state, e.version, e.actor, e.at, e.summary
           FROM event e ORDER BY e.at, e.id"""
    )

    # ===== v0.2.0 新增：概览指标、链路、校验、交付聚合 =====

    # 概览指标
    def count_status(sql, args=()):
        rows = query(sql, args)
        return rows[0]["c"] if rows else 0

    overview = {}
    overview["item_total"] = count_status("SELECT COUNT(*) AS c FROM item")
    overview["request_total"] = count_status("SELECT COUNT(*) AS c FROM request")
    # 状态分组
    overview["status_dist"] = query(
        "SELECT current_status AS s, COUNT(*) AS c FROM item GROUP BY current_status ORDER BY c DESC"
    )
    # 在办（尚未到终态：排除 已登记/已取消）
    overview["in_progress"] = count_status(
        "SELECT COUNT(*) AS c FROM item WHERE current_status NOT IN ('已登记','已取消')"
    )
    overview["registered"] = count_status(
        "SELECT COUNT(*) AS c FROM item WHERE current_status='已登记'"
    )
    overview["cancelled"] = count_status(
        "SELECT COUNT(*) AS c FROM item WHERE current_status='已取消'"
    )
    # 已批准报价金额合计（只统计 status='已批准' 且未被冲销的 item）
    amt = query(
        """SELECT COALESCE(SUM(q.amount),0) AS s FROM quote_version q
           WHERE q.status='已批准'"""
    )
    overview["approved_amount"] = amt[0]["s"] if amt else 0
    # 台账累计金额（已更新状态，排除冲销）
    led_amt = query(
        """SELECT COALESCE(SUM(COALESCE(q.amount,0)),0) AS s
           FROM ledger_ref l
           JOIN quote_version q ON q.item_id = l.item_id
           WHERE l.status='已更新' AND q.status='已批准'"""
    )
    overview["ledger_amount"] = led_amt[0]["s"] if led_amt else 0
    payload["overview"] = overview

    # 每个 item 的完整链路聚合
    items_full = query(
        """SELECT i.id, i.item_id, i.request_id, i.product_id, i.raw_desc, i.std_name,
                  i.brand, i.spec, i.unit, i.qty, i.evidence_ref, i.info_status, i.current_status,
                  r.customer, r.received_at, r.source
           FROM item i LEFT JOIN request r ON i.request_id = r.request_id
           ORDER BY i.id"""
    )
    item_ids = [it["item_id"] for it in items_full]

    # 交付聚合：累计交付 + 明细
    delivery_agg = {}
    if item_ids:
        qmarks = ",".join("?" * len(item_ids))
        rows = query(
            f"""SELECT item_id, COUNT(*) AS batches, COALESCE(SUM(delivered_qty),0) AS delivered
                FROM delivery WHERE item_id IN ({qmarks}) GROUP BY item_id""",
            item_ids,
        )
        for r in rows:
            delivery_agg[r["item_id"]] = r
        # 送货明细
        detail_rows = query(
            f"""SELECT item_id, delivery_id, approved_quote, delivered_qty, status, at
                FROM delivery WHERE item_id IN ({qmarks}) ORDER BY at, id""",
            item_ids,
        )
        delivery_detail = {}
        for r in detail_rows:
            delivery_detail.setdefault(r["item_id"], []).append(r)

    # 报价聚合：已批准版本 + 最新版本
    quote_agg = {}
    if item_ids:
        qmarks = ",".join("?" * len(item_ids))
        rows = query(
            f"""SELECT item_id, quote_id, version, qty, unit_price, amount, valid_until, status, created_at
                FROM quote_version WHERE item_id IN ({qmarks}) ORDER BY version, id""",
            item_ids,
        )
        for r in rows:
            quote_agg.setdefault(r["item_id"], []).append(r)

    # 台账引用聚合
    ledger_agg = {}
    if item_ids:
        qmarks = ",".join("?" * len(item_ids))
        rows = query(
            f"""SELECT item_id, ledger_ref_code, status, updated_at, error
                FROM ledger_ref WHERE item_id IN ({qmarks}) ORDER BY id""",
            item_ids,
        )
        for r in rows:
            ledger_agg.setdefault(r["item_id"], []).append(r)

    # 事件按 item 分组
    events_by_item = {}
    if item_ids:
        qmarks = ",".join("?" * len(item_ids))
        rows = query(
            f"""SELECT item_id, from_state, to_state, version, actor, at, summary
                FROM event WHERE item_id IN ({qmarks}) ORDER BY id""",
            item_ids,
        )
        for r in rows:
            events_by_item.setdefault(r["item_id"], []).append(r)

    # 组装 item 完整链路 + 一致性校验
    def latest(rows, key="status"):
        return rows[-1][key] if rows else None

    items_out = []
    checks = []
    for it in items_full:
        iid = it["item_id"]
        qty = it["qty"] or 0
        delivered = (delivery_agg.get(iid) or {}).get("delivered", 0) or 0
        remaining = qty - delivered
        quotes = quote_agg.get(iid, [])
        approved_quote = None
        for q in quotes:
            if q["status"] == "已批准":
                approved_quote = q
        ledgers = ledger_agg.get(iid, [])
        ledger_latest_status = latest(ledgers) if ledgers else None
        evs = events_by_item.get(iid, [])
        event_latest_state = evs[-1]["to_state"] if evs else None

        # 一致性校验规则
        issues = []
        # 1. 状态双写：item.current_status 与 event 最新 to_state 是否一致
        if evs and event_latest_state != it["current_status"]:
            issues.append(f"状态双写不一致：item={it['current_status']}，event最新={event_latest_state}")
        # 2. 剩余数量：已登记/已交付后剩余应为 0，未完成且剩余为负则异常
        if remaining < 0:
            issues.append(f"交付数量异常：累计交付 {delivered} 超过申请 {qty}")
        if it["current_status"] == "已登记" and remaining > 0:
            issues.append(f"已登记但仍有剩余 {remaining}（交付未达申请量）")
        if it["current_status"] == "已登记" and not ledger_latest_status:
            issues.append("已登记但无台账更新引用")
        if it["current_status"] == "已取消" and remaining > 0 and ledger_latest_status not in ("已冲销",):
            issues.append("已取消但台账未冲销")
        # 3. 卡住判定：停在中间态且无最近推进
        stuck_states = ("待寻货", "待确认商品", "报价草稿", "人工检阅中", "修改中", "送货单待制作", "台账待更新")
        is_stuck = it["current_status"] in stuck_states
        # 4. 信息不全：无 std_name 或 qty 为 0 或 unit 空
        if not it["std_name"]:
            issues.append("商品名称缺失")
        if not it["unit"] and qty > 0:
            issues.append("单位缺失")
        if qty == 0:
            issues.append("申请数量为 0")

        items_out.append({
            "item_id": iid,
            "request_id": it["request_id"],
            "customer": it["customer"],
            "std_name": it["std_name"],
            "brand": it["brand"],
            "spec": it["spec"],
            "unit": it["unit"],
            "qty": qty,
            "raw_desc": it["raw_desc"],
            "info_status": it["info_status"],
            "current_status": it["current_status"],
            "received_at": it["received_at"],
            "source": it["source"],
            # 聚合
            "delivered": delivered,
            "remaining": remaining,
            "delivery_batches": (delivery_agg.get(iid) or {}).get("batches", 0),
            "delivery_detail": delivery_detail.get(iid, []),
            "quotes": quotes,
            "approved_quote": approved_quote,
            "ledgers": ledgers,
            "ledger_latest_status": ledger_latest_status,
            "events": evs,
            "event_latest_state": event_latest_state,
            # 校验
            "issues": issues,
            "is_stuck": is_stuck,
        })
        checks.append({
            "item_id": iid,
            "std_name": it["std_name"],
            "current_status": it["current_status"],
            "is_stuck": is_stuck,
            "issues": issues,
        })

    payload["items_full"] = items_out
    payload["checks"] = checks
    payload["stuck_items"] = [c for c in checks if c["is_stuck"]]
    payload["issue_items"] = [c for c in checks if c["issues"]]

    # 各表全量数据（供"点开看表"）
    tables = {}
    for t in TABLES:
        try:
            tables[t] = query(f"SELECT * FROM {t} ORDER BY rowid DESC LIMIT 200")
        except Exception:
            tables[t] = []
    payload["tables"] = tables
    payload["table_names"] = TABLE_NAMES
    payload["column_names"] = COLUMN_NAMES

    # 台账数据（各实体 sheet 的成单记录）
    try:
        if ledger_key not in LEDGER_SOURCES:
            ledger_key = "template"
        ledger_display, ledger_path, ledger_kind = LEDGER_SOURCES[ledger_key]
        if ledger_kind == "shekou":
            payload["ledger"] = read_shekou_summary(ledger_path)
        else:
            payload["ledger"] = read_ledger_summary(ledger_path)
        payload["ledger_path"] = ledger_path
        payload["ledger_name"] = os.path.basename(ledger_path)
        payload["ledger_key"] = ledger_key
        payload["ledger_display"] = ledger_display
        # 台账固定 27 列 + 需底色高亮的列（供前端按序渲染与着色）
        payload["ledger_columns"] = LEDGER_COLUMNS
        payload["ledger_highlight"] = HIGHLIGHT_COLUMNS
        payload["ledger_sources"] = [
            {"key": k, "display": v[0]} for k, v in LEDGER_SOURCES.items()
        ]
    except Exception as e:
        payload["ledger"] = {"_error": str(e)}
        payload["ledger_name"] = ""
        payload["ledger_key"] = ledger_key
        payload["ledger_display"] = ""
        payload["ledger_sources"] = [{"key": k, "display": v[0]} for k, v in LEDGER_SOURCES.items()]

    return payload


def chat_reply(text):
    """chatbot：委托 agent 编排层处理（意图识别 + 能力分派 + guardrail）。

    阶段 1 用规则分派器；阶段 2 接 LLM 后此处改为调 LLM 意图识别。
    """
    import sys
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "agent"))
    import orchestrator
    result = orchestrator.handle(text or "")
    return result["reply"]

    # ---- 以下为旧规则原型，已由 orchestrator 取代 ----
    data = build_payload()
    overview = data["overview"]
    items = data["items_full"]
    stuck = data["stuck_items"]
    issues = data["issue_items"]
    q = (text or "").strip()

    def money(n):
        return "¥" + format(int(n), ",") if n else "¥0"

    # 1. 台账问询（明确的"台账/成单/实体/净利润"优先，避免被"多少/金额"抢走）
    if any(k in q for k in ("台账", "成单", "实体", "净利润")):
        led = data.get("ledger") or {}
        if led.get("_error"):
            return f"台账读取失败：{led['_error']}"
        names = [n for n in led.keys() if not n.startswith("_")]
        total_c = sum(led[n]["count"] for n in names)
        total_a = sum(led[n]["total_amount"] for n in names)
        lines = [f"台账共 {len(names)} 个经营实体，{total_c} 笔成单，销售总价 {money(total_a)}。"]
        lines.append("各实体：")
        for n in names:
            lines.append(f"· {n}：{led[n]['count']} 笔，销售 ¥{format(int(led[n]['total_amount']), ',')}")
        return "\n".join(lines)

    # 2. 异常/卡住问询
    if any(k in q for k in ("异常", "卡住", "问题", "出错", "不一致", "有错")):
        lines = []
        if issues:
            for c in issues:
                lines.append(f"· {c['item_id']}（{c['current_status']}）：{'；'.join(c['issues'])}")
        else:
            lines.append("· 无数据异常")
        lines.append("")
        if stuck:
            for c in stuck:
                if any(x["item_id"] == c["item_id"] for x in issues):
                    continue
                lines.append(f"· {c['item_id']}（{c['current_status']}）：停在中间态待推进")
        return "异常与卡住事项：\n" + "\n".join(lines)

    # 3. 单个商品项查询（按 item_id 或名称/客户关键词）
    # 先精确匹配 item_id
    hit = next((it for it in items if it["item_id"].lower() == q.lower()), None)
    if hit is None:
        # 模糊匹配：名称/客户/规格含关键词
        cands = [it for it in items if q and (q in (it["std_name"] or "") or q in (it["customer"] or "") or q in (it["spec"] or ""))]
        if len(cands) == 1:
            hit = cands[0]
        elif len(cands) > 1:
            names = "、".join(f"{it['item_id']}（{it['std_name']}）" for it in cands[:5])
            more = f" 等 {len(cands)} 项" if len(cands) > 5 else ""
            return f"匹配到 {len(cands)} 个商品项：{names}{more}。请输入完整 item_id 查看其中一项。"
    if hit is not None:
        aq = hit.get("approved_quote")
        lines = [
            f"商品项 {hit['item_id']}",
            f"· 名称：{hit['std_name'] or '—'}",
            f"· 客户：{hit['customer'] or '—'}",
            f"· 规格：{hit['spec'] or '—'}",
            f"· 申请数量：{hit['qty']} {hit['unit'] or ''}",
            f"· 当前状态：{hit['current_status']}",
            f"· 已交付 {hit['delivered']}，剩余 {hit['remaining']}",
        ]
        if aq:
            lines.append(f"· 已批准报价：单价 ¥{format(aq['unit_price'], ',')}，金额 ¥{format(aq['amount'], ',')}")
        if hit["ledgers"]:
            lines.append(f"· 台账登记：{'、'.join(l['ledger_ref_code'] + '(' + l['status'] + ')' for l in hit['ledgers'])}")
        if hit["issues"]:
            lines.append(f"· 异常：{'；'.join(hit['issues'])}")
        return "\n".join(lines)

    # 4. 金额问询
    if any(k in q for k in ("金额", "报价金额", "多少钱", "总额", "总计")):
        return f"已批准报价金额合计 {money(overview['approved_amount'])}，台账登记金额合计 {money(overview['ledger_amount'])}。"

    # 5. 概览问询（兜底统计类）
    if any(k in q for k in ("多少", "在办", "已登记", "已取消", "总数", "概览", "情况", "状态分布", "统计")):
        dist = "、".join(f"{d['s']} {d['c']}" for d in overview["status_dist"]) or "无"
        return (
            f"当前流程数据库概览：\n"
            f"· 商品项总数 {overview['item_total']}，来自 {overview['request_total']} 份申请\n"
            f"· 状态分布：{dist}\n"
            f"· 在办（未终态）{overview['in_progress']}，已登记 {overview['registered']}，已取消 {overview['cancelled']}\n"
            f"· 已批准报价金额 {money(overview['approved_amount'])}\n"
            f"· 台账登记金额 {money(overview['ledger_amount'])}\n"
            f"· 卡住 {len(stuck)} 项，数据异常 {len(issues)} 项"
        )

    # 6. 兜底帮助
    return (
        "我是大为鑫智能助手原型，可以回答流程数据库与台账的问题。试试问我：\n"
        "· 「现在有多少在办的？」\n"
        "· 「有哪些异常？」\n"
        "· 「DX-20261225-001 走到哪了？」（输入完整 item_id）\n"
        "· 「台账金额多少？」\n\n"
        "（当前为规则回答原型，尚未接入大模型。）"
    )


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path == "/api/chat":
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length).decode("utf-8")
            try:
                req = json.loads(raw or "{}")
            except Exception:
                req = {}
            text = req.get("text", "")
            reply = chat_reply(text)
            body = json.dumps({"reply": reply}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def _ledger_key(self):
        """从 query string 解析 ?ledger=xxx，返回台账 key（默认 template）。"""
        from urllib.parse import urlparse, parse_qs
        qs = parse_qs(urlparse(self.path).query)
        k = (qs.get("ledger") or ["template"])[0]
        return k if k in LEDGER_SOURCES else "template"

    def do_GET(self):
        if self.path.split("?")[0] == "/api/data":
            body = json.dumps(build_payload(self._ledger_key()), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.split("?")[0] == "/api/ledger-file":
            # 返回台账原文件，供"打开原表格"按钮下载/打开
            try:
                ledger_path = LEDGER_SOURCES[self._ledger_key()][1]
                with open(ledger_path, "rb") as f:
                    body = f.read()
                fname = os.path.basename(ledger_path)
                # 中文文件名用 RFC5987 编码，避免 header 非 ASCII 导致解析失败
                from urllib.parse import quote
                fname_enc = quote(fname)
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                self.send_header("Content-Disposition", f"attachment; filename=\"ledger.xlsx\"; filename*=UTF-8''{fname_enc}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self.send_response(404)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                msg = json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers()
                self.wfile.write(msg)
        elif self.path == "/" or self.path == "/index.html":
            html_path = os.path.join(os.path.dirname(__file__), "index.html")
            with open(html_path, "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = 39100
    print(f"看板后端启动: http://127.0.0.1:{port}  (读 {DB_PATH})")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
