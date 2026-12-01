# 变更记录

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

### 新增

- **任务与调度（P2）**：`tasks/*.yaml` 把配方升级成「节奏 + 守卫 + 告警 + 数据出口」。
  一个任务 = `recipe` + `schedule` + `guard` + `alerts` + `outputs`，配方仍只负责怎么抓。
- **四道门**（`task_guard.py`）：G1 执行（异常 / 超时 / 验证墙）、G2 空结果（条数 / 空壳页 /
  整条为空）、G3 基线（最近 N 次中位数）、G4 质量（字段缺失 / 值重复 / 长度突变）。
  前置门硬失败时后续门标 `skip`，不会把「没判定」伪装成「通过」。
- **告警状态机**（`alerts.py`）：只在状态跃迁时发通知（首次 / 升级 / 恢复），同状态在
  `cooldown_hours` 内不重复；连续 3 次 `degraded` 升级为 `broken`。状态独立存
  `runs/<task_id>/state.json`，原子写。
- **调度器**（`scheduler.py`）：`interval` / `daily` / `weekly` / `cron`；错过超过 24 小时记
  `missed` 而不无限补跑，单次启动最多补 3 个。cron 的日与周同时指定时按 AND 处理。
- **数据出口**（`data_out.py`）：CSV（UTF-8 BOM，Excel 直接开）、JSONL、SQLite（按任务建表、
  同批次重复导入幂等、新字段自动补列）、Webhook。另带字段级 `diff_records`（新增 / 删除 /
  字段变化），给「数据可比」打底。
- `ack-ui` 新增 `/tasks` 任务页：状态灯、上次条数、基线、下次运行、四道门详情、最近报告与
  导出结果；新增 `GET/POST /api/tasks`、`GET /api/tasks/<id>/state`、
  `POST .../run`、`POST .../enable`、`GET /api/scheduler`。
- `ack-daemon`：无界面常驻调度，复用同一个 `UiService`；`--once` 扫一遍、等作业跑完并按结果
  返回退出码，适合调试与 CI。`ack daemon` 是等价子命令。
- `ack-ui` 的 `--tasks` / `--tick` / `--no-scheduler`：内嵌调度器默认开启，关窗口即停。
- **字段级对比页**：`/diff?task=<id>` 默认对比最近两次运行，可切任意两次、改主键；
  分「新增 / 删除 / 字段变化」三块，变化表逐字段显示 before → after。
  接口 `GET /api/tasks/<id>/diff`。
- **Webhook 重试**：网络错误 / 5xx / 429 按指数退避重试（`webhook_retries`，默认 3 次），
  4xx 立即放弃；失败结果带尝试次数，不阻塞其它出口。

### 变更

- `OutputConfig` 新增 `webhook_retries` / `webhook_backoff_s`；旧任务文件缺这两个字段时
  使用默认值（3 次 / 0.5s）。
- 任务的运行报告改落 `runs/<task_id>/`，与 `state.json`、导出文件同目录；手动跑的配方仍按
  `recipe_id`。否则基线、任务详情、导出三处会各看各的目录。
- `AUTO_SKIP_STEMS` 增加 `state`：告警状态不是一次运行，不能被 `--baseline auto` 当成历史报告。

### 修复

- `_send` 静默处理客户端断连（关标签页、取消轮询），不再刷一屏 `WinError 10053` 堆栈。

## [0.16.0] - 2026-12-01

### 新增

- **可视化建任务（P1 向导）**：`ack-ui` 新增 `/wizard` 四步向导——填 URL、在真实浏览器里点
  列表项、点字段、预览并保存。保存前强制试跑，0 条或失败都不落盘。配方形态按页面形态自动选择
  （SSR 走 HTTP，SPA 走浏览器），并自动追加 `assert_non_empty` 守卫。
- 引擎新增两个步骤：`extract_html`（零浏览器的卡片抽取）与 `browser_extract`
  （浏览器内按同一份字段契约抽取），保证向导生成的两类配方语义一致。
  SSR 页面的选择器若含 `>`、属性选择器或伪类，会自动改走浏览器路径——纯 HTML 解析器
  不支持这些语法，硬走 HTTP 会静默抽出 0 条。
- 向导 API：`POST /api/wizard/probe`、`GET /api/wizard/<sid>/state`、
  `.../mode`、`.../confirm`、`.../verify`、`.../preview`、`.../save`、`.../close`；
  错误映射为 400（参数/选择器）、403（路径越界或内网地址）、404（会话不存在）、
  429（已有探测在跑）、503（浏览器不可用）。
- `PickSession`：点选会话独占一个 worker 线程（patchright 的 page 绑定创建线程），
  支持空闲超时与最多 4 个并发会话的自动淘汰；`UiService` 另起一个 30 秒清扫线程，
  关掉标签页后也会回收浏览器。
- 产品文档：`docs/product/01-positioning.md`、`02-p1-wizard-tech-design.md`、
  `03-p2-ops-tech-design.md`。

### 安全

- 向导浏览器 profile 默认改到 `<runs 的同级>/.wizard_profile`：Chromium 的 profile 里有
  cookie 库，原来放在 `--runs` 下会被 `/runs/` 静态服务读走。`/runs/` 同时收紧为
  只放行 html/json、跳过点开头的路径段，并给所有响应加 `X-Content-Type-Options: nosniff`。
- 探测默认拒绝 loopback / 私网 / 链路本地地址（含云元数据 `169.254.169.254`），
  重定向后的最终 URL 会再校验一次；本地页面调试需显式 `--allow-private`。
- 保存文件名改为白名单校验（单段、无盘符/UNC/目录），在拼路径前就拒绝，避免 Windows
  对 UNC 的 `resolve()` 触发 SMB 连接。
- 向导页面两处来自目标页的计数值补上转义（`c.count`、`p.hits_in_item`），
  堵住「恶意站点伪造 `window.__ACK_PICK` 打同源 XSS」的路径。
- 写接口只接受 `application/json`（有 body 时），并拒绝跨站 `Origin`；请求体上限 1MB。
- 同一 profile 的探测串行化：新探测先关旧会话，并发探测返回 429。

### 修复

- `ssr_state` 页面（Next.js/Nuxt 首屏）不再错误地走 `extract_html`：数据在
  `__NEXT_DATA__` 里，HTML 没有卡片，现在改走浏览器；`type=html` 字段同理。
- 保存前增加字段覆盖率硬门槛：任一字段 0 命中或覆盖率低于 50% 直接拒绝，
  不再只看总条数。
- 字段点选不再强制「首条记录必须命中」：置顶/广告导致首条结构不同时，改用全页命中兜底，
  覆盖率交给 verify 判定。

### 变更

- `ui.py` 顶部的立场说明改写：早期「刻意不做选择器点选」的判断基于「库给 agent 用」，
  产品化后点选是不写 YAML 的人唯一入口，故在文档与注释里显式记录这次推翻。

### 计划

- 无（0.15.1 已清零 mypy；后续新代码不应再引入类型错误）。

## [0.15.1] - 2026-11-24

### 变更

- **mypy 清零并转为阻塞检查**：`mypy src/anti_crawl_kit` 从 143 个错误降到 0，
  CI 的 `typecheck` job 去掉 `continue-on-error`。
- mypy 检查口径改为 Python 3.11：`enum.StrEnum` 只在 3.11+ 的 typeshed 里，
  3.10 模式会把所有 `StrEnum` 子类误判成普通 `str`（曾贡献 76 个假错误）。
  运行时兼容 3.10 仍由 CI 的 3.10 测试矩阵保证。

### 修复

- `session.py` 的 playwright/browser/context/page 字段显式标注 `Any`：
  patchright 是可选依赖，之前被推断成 `None`，导致 17 个误报。
- `report.py` 的 `meta` / `summary` 先收窄成 `Mapping` 再用，
  不再对可能为 `None` 的 `.get()` 调用。
- `report_diff.py` 的 `before` / `after` 在条目与指标两个循环里复用，
  类型互相冲突；改名为 `before_item` / `before_metric` 并补 None 守卫。
- `recipe.py` 的断言比较把左右值显式放宽为 `Any`：`>=` / `in` 对 `None`
  不合法，但具体类型由调用方保证。
- `generic.py` 的 `kwargs` 标注 `dict[str, Any]`；计数转换不再借用 `str` 变量。
- `page.py` 的 `wait_until` 用 `cast` 传给驱动（配置是字符串，驱动要 Literal）；
  `get_cookies()` 显式转成 `list[dict]`。
- `tools/bench.py` 的 `_median` 重复定义合并为一个 `Sequence[float] -> float`。
  **输出有一处可见变化**：`_aggregate` 的 `elapsed_ms` / `bytes` / `items` 在调用处
  `int()` 回退，bench 表格与终端汇总从浮点变成整数——这与 `BenchResult` 的字段
  声明一致；原来是后定义的 float 版覆盖了 int 版，属于隐式行为。
- `data_contract.py` 用 `isinstance(value, Sized)` 替代 `hasattr("__len__")`。
- `adaptive_selector.py` 的父节点判断改用 `parent is not None`，让类型窄化生效；
  去重不再依赖 `set.add()` 的返回值。
- `console.py` 删除两处已被 mypy 判定为无用的 `type: ignore`。
- `PageAdapter.goto` 增加 `wait_until` 白名单：配置写错时立刻 `ValueError`，
  不再进 3 次重试（原来要白等约 6 秒）。
- `data_contract` 的长度校验保留「没有 `__len__` 就跳过」的语义，同时容忍
  动态 `__getattr__` 提供的 `__len__`，脏值不会让整批校验抛 `TypeError`。
- `dev` 依赖的 mypy 加上界（`<3`），CI 的 typecheck 改为装 `.[all,dev]`，
  让可选依赖的存根参与检查，避免以后 mypy 大版本升级把 PR 全部打红。
- `mcp` 依赖收窄为 `mcp>=1.0,<2`：mcp 2.x 已把 `FastMCP` 改名为
  `MCPServer`（`mcp.server.fastmcp` 只剩报错存根），当前适配的是 1.x。
- `notify.py` 的 `winsound.MessageBeep` / `MB_ICONHAND` 改用 `getattr` 探针：
  Linux 的 typeshed 里 win­sound 没有这两个成员，会让跨平台类型的 CI 误报。

## [0.15.0] - 2026-11-24

### 新增

- 覆盖率门槛：CI 新增 `coverage` job，`--cov-fail-under=70`；当前基线 71.6%
  （9890 条语句）。`dev` extras 增加 `pytest-cov`。
- `ack init health --out <路径>`：与 `ack init recipe|assess` 对齐，可指定输出
  位置，已存在的文件默认不覆盖。
- PR 门禁落地（`prctl`）：`.prctl/policy.yml`、五个 JSON Schema、
  `.github/pull_request_template.md`、`.github/CODEOWNERS`、
  `prctl-gate` / `prctl-risk` 工作流。高风险改动需要 2 次独立复核。
- 8 个模块补齐离线测试：`resources`、`headers`、`strategy`、`risk`、`alive`、
  `captcha`、`guard`、`user_agent`；`text` 补水印清洗、文件名安全、去重键。

### 变更

- ruff 规则从「只查运行错误」扩到常规集合 `E / F / W / I / UP / B / RUF100`：
  自动修复 112 处，另外手工处理 74 处（66 处长行折行、8 处语义问题）。
  `RUF100` 让无用的 `noqa` 也能被直接发现；本轮清掉了 8 处指向未启用规则的残留。
  `ui_assets.py` 是唯一豁免 `E501` 的文件——它只放内嵌 HTML/CSS/JS。
- `report.py` 的样式表移入 `ui_assets.py`（`REPORT_CSS`），报告与 UI 的内嵌
  资源集中到一个模块，职责更清楚。
- `captcha.py` / `challenge.py` 的 JS 模板从 `%` 格式化改成具名占位符 +
  `.replace()`；`notify.py` 的 PowerShell 脚本改成 f-string 注入命名空间，
  长行不再需要例外。
- `ack init health` 现在会打印真实生成路径，而不是固定示例名。

### 修复

- `generic.py` 删除未使用的 `fields_payload`；循环变量 `field` 改名
  `field_spec`，不再遮蔽 `dataclasses.field`。
- `tools/doctor.py` 恢复 Python 版本检查：`sys.version_info < (3, 10)` 时返回
  FAIL，源码直跑 3.9 不再出现「OK 3.9.0 (>= 3.10)」的假绿灯。
- 门禁规则不能在同一 PR 里被改弱：`.prctl/policy.yml` 与 `.prctl/schemas/**`
  列为 high；CI 检测到改动门禁规则时，会用 base 分支的 policy 重新分级并 gate，
  锚点放在 `$RUNNER_TEMP` 并用显式开关判断，不看工作区文件是否存在。
- `.prctl/artifacts/**` 归 low：证据产物每个 PR 都会提交，算 high 会让高风险
  这个信号失去区分度。
- `prctl` 的 `Policy.load` 增加 `strict`：显式指定的 `--policy` 不存在或为空时
  直接报错，不再静默回落到内置默认规则。
- 风险分级改用 `core.quotepath=false` 输出路径：中文文件名不再被八进制
  转义，否则 `.github/workflows/**` 这类规则会匹配失败、高风险被降级。

### 文档

- 新增 `CONTRIBUTING.md`：本地门禁、证据包、审核轮次与风险分级。

## [0.14.0] - 2026-11-23

### 新增

- MCP 新增 `dom_probe`：返回列表容器与字段选择器候选，补齐纯 MCP agent
  在 G2（数据契约）上的断点。它是 async 工具 + 线程池——FastMCP 的同步
  工具跑在事件循环里，patchright 的 sync API 会直接报错。
- MCP 新增 `draft_assessment`：把探测结果转成 `ack-assess` 配置，
  可只返回 YAML 文本，也可直接落盘。
- `ack init assess --from-probe <probe.json>`：同一链路的命令行版本，
  同时生成 `<platform>_assessment.yaml` 与 `<platform>_audit.yaml`。
- `assess_draft` 模块：从真实 DOM 推导 `item_selector` / `field_selectors`，
  字段名只做保守猜测（title/url/price/stock），其余用中性名待确认。
- `serverInfo.version` 改为包版本，不再显示 MCP SDK 的版本号。

### 修复

- MCP 把验证墙（`captcha_wall`）判成 `browser_or_js`，会让 agent 继续开浏览器。
  现在统一返回 `stop`。
- `test_mcp_service.py` 的 `test_assess_project_job` 依赖测试执行顺序：
  `from anti_crawl_kit import assess` 拿到的是同名函数，不是子模块。

### 文档

- `docs/26` 增加 4.4「纯 MCP 勘察链路」与实测记录。
- `docs/27` 增加 3.0「配置从探测结果生成」。
- `docs/15` 区分「MCP 做勘察评估 / CLI 做生产执行」，并补 pip 等价入口。
- `docs/12` 模板 A、`AGENTS.md`、README 中英版同步新链路。

## [0.13.3] - 2026-11-21

### 新增

- Windows CI（`windows-offline`）：路径分隔符、GBK 控制台、文件 mtime 精度
  这些平台差异现在会被真正跑到。
- 类型检查 job：mypy 先只报告不阻塞（当前基线约 140 个错误 / 22 个文件）。

### 变更

- 无头 UA 实测结论：Chrome 158 + patchright 1.62.2 / 1.64.4 下，
  `--headless=new` 与旧无头模式的 UA 完全相同，都带 `HeadlessChrome`。
  `docs/02` 改为「有头 / xvfb / 接受特征」三条路，不再建议靠启动参数规避；
  `ack-detect` 对这条未通过项会直接提示「属预期」。
- `dev` extras 增加 `mypy>=1.11`。

## [0.13.2] - 2026-11-21

### 新增

- `ack-dom` / `ack-detect` 新增 `--skip-version-check`：系统 Chrome 自动更新跑在
  patchright 前面时，探测工具不再只能等降级；默认仍是严格检查。

### 文档

- `docs/11` 补充「探测工具默认严格、配方和 UI 默认跳过」的说明。

## [0.13.1] - 2026-11-21

### 修复

- `ack probe|dom|detect --help` 崩溃：三个旧工具的 `main()` 不接受 argv，
  而 `ack` 统一入口会转发参数。现在统一改为 `main(argv=None)`。

### 测试

- 新增 15 个子命令 `--help` 的参数化测试。
- 新增 GBK 控制台回归测试，确保 fixture 里的 `¥` 不会让进程崩。

## [0.13.0] - 2026-11-21

### 新增

- `ack` 统一入口：`ack doctor` / `ack init recipe` / `ack recipe ...`，
  旧的 `ack-xxx` 全部保留。
- `ack doctor`：Python、可选依赖、Chrome/Edge、patchright 版本差、端口、
  `runs` 目录、临时目录、代理变量自检；每个问题带可直接粘贴的修复命令。
  只有阻塞问题返回 1，缺可选依赖只是 WARN。
- `ack init recipe`：生成可直接运行的 logic / http / browser 三种配方骨架，
  生成后立即解析验证；`ack init health` 等价于 `ack-health --init`。
- 离线 fixture：`examples/fixtures/` 三个静态页 + `examples/16_local_fixture.py`，
  演示页面形态判断、DOM 提取、分页、空壳页与验证墙识别，不联网、不启浏览器。
- `README_EN.md` 与 `docs/assets/demo.gif`（`ack-ui` 真实录屏）。
- `docs/32-三分钟上手.md`。

## [0.12.0] - 2026-11-20

### 新增

- `--baseline auto`：在同目录自动找上一次同类型报告，跳过 `latest.*`，
  只选更旧的文件；`--dir` 模式逐份对比并汇总退化。
- `ack-recipe` 命令行入口，与 `ack-ui` 共用 `runs.py` 的落盘规则。
- `ack-ui` 历史对比页：`GET /api/runs/history`，复用 `report_diff`。
- 每日监控模板 `examples/ci/daily-recipe.yml` 与 `docs/31`。

### 修复

- `ack-report --dir` 不再把 `latest.json` 当成一份独立报告；
  `ack-ui` 的份数也按 JSON 统计且不计 `latest`。

## [0.11.0] - 2026-11-18

### 新增

- 运行结果落盘：`runs/<recipe>/<timestamp>.json|html` + `latest.*`。
- `ack-report --baseline <JSON>` 对比两次报告，退化退出码 1。

### 变更

- PyPI 发布改为 `PUBLISH_PYPI` 开关，默认跳过。
