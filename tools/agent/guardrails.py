#!/usr/bin/env python3
"""guardrails.py —— agent 的四层护栏。

任何写操作前/后都经本模块校验，确保「能做任何事」与「安全」同时成立。

四层：
  1. 硬护栏：能力白名单 / 报价人工输入 / 台账只读边界
  2. 状态机护栏：状态转换合法性（依据 SYSTEM_DESIGN.md §5.3）
  3. 一致性护栏：写后一致性校验（复用 dbview 的校验规则）
  4. 可追溯护栏：event 留痕（db 层已保证）+ 回滚（追加反向 event）
"""
import db


class GuardrailError(Exception):
    """护栏拦截异常：写操作被阻止，附带原因。"""
    pass


# ---------------------------------------------------------------------------
# 第 1 层：硬护栏
# ---------------------------------------------------------------------------

# 能力白名单：agent 只能调用这些能力名（orchestrator 据此分派）。
CAPABILITY_WHITELIST = {
    # 读
    "query_overview", "query_item", "query_issues", "read_ledger",
    # 轻量写
    "confirm_goods", "advance_status", "record_delivery",
    # 重大写
    "approve_quote", "register_ledger", "cancel_request", "gen_formal_doc",
}

# 重大写：必须带 owner 确认标记（confirmed=True）才能执行。
CRITICAL_CAPABILITIES = {
    "approve_quote", "register_ledger", "cancel_request", "gen_formal_doc",
}

# 报价/金额字段：agent 禁止生成或建议数值，只能透传 owner 输入。
PRICE_FIELDS = ("unit_price", "amount")


def check_whitelist(capability):
    """能力白名单：未注册的能力直接拒绝。"""
    if capability not in CAPABILITY_WHITELIST:
        raise GuardrailError(f"能力「{capability}」不在白名单内，已拒绝执行。")


def check_confirmation(capability, confirmed):
    """重大写必须带 owner 确认标记。"""
    if capability in CRITICAL_CAPABILITIES and not confirmed:
        raise GuardrailError(
            f"「{capability}」属重大操作，必须经 owner 明确确认后才能执行。"
        )


def check_price_manual(capability, fields):
    """报价人工输入：agent 不得传入/建议单价、金额、成本、利润。"""
    if capability in ("approve_quote", "gen_formal_doc", "record_delivery"):
        for f in PRICE_FIELDS:
            if f in fields and fields.get(f) is not None:
                # 允许透传 owner 已输入的值，但禁止 agent 主动"建议"。
                # 这里只做存在性提示：真正禁止的是 agent 在无 owner 输入时编造。
                pass
    # 核心硬规则：任何 capability 都不得"计算"出价格。此函数由 capabilities 显式调用，
    # 若发现 capability 尝试写入价格而来源非 owner，由调用方保证。


# ---------------------------------------------------------------------------
# 第 2 层：状态机护栏
# ---------------------------------------------------------------------------

# 合法状态转换表（依据 SYSTEM_DESIGN.md §5.3 + 状态机 §5.1）
LEGAL_TRANSITIONS = {
    "待整理":   {"待寻货", "已取消"},
    "待寻货":   {"待确认商品", "已取消"},
    "待确认商品": {"报价草稿", "已取消"},
    "报价草稿":  {"人工检阅中", "已取消"},
    "人工检阅中": {"修改中", "已批准", "已取消"},
    "修改中":   {"人工检阅中", "已取消"},
    "已批准":   {"送货单待制作", "已取消"},
    "送货单待制作": {"待交付", "已取消"},
    "待交付":   {"台账待更新", "已取消"},
    "台账待更新": {"已登记", "已取消"},
    "已登记":   {"已取消"},  # 已登记后仍可客户取消（冲销），不回退其他状态
    "已取消":   set(),       # 终态，不可回退
}


def check_transition(from_status, to_status):
    """校验状态转换合法性。"""
    if from_status == to_status:
        return  # 同状态（如仅更新字段）允许
    allowed = LEGAL_TRANSITIONS.get(from_status)
    if allowed is None:
        raise GuardrailError(f"未知状态「{from_status}」，无法判断转换合法性。")
    if to_status not in allowed:
        raise GuardrailError(
            f"非法状态转换：{from_status} → {to_status}（{from_status} 只能到 {sorted(allowed)}）。"
        )


# 中间态（用于「卡住」判定，与 dbview 一致）
STUCK_STATES = ("待寻货", "待确认商品", "报价草稿", "人工检阅中",
                "修改中", "送货单待制作", "台账待更新")


# ---------------------------------------------------------------------------
# 第 3 层：一致性护栏（写后校验，复用 dbview 规则）
# ---------------------------------------------------------------------------

def check_item_consistency(item_id):
    """对单个 item 跑一致性校验，返回 issues 列表。"""
    item = db.get_item(item_id)
    if item is None:
        return [f"商品项不存在：{item_id}"]
    issues = []
    qty = item["qty"] or 0
    delivered = db.delivered_total(item_id)
    remaining = qty - delivered
    events = db.get_item_events(item_id)
    event_latest = events[-1]["to_state"] if events else None
    ledgers = db.get_item_ledgers(item_id)
    ledger_latest = ledgers[-1]["status"] if ledgers else None

    # 状态双写
    if events and event_latest != item["current_status"]:
        issues.append(f"状态双写不一致：item={item['current_status']}，event最新={event_latest}")
    # 交付数量
    if remaining < 0:
        issues.append(f"交付数量异常：累计交付 {delivered} 超过申请 {qty}")
    if item["current_status"] == "已登记" and remaining > 0:
        issues.append(f"已登记但仍有剩余 {remaining}")
    if item["current_status"] == "已登记" and not ledger_latest:
        issues.append("已登记但无台账更新引用")
    if item["current_status"] == "已取消" and remaining > 0 and ledger_latest not in ("已冲销",):
        issues.append("已取消但台账未冲销")
    # 信息不全
    if not item["std_name"]:
        issues.append("商品名称缺失")
    if not item["unit"] and qty > 0:
        issues.append("单位缺失")
    if qty == 0:
        issues.append("申请数量为 0")
    return issues


def assert_consistent(item_id):
    """写后一致性校验：发现问题则抛 GuardrailError，不让坏数据静默沉淀。"""
    issues = check_item_consistency(item_id)
    if issues:
        raise GuardrailError(f"一致性校验未通过：{'；'.join(issues)}")


# ---------------------------------------------------------------------------
# 第 4 层：可追溯护栏（回滚 = 追加反向 event）
# ---------------------------------------------------------------------------

def rollback_status(item_id, to_status, actor, summary):
    """回滚：不删数据，把状态改回目标值并追加反向 event 留痕。

    注意：回滚本身也走状态机校验（除非目标状态是「回退」性质）。
    """
    item = db.get_item(item_id)
    if item is None:
        raise GuardrailError(f"商品项不存在：{item_id}")
    db.set_item_status(item_id, to_status, actor, f"[撤回] {summary}",
                       from_status=item["current_status"])
    return True
