# 边远邮路寄件网点推荐的输入与排序

核对台账接入或结果异常时阅读。先固定 `as_of` 并运行主样例，再按候选 ID 核对台账条目和复核单。

## 查询单字段

`text` 保存自由检索文本，`as_of` 为必填带时区时间，`top_k` 为 1 至 30。下列字段放入 `criteria`。

| 字段 | 业务含义 | 类型 |
|---|---|---|
| `origin` | 出发点 | `text` |
| `parcel` | 寄件类型 | `text` |
| `ready` | 出发分钟 | `int` |
| `weight` | 克重 | `int` |
| `max_cost` | 预算元 | `int` |
| `closed` | 停运道路 | `tags` |

## 台账与有效版本

`sample_data/乡邮交通班次台账.json` 中的记录包含 `id`、`revision`、`published_at`、`effective_from`、`effective_to`、`status`、`title`、`index_text`、`group` 和 `facts`。业务事实字段为 `node`、`routes`、`types`、`cutoff`、`capacity`、`last_mile`、`fee`、`reliability`。

收录条件是快照时点已发布，且落在左闭右开的生效区间。区间内优先取修订号最大、发布时间最新的版本。同一修订和发布时间有冲突、或最新版本业务值不合法时隔离该标识。下架时不退回旧版。

## 召回与裁决

- 查询保留 NFKC 文本与原始字符区间映射。关键词通路与业务信号通路分别求秩，再使用平方根秩加权融合。各通路得分含义不同，合并以同一通路下的候选相对顺序为准。
- 道路图最短路、停运边与班次、截单和中转代价。具体筛选与排序证据见 `rejections[].evidence`、`results[].evidence`；所有失败原因同时保留。
- 纯关键词基线也使用同一套硬约束。批量评估使用人工 0–3 级标签，NDCG、召回和精确率仅对存在正例的单据求平均，无正例单独计数。

## 内置待验场景

- **北岗普通信件** · W-11、W-27、W-13
- **河桥临时停运** · W-27、W-13
- **超重夜件** · 核验无放行候选

## 多乡离线包（offline_dispatch）

断网场景下把多个乡的推荐结果打成一个离线版本，网点与路段在同一版本内同生共换。

### 构建请求

`POST /api/v1/offline/packages/plan` 只预检不发布；`POST /api/v1/offline/packages` 规划通过才原子发布。请求体：

| 字段 | 业务含义 | 约束 |
|---|---|---|
| `as_of` | 台账快照时点 | 带时区 ISO 8601 |
| `capacity_slots` | 包容量（格） | 1 至 10000 的整数 |
| `townships` | 乡列表（1 至 50，名称唯一） | 每项含 `township`、`criteria`（同查询单）、可选 `text` |

### 格数与优化口径

- 一格 = 一个去重网点 **或** 一条去重路段；跨乡共用的网点、共用路段都只占一格。
- 每个乡对每个可行网点用有界 DFS 求至多 4 条无环简单邮路，仅保留 `到达 + 10 < 截单` 的去向，截单规则与 `acceptance_window` 完全一致。
- 优化器在「格数 ≤ 容量」的可行组合里最小化各乡总车程；独立最快路装不下时允许部分乡改走可共用的绕路方案，无解则 `feasible=false` 并拒绝发布。
- 没有任何可行网点的乡进入 `uncovered` 留痕（含裁决理由），不静默丢单；有可行网点的乡必须各留一条赶得上截单的去向。

### 离线包字段与换版

- 包含 `stations`（完整网点台账）、`segments`（去重路段）、`plans`（每乡去向与完整邮路 `route_nodes`/`roads`）、`uncovered`、`used_slots`、`total_drive_minutes` 与 64 位 `checksum`。
- `checksum` 覆盖除自身外的全部载荷；装载时校验结构、引用完整性、格数守恒、车程守恒与校验和，任一不过即拒绝。
- 发布走「临时文件 → 落盘复检 → 原子改名」，`POST /api/v1/offline/sync` 收到坏包时保留上一版并返回 `synced=false`；断网查询用 `GET /api/v1/offline/townships/{乡}` 与 `GET /api/v1/offline/packages/active`，全程不依赖在线台账。
