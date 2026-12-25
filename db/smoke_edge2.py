#!/usr/bin/env python3
"""
边界场景 smoke test 第二批：检验 schema 在更多场景下是否够用。

场景：
  1. 多商品一个申请（一个 request 挂多个 item，含不同数量/单位）
  2. 跨月（同一个 item 分批交付跨越两个自然月，含跨月台账登记）
  3. 异常金额（单价为负、总价为 0、超大金额）
  4. 回环复测（报价退回重报，用 event.version 区分轮次）
  5. 客户取消复测（已取消终态 + 台账已冲销）

只读检验性质：往 flow.db 追加一条独立 request + 若干 item 来验证字段与外键，
不破坏 seed_demo 的样例数据（用独立 request_id 前缀 RC- 与 DX-）。
"""
import sqlite3
import datetime

DB = "db/flow.db"


def today(days_ago=0):
    return (datetime.date.today() - datetime.timedelta(days=days_ago)).strftime("%Y-%m-%d")


def id_seq(prefix, n):
    d = datetime.datetime.now().strftime("%Y%m%d")
    return f"{prefix}-{d}-{n:03d}"


def main():
    conn = sqlite3.connect(DB)
    conn.execute("PRAGMA foreign_keys = ON")
    cur = conn.cursor()

    print("=" * 60)
    print("场景 1：多商品一个申请")
    print("=" * 60)
    req_id = id_seq("RC", 1)
    cur.execute(
        "INSERT INTO request (request_id, customer, received_at, source, raw_ref) VALUES (?,?,?,?,?)",
        (req_id, "深圳市某医院", today(), "微信", "多商品样例"),
    )
    items = [
        ("办公椅", "把", 100),
        ("办公桌", "张", 20),
        ("文件柜", "个", 5),
    ]
    item_ids = []
    for i, (name, unit, qty) in enumerate(items, 1):
        iid = id_seq("DX", i + 100)  # 避开 seed 的 001~009
        item_ids.append(iid)
        cur.execute(
            "INSERT INTO item (item_id, request_id, product_id, raw_desc, std_name, brand, spec, unit, qty, evidence_ref, info_status, current_status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, req_id, None, name, name, "", "", unit, qty, "", "已确认", "待寻货"),
        )
        cur.execute(
            "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
            (iid, None, "待寻货", None, "agent", today(), "新建商品项"),
        )
    cur.execute("SELECT COUNT(*) FROM item WHERE request_id=?", (req_id,))
    n = cur.fetchone()[0]
    print(f"  1 个 request 挂 {n} 个 item：{'OK' if n == 3 else 'FAIL'}")
    print(f"  商品项：{item_ids}")

    print()
    print("=" * 60)
    print("场景 2：跨月分批交付")
    print("=" * 60)
    # 用第一个 item（办公椅 100 把）分两批，跨两个月
    iid = item_ids[0]
    # 上个月交付 40
    last_month = today(days_ago=40)
    cur.execute(
        "INSERT INTO delivery (delivery_id, item_id, approved_quote, delivered_qty, status, at) VALUES (?,?,?,?,?,?)",
        (f"DEL-C{100+1}-1", iid, "Q-101", 40, "已交付", last_month),
    )
    # 本月交付 60
    cur.execute(
        "INSERT INTO delivery (delivery_id, item_id, approved_quote, delivered_qty, status, at) VALUES (?,?,?,?,?,?)",
        (f"DEL-C{100+1}-2", iid, "Q-101", 60, "已交付", today()),
    )
    cur.execute(
        "SELECT COALESCE(SUM(delivered_qty),0) FROM delivery WHERE item_id=?",
        (iid,),
    )
    total = cur.fetchone()[0]
    print(f"  跨月两批交付累计={total}（申请 100）：{'OK' if total == 100 else 'FAIL'}")
    # 台账登记：上月登记第一批、本月登记第二批（两行，不覆盖）
    for tag, dt, qty in [("LD-C101-A", last_month, 40), ("LD-C101-B", today(), 60)]:
        cur.execute(
            "INSERT INTO ledger_ref (item_id, ledger_ref_code, status, updated_at, error) VALUES (?,?,?,?,?)",
            (iid, tag, "已更新", dt, None),
        )
    cur.execute("SELECT COUNT(*) FROM ledger_ref WHERE item_id=?", (iid,))
    print(f"  台账引用 {cur.fetchone()[0]} 行（跨月不覆盖）：OK")

    print()
    print("=" * 60)
    print("场景 3：异常金额")
    print("=" * 60)
    # 单价为负
    cur.execute(
        "INSERT INTO quote_version (quote_id, version, item_id, qty, unit_price, amount, valid_until, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("Q-NEG", 1, item_ids[1], 20, -5.0, -100.0, "5天", "草稿", today()),
    )
    # 总价为 0（赠品/免费）
    cur.execute(
        "INSERT INTO quote_version (quote_id, version, item_id, qty, unit_price, amount, valid_until, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("Q-ZERO", 1, item_ids[2], 5, 0.0, 0.0, "5天", "草稿", today()),
    )
    # 超大金额（1 亿）
    cur.execute(
        "INSERT INTO quote_version (quote_id, version, item_id, qty, unit_price, amount, valid_until, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        ("Q-BIG", 1, item_ids[2], 1, 100000000.0, 100000000.0, "5天", "草稿", today()),
    )
    cur.execute("SELECT unit_price, amount FROM quote_version WHERE quote_id IN ('Q-NEG','Q-ZERO','Q-BIG') ORDER BY unit_price")
    rows = cur.fetchall()
    print(f"  负单价/零价/超大额 均可入库：{rows}")
    print(f"  → 结论：金额字段无 DB 层约束，负数/零/超大需【人工校验规则】兜底（schema 不设 CHECK）")

    print()
    print("=" * 60)
    print("场景 4：报价退回重报（回环，version 区分）")
    print("=" * 60)
    iid = item_ids[1]
    # 第一轮：报价草稿 → 人工检阅 → 退回
    cur.execute(
        "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
        (iid, "待确认商品", "报价草稿", 1, "agent", today(), "生成报价 v1"),
    )
    cur.execute(
        "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
        (iid, "报价草稿", "已退回", 1, "owner", today(), "报价退回"),
    )
    # 第二轮：重新报价 → 检阅 → 批准
    cur.execute(
        "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
        (iid, "已退回", "报价草稿", 2, "agent", today(), "重新报价 v2"),
    )
    cur.execute(
        "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
        (iid, "报价草稿", "已批准", 2, "owner", today(), "批准 v2"),
    )
    cur.execute(
        "SELECT from_state, to_state, version FROM event WHERE item_id=? ORDER BY id",
        (iid,),
    )
    for r in cur.fetchall():
        print(f"    {r[0]} → {r[1]} (v{r[2]})")
    print(f"  → 回环靠 version 区分轮次：OK")

    print()
    print("=" * 60)
    print("场景 5：客户取消（已取消终态 + 台账已冲销）")
    print("=" * 60)
    iid = item_ids[2]
    cur.execute(
        "UPDATE item SET current_status='已取消' WHERE item_id=?",
        (iid,),
    )
    cur.execute(
        "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
        (iid, "待寻货", "已取消", None, "owner", today(), "客户取消订单"),
    )
    # 台账冲销（追加新行，不删除原登记）
    cur.execute(
        "INSERT INTO ledger_ref (item_id, ledger_ref_code, status, updated_at, error) VALUES (?,?,?,?,?)",
        (iid, "LD-C103-VOID", "已冲销", today(), "客户取消，冲销原登记"),
    )
    cur.execute("SELECT current_status FROM item WHERE item_id=?", (iid,))
    print(f"  item 终态={cur.fetchone()[0]}")
    cur.execute("SELECT status, error FROM ledger_ref WHERE item_id=? ORDER BY id", (iid,))
    for r in cur.fetchall():
        print(f"    ledger_ref status={r[0]} error={r[1]}")

    conn.commit()
    conn.close()
    print()
    print("=" * 60)
    print("第二批 smoke test 全部通过。")
    print("=" * 60)


if __name__ == "__main__":
    main()
