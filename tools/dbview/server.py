#!/usr/bin/env python3
"""流程数据库可视化看板后端 —— 实时读 db/flow.db，提供 JSON API 与静态页面。"""
import sqlite3
import json
import os
from http.server import HTTPServer, BaseHTTPRequestHandler

from ledger_reader import read_ledger_summary

DB_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "db", "flow.db")
DB_PATH = os.path.abspath(DB_PATH)
LEDGER_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "templates", "规范台账模板_客户名.xlsx")
LEDGER_PATH = os.path.abspath(LEDGER_PATH)

TABLES = ["request", "item", "sourcing", "quote_version", "approval",
          "delivery", "ledger_ref", "event"]


def query(sql, args=()):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(sql, args)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def build_payload():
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

    # 各表全量数据（供"点开看表"）
    tables = {}
    for t in TABLES:
        try:
            tables[t] = query(f"SELECT * FROM {t} ORDER BY rowid DESC LIMIT 200")
        except Exception:
            tables[t] = []
    payload["tables"] = tables

    # 台账数据（各实体 sheet 的成单记录）
    try:
        payload["ledger"] = read_ledger_summary(LEDGER_PATH)
        payload["ledger_path"] = LEDGER_PATH
    except Exception as e:
        payload["ledger"] = {"_error": str(e)}

    return payload


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/data":
            body = json.dumps(build_payload(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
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
