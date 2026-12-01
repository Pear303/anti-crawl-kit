# 04 · P3 技术方案：数据可用、可比

> 目标：**抓到的数据能直接交给下游，两次抓取之间的变化能一眼看出来。**
> 前置阅读：`01-positioning.md`、`03-p2-ops-tech-design.md`。

---

## 一、P3 的位置

P1 解决「配得出来」，P2 解决「坏了会叫人」，P3 解决「数据拿到手之后」。

P2 已经落了四种出口（CSV / JSONL / SQLite / Webhook），但有两个缺口：

1. **变化不可见**：只有「条数」和整体报告对比，看不出「哪条记录删了、哪个字段从 10 变成 12」。
2. **出口不够韧**：Webhook 一次失败就放弃，临时 502 或网络抖动会直接丢一批数据。

P3 只补这两块，不扩新出口。Excel 用 CSV 替代——带 UTF-8 BOM 的 CSV
双击就能进 Excel，不值得为此引入 openpyxl 依赖。

---

## 二、字段级对比的模型

一次对比 = 两份运行报告 + 一个主键：

```text
before = runs/<task>/20261201-090000.json
after  = runs/<task>/20261202-090000.json
key    = outputs.key（默认 id）
```

按主键建索引后分三类：

| 类别 | 判定 | 页面呈现 |
|---|---|---|
| 新增 | after 有、before 没有 | 一行一条，展示全部字段 |
| 删除 | before 有、after 没有 | 一行一条，展示全部字段 |
| 字段变化 | 两边都有，但某些字段值不同 | 每个变化字段一行：before → after |

没有主键时退化为「第几条」（`#0`、`#1`），并在页面说明这一点——
对齐可能错位，但总比什么都看不到强。

**数据来源**：报告 JSON 里的 `steps[*].output.items`。P2 的 `extract_html` 与
`browser_extract` 都输出这个键，所以不依赖具体抓取路径。

**为什么不做三方对比**：两次已能回答「这次和上次比变了什么」。三方对比的
组合复杂度（A/B、B/C、A/C）对使用者是负担，留给需要的人自己调 API。

---

## 三、页面设计（`/diff`）

```text
任务 [下拉]  之前 [下拉]  之后 [下拉]  主键 [输入]  [对比]
对比 12-01 09:00（24 条） → 12-02 09:00（20 条），主键 id

[新增 1]  [删除 5]  [字段变化 3]

字段变化
记录   字段     之前      之后
1024   price    10.00     12.00

新增记录（前 200 条）
...动态列...

删除记录（前 200 条）
...动态列...
```

约束：

- 默认对比最近两份；下拉可以切任意两份，主键可以改。
- 样本最多 200 条，但计数是全量的——先给结论，再给样本。
- 所有值经 `esc()`，`changed` 的字段名也转义；对象值 JSON 化后展示。
- 空差异时显示「两次运行没有差异」，不画空表。

入口：任务详情页的「字段级对比」链接 → `/diff?task=<id>`。

---

## 四、Webhook 重试

### 4.1 哪些错误值得重试

| 情况 | 处理 |
|---|---|
| 网络错误 / 超时 | 重试 |
| 5xx | 重试 |
| 429 | 重试（对方明确说「稍后再来」） |
| 其它 4xx | **不重试**，地址或 payload 有问题，重试只会更糟 |
| 2xx | 成功 |

### 4.2 退避与上限

- 默认 `webhook_retries=3`（总共最多 4 次），`webhook_backoff_s=0.5`；
- 指数退避：0.5s → 1s → 2s；
- 配置范围：retries 0–10，backoff 0–30s，超出直接判任务定义非法；
- 最终失败仍只记一条 `ok=false`，`detail` 带「HTTP 500（4 次尝试）」。

### 4.3 幂等提醒

重试可能让对方收到重复数据。payload 里带 `task_id` 与 `count`，但**没有**唯一
批次号——这是有意的：加批次号需要对方配合去重，而大多数 webhook 接收端
本来就会按业务主键 upsert。文档里写明「重试可能重复投递」，需要严格一次
的场景请让接收端按主键幂等。

---

## 五、接口契约

```text
GET /diff?task=<id>                            对比页面
GET /api/tasks/<id>/diff                       默认最近两份
GET /api/tasks/<id>/diff?before=<stem>&after=<stem>&key=<field>
```

响应：

```json
{
  "task_id": "example_list",
  "title": "示例站商品列表",
  "key": "id",
  "before": {"stem": "20261201-090000", "count": 24},
  "after": {"stem": "20261202-090000", "count": 20},
  "added": 1,
  "removed": 5,
  "changed": 3,
  "items": {
    "added": [{"id": "1025", "name": "..."}],
    "removed": [{"id": "1001", "name": "..."}],
    "changed": [{"key": "1024", "fields": {"price": {"before": "10.00", "after": "12.00"}}}]
  },
  "runs": [{"stem": "20261202-090000", "count": 20}]
}
```

错误：

- 500 之前：报告不足两份 → 400「至少需要两次运行才能对比字段变化」；
- 指定了不存在的 stem → 400「找不到这次运行：…」；
- 任务不存在 → 404。

---

## 六、实现记录（2026-12-01）

### 6.1 实际交付

- `data_out.py`：`records_from_report()`、`export_webhook(retries, backoff)`；
- `tasks.py`：`OutputConfig.webhook_retries` / `webhook_backoff_s` 与校验；
- `ui.py`：`task_diff()`、`/diff` 页面、`GET /api/tasks/<id>/diff`、
  `_report_files()` 统一报告排序；
- `ui_assets.py`：`DIFF_HTML`，任务详情页加入口；
- 测试：`test_data_out.py` +7、`test_tasks.py` +2、`test_ui_tasks.py` +5。

### 6.2 与设计的偏差

1. **样本上限 200 是 `diff_records` 的既有默认值**，页面不再二次截断；计数始终全量。
2. **页面不提供「导出对比结果」**：对比是给人看的，需要结构化数据直接调 API。
3. **重试不区分 DNS 失败与连接超时**：都按网络错误处理，避免在库内做太细的网络诊断。
4. **`runs` 列表只取最近 10 份**：下拉里塞几百个选项反而难选；更早的对比用 API 指定 stem。

### 6.3 验证证据

```text
pytest -q        898 passed, 2 skipped
coverage         TOTAL 11951 statements, 73%
ruff check .     All checks passed
mypy src         Success: no issues found in 74 source files
```

真实浏览器（`ui_smoke_diff.py`，headless Chrome）：

- `/diff?task=demo` 汇总 `[1, 1, 1]`（新增 / 删除 / 字段变化）；
- 对比范围「12-01 09:00（2 条）→ 12-02 09:00（2 条），主键 id」；
- 变化表 `1 | price | 10 | 12`；下拉 2 个选项；控制台 0 error；
- 截图 `C:\Windows\Temp\opencode\diff-page.png`。

Webhook 重试（单测）：

- 500、500、200 → 成功，detail「第 3 次成功」，调用 3 次；
- 404 → 不重试，调用 1 次；
- 连续网络错误 → 「（3 次尝试）」后放弃。

### 6.4 已知缺口

- 对比以「报告里的 items」为准，报告被清理后无法回溯；
- 没有「跨任务对比」（不同任务同结构时）——需要先统一主键语义；
- Webhook 重试是同步阻塞的，4 次 × 10s 超时最坏会让作业多等 40s；
- 没有 Webhook 签名 / 批次号，幂等由接收端负责。
