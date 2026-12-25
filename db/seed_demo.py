#!/usr/bin/env python3
"""
流程数据库原型 —— 灌入蛇口台账样例数据，跑通流程，检验 schema。

用法：python3 db/seed_demo.py

思路：
- 把"蛇口医院"这份台账视为【一个客户申请 request】。
- 台账里每条已成单记录 = 一个【商品项 item】，已走到终态"已登记"。
- 为每个 item 补一条完整的 event 历史（简化：从"待整理"到"已登记"的里程碑）。
- 生成 quote_version / delivery / ledger_ref 各一条，模拟完整流程链。

目的：检验 8 表 64 列的字段是否够用、外键关系是否通、状态双写是否一致。
"""

import sqlite3
import datetime

DB = "db/flow.db"

# ---- 蛇口台账里已知的 8 个经营实体 + 样例商品（取自之前读台账结果，用于构造 item）----
ENTITIES = ["大为鑫", "振华宇商贸", "振英科技", "电和科技",
            "新中图科技", "智慧华建", "万大实业", "君义科技"]

# 每个实体取 1~2 条代表性商品（名称/规格/单位/数量/单价，取自蛇口台账）
SAMPLE_ITEMS = [
    ("大为鑫", "一次性纸无纺布床单卷（卓越医疗）", "35g，62cm宽*长80米/卷", "卷", 12, 115.0),
    ("大为鑫", "电源记事本", "", "本", 1, 48180.0),
    ("君义科技", "九阳暖水壶", "", "个", 1, 7425.0),
    ("振英科技", "取暖机格力", "", "台", 1, 5236.0),
    ("振华宇商贸", "硅胶防火毯", "", "件", 1, 495.0),
    ("万大实业", "沙袋好的", "", "个", 1, 7750.0),
    ("新中图科技", "护理部羽绒马甲", "", "件", 1, 0.0),
    ("智慧华建", "亚克力箱子", "", "个", 1, 0.0),
    ("电和科技", "耳机", "", "个", 1, 0.0),
]

# 状态机（取自 SYSTEM_DESIGN §5，用于 event 历史）
STATES = ["待整理", "待寻货", "待确认商品", "报价草稿", "人工检阅中",
          "已批准", "送货单待制作", "待交付", "台账待更新", "已登记"]


def today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def id_seq(prefix, n):
    """生成 DX-YYYYMMDD-NNN 风格业务 ID。"""
    d = datetime.datetime.now().strftime("%Y%m%d")
    return f"{prefix}-{d}-{n:03d}"


def main():
    conn = sqlite3.connect(DB)
    cur = conn.cursor()

    # 1. 建一个客户申请：蛇口医院
    request_id = id_seq("RQ", 1)
    cur.execute(
        "INSERT INTO request (request_id, customer, received_at, source, raw_ref) VALUES (?,?,?,?,?)",
        (request_id, "深圳市前海蛇口自贸区医院", today(),
         "历史台账导入", "data/sample_shekou/2022.10.25蛇口医院采购已成单统计表2023.03.21.xlsx"),
    )

    n_item = 0
    n_event = 0
    n_quote = 0
    n_delivery = 0
    n_ledger = 0

    for ent, name, spec, unit, qty, price in SAMPLE_ITEMS:
        n_item += 1
        item_id = id_seq("DX", n_item)

        # 2. item：走到"已登记"终态
        cur.execute(
            """INSERT INTO item
               (item_id, request_id, product_id, raw_desc, std_name, brand, spec, unit, qty, evidence_ref, info_status, current_status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (item_id, request_id, None, name, name, "", spec, unit, qty, "",
             "已确认", "已登记"),
        )

        # 3. event 历史：从"待整理"到"已登记"走完状态机（version 用报价版本号锚定）
        for i, st in enumerate(STATES):
            from_st = STATES[i - 1] if i > 0 else None
            n_event += 1
            cur.execute(
                "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) VALUES (?,?,?,?,?,?,?)",
                (item_id, from_st, st, 1, "agent", today(), f"状态推进至 {st}"),
            )

        # 4. quote_version：一条已批准报价
        quote_id = f"Q-{n_item:03d}"
        n_quote += 1
        cur.execute(
            "INSERT INTO quote_version (quote_id, version, item_id, qty, unit_price, amount, valid_until, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (quote_id, 1, item_id, qty, price, qty * price, "5天", "已批准", today()),
        )
        quote_version_id = cur.lastrowid

        # 5. approval：一条批准记录（外键引用 quote_version 主键 id）
        cur.execute(
            "INSERT INTO approval (quote_version_id, quote_id, version, decision, comment, operator, at) VALUES (?,?,?,?,?,?,?)",
            (quote_version_id, quote_id, 1, "批准", "确认", "owner", today()),
        )

        # 6. delivery：一条送货记录
        n_delivery += 1
        cur.execute(
            "INSERT INTO delivery (delivery_id, item_id, approved_quote, delivered_qty, status, at) VALUES (?,?,?,?,?,?)",
            (f"DEL-{n_item:03d}", item_id, quote_id, qty, "已交付", today()),
        )

        # 7. ledger_ref：一条台账登记引用（唯一编码 = 台账新增列的值）
        n_ledger += 1
        ledger_code = id_seq("LD", n_item)
        cur.execute(
            "INSERT INTO ledger_ref (item_id, ledger_ref_code, status, updated_at, error) VALUES (?,?,?,?,?)",
            (item_id, ledger_code, "已更新", today(), None),
        )

    conn.commit()

    # ---- 校验：输出各表行数 + 一个 item 的完整链路 ----
    print("=" * 50)
    print("灌数完成，各表行数：")
    for t in ["request", "item", "sourcing", "quote_version",
              "approval", "delivery", "ledger_ref", "event"]:
        cur.execute(f"SELECT COUNT(*) FROM {t}")
        print(f"  {t:15s} {cur.fetchone()[0]}")

    print("\n" + "=" * 50)
    print("抽样检验：item DX 第一个的完整链路")
    cur.execute("SELECT item_id, current_status FROM item ORDER BY id LIMIT 1")
    item_id, cur_status = cur.fetchone()
    print(f"  item_id={item_id}  current_status={cur_status}")

    cur.execute("SELECT COUNT(*) FROM event WHERE item_id=?", (item_id,))
    print(f"  event 条数（历史）={cur.fetchone()[0]}")

    cur.execute(
        "SELECT to_state FROM event WHERE item_id=? ORDER BY id DESC LIMIT 1",
        (item_id,))
    print(f"  event 最新状态={cur.fetchone()[0]}（应与 current_status 一致）")

    conn.close()
    print("\n校验完成。")


if __name__ == "__main__":
    main()
