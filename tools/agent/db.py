#!/usr/bin/env python3
"""agent 数据访问层 —— 封装 flow.db 的读写，统一连接初始化与留痕。

设计原则：
- 所有对 flow.db 的读写都走本模块，capabilities 不直接碰 sqlite3。
- 每次连接强制 PRAGMA foreign_keys = ON（docs/流程数据库schema设计.md §5 踩过的坑）。
- 写操作统一追加 event 留痕（状态双写：item.current_status + event 历史保持一致）。
- 本模块不做业务校验（那是 guardrails 的职责），只做「正确的机械读写」。
"""
import sqlite3
import datetime
import os

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "db", "flow.db")
DB_PATH = os.path.abspath(DB_PATH)


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today():
    return datetime.datetime.now().strftime("%Y-%m-%d")


def connect():
    """建立连接，统一开启外键约束 + row_factory。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------

def query(sql, args=()):
    conn = connect()
    try:
        cur = conn.execute(sql, args)
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def query_one(sql, args=()):
    rows = query(sql, args)
    return rows[0] if rows else None


def get_item(item_id):
    return query_one("SELECT * FROM item WHERE item_id = ?", (item_id,))


def get_request(request_id):
    return query_one("SELECT * FROM request WHERE request_id = ?", (request_id,))


def get_item_events(item_id):
    return query(
        "SELECT * FROM event WHERE item_id = ? ORDER BY id", (item_id,)
    )


def get_item_quotes(item_id):
    return query(
        "SELECT * FROM quote_version WHERE item_id = ? ORDER BY version, id",
        (item_id,),
    )


def get_item_deliveries(item_id):
    return query(
        "SELECT * FROM delivery WHERE item_id = ? ORDER BY id", (item_id,)
    )


def get_item_ledgers(item_id):
    return query(
        "SELECT * FROM ledger_ref WHERE item_id = ? ORDER BY id", (item_id,)
    )


def get_approved_quote(item_id):
    """返回该 item 当前已批准报价版本（若有多个取最新）。"""
    rows = query(
        "SELECT * FROM quote_version WHERE item_id = ? AND status = '已批准' "
        "ORDER BY version DESC, id DESC",
        (item_id,),
    )
    return rows[0] if rows else None


def count(table):
    return query_one(f"SELECT COUNT(*) AS c FROM {table}")["c"]


def delivered_total(item_id):
    row = query_one(
        "SELECT COALESCE(SUM(delivered_qty),0) AS s FROM delivery WHERE item_id = ?",
        (item_id,),
    )
    return row["s"] if row else 0


# ---------------------------------------------------------------------------
# 写（机械写 + event 留痕）
# ---------------------------------------------------------------------------

def _append_event(cur, item_id, from_state, to_state, actor, summary, version=None):
    cur.execute(
        "INSERT INTO event (item_id, from_state, to_state, version, actor, at, summary) "
        "VALUES (?,?,?,?,?,?,?)",
        (item_id, from_state, to_state, version, actor, _now(), summary),
    )


def set_item_status(item_id, to_status, actor, summary, from_status=None, version=None):
    """推进 item 状态：写 current_status 快照 + 追加 event（状态双写）。"""
    conn = connect()
    try:
        cur = conn.cursor()
        item = query_one("SELECT * FROM item WHERE item_id = ?", (item_id,))
        if item is None:
            raise ValueError(f"商品项不存在：{item_id}")
        from_st = from_status if from_status is not None else item["current_status"]
        cur.execute(
            "UPDATE item SET current_status = ?, info_status = COALESCE(info_status, '待确认') "
            "WHERE item_id = ?",
            (to_status, item_id),
        )
        _append_event(cur, item_id, from_st, to_status, actor, summary, version)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def update_item_fields(item_id, fields, actor, summary):
    """更新 item 的可编辑字段（std_name/brand/spec/unit/qty 等），并追加 event 留痕。

    fields: dict，仅允许白名单字段。不做状态推进。
    """
    ALLOWED = {"raw_desc", "std_name", "brand", "spec", "unit", "qty",
               "evidence_ref", "info_status", "product_id"}
    unknown = set(fields) - ALLOWED
    if unknown:
        raise ValueError(f"不允许更新的字段：{', '.join(sorted(unknown))}")
    conn = connect()
    try:
        cur = conn.cursor()
        item = query_one("SELECT * FROM item WHERE item_id = ?", (item_id,))
        if item is None:
            raise ValueError(f"商品项不存在：{item_id}")
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            cur.execute(f"UPDATE item SET {sets} WHERE item_id = ?",
                        (*fields.values(), item_id))
        _append_event(cur, item_id, item["current_status"], item["current_status"],
                      actor, summary)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_quote_version(item_id, quote_id, version, qty, unit_price, amount,
                         valid_until, status, actor):
    """新增一条报价版本 + 留痕。unit_price/amount 为 owner 人工输入（guardrail 校验）。"""
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO quote_version (quote_id, version, item_id, qty, unit_price, "
            "amount, valid_until, status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (quote_id, version, item_id, qty, unit_price, amount, valid_until,
             status, _today()),
        )
        qv_id = cur.lastrowid
        _append_event(cur, item_id, None, None, actor,
                      f"新增报价版本 {quote_id} v{version}（{status}）", version)
        conn.commit()
        return qv_id
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_approval(quote_version_id, quote_id, version, decision, comment, operator):
    """新增审批记录。"""
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO approval (quote_version_id, quote_id, version, decision, "
            "comment, operator, at) VALUES (?,?,?,?,?,?,?)",
            (quote_version_id, quote_id, version, decision, comment, operator, _now()),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def mark_quote_status(quote_version_id, status):
    """锁定报价版本状态（如置「已批准」）。"""
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute("UPDATE quote_version SET status = ? WHERE id = ?",
                    (status, quote_version_id))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_delivery(delivery_id, item_id, approved_quote, delivered_qty, status, actor):
    """新增送货记录 + 留痕。"""
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO delivery (delivery_id, item_id, approved_quote, delivered_qty, "
            "status, at) VALUES (?,?,?,?,?,?)",
            (delivery_id, item_id, approved_quote, delivered_qty, status, _now()),
        )
        _append_event(cur, item_id, None, None, actor,
                      f"记录交付 {delivered_qty}（{status}）")
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def insert_ledger_ref(item_id, ledger_ref_code, status, error=None):
    """追加台账引用（只追加不改写，保留历史）。"""
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO ledger_ref (item_id, ledger_ref_code, status, updated_at, error) "
            "VALUES (?,?,?,?,?)",
            (item_id, ledger_ref_code, status, _now(), error),
        )
        conn.commit()
        return cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def next_id(prefix, seq_field_table, n):
    """生成 DX-YYYYMMDD-NNN 风格业务 ID（按当日流水）。"""
    d = datetime.datetime.now().strftime("%Y%m%d")
    return f"{prefix}-{d}-{n:03d}"


def max_item_seq():
    """返回当日 item_id 的最大序号（用于新 item 流水）。"""
    d = datetime.datetime.now().strftime("%Y%m%d")
    rows = query(
        "SELECT item_id FROM item WHERE item_id LIKE ? ORDER BY item_id DESC LIMIT 1",
        (f"DX-{d}-%",),
    )
    if not rows:
        return 0
    last = rows[0]["item_id"]
    try:
        return int(last.rsplit("-", 1)[-1])
    except (ValueError, IndexError):
        return 0


def insert_item(item_id, request_id, raw_desc, std_name, spec, unit, qty,
                actor, source="对话录入"):
    """新建商品项（初始状态「待整理」）+ 留痕。"""
    conn = connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO item (item_id, request_id, product_id, raw_desc, std_name, "
            "brand, spec, unit, qty, evidence_ref, info_status, current_status) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (item_id, request_id, None, raw_desc, std_name, "", spec, unit, qty,
             "", "待确认", "待整理"),
        )
        _append_event(cur, item_id, None, "待整理", actor, "新建商品项", None)
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
