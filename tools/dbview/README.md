# 流程数据库可视化看板

实时读取 `db/flow.db`，用浏览器查看 8 张表的数据、商品项状态、状态流转时间线。

## 启动

```bash
python3 tools/dbview/server.py
```

然后浏览器打开 <http://127.0.0.1:39100/>。

## 说明

- `server.py`：后端，Python 内置 http server，直读 SQLite，提供 `/api/data` JSON 接口 + 静态页面。
- `index.html`：前端，纯 HTML+JS，无依赖，点「刷新」拉取最新数据。
- 依赖：`db/flow.db`（由 `db/schema.sql` + `db/seed_demo.py` 生成，见项目根 README）。
