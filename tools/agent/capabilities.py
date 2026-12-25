#!/usr/bin/env python3
"""capabilities.py —— 能力层（agent 唯一写库入口）。

每个能力 = 一个确定性函数，内部：
  1. 调 guardrails 做前置校验（白名单/确认/状态机）
  2. 调 db 做机械读写
  3. 调 guardrails 做写后一致性校验
所有返回值都是「结构化 dict」，由 orchestrator 转成自然语言。
"""
import db
import guardrails


# ---------------------------------------------------------------------------
# 读能力
# ---------------------------------------------------------------------------

def query_overview():
    """概览指标。"""
    item_total = db.count("item")
    request_total = db.count("request")
    status_dist = db.query(
        "SELECT current_status AS s, COUNT(*) AS c FROM item "
        "GROUP BY current_status ORDER BY c DESC"
    )
    in_progress = db.query_one(
        "SELECT COUNT(*) AS c FROM item WHERE current_status NOT IN ('已登记','已取消')"
    )["c"]
    registered = db.query_one(
        "SELECT COUNT(*) AS c FROM item WHERE current_status='已登记'"
    )["c"]
    cancelled = db.query_one(
        "SELECT COUNT(*) AS c FROM item WHERE current_status='已取消'"
    )["c"]
    approved_amt = db.query_one(
        "SELECT COALESCE(SUM(amount),0) AS s FROM quote_version WHERE status='已批准'"
    )["s"]
    ledger_amt = db.query_one(
        "SELECT COALESCE(SUM(COALESCE(q.amount,0)),0) AS s "
        "FROM ledger_ref l JOIN quote_version q ON q.item_id = l.item_id "
        "WHERE l.status='已更新' AND q.status='已批准'"
    )["s"]
    return {
        "item_total": item_total,
        "request_total": request_total,
        "status_dist": status_dist,
        "in_progress": in_progress,
        "registered": registered,
        "cancelled": cancelled,
        "approved_amount": approved_amt,
        "ledger_amount": ledger_amt,
    }


def _item_full(item_id):
    """组装单个 item 的完整链路。"""
    item = db.get_item(item_id)
    if item is None:
        return None
    req = db.get_request(item["request_id"]) if item["request_id"] else None
    qty = item["qty"] or 0
    delivered = db.delivered_total(item_id)
    return {
        "item_id": item_id,
        "customer": req["customer"] if req else None,
        "std_name": item["std_name"],
        "brand": item["brand"],
        "spec": item["spec"],
        "unit": item["unit"],
        "qty": qty,
        "raw_desc": item["raw_desc"],
        "info_status": item["info_status"],
        "current_status": item["current_status"],
        "delivered": delivered,
        "remaining": qty - delivered,
        "quotes": db.get_item_quotes(item_id),
        "approved_quote": db.get_approved_quote(item_id),
        "deliveries": db.get_item_deliveries(item_id),
        "ledgers": db.get_item_ledgers(item_id),
        "events": db.get_item_events(item_id),
        "issues": guardrails.check_item_consistency(item_id),
    }


def query_item(item_id):
    """查单个商品项完整链路。"""
    full = _item_full(item_id)
    if full is None:
        return {"error": f"未找到商品项 {item_id}"}
    return full


def query_issues():
    """查数据一致性异常 + 卡住事项。"""
    items = db.query("SELECT item_id, current_status, std_name FROM item ORDER BY id")
    issues = []
    stuck = []
    for it in items:
        iid = it["item_id"]
        iss = guardrails.check_item_consistency(iid)
        if iss:
            issues.append({"item_id": iid, "std_name": it["std_name"],
                           "current_status": it["current_status"], "issues": iss})
        if it["current_status"] in guardrails.STUCK_STATES:
            stuck.append({"item_id": iid, "std_name": it["std_name"],
                          "current_status": it["current_status"]})
    return {"issues": issues, "stuck": stuck}


def read_ledger():
    """读台账（由 server 层注入解析结果，此处为占位，实际数据在 dbview 的 reader）。

    说明：台账是 Excel 文件，读取逻辑在 tools/dbview/ledger_reader.py / shekou_reader.py。
    本能力返回「台账读取入口」说明，实际调用由 orchestrator 委托 dbview 解析器。
    """
    return {"note": "台账读取由 dbview 解析器提供，见 tools/dbview/ledger_reader.py"}


# ---------------------------------------------------------------------------
# 写能力（经 guardrail）
# ---------------------------------------------------------------------------

def confirm_goods(item_id, std_name=None, spec=None, unit=None, qty=None,
                  brand=None, confirmed=True, actor="owner"):
    """确认商品信息，推进 待确认商品 → 报价草稿。轻量写。"""
    guardrails.check_whitelist("confirm_goods")
    item = db.get_item(item_id)
    if item is None:
        return {"error": f"未找到商品项 {item_id}"}

    # 更新确认的字段
    fields = {}
    if std_name is not None:
        fields["std_name"] = std_name
    if spec is not None:
        fields["spec"] = spec
    if unit is not None:
        fields["unit"] = unit
    if qty is not None:
        fields["qty"] = qty
    if brand is not None:
        fields["brand"] = brand
    if fields:
        db.update_item_fields(item_id, fields, actor, "确认商品信息")
    if "info_status" not in fields:
        db.update_item_fields(item_id, {"info_status": "已确认"}, actor, "确认商品信息")

    # 推进状态
    cur = db.get_item(item_id)["current_status"]
    if cur == "待确认商品":
        guardrails.check_transition(cur, "报价草稿")
        db.set_item_status(item_id, "报价草稿", actor, "商品已确认，进入报价草稿")
    elif cur == "待寻货":
        guardrails.check_transition(cur, "待确认商品")
        db.set_item_status(item_id, "待确认商品", actor, "找到候选，待确认商品")
    else:
        # 已在后续状态，仅更新信息，不推进
        pass
    guardrails.assert_consistent(item_id)
    return _item_full(item_id)


def advance_status(item_id, to_status, actor="owner", summary="", confirmed=True):
    """推进中间态（状态机内合法转换）。轻量写。"""
    guardrails.check_whitelist("advance_status")
    item = db.get_item(item_id)
    if item is None:
        return {"error": f"未找到商品项 {item_id}"}
    from_status = item["current_status"]
    guardrails.check_transition(from_status, to_status)
    db.set_item_status(item_id, to_status, actor,
                       summary or f"状态推进 {from_status} → {to_status}")
    guardrails.assert_consistent(item_id)
    return _item_full(item_id)


def approve_quote(item_id, quote_version_id=None, comment="", operator="owner",
                  confirmed=False):
    """批准某报价版本：锁版本 + 写 approval + 触发流程二。重大写。"""
    guardrails.check_whitelist("approve_quote")
    guardrails.check_confirmation("approve_quote", confirmed)

    item = db.get_item(item_id)
    if item is None:
        return {"error": f"未找到商品项 {item_id}"}

    # 确定要批准的报价版本
    qv = None
    if quote_version_id is not None:
        qv = db.query_one("SELECT * FROM quote_version WHERE id = ?", (quote_version_id,))
    if qv is None:
        qv = db.query_one(
            "SELECT * FROM quote_version WHERE item_id = ? AND status != '已批准' "
            "ORDER BY version DESC, id DESC LIMIT 1",
            (item_id,),
        )
    if qv is None:
        return {"error": f"商品项 {item_id} 没有可批准的报价版本"}

    # 状态机校验
    from_status = item["current_status"]
    if from_status not in ("人工检阅中", "修改中"):
        guardrails.check_transition(from_status, "已批准")
    guardrails.check_transition(from_status, "已批准")

    # 锁版本 + 写审批 + 推进状态
    db.mark_quote_status(qv["id"], "已批准")
    db.insert_approval(qv["id"], qv["quote_id"], qv["version"], "批准", comment, operator)
    db.set_item_status(item_id, "已批准", operator,
                       f"批准报价 {qv['quote_id']} v{qv['version']}，触发流程二",
                       version=qv["version"])
    guardrails.assert_consistent(item_id)
    return _item_full(item_id)


def record_delivery(item_id, delivered_qty, delivery_id=None, status="已交付",
                    actor="owner", confirmed=True):
    """记录本次/分批交付数量。轻量写（数量值须 owner 确认后录入）。"""
    guardrails.check_whitelist("record_delivery")
    item = db.get_item(item_id)
    if item is None:
        return {"error": f"未找到商品项 {item_id}"}

    approved = db.get_approved_quote(item_id)
    if approved is None:
        return {"error": f"商品项 {item_id} 无已批准报价，不能记录交付"}

    if delivered_qty is None or delivered_qty < 0:
        return {"error": "交付数量必须为非负整数"}

    if delivery_id is None:
        n = db.query_one("SELECT COUNT(*) AS c FROM delivery WHERE item_id = ?",
                         (item_id,))["c"]
        delivery_id = f"{item_id}-DEL-{n + 1}"

    db.insert_delivery(delivery_id, item_id, approved["quote_id"],
                       delivered_qty, status, actor)

    # 若累计交付已达申请量，推进 待交付 → 台账待更新
    item = db.get_item(item_id)
    if item["current_status"] in ("待交付", "送货单待制作"):
        remaining = (item["qty"] or 0) - db.delivered_total(item_id)
        if remaining <= 0:
            db.set_item_status(item_id, "台账待更新", actor,
                               "累计交付达申请量，进入台账待更新")
    guardrails.assert_consistent(item_id)
    return _item_full(item_id)


def register_ledger(item_id, ledger_ref_code, actor="owner", confirmed=False):
    """登记台账：写 ledger_ref + 推进 台账待更新 → 已登记。重大写。"""
    guardrails.check_whitelist("register_ledger")
    guardrails.check_confirmation("register_ledger", confirmed)

    item = db.get_item(item_id)
    if item is None:
        return {"error": f"未找到商品项 {item_id}"}

    db.insert_ledger_ref(item_id, ledger_ref_code, "已更新")
    from_status = item["current_status"]
    if from_status == "台账待更新":
        guardrails.check_transition(from_status, "已登记")
        db.set_item_status(item_id, "已登记", actor,
                           f"台账已登记（{ledger_ref_code}）")
    else:
        # 非标准前置状态，仍记录引用，但提示状态未按标准流转
        db.set_item_status(item_id, "已登记", actor,
                           f"台账已登记（{ledger_ref_code}），原状态 {from_status}")
    guardrails.assert_consistent(item_id)
    return _item_full(item_id)


def cancel_request(item_id, reason="", actor="owner", confirmed=False):
    """客户取消：置「已取消」终态 + 台账冲销。重大写。"""
    guardrails.check_whitelist("cancel_request")
    guardrails.check_confirmation("cancel_request", confirmed)

    item = db.get_item(item_id)
    if item is None:
        return {"error": f"未找到商品项 {item_id}"}

    # 若已写台账，追加「已冲销」而非删除
    ledgers = db.get_item_ledgers(item_id)
    if any(l["status"] == "已更新" for l in ledgers):
        db.insert_ledger_ref(item_id,
                             (ledgers[-1]["ledger_ref_code"] if ledgers else ""),
                             "已冲销")

    from_status = item["current_status"]
    db.set_item_status(item_id, "已取消", actor, f"客户取消：{reason}" if reason else "客户取消",
                       from_status=from_status)
    guardrails.assert_consistent(item_id)
    return _item_full(item_id)
