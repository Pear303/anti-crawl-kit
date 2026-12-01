# 03 · P2 技术方案：调度、体检与告警

> 目标：**从「能跑一次」变成「长期自己跑，坏了会叫我」。**
> 前置阅读：`01-positioning.md`、`02-p1-wizard-tech-design.md`。

---

## 一、为什么 P2 才是产品的分水岭

P1 解决「配得出来」，P2 解决「配完之后呢」。

一个任务配好之后，真实的生命周期是这样的：

```
第 1 天   跑通了，24 条 ✅
第 30 天  站点改版，返回 200 但 0 条 ❌  ← 没人知道
第 45 天  用户拿着空表格去找领导      ← 才发现
```

**P2 的全部价值，是把第 45 天提前到第 30 天的那个晚上。**

这也是 `01-positioning.md` 里 L3「放心用」的落地层。L3 的模块（`empty_shell` / `report_diff` / `health` / `content_quality`）都已经存在，P2 做的是**把它们串起来、定时跑、出问题时说人话**。

---

## 二、领域模型

### 2.1 Task：任务 = 配方 + 节奏 + 守卫 + 告警

```yaml
# tasks/example_list.yaml
id: example_list
title: 示例站商品列表
recipe: example_list.yaml          # 相对 recipes 目录

enabled: true

schedule:
  type: daily                      # interval / daily / weekly / cron
  at: "09:00"
  tz: Asia/Shanghai
  # type=interval 时用 every: 6h
  # type=cron 时用 cron: "0 9 * * 1-5"

guard:
  min_count: 10                    # G2：少于这个数判空结果
  baseline_window: 5               # G3：取最近 N 次的中位数做基线
  drop_threshold: 0.3              # G3：跌超 30% 判退化
  quality: true                    # G4：是否做内容质量检查
  max_duration_s: 300              # G1：单次超时

alerts:
  channels: [desktop, webhook]
  webhook: ""                      # 留空则读 AC_KIT_NOTIFY_WEBHOOK
  cooldown_hours: 24               # 同一故障的重提醒间隔
```

**设计取舍：调度类型优先给预设，cron 只作高级选项。**
目标用户是非技术岗，让他写 `0 9 * * 1-5` 等于劝退。界面上是三个下拉：

- 每隔 [6] 小时
- 每天 [09:00]
- 每周 [周一] [09:00]
- ⋯ 高级：cron 表达式

### 2.2 RunState：告警状态机（必须独立持久化）

**关键决策：运行结果和告警状态分开存。**

- `runs/<task>/*.json` 是**每次运行的事实**（不可变，只追加）
- `runs/<task>/state.json` 是**告警状态**（可变，跨运行保留）

不分开的话，删掉一个旧报告就会让「已提醒过」的记录丢失，导致重复轰炸。

```json
{
  "task_id": "example_list",
  "health": "degraded",
  "since": "2026-12-01T09:00:12",
  "last_alert_at": "2026-12-01T09:00:15",
  "last_run_at": "2026-12-01T09:00:12",
  "last_ok_at": "2026-11-30T09:00:08",
  "consecutive_failures": 3,
  "last_count": 0,
  "baseline_count": 24
}
```

---

## 三、四道门（Guard）

按顺序执行，**任一道硬失败即停止后续门**。

### G1 · 执行门

| 检查 | 判定 | 复用 |
|---|---|---|
| 配方执行异常 | `run.status != "done"` → 红 | `recipe.RecipeRun.status` |
| 超时 | 耗时 > `max_duration_s` → 红 | 新增计时 |
| 验证墙 | `challenge` 命中 → 红 + **不重试** | `challenge` / `captcha` |

**验证墙必须单独标记**，因为它需要人工介入，和「代码 bug」是不同的处理路径。

### G2 · 空结果门

| 检查 | 判定 | 复用 |
|---|---|---|
| 总条数 < `min_count` | 红 | `assert_non_empty` 同款逻辑 |
| 空壳页特征 | 红 | `empty_shell.detect_empty_shell` |
| 单条记录全字段为空 | 黄 | 新增 |

**为什么 `min_count` 不用 0**：0 太宽松。一个正常 24 条的任务突然变 1 条，和变 0 条一样是事故。默认取「基线的 50%」和用户设定值的较大者。

### G3 · 基线门

```
baseline = median(最近 baseline_window 次成功运行的 count)
ratio = current / baseline
ratio < (1 - drop_threshold) → 黄（退化）
ratio < 0.2                  → 红（近乎失效）
```

复现现有 `report_diff.diff_reports` 的指标对比能力，但判定阈值由任务配置决定，而不是写死。

**为什么用中位数而不是上次**：单次抖动（节假日、临时置顶）不该触发告警。中位数对异常值不敏感。

### G4 · 质量门

| 检查 | 阈值 | 复用 |
|---|---|---|
| 字段缺失率 | 任一字段 > 30% → 黄 | P1 的 `coverage` |
| 文本重复率 | > 50% → 黄 | `content_quality.check_content` |
| 文本唯一率 | < 30% → 黄 | 同上 |
| 平均文本长度突变 | 相比基线 ±50% → 黄 | 新增 |

G4 只出黄灯，不阻断——因为质量问题是「可能有问题」，需要人看，不能替人下结论。

---

## 四、告警：状态机 + 去重

### 4.1 状态跃迁（唯一发通知的时机）

```
        ┌──────────┐
        │ healthy  │◄──────── 恢复通知（一条）
        └────┬─────┘
             │ 任一硬门失败
             ▼
        ┌──────────┐
        │ degraded │──── 每 cooldown_hours 重提醒一次
        └────┬─────┘
             │ 连续失败 ≥ 3 次
             ▼
        ┌──────────┐
        │  broken  │──── 每 cooldown_hours 重提醒一次（措辞升级）
        └──────────┘
```

**规则**

| 事件 | 发通知？ |
|---|---|
| healthy → degraded | ✅ 一条 |
| degraded → broken | ✅ 一条（升级措辞） |
| 持续 degraded，未到 cooldown | ❌ |
| 持续 degraded，已过 cooldown | ✅ 一条 |
| degraded → healthy | ✅ 一条「已恢复」 |
| healthy → healthy | ❌ |

**这条规则是 P2 最重要的设计。** 没有去重的告警系统，用户会在第三天关掉通知，然后第四十五天出事。

### 4.2 通知内容模板（说人话）

**差**
```
任务失败：example_list，status=degraded，count=0
```

**好**
```
⚠️ 示例站商品列表 可能失效

上次正常：昨天 09:00，24 条
本次结果：0 条
可能原因：页面结构变了，或数据被拦截

👉 点这里查看截图和详情
```

要求：**必须包含「上次正常是什么时候、多少条」**，因为这是用户判断严重性的唯一依据。

### 4.3 通道

复用 `notify.Notifier`（已支持 console / webhook / desktop / sound，且 `send` 永不抛异常）。

| 通道 | 适用 |
|---|---|
| desktop | 本机运行，最直接 |
| webhook | 钉钉 / 飞书 / Slack（`build_webhook_payload` 已支持多格式） |
| console | 后台运行时留痕 |

**告警通道故障不能影响任务本身**——`Notifier.send` 已经是「永不抛异常」语义，直接复用。

---

## 五、调度器

### 5.1 P2a：内嵌在 ack-ui 里（先做这个）

```
ack-ui 启动
  └─> SchedulerThread（daemon）
        └─ 每 30s 扫描一次 tasks/*.yaml
              └─ 找出 next_run_at <= now 的任务
                    └─ 提交到现有 UiJob 队列执行
```

**优点**：零新增进程，复用现有 `UiService.start()`，改动最小。
**缺点**：关掉 `ack-ui` 就不跑了。

**必须诚实告知用户**：界面上明确写「保持 ack-ui 运行中，任务才会按计划执行」。并在启动时打印：

```
[INFO] 调度器已启动：3 个任务启用中，下次运行 09:00（示例站商品列表）
```

### 5.2 P2b：独立 daemon（长期运行方案）

新增 `ack-daemon`，无界面，只跑调度 + 告警，写同一套 `runs/` 数据。

| 平台 | 常驻方式 |
|---|---|
| Windows | 任务计划程序 → 登录时启动 `ack-daemon` |
| Linux | systemd user unit |
| macOS | launchd plist |

文档直接给出三个平台的配置片段，不做跨平台抽象——**具体比抽象有用**。

### 5.3 补跑策略

进程重启后，错过的任务怎么办？

| 错过时长 | 策略 |
|---|---|
| < 1 个周期 | 立即补跑一次 |
| 1 ~ 24 小时 | 立即补跑一次，并在报告里标注「延迟运行」 |
| > 24 小时 | 不补跑，等下一个周期；`state.json` 记一条 `missed` |

不无限补跑——那会在长时间关机后引发惊群。

---

## 六、接口契约

### 6.1 `GET /api/tasks` — 任务列表（首页主视图）

```json
[
  {
    "id": "example_list",
    "title": "示例站商品列表",
    "enabled": true,
    "health": "degraded",
    "last_run_at": "2026-12-01T09:00:12",
    "last_count": 0,
    "baseline_count": 24,
    "next_run_at": "2026-12-02T09:00:00",
    "consecutive_failures": 3,
    "last_alert_at": "2026-12-01T09:00:15"
  }
]
```

`health` 是前端状态灯的唯一依据：`healthy` 绿 / `warning` 黄 / `degraded` / `broken` 红 / `disabled` 灰。

### 6.2 `POST /api/tasks` — 创建或更新

请求体即 §2.1 的 YAML 结构（JSON 表示）。校验：

- `recipe` 必须存在于配方目录
- `schedule` 至少有一种合法配置
- `guard.min_count >= 0`
- 写盘前用 `validate_recipe` 校验对应配方

**越界拦截**：`id` 只允许 `[a-z0-9_-]+`，防止路径穿越。

### 6.3 `POST /api/tasks/{id}/run` — 立即运行

复用 `UiService.start()`，返回 `job_id`，后续走现有 SSE。

界面上「立即运行」和「定时运行」走同一条执行路径——**不允许有两套代码**，否则定时那套一定会有 bug。

### 6.4 `POST /api/tasks/{id}/enable` — 启停

```json
{"enabled": false}
```

停用不清空历史，只停调度。

### 6.5 `GET /api/tasks/{id}/state` — 状态详情

```json
{
  "task_id": "example_list",
  "health": "degraded",
  "since": "2026-12-01T09:00:12",
  "gates": [
    {"gate": "G1", "name": "执行", "ok": true, "detail": "耗时 1.9s"},
    {"gate": "G2", "name": "空结果", "ok": false, "detail": "0 条 < 要求 10 条"},
    {"gate": "G3", "name": "基线", "ok": null, "detail": "已跳过（G2 失败）"},
    {"gate": "G4", "name": "质量", "ok": null, "detail": "已跳过（G2 失败）"}
  ],
  "baseline_count": 24,
  "recent": [
    {"at": "2026-12-01T09:00:12", "count": 0, "health": "degraded"},
    {"at": "2026-11-30T09:00:08", "count": 24, "health": "healthy"}
  ]
}
```

**把四道门逐条列出来**，是这个接口的价值：用户能一眼看到「哪道门挂了、为什么」，而不是一个笼统的「失败」。

---

## 七、存储布局

```
tasks/
  example_list.yaml          # 任务定义（人可读、可版本控制）
  juejin_daily.yaml

runs/
  example_list/
    2026-12-01T090012.json   # 单次运行事实（不可变）
    2026-12-01T090012.html   # 单次运行报告
    latest.json              # 最新副本（指向）
    latest.html
    state.json               # 告警状态机（可变，跨运行保留）
    shots/
      2026-12-01T090012.png  # 失败时自动截图
```

**`state.json` 的写入必须是原子的**：写临时文件 → `os.replace`。否则进程在写一半时被杀，状态就坏了。

---

## 八、改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `src/anti_crawl_kit/tasks.py` | **新增** | Task 模型、加载/校验/保存 |
| `src/anti_crawl_kit/guard.py` | **新增** | 四道门实现（不叫 `guard.py` 是重名风险，见下） |
| `src/anti_crawl_kit/scheduler.py` | **新增** | 扫描 + 下次运行时间计算 + 补跑 |
| `src/anti_crawl_kit/alerts.py` | **新增** | 状态机、去重、通知文案 |
| `src/anti_crawl_kit/tools/daemon_cli.py` | **新增** | `ack-daemon` 入口 |
| `src/anti_crawl_kit/ui.py` | 修改 | `/api/tasks/*` 路由；启动调度线程 |
| `src/anti_crawl_kit/ui_assets.py` | 修改 | 任务列表页（状态灯）+ 状态详情页 |
| `pyproject.toml` | 修改 | 新增 `ack-daemon` script |
| `tests/test_tasks.py` | **新增** | 模型与校验 |
| `tests/test_guard.py` | **新增** | 四道门（纯逻辑，全部可构造数据） |
| `tests/test_alerts.py` | **新增** | 状态机去重（重点测「不重复发」） |
| `tests/test_scheduler.py` | **新增** | 下次运行时间计算、补跑策略 |

> **命名冲突提醒**：项目中已存在 `src/anti_crawl_kit/guard.py`（前文的 `guard` 是风控相关模块）。新增的四道门模块必须换名，建议 `task_guard.py`。**这条务必在动手前确认，否则会覆盖既有模块。**

---

## 九、验收标准

### 9.1 功能验收

| # | 用例 | 通过标准 |
|---|---|---|
| 1 | 创建一个每日任务 | `tasks/*.yaml` 生成，`GET /api/tasks` 可见，`next_run_at` 正确 |
| 2 | 到点自动执行 | 报告落到 `runs/<task>/<时间戳>.json`，`latest.*` 更新 |
| 3 | 空结果触发告警 | 造一个返回 0 条的配方，一次运行后 `health=degraded`，收到通知 |
| 4 | **重复告警抑制** | 连续 5 次失败只收到 **1 条**通知（cooldown 内） |
| 5 | 恢复通知 | 失败后恢复正常，收到且仅收到 1 条「已恢复」 |
| 6 | 基线退化 | 24 条 → 8 条（跌 67%），`health=warning` 或 `degraded`，通知含「上次 24 条」 |
| 7 | 验证墙 | 返回验证页时 `health=broken` + 截图落盘 + 通知含「需要人工介入」，**不重试** |
| 8 | 超时 | 单次超过 `max_duration_s` 判红，进程不挂 |
| 9 | 进程重启补跑 | 停机 2 小时后启动，立即补跑一次并标注「延迟运行」 |
| 10 | 停用任务 | `enabled=false` 后不再调度，历史仍可查 |
| 11 | 状态原子写 | 模拟写 `state.json` 时进程被杀，重启后文件可读 |
| 12 | 路径穿越 | `id=../../evil` 返回 400 |

### 9.2 工程质量

- 新增测试 ≥ 30 个，全部离线可跑
- `test_alerts.py` 必须覆盖状态机所有跃迁（这是最容易出错的地方）
- 覆盖率不低于 72%，新增模块 ≥ 80%
- `mypy` 0 errors、`ruff` 全绿

### 9.3 体验验收

- 打开 `ack-ui` 首页，**3 秒内能判断**「我的任务现在都还好吗」——靠状态灯，不需要点进去
- 收到告警后，**不需要看日志**就能知道下一步该干什么

---

## 十、风险与对策

| 风险 | 对策 |
|---|---|
| 调度器与 UI 共进程，UI 崩了任务停 | daemon 写日志到文件；P2b 独立进程解决 |
| 长时间运行内存泄漏 | 每 24 小时重启 worker 线程；`UiJob` 已有 `_prune_locked` |
| 告警刷屏导致用户关闭通知 | 状态机 + cooldown（§4.1），这是硬要求 |
| 补跑引发惊群 | 单次启动最多补跑 3 个任务，其余标记 `missed` |
| `state.json` 损坏 | 原子写 + 读取失败时重建（从最近报告推导），不阻塞任务 |
| 与既有 `guard.py` 重名 | **新增模块命名为 `task_guard.py`**（见 §8） |
| 用户以为关了网页还在跑 | 启动时打印调度状态；界面上常驻「调度器运行中 / 已停止」指示 |

---

## 十一、工期估算

| 任务 | 预估 |
|---|---|
| `tasks.py` 模型与校验 | 1.5 天 |
| `task_guard.py` 四道门 | 2 天 |
| `alerts.py` 状态机 + 文案 | 1.5 天 |
| `scheduler.py` + 补跑 | 2 天 |
| `/api/tasks/*` 路由 | 1 天 |
| 前端任务列表 + 状态详情 | 3 天 |
| `ack-daemon` 与三平台常驻文档 | 1 天 |
| **合计** | **约 12 人日** |

---

## 十二、实现顺序

1. `tasks.py` 模型 + `task_guard.py` 四道门（**纯逻辑，最好测**）
2. `alerts.py` 状态机（先写测试再写实现）
3. `scheduler.py`（下次运行时间计算是纯函数，先测）
4. 接进 `UiService`，用「立即运行」验证整条链路
5. `/api/tasks/*` 路由
6. 前端任务列表 + 状态灯
7. `ack-daemon` + 三平台文档

**第 1、2 步做完，即使没有界面，也已经能通过 `ack-recipe` + 一个 cron 实现 80% 的价值**——这是可交付的最小颗粒。

---

## 十三、实现记录（2026-12-01）

### 13.1 实际交付

| 设计项 | 落地 | 说明 |
|---|---|---|
| `tasks.py` 领域模型 | ✅ | `Task` / `Schedule` / `GuardConfig` / `AlertConfig` / `OutputConfig`，读写与校验 |
| `task_guard.py` 四道门 | ✅ | G1~G4 + `GuardReport`；模块名避开既有 `guard.py` |
| `alerts.py` 状态机 | ✅ | 跃迁判定、文案、通道、`state.json` 原子写 |
| `scheduler.py` | ✅ | 纯函数时间计算 + 每 tick 扫描 + 补跑上限 |
| `data_out.py` 数据出口 | ✅ | CSV / JSONL / SQLite / Webhook + `diff_records` |
| `UiService` 接线 | ✅ | `start_task` / `tasks` / `task_state` / `save_task` / `enable_task` / `_after_task_run` |
| `/api/tasks/*` | ✅ | 列表、创建、详情、运行、启停、调度状态 |
| `/tasks` 前端 | ✅ | 状态灯、四道门详情、最近报告、导出结果；10 秒刷新 |
| `ack-daemon` | ✅ | 常驻循环 + `--once`；`ack daemon` 等价子命令 |

新增测试 6 个文件、138 例（另有 `ack daemon` 让既有参数化测试多 1 例）：
`test_tasks.py`（35）、`test_task_guard.py`（25）、`test_alerts.py`（22）、
`test_scheduler.py`（25）、`test_data_out.py`（17）、`test_ui_tasks.py`（14）。

### 13.2 与设计的偏差（都是有意的）

1. **任务报告落 `runs/<task_id>/`，不是 `runs/<recipe_id>/`**：设计里 state 按任务存、
   报告按配方存，两者目录不同。结果是 G3 基线、任务详情、导出三处各看各的目录，
   基线永远为空。任务运行统一用 task_id 做目录名；手动跑配方（没有 task）仍按 recipe_id。
2. **G3 的 fail 分支在正常路径不可达**：G2 先把门槛抬到「中位数 × 50%」，而 G3 只在
   `< 20%` 时 fail，所以 G3 实际只会出 warn。保留 fail 作为防御性冗余（例如 G2 被显式
   关掉时），单元测试直接调 `_g3` 覆盖。
3. **`--once` 需要 `settled` 标记**：`job.status` 在落盘后就变成 `done`，但四道门、告警、
   导出还在跑。只看状态会让 daemon 提前退出，写出半截 `state.json`。`UiJob.settled`
   在后处理结束后才置 True，`wait_jobs` 两个条件都看。
4. **告警的「成功」按渠道判定**：只有至少一个渠道返回 `ok` 才更新 `last_alert_at`；
   全部失败时下一次仍会重试。否则一个配错 webhook 的任务会永久静音。
5. **`state.json` 加进 `AUTO_SKIP_STEMS`**：它不是运行报告，不能被 `--baseline auto`
   当成历史，也不能出现在「最近运行」列表里。
6. **cron 的日与周按 AND**：标准 cron 是 OR，但「每月 1 号且周一」更符合直觉；
   本项目选择可预测，且在 `parse_cron` docstring 里写明。
7. **前端不做任务创建表单**：P2 的创建入口仍是 YAML 与 `POST /api/tasks`。
   表单要和 P1 向导合并成「建任务」一条流，留给 P2.1；现在硬塞一个半成品表单
   只会让两条创建路径各说各话。

### 13.3 验证证据

```
pytest -q                 884 passed, 2 skipped
coverage                  TOTAL 11875 statements, 73%
ruff check .              All checks passed
mypy src                  Success: no issues found in 74 source files
```

真实浏览器冒烟（`C:\Windows\Temp\opencode\ui_smoke_tasks.py`，headless Chrome）：

- `/tasks` 渲染任务行，调度条显示「调度中 / 每 2s 扫描 / 接下来 demo · 20:34」；
- 点「运行」后状态灯从「未运行」变「正常」，上次 12-01 18:34，2 条；
- 详情页四道门 4 行：G1 通过（0.0s）、G2 通过（2 条 ≥ 1）、G3 跳过（无基线）、G4 通过；
- 导出 `csv` 显示 OK；落盘 `20261201-183406.json|html`、`latest.*`、`state.json`；
- 控制台 0 error，截图 `C:\Windows\Temp\opencode\tasks-page.png`。

### 13.4 已知缺口

- 调度器与 `ack-ui` 同进程，关掉控制台就停；长期挂机用 `ack-daemon`，目前还没有
  systemd / 计划任务模板（设计 §5.2 的片段还没落进 README）。
- 任务创建没有前端表单，需要手写 YAML 或调 API。
- Webhook 出口不做重试与签名；失败只记一条 `ok=false`。
- SQLite 用「删同批次再插入」保证幂等，没有事务级并发保护；单进程调度下够用。
- 补跑只按「错过时长」判断，没有考虑时区变化（`tz` 字段当前只记录，不参与计算）。
