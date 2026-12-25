# 流程数据库 Schema 设计（v0.1 草案）

> 本文档是流程数据库（本地原型，SQLite 起步）的表结构设计，供 owner 审阅。
> 状态：**草案，待确认**。定稿后可据本文档生成 SQL DDL。
> 上游依据：`SYSTEM_DESIGN.md` §4「数据模型」。

---

## 1. 设计原则（本次已确认）

| 原则 | 决策 |
|---|---|
| 主键策略 | DB 自增主键（`id`）+ 业务展示用 `item_id` |
| 状态留痕 | 统一 `event` 表追加记录完整历史 |
| 当前状态 | **item 存 `current_status` 快照（查询快）+ event 存历史（可追溯），两者都写、保持一致** |
| product_id | 暂未定，见 §5 |

---

## 2. 实体总览（8 表）

```
request 客户申请 ──1:N──> item 商品项 ──1:N──> sourcing 寻货记录
                              │
                              ├──1:N──> quote_version 报价版本 ──> approval 审批
                              ├──1:N──> delivery 送货记录
                              └──1:N──> ledger_ref 台账更新引用
event 流程事件（贯穿所有 item）
```

---

## 3. 各表字段定义

### 3.1 request（客户申请）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | request_id | TEXT | UNIQUE NOT NULL | 业务 ID，格式 `RQ-YYYYMMDD-NNN`（待定） |
| 3 | customer | TEXT | | 客户名 |
| 4 | received_at | TEXT | | 收到时间 |
| 5 | source | TEXT | | 来源（微信/语音/图片/附件） |
| 6 | raw_ref | TEXT | | 原始资料引用 |

### 3.2 item（商品项）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | item_id | TEXT | UNIQUE NOT NULL | 业务 ID，`DX-YYYYMMDD-NNN` |
| 3 | request_id | TEXT | FK → request.request_id | 关联客户申请 |
| 4 | product_id | TEXT | NULL | 预留，暂不启用 |
| 5 | raw_desc | TEXT | | 原始描述 |
| 6 | std_name | TEXT | | 标准化名称 |
| 7 | brand | TEXT | | 品牌 |
| 8 | spec | TEXT | | 规格 |
| 9 | unit | TEXT | | 单位 |
| 10 | qty | INTEGER | | 申请数量 |
| 11 | evidence_ref | TEXT | | 图片/证据引用 |
| 12 | info_status | TEXT | | 信息确认状态 |
| 13 | current_status | TEXT | | 当前状态快照（与 event 同步） |

### 3.3 sourcing（寻货记录）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | item_id | TEXT | FK → item.item_id | 关联商品项 |
| 3 | candidate | TEXT | | 候选商品 |
| 4 | supplier | TEXT | | 供应商/平台 |
| 5 | match_basis | TEXT | | 匹配依据 |
| 6 | source | TEXT | | 来源 |
| 7 | collected_at | TEXT | | 采集时间 |
| 8 | confirmed | TEXT | | 确认状态 |

### 3.4 quote_version（报价版本）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | quote_id | TEXT | | 报价单 ID |
| 3 | version | INTEGER | | 版本号 |
| 4 | item_id | TEXT | FK → item.item_id | 关联商品项 |
| 5 | qty | INTEGER | | 报价数量 |
| 6 | unit_price | REAL | | 销售单价（人工输入） |
| 7 | amount | REAL | | 金额（人工输入） |
| 8 | valid_until | TEXT | | 有效期 |
| 9 | status | TEXT | | 版本状态 |
| 10 | created_at | TEXT | | 创建时间 |

### 3.5 approval（审批记录）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | quote_id | TEXT | FK → quote_version.quote_id | 关联报价单 |
| 3 | version | INTEGER | | 审批的版本号 |
| 4 | decision | TEXT | | 批准/退回/修改 |
| 5 | comment | TEXT | | 意见 |
| 6 | operator | TEXT | | 操作人 |
| 7 | at | TEXT | | 时间 |

### 3.6 delivery（送货记录）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | delivery_id | TEXT | | 送货单 ID |
| 3 | item_id | TEXT | FK → item.item_id | 关联商品项 |
| 4 | approved_quote | TEXT | | 关联的已批准版本 |
| 5 | delivered_qty | INTEGER | | 本次交付数量 |
| 6 | status | TEXT | | 送货状态 |
| 7 | at | TEXT | | 时间 |

### 3.7 ledger_ref（台账更新引用）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | item_id | TEXT | FK → item.item_id | 关联商品项 |
| 3 | ledger_ref_code | TEXT | | 台账唯一编码（对应台账新增列） |
| 4 | status | TEXT | | 待更新/已更新/失败 |
| 5 | updated_at | TEXT | | 更新时间 |
| 6 | error | TEXT | | 错误说明 |

### 3.8 event（流程事件）

| # | 列名 | 类型 | 约束 | 说明 |
|---|---|---|---|---|
| 1 | id | INTEGER | PRIMARY KEY AUTOINCREMENT | 内部主键 |
| 2 | item_id | TEXT | FK → item.item_id | 关联商品项 |
| 3 | from_state | TEXT | | 变化前状态 |
| 4 | to_state | TEXT | | 变化后状态 |
| 5 | actor | TEXT | | 操作者/来源 |
| 6 | at | TEXT | | 时间 |
| 7 | summary | TEXT | | 变更摘要 |

---

## 3.9 列数统计

| 表 | 列数 |
|---|---|
| request | 6 |
| item | 13 |
| sourcing | 8 |
| quote_version | 10 |
| approval | 7 |
| delivery | 7 |
| ledger_ref | 6 |
| event | 7 |
| **合计** | **64** |

---

## 4. 关键设计点

1. **状态双写**：`item.current_status` 存最新状态快照（供快速查询、列表筛选、导出快照），`event` 表存完整历史（供追溯）。每次状态变化同时更新两者，保持一致。
2. **主键分两层**：`id`（DB 自增，表内部用）+ 业务 ID（`item_id`/`request_id`，跨表关联、对外展示用）。
3. **金额/成本/利润人工输入**：`quote_version` 的 `unit_price`/`amount` 均由 owner 填写，agent 不自动计算。
4. **台账关联走 ledger_ref**：通过 `ledger_ref_code` 关联台账新增的唯一编码列，不直接引用台账行号。

---

## 5. 原型实践检验记录（SQLite）

已完成本地 SQLite 原型（`db/flow.db`）建表 + 灌入蛇口样例数据跑通流程：

- 8 表全部建表成功，灌入 1 个 request、9 个 item、各 9 条 quote/approval/delivery/ledger_ref、90 条 event。
- 状态双写校验通过：`item.current_status` 与 `event` 最新状态一致（均为"已登记"）。
- 完整流程链（申请→item→报价→审批→送货→台账登记）能走通。

**发现的一个坑**：SQLite 的**外键约束默认关闭**，必须在每个连接里执行 `PRAGMA foreign_keys = ON` 才生效。原型里若忘记，`request_id` 等外键就形同虚设（已实测：默认连接可插入不存在的 request_id，开启后正确拒绝）。落地时要在连接初始化处统一开启。

---

## 6. 待确认项

- [ ] **product_id**：是否在 `item` 表保留该字段（已按"预留置空"写了 `TEXT NULL`），还是彻底删除？看完整字段后由 owner 定。
- [ ] `request_id` 的格式（建议 `RQ-YYYYMMDD-NNN`，与 item_id 对齐）。
- [ ] 各 `status`/`decision`/`info_status` 字段的**枚举取值**（状态机已在 SYSTEM_DESIGN §5，但需落成字段枚举）。
- [ ] `event` 表是否也记录 request 级事件（还是只记录 item 级）。
