# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 抽签拼版动作

| 动作 | 关键入参 | 说明 |
| --- | --- | --- |
| `arrange-lottery-layout` | `layout_id`、四篇 `drafts`（`topic`、`length_role`、`words`）、`actor`、`at`，可选 `excluded_pair` | 三副版六签，回读每签配稿与各稿缺签/余签；省略 `excluded_pair` 时按短稿、长稿标识排序剔除第一种搭配 |
| `draw-lottery-lot` | `layout_id`、`actor`、`at` | 1–6 签等可能抽一签，同参重试返回同一中签结果 |
| `withdraw-lottery-draft` | `layout_id`、`draft_id`、`actor`、`recorded_at`、`note` | 撤稿不改历史；已付印稿撤稿返回 409 `lottery_draft_printed` |
| `redeem-lottery-lot` | `layout_id`、`lot_number`、`actor`、`at`、`note` | `reason` 为 `original_pair`、`substitute_pair` 或 `no_substitute`；无替搭时 `printed=false` 且只登记一次，重复兑印回 `already_redeemed=true` |
| `inspect-lottery-layout` | `layout_id` | 回读版、签、抽签、撤稿和兑印全轨迹，原签号始终保留原配稿 |
| `list-lottery-layouts` | 可选 `limit`（1–50） | 列出拼版摘要、是否已抽签与已付印签数 |

并发兑同一签由数据库主键和 `BEGIN IMMEDIATE` 事务保证只付印一次，常规本地请求的 P95
在一秒以内。独立演示脚本见 `fixtures/lottery-demo.json`，可用
`python3 -m service --db state/lottery.sqlite3 demo --scenario fixtures/lottery-demo.json` 复演。
