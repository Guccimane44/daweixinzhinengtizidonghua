#!/usr/bin/env python3
"""intent_rules.py —— 阶段 1 的规则意图分派器。

把用户自然语言映射到 (capability, args)。阶段 2 将被 LLM 工具调用替换，
但分派结果的结构保持一致，便于无缝切换。

返回：dict，形如
  {"capability": "query_item", "args": {"item_id": "DX-..."}, "confirmed": False}
或
  {"error": "无法识别意图"}
"""
import re


# item_id 精确匹配：DX-YYYYMMDD-NNN
ITEM_ID_RE = re.compile(r"\bDX-\d{8}-\d{3}\b", re.IGNORECASE)


def _find_item_id(text):
    m = ITEM_ID_RE.search(text)
    return m.group(0).upper() if m else None


def dispatch(text):
    """根据用户输入返回意图分派。"""
    q = (text or "").strip()
    if not q:
        return {"error": "请输入内容"}

    iid = _find_item_id(q)

    # 1. 客户取消（重大写，需确认）
    if any(k in q for k in ("取消", "撤销申请", "不做了", "撤单")):
        if iid:
            return {"capability": "cancel_request",
                    "args": {"item_id": iid, "reason": q}, "confirmed": False}
        return {"error": "取消操作需要指定商品项 ID（DX-YYYYMMDD-NNN）"}

    # 2. 批准报价（重大写，需确认）
    if any(k in q for k in ("批准", "通过报价", "同意报价", "批报价")):
        if iid:
            return {"capability": "approve_quote",
                    "args": {"item_id": iid}, "confirmed": False}
        return {"error": "批准报价需要指定商品项 ID（DX-YYYYMMDD-NNN）"}

    # 3. 登记台账（重大写，需确认）
    if any(k in q for k in ("登记台账", "台账登记", "入台账", "记台账", "台账更新")):
        if iid:
            return {"capability": "register_ledger",
                    "args": {"item_id": iid}, "confirmed": False}
        return {"error": "登记台账需要指定商品项 ID（DX-YYYYMMDD-NNN）"}

    # 4. 记录交付（轻量写）
    if any(k in q for k in ("交付", "送货", "到货")):
        if iid:
            # 尝试提取交付数量
            m = re.search(r"(\d+)\s*(?:个|台|件|卷|箱|本|条)", q)
            qty = int(m.group(1)) if m else None
            return {"capability": "record_delivery",
                    "args": {"item_id": iid, "delivered_qty": qty}, "confirmed": True}
        return {"error": "记录交付需要指定商品项 ID（DX-YYYYMMDD-NNN）"}

    # 5. 确认商品（轻量写）
    if any(k in q for k in ("确认商品", "商品确认", "确认规格", "确认信息", "信息确认")):
        if iid:
            return {"capability": "confirm_goods",
                    "args": {"item_id": iid}, "confirmed": True}
        return {"error": "确认商品需要指定商品项 ID（DX-YYYYMMDD-NNN）"}

    # 6. 异常/卡住查询（读）
    if any(k in q for k in ("异常", "卡住", "问题", "出错", "不一致", "有错")):
        return {"capability": "query_issues", "args": {}, "confirmed": True}

    # 7. 台账查询（读，注意在"登记台账"之后）
    if any(k in q for k in ("台账", "成单", "实体")):
        return {"capability": "read_ledger", "args": {}, "confirmed": True}

    # 8. 单商品项查询（读）
    if iid:
        return {"capability": "query_item", "args": {"item_id": iid}, "confirmed": True}

    # 9. 概览查询（读，兜底统计类）
    if any(k in q for k in ("多少", "在办", "已登记", "已取消", "总数", "概览",
                            "情况", "状态分布", "统计", "金额", "总额", "总计")):
        return {"capability": "query_overview", "args": {}, "confirmed": True}

    # 兜底：无法识别
    return {"error": "无法识别意图"}
