-- 流程数据库 Schema（v0.1 原型）
-- 依据：docs/流程数据库schema设计.md
-- 本地 SQLite 原型，用于实践检验 schema 细节

PRAGMA foreign_keys = ON;

-- 1. request（客户申请）
CREATE TABLE IF NOT EXISTS request (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  TEXT NOT NULL UNIQUE,
    customer    TEXT,
    received_at TEXT,
    source      TEXT,
    raw_ref     TEXT
);

-- 2. item（商品项）
CREATE TABLE IF NOT EXISTS item (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id        TEXT NOT NULL UNIQUE,
    request_id     TEXT,
    product_id     TEXT,
    raw_desc       TEXT,
    std_name       TEXT,
    brand          TEXT,
    spec           TEXT,
    unit           TEXT,
    qty            INTEGER,
    evidence_ref   TEXT,
    info_status    TEXT,
    current_status TEXT,
    FOREIGN KEY (request_id) REFERENCES request(request_id)
);

-- 3. sourcing（寻货记录）
CREATE TABLE IF NOT EXISTS sourcing (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id      TEXT,
    candidate    TEXT,
    supplier     TEXT,
    match_basis  TEXT,
    source       TEXT,
    collected_at TEXT,
    confirmed    TEXT,
    FOREIGN KEY (item_id) REFERENCES item(item_id)
);

-- 4. quote_version（报价版本）
CREATE TABLE IF NOT EXISTS quote_version (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_id    TEXT,
    version     INTEGER,
    item_id     TEXT,
    qty         INTEGER,
    unit_price  REAL,
    amount      REAL,
    valid_until TEXT,
    status      TEXT,
    created_at  TEXT,
    FOREIGN KEY (item_id) REFERENCES item(item_id)
);

-- 5. approval（审批记录）
CREATE TABLE IF NOT EXISTS approval (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    quote_version_id INTEGER,
    quote_id       TEXT,
    version        INTEGER,
    decision       TEXT,
    comment        TEXT,
    operator       TEXT,
    at             TEXT,
    FOREIGN KEY (quote_version_id) REFERENCES quote_version(id)
);

-- 6. delivery（送货记录）
CREATE TABLE IF NOT EXISTS delivery (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    delivery_id    TEXT,
    item_id        TEXT,
    approved_quote TEXT,
    delivered_qty  INTEGER,
    status         TEXT,
    at             TEXT,
    FOREIGN KEY (item_id) REFERENCES item(item_id)
);

-- 7. ledger_ref（台账更新引用）
CREATE TABLE IF NOT EXISTS ledger_ref (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id         TEXT,
    ledger_ref_code TEXT,
    status          TEXT,
    updated_at      TEXT,
    error           TEXT,
    FOREIGN KEY (item_id) REFERENCES item(item_id)
);

-- 8. event（流程事件）
CREATE TABLE IF NOT EXISTS event (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id    TEXT,
    from_state TEXT,
    to_state   TEXT,
    version    INTEGER,
    actor      TEXT,
    at         TEXT,
    summary    TEXT,
    FOREIGN KEY (item_id) REFERENCES item(item_id)
);

-- 索引（加速常用查询）
CREATE INDEX IF NOT EXISTS idx_item_request ON item(request_id);
CREATE INDEX IF NOT EXISTS idx_event_item ON event(item_id);
CREATE INDEX IF NOT EXISTS idx_sourcing_item ON sourcing(item_id);
CREATE INDEX IF NOT EXISTS idx_quote_item ON quote_version(item_id);
CREATE INDEX IF NOT EXISTS idx_delivery_item ON delivery(item_id);
CREATE INDEX IF NOT EXISTS idx_ledger_item ON ledger_ref(item_id);
