#!/usr/bin/env python3
"""orchestrator.py —— 编排层。

职责：
  1. 意图识别（阶段 1 用规则分派器 intent_rules，阶段 2 换 LLM）
  2. 分派到 capability 并执行
  3. 把结构化结果转成自然语言回复（给老板看的人话）
"""
import capabilities
import intent_rules
import guardrails


def _money(n):
    try:
        return "¥" + format(int(n), ",")
    except (TypeError, ValueError):
        return "¥0"


def _render_overview(o):
    dist = "、".join(f"{d['s']} {d['c']}" for d in o["status_dist"]) or "无"
    return (
        f"当前流程概览：\n"
        f"· 商品项 {o['item_total']} 个，来自 {o['request_total']} 份申请\n"
        f"· 状态分布：{dist}\n"
        f"· 在办 {o['in_progress']}，已登记 {o['registered']}，已取消 {o['cancelled']}\n"
        f"· 已批准报价金额 {_money(o['approved_amount'])}\n"
        f"· 台账登记金额 {_money(o['ledger_amount'])}"
    )


def _render_item(f):
    lines = [
        f"商品项 {f['item_id']}",
        f"· 名称：{f['std_name'] or '—'}",
        f"· 客户：{f['customer'] or '—'}",
        f"· 规格：{f['spec'] or '—'}",
        f"· 申请数量：{f['qty']} {f['unit'] or ''}",
        f"· 当前状态：{f['current_status']}",
        f"· 已交付 {f['delivered']}，剩余 {f['remaining']}",
    ]
    if f.get("approved_quote"):
        aq = f["approved_quote"]
        lines.append(f"· 已批准报价：单价 {_money(aq['unit_price'])}，金额 {_money(aq['amount'])}")
    if f.get("ledgers"):
        lines.append("· 台账：" + "、".join(
            f"{l['ledger_ref_code']}({l['status']})" for l in f["ledgers"]))
    if f.get("issues"):
        lines.append("· 异常：" + "；".join(f["issues"]))
    return "\n".join(lines)


def _render_issues(r):
    lines = []
    if r["issues"]:
        lines.append("数据异常事项：")
        for c in r["issues"]:
            lines.append(f"· {c['item_id']}（{c['current_status']}）：{'；'.join(c['issues'])}")
    else:
        lines.append("· 无数据异常")
    lines.append("")
    if r["stuck"]:
        lines.append("卡住待推进：")
        for c in r["stuck"]:
            lines.append(f"· {c['item_id']}（{c['current_status']}）：停在中间态")
    else:
        lines.append("· 无卡住事项")
    return "\n".join(lines)


def _render_ledger(r):
    return "台账读取请切换到「台账」页查看完整明细，或告诉我具体想查哪个实体/成单。"


_RENDERERS = {
    "query_overview": _render_overview,
    "query_item": _render_item,
    "query_issues": _render_issues,
    "read_ledger": _render_ledger,
    "confirm_goods": lambda r: "已确认商品信息。\n" + _render_item(r),
    "advance_status": lambda r: "状态已推进。\n" + _render_item(r),
    "approve_quote": lambda r: "报价已批准，已触发流程二。\n" + _render_item(r),
    "record_delivery": lambda r: "已记录交付。\n" + _render_item(r),
    "register_ledger": lambda r: "台账已登记。\n" + _render_item(r),
    "cancel_request": lambda r: "已取消该商品项。\n" + _render_item(r),
}


def handle(text):
    """编排入口：识别意图 → 执行 → 转人话。返回 {"reply": str, "needs_confirmation": bool}。"""
    intent = intent_rules.dispatch(text)
    if "error" in intent:
        return {"reply": intent["error"], "needs_confirmation": False}

    cap = intent["capability"]
    args = intent.get("args", {})
    confirmed = intent.get("confirmed", False)

    # 重大写未确认 → 返回待确认提示，不执行
    if cap in guardrails.CRITICAL_CAPABILITIES and not confirmed:
        return {
            "reply": f"这是一项重要操作（{cap}），请明确回复「确认」后我再执行。",
            "needs_confirmation": True,
            "pending": intent,
        }

    try:
        fn = getattr(capabilities, cap)
        result = fn(**args)
    except guardrails.GuardrailError as e:
        return {"reply": f"操作被拦截：{e}", "needs_confirmation": False}
    except Exception as e:
        return {"reply": f"执行出错：{e}", "needs_confirmation": False}

    if isinstance(result, dict) and result.get("error"):
        return {"reply": result["error"], "needs_confirmation": False}

    renderer = _RENDERERS.get(cap)
    reply = renderer(result) if renderer else str(result)
    return {"reply": reply, "needs_confirmation": False}
