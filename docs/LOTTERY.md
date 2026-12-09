# 抽签拼版操作演示

在工程根目录对新库运行：

```sh
python3 -m service --db state/lottery.sqlite3 demo --scenario fixtures/lottery-demo.json
```

脚本逐步复演下面的流程，并核对每一步响应中的关键字段。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `arrange-lottery-layout` | `plate_words=11`、`lots_per_plate=2`、`target_lots_per_draft=3`，回读各稿 `short_lots`/`surplus_lots` |
| 2 | `arrange-lottery-layout`（同参重试） | 幂等返回同一份版面，不生成第二份 |
| 3 | `draw-lottery-lot` | 中签号在 1–6 之间，带原签号、配稿与 `plate_id` |
| 4 | `withdraw-lottery-draft` | 撤稿落库，原签号配稿不被改写 |
| 5 | `inspect-lottery-layout` | `withdrawn_drafts` 含撤稿，每签仍可查原始两篇稿 |
| 6 | `redeem-lottery-lot` | 撤稿稿位由有效替搭接替，`printed=true`、`substituted=true` |
| 7 | `redeem-lottery-lot`（同签重试） | `already_redeemed=true`，不重复付印 |
| 8 | `list-lottery-layouts` | 版面摘要含抽签与付印状态 |

## 数量关系

- 四篇稿（交通/服务 × 短/长）理论四种短长搭配；六签分给三副版、每版两签，固定缺一种搭配。
- 剔除的搭配上两篇稿各占两签，即各少一签；另外两篇各占四签，即各余一签。总缺签与总余签都是 2。
- 翻倍版把入参改为十词、十二词，`plate_words` 变为 22，签数与每版两签保持不变。

## 兑印结果

- `original_pair`：两篇原稿都有效，按原搭配付印。
- `substitute_pair`：一篇撤稿，但仍有同时含幸存稿的有效版，换搭保住幸存稿付印，`original_pair` 保留原签号配稿。
- `no_substitute`：幸存稿的另一搭配正是被剔除的版，或对应稿也已撤稿；登记一条 `printed=false` 记录，不付印，重试只读该记录。
