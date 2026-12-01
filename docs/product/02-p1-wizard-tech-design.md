# 02 · P1 技术方案：向导式建任务

> 目标：**让不会写 YAML 的人，从「一个 URL」走到「一份能跑的配方」。**
> 前置阅读：`01-positioning.md`。本文不含实现代码，只定义接口、交互与验收。

---

## 一、范围与目标

### 1.1 交付定义

P1 完成的标志是这条链路能全程走通，且中途不出现任何 YAML：

```
输入 URL
  → 探测（形态判断 + 结构摘要 + 截图）
  → 点选列表项（在有头浏览器里点）
  → 点选字段（在列表项内点，2~5 个）
  → 验证（命中数、字段覆盖率、预览前 10 条）
  → 保存（生成 YAML，直接可被 ack-recipe 执行）
```

### 1.2 明确不做

- 不做多页翻页配置（P3 再做）
- 不做登录流程引导（复用已有 profile，手工登录一次）
- 不做字段清洗/转换（P3）
- 不做无头模式的截图坐标点选（列为降级方案，见 §5.4）

---

## 二、架构决策

### 2.1 点选发生在哪里：三个方案对比

| 方案 | 做法 | 问题 | 结论 |
|---|---|---|---|
| A. iframe 嵌入 | UI 页面里 `<iframe src=目标页>` | 绝大多数站点 `X-Frame-Options: DENY` / CSP `frame-ancestors` 直接拒绝；跨域也读不到 DOM | **不可行** |
| B. 截图 + 坐标 | 截整页图，前端叠加可点击层，坐标换算回页面 | 滚动、缩放、响应式布局导致错位；无原生 hover；动态内容对不上 | 仅作降级 |
| C. 有头浏览器 + overlay 注入 | 真实浏览器窗口打开目标页，注入脚本拦截点击 | 用户要在两个窗口间切换 | **主路径** |

**选 C。** 理由：overlay 运行在目标页自己的 DOM 里，选择器生成、`querySelectorAll` 计数、`scrollIntoView` 全部是浏览器原生能力，**零坐标换算、零跨域限制**。

### 2.2 会话模型：PickSession 必须有专属线程

patchright 的 `page` 对象绑定在创建它的线程上，跨线程调用会报错。而 `ThreadingHTTPServer` 每个请求一个线程，不能直接在请求线程里操作 page。

**方案：PickSession 起一个专属 worker 线程，通过命令队列串行执行。**

```
HTTP 请求线程 ──put(cmd)──> [queue] ──> Pick worker 线程 ──> page.evaluate(...)
                                         （独占 BrowserSession）
HTTP 响应      <──Future───  [result]
```

- 所有对 page 的操作都经 `PickSession.call(fn, *args)`，内部用 `queue.Queue` + `concurrent.futures.Future`
- worker 线程的 `finally` 块保证浏览器一定被关闭
- 会话空闲超时（默认 10 分钟）自动关闭，防止孤儿 Chrome 进程

**这是 P1 最容易踩坑的地方，必须先在技术评审时确认。**

### 2.3 字段对齐：两步点选，而不是平铺

如果让用户平铺点 5 个字段（标题、作者、时间…），后端无法知道它们属于同一条记录，只能靠启发式猜共同祖先——不可靠。

**方案：先点列表项，再在列表项内部点字段。**

```
第 1 步：点列表项中的任意一个 ──> item_selector = ".article-card"
第 2 步：在这个已高亮的 item 内部点标题 ──> title = "h2"       （相对选择器）
                                    点链接 ──> link  = "a@href"
```

相对选择器从 `element` 向上走到 `item_selector` 命中的祖先为止，路径天然正确，**对齐问题从根上消失**。

---

## 三、数据模型

```python
@dataclass
class PickField:
    name: str              # 用户命名，如 "title"
    selector: str          # 相对 item 的选择器
    type: str = "text"     # text / attr / html
    attr: str = ""         # type=attr 时必填，如 "href"
    multiple: bool = False # 是否取全部命中（如标签列表）
    hits: int = 0          # 在单条记录内的命中数
    coverage: float = 0.0  # 在全部 item 中能取到值的比例

@dataclass
class PickSession:
    id: str
    url: str
    item_selector: str = ""
    item_count: int = 0
    fields: list[PickField] = field(default_factory=list)
    shape: dict = field(default_factory=dict)   # classify_page_shape 结果
    status: str = "probing"  # probing / picking_item / picking_field / ready / closed / failed
    error: str = ""
```

---

## 四、接口契约

所有接口都在现有 `ack-ui` 的 `make_handler` 里新增，沿用 `_json` / `_error` 约定。
统一前缀：`/api/wizard`。

### 4.1 `POST /api/wizard/probe` — 打开页面并探测

**请求**

```json
{
  "url": "https://example.com/list",
  "headless": false,
  "wait_ms": 3000,
  "profile": ""            // 可选，复用登录态目录
}
```

**响应 200**

```json
{
  "session_id": "pk_7f3a9c21",
  "url": "https://example.com/list",
  "title": "商品列表 - 示例站",
  "shape": {
    "kind": "ssr",
    "advice": "数据在 HTML，直接解析，不要开浏览器",
    "markers": [],
    "body_chars": 18432
  },
  "item_candidates": [
    {"selector": ".article-card", "count": 24, "sample_text": "标题一…"},
    {"selector": "li.row", "count": 24, "sample_text": "标题一…"}
  ],
  "shot": "data:image/png;base64,...",
  "browser_visible": true
}
```

**错误**

| 状态码 | 场景 | `error` 文案要求 |
|---|---|---|
| 400 | URL 非法 / 非 http(s) | 「只支持 http/https」 |
| 409 | 验证墙 / 登录墙 | 「检测到验证墙，已停止。请在浏览器里手动通过后重试」 |
| 503 | 浏览器未安装 | 「patchright 未安装：pip install 'anti-crawl-kit[browser]'」 |

**要点**

- `item_candidates` 不是让用户从零写选择器，而是**给 3~5 个候选让用户点选确认**——把开放式输入变成选择题。
- 候选来源：页面中「子元素 ≥ 3 且重复 ≥ 3 次」的结构块，按重复度降序。
- `browser_visible=true` 表示浏览器已打开并停留在目标页，前端应提示用户切换窗口。

### 4.2 `GET /api/wizard/{sid}/state` — 轮询会话状态

**响应**

```json
{
  "session_id": "pk_7f3a9c21",
  "status": "picking_field",
  "item_selector": ".article-card",
  "item_count": 24,
  "fields": [
    {"name": "title", "selector": "h2", "type": "text", "hits": 1, "coverage": 1.0}
  ],
  "pending": {
    "selector": "a.title-link",
    "type": "attr",
    "attr": "href",
    "text": "示例标题",
    "hits_in_item": 1,
    "candidates": [".title-link", "a.title-link", "a"]
  },
  "hint": "已选中：<a class=title-link>，请在前端确认字段名"
}
```

**轮询频率建议 800ms**，不用 SSE——点选是低频交互，省一条长连接。

`pending` 由 worker 从 `window.__ACK_PICK.selection` 读取。为 `null` 表示用户还没点。

### 4.3 `POST /api/wizard/{sid}/mode` — 切换点选模式

**请求**

```json
{"mode": "item"}     // item / field / off
```

**响应** `{"ok": true, "status": "picking_item"}`

进入 `field` 模式前必须已有 `item_selector`，否则 `400`。

### 4.4 `POST /api/wizard/{sid}/confirm` — 确认选中

**请求**

```json
{
  "name": "title",
  "selector": "h2",          // 可用前端改写，覆盖 pending 的推荐值
  "type": "text",
  "attr": "",
  "multiple": false
}
```

`mode=item` 时 `name` 忽略，只接受 `selector`，写入 `item_selector`。

**响应**

```json
{"ok": true, "item_count": 24, "status": "picking_field"}
```

**校验规则**

- 选择器必须在页面内命中 ≥ 1，否则 `400`「选择器未命中任何元素」
- `mode=item` 要求命中 ≥ 2，否则 `400`「只命中 1 个，不像列表项」
- 选择器禁止包含 `:nth-child(`（前端已模糊化，后端二次拦截）

### 4.5 `POST /api/wizard/{sid}/verify` — 验证字段质量

**响应**

```json
{
  "item_count": 24,
  "fields": [
    {"name": "title", "hits": 1, "coverage": 1.0, "missing": 0},
    {"name": "price", "hits": 1, "coverage": 0.875, "missing": 3}
  ],
  "warnings": [
    "price 在 3/24 条记录中缺失，可能是选择器过窄或有条目本身无价格"
  ],
  "ok": true
}
```

**判定规则**

| 情况 | 结果 |
|---|---|
| 所有字段 coverage = 1.0 | `ok: true` |
| 任一字段 0.5 ≤ coverage < 1.0 | `ok: true` + warning |
| 任一字段 coverage < 0.5 | `ok: false` + 建议换选择器 |
| 任一字段 hits = 0 | `ok: false` |

**coverage 是 P1 最有价值的指标**：它把「选择器写错」这种最隐蔽的错误，变成了用户能一眼看穿的百分比。

### 4.6 `POST /api/wizard/{sid}/preview` — 预览前 N 条

**请求** `{"limit": 10}`

**响应**

```json
{
  "rows": [
    {"title": "示例标题一", "price": "¥99", "link": "https://example.com/p/1"},
    {"title": "示例标题二", "price": "¥129", "link": "https://example.com/p/2"}
  ],
  "total": 24,
  "elapsed_ms": 412
}
```

### 4.7 `POST /api/wizard/{sid}/save` — 生成 YAML

**请求**

```json
{
  "recipe_id": "example_list",
  "title": "示例站商品列表",
  "filename": "example_list.yaml",
  "overwrite": false
}
```

**响应**

```json
{
  "path": "example_list.yaml",
  "yaml": "id: example_list\ntitle: ...\n",
  "dry_run": {"ok": true, "count": 24, "elapsed_ms": 1890}
}
```

**关键要求：保存前必须跑一次 dry-run。** 生成的配方立刻执行一遍，条数对不上就拒绝保存并返回差异。**不允许保存一个没验证过的配方。**

`filename` 必须落在配方目录内，越界返回 `403`（沿用现有 `_resolve_recipe` 的路径校验逻辑）。

### 4.8 `POST /api/wizard/{sid}/close`

关闭浏览器会话，幂等。前端在向导退出、保存成功、超时后都应调用。

---

## 五、Overlay JS 设计要点

注入脚本约 200 行，独立放在 `src/anti_crawl_kit/pick_overlay.py`（字符串常量），便于单测拼接。

### 5.1 状态对象

```js
window.__ACK_PICK = {
  mode: "off",          // off / item / field
  selection: null,      // 最近一次点选
  itemSelector: "",     // 已确认的列表项选择器
  hover: null           // 当前悬停元素
};
```

### 5.2 核心交互

| 行为 | 处理 |
|---|---|
| `mousemove` | `document.elementFromPoint` 取元素，加高亮 class，移除上一个 |
| `click`（capture 阶段） | `preventDefault()` + `stopPropagation()`，写入 `selection`，**不改变页面状态** |
| `keydown Escape` | 退出点选模式，清除高亮 |
| 滚动 | 高亮跟随（因为高亮的是真实 DOM 节点，天然跟随） |

**必须用 capture 阶段**，否则 `a` 标签、按钮的既有监听会先触发，页面可能跳转。

### 5.3 高亮样式

```css
.__ack_hl {
  outline: 2px solid #2979ff !important;
  outline-offset: -2px !important;
  background: rgba(41, 121, 255, 0.12) !important;
  cursor: crosshair !important;
}
```

用 `!important` 覆盖站点自身样式；`outline-offset: -2px` 避免撑破布局。

### 5.4 选择器生成与模糊化

**这一步决定配方的寿命，是 P1 的技术核心。**

生成顺序（以相对选择器为例）：

1. `#id`（仅当 id 匹配 `/^[A-Za-z][\w-]{0,40}$/` 且不含长数字）
2. `tag[data-testid]` / `tag[data-role]`（语义属性优先级最高）
3. `tag.class1.class2`（排除不稳定 class）
4. `.class`（单类，取最独特的一个）
5. `parent > tag`
6. `tag`（最后兜底）

**必须剔除的 class**（正则）：

```python
UNSTABLE_CLASS = [
    r"^(css|sc|jsx|svelte|emotion)-[a-z0-9]{5,}$",  # 构建工具 hash
    r"^(active|selected|hover|focus|open|show|current|disabled)$",  # 状态
    r"^(col|offset|order)-",                         # 栅格布局
    r"^\d",                                          # 纯数字开头
    r"[0-9a-f]{8,}",                                 # 长 hash 片段
]
```

**评分函数**（选最优候选）：

```
score = 命中数合理性 × 0.5 + 选择器长度倒数 × 0.3 + 语义性 × 0.2
```

- 列表项：期望命中 ≥ 2，命中数越多越好（但 > 500 视为异常，可能是选到了 `<div>`）
- 字段：期望在单条记录内命中 1，命中 1 得满分

**硬性禁止**：输出中不得出现 `:nth-child` / `:nth-of-type`。前端生成时就不产出，后端 `confirm` 时二次拦截。

### 5.5 相对选择器的计算

```js
function relPath(el, rootSelector) {
  const parts = [];
  let node = el;
  while (node && node !== document.documentElement) {
    if (node.matches && node.matches(rootSelector)) break;
    parts.unshift(describe(node));   // 用同一套候选逻辑，取第一个唯一命中的
    node = node.parentElement;
  }
  return parts.join(" > ") || describe(el);
}
```

若路径层数 > 4，说明结构过深，回退到「最近的唯一 class」。

### 5.6 会话与注入时机

| 时机 | 处理 |
|---|---|
| `probe` 成功后 | 注入 overlay，`mode=off` |
| 切换 mode | 只改 `__ACK_PICK.mode`，不重复注入 |
| 页面发生导航 / SPA 路由变化 | worker 在每次 `state` 轮询前检查 `__ACK_PICK` 是否存在；不存在则重新注入 |
| 用户手动刷新页面 | 同上，自动恢复 |

**SPA 场景必须处理**，否则用户点一下切换分类页，overlay 就没了，且没有任何提示。

---

## 六、配方生成规则

### 6.1 形态决定配方骨架（关键设计）

**不让用户选，由探测结论自动决定**：

| `shape.kind` | 生成的配方 | 理由 |
|---|---|---|
| `ssr` | `http_get` → `extract_html` → `assert_non_empty` | 数据在 HTML 里，不开浏览器，快 10 倍 |
| `ssr_state` | `http_get` → `extract_state` → `assert_non_empty` | 数据在全局状态，正则/JSON 提取 |
| `spa_shell` / `unknown` | `browser_goto` → `browser_wait_count` → `browser_extract` → `assert_non_empty` | 必须等 JS 渲染 |

界面上要把这个决定**显式展示**：「检测到数据在 HTML 中，已生成 HTTP 配方（无需浏览器）」。**看得见的降级才叫可靠。**

### 6.2 需要新增的两个引擎步骤

现有 `recipe.py` 有 `browser_count` / `browser_wait_count`，但**没有提取步骤**。P1 必须补：

#### `browser_extract`

```yaml
- id: extract
  uses: browser_extract
  with:
    item: ".article-card"
    limit: 0            # 0 = 全部
    fields:
      title: {selector: "h2", type: text}
      link:  {selector: "a", type: attr, attr: "href"}
```

返回值：

```json
{"count": 24, "items": [{"title": "...", "link": "..."}]}
```

实现：`page.evaluate` 传入 `{item, fields, limit}`，JS 内遍历 `querySelectorAll(item)`，逐字段取值。

#### `extract_html`

```yaml
- id: extract
  uses: extract_html
  with:
    html: "${steps.fetch.text}"
    item: ".article-card"
    fields: {...}
```

实现：直接包装 `dom_extract.extract_records(html, item, fields)`——**该函数已存在，零新增逻辑**。

两个步骤共用同一套 `fields` 契约，用户界面不用区分。

### 6.3 生成的 YAML 示例（SSR 路径）

```yaml
id: example_list
title: 示例站商品列表
description: 由 ack-ui 向导生成
version: "1"
inputs:
  url:
    type: string
    required: true
    default: https://example.com/list
steps:
  - id: fetch
    uses: http_get
    with:
      url: ${inputs.url}
  - id: extract
    uses: extract_html
    with:
      html: ${steps.fetch.text}
      item: .article-card
      fields:
        title: {selector: h2, type: text}
        link: {selector: "a", type: attr, attr: href}
  - id: guard
    uses: assert_non_empty
    with:
      value: ${steps.extract.items}
      min: 1
      label: 商品列表
outputs:
  count: ${steps.extract.count}
  items: ${steps.extract.items}
```

`assert_non_empty` 是**自动加上的，不可关闭**——它是 L3 价值主张在配方层的落地。

---

## 七、前端向导（四步）

新增独立页面 `/wizard`，复用现有 `ui_assets` 的极简风格（无框架，原生 JS）。

| 步骤 | 界面 | 关键交互 |
|---|---|---|
| ① 输入地址 | URL 输入框 + 「开始探测」 | 探测中显示 spinner + 实时阶段（「启动浏览器 → 打开页面 → 分析结构」） |
| ② 确认列表项 | 候选卡片列表（选择器 + 命中数 + 示例文本） | 点卡片选中；也可「在浏览器里自己点一个」 |
| ③ 添加字段 | 左侧已加字段表格，右侧「在浏览器中点选下一个字段」 | 点完弹小框填字段名 + 类型（text/链接/HTML） |
| ④ 验证与保存 | 预览表格 + coverage 条形图 + 保存表单 | coverage < 0.5 时保存按钮置灰并给出原因 |

**贯穿全流程的提示条**（固定在顶部）：

> 点选在**已弹出的浏览器窗口**中进行。点完后回到本页面即可看到结果。

这是 A→C 方案唯一的体验代价，必须显式说明，否则用户会以为没反应。

---

## 八、改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `src/anti_crawl_kit/pick.py` | **新增** | PickSession、worker 线程、选择器评分、YAML 生成 |
| `src/anti_crawl_kit/pick_overlay.py` | **新增** | overlay JS 字符串常量 |
| `src/anti_crawl_kit/recipe.py` | 修改 | 新增 `browser_extract`、`extract_html` 两个步骤 |
| `src/anti_crawl_kit/ui.py` | 修改 | 新增 `/api/wizard/*` 路由；**修正开篇 docstring**（原文写「刻意不做选择器点选」，与新定位冲突） |
| `src/anti_crawl_kit/ui_assets.py` | 修改 | 新增向导页面与路由切换 |
| `tests/test_pick.py` | **新增** | 选择器模糊化、评分、YAML 生成的单元测试 |
| `tests/test_recipe_extract.py` | **新增** | 两个新步骤的单测（用 fixtures，不需要浏览器） |
| `tests/test_ui_wizard.py` | **新增** | 路由层测试（mock PickSession） |
| `docs/29-可视化控制台与本地控制台.md` | 修改 | 补充向导章节 |
| `README.md` | 修改 | 首屏加「60 秒建一个任务」 |

**不动**：`page_shape`、`adaptive_selector`、`dom_extract`、`empty_shell`、`session`、`strategy`——全部直接复用。

---

## 九、验收标准

### 9.1 功能验收（必须全绿）

| # | 用例 | 通过标准 |
|---|---|---|
| 1 | 用 `examples/fixtures/` 里的静态页跑完整流程 | 生成 YAML → `ack-recipe` 执行 → 条数与预览一致 |
| 2 | SSR 页面 | 生成的配方**不含** `browser_*` 步骤 |
| 3 | SPA 页面 | 生成的配方含 `browser_wait_count` 且 min ≥ 1 |
| 4 | 选择器模糊化 | 生成的任意选择器中 `nth-child` / `nth-of-type` 出现次数 = 0 |
| 5 | 命中数异常 | 列表项只命中 1 个时，`confirm` 返回 400 |
| 6 | 字段覆盖率 | 故意选一个 30% 覆盖率的选择器，`verify` 返回 `ok: false` + warning |
| 7 | 保存前 dry-run | 篡改 item 选择器使其命中 0，`save` 拒绝并返回差异 |
| 8 | 会话超时 | 空闲超过 `--wizard-timeout`（默认 600s）后浏览器自动关闭 |
| 9 | 无浏览器依赖 | 未装 patchright 时，`probe` 返回 503 + 安装命令，不是 500 |
| 10 | 路径越界 | `save` 传 `../../evil.yaml` 返回 403 |

### 9.2 工程质量

- `pytest` 全绿，新增用例 ≥ 25 个
- 覆盖率不低于当前基线（72%），新增模块覆盖 ≥ 80%
- `mypy` 0 errors
- `ruff` 全绿
- 所有新增公开函数有中文 docstring
- **不需要网络即可跑完**：全部测试基于 `examples/fixtures/` 与 mock

### 9.3 体验验收（人工）

让一个不会 Python 的人（或自己扮演）独立完成一次任务创建，记录：

- 总耗时（目标 < 5 分钟）
- 卡壳点（每一处都记下来，作为下次迭代输入）
- 是否需要解释「什么是选择器」（如果需要，说明文案不合格）

---

## 十、风险与对策

| 风险 | 概率 | 对策 |
|---|---|---|
| 用户在浏览器窗口里关掉页面 | 中 | `state` 轮询捕获 `page.is_closed()`，返回 `status=closed` + 前端提示「请重新探测」 |
| overlay 被站点 CSP 拦截 | 低 | patchright 注入走 CDP，不受页面 CSP 限制；但需在真实站点抽样验证 |
| 选择器生成后站点改版 | 必然 | 这是 P2 的职责（基线退化告警），P1 不解决 |
| 用户点选时页面有弹窗/浮层遮挡 | 中 | 提供「按 Esc 退出后手动关闭弹窗，再按 R 恢复点选」 |
| 两步点选让用户困惑 | 中 | 步骤③标题直接写「现在请点选**这一条记录里**的标题」，用「这一条」强调作用域 |

---

## 十一、工期估算

| 任务 | 预估 |
|---|---|
| `pick.py` 会话与选择器逻辑 | 3 天 |
| overlay JS + 注入 / 恢复 | 2 天 |
| 两个新 recipe 步骤 + 测试 | 1 天 |
| `/api/wizard/*` 路由 | 1 天 |
| 前端四步向导 | 3 天 |
| 联调 + 真实站点抽样 | 2 天 |
| **合计** | **约 12 人日** |

按每天 2~3 小时投入，约 3~4 周。

---

## 十二、实现顺序建议

严格按此顺序，每一步都可独立验证：

1. `browser_extract` / `extract_html` 两个步骤 + 单测（**先补引擎，再做界面**）
2. 选择器评分与模糊化（纯函数，最容易测）
3. `PickSession` + worker 线程（用 fixture 页面验证，不接 UI）
4. `/api/wizard/*` 路由 + 接口测试（用 curl 验证）
5. overlay JS（在真实站点手工验证）
6. 前端向导
7. 端到端联调

**第 1 步做完就能发一版**：用户可以手写 `fields` 配 YAML，比现在裸写选择器舒服。这是可交付的最小颗粒。

---

## 十三、实现记录（2026-12-01）

本节记录**实际落地**与上文设计的差异，避免文档与代码互相打脸。

### 13.1 实际交付

| 文件 | 状态 | 说明 |
|---|---|---|
| `src/anti_crawl_kit/pick.py` | 新增 | `PickSession`（worker 线程 + 命令队列 + Future）、`PickField`、`build_recipe_dict/yaml` |
| `src/anti_crawl_kit/pick_overlay.py` | 新增 | `OVERLAY_JS` / `STATE_JS` / `SET_MODE_JS` / `COUNT_JS` / `EXTRACT_JS` |
| `src/anti_crawl_kit/recipe.py` | 修改 | 新增 `extract_html`、`browser_extract` 两个步骤 + `_to_record_fields` |
| `src/anti_crawl_kit/ui.py` | 修改 | `/wizard` + `/api/wizard/*`、`BrowserNotAvailable`、`_safe_recipe_id` |
| `src/anti_crawl_kit/ui_assets.py` | 修改 | `WIZARD_HTML`（四步向导，约 700 行） |
| `tests/test_pick.py` | 新增 | 24 例：校验、字段契约、两条配方分支、YAML 回读 |
| `tests/test_recipe_extract.py` | 新增 | 10 例：`extract_html` 的文本/属性/多值/降级/空命中 |
| `tests/test_ui_wizard.py` | 新增 | 19 例：路由、400/403/404/503、保存前三道拦截 |
| `README.md` / `CHANGELOG.md` / `docs/product/*` | 修改 | 使用说明、变更记录、路线状态 |

### 13.2 与设计的偏差（都是有意的）

1. **截图不单独开接口**：`shot`（base64 jpeg）只在 `probe` 且 `headless=true` 时返回，省掉一次
   `GET .../shot` 的会话状态机。有头模式窗口就在用户眼前，截图没有意义。
2. **保存的 dry-run 跑在点选会话的 worker 线程里**：复用当前页面，SPA 配方不用再开一次浏览器；
   SSR 配方按需创建 HTTP client。失败一轮就不再重试——失败原因原样返回给前端。
3. **会话淘汰在锁外关闭**：`_prune_picks_locked()` 只负责从字典摘除并返回被淘汰的会话，
   调用方释放 `self._lock` 后再 `close()`。持锁 join 浏览器线程会把所有 HTTP 请求一起卡住。
4. **并发会话上限 4**：每个会话是一个真实浏览器进程，超过 4 个说明使用方式不对（或前端在刷接口），
   直接淘汰最早的。
5. **前端不做 headless 开关**：点选的定义就是「人看着窗口点」。`headless` 只保留为 API 能力，
   供无桌面环境和自动化测试使用。
6. **`confirm` 只有两级**：`target=item|field`，字段类型用 `type` 字段区分；没有为「选 attr」
   单独做一次交互，属性名在添加字段时填。
7. **SSR 判定不是绝对的**：`build_recipe_dict` 额外检查选择器语法，含 `> + ~ [ :` 时即使页面是
   SSR 也走浏览器。`dom_extract` 只实现 `tag / .class / #id / 后代组合`，这是它和
   `querySelectorAll` 的真实差距，靠试跑兜底会把错误推迟到用户面前，不如生成时就选对路径。
8. **`ssr_state` 与 `type=html` 一律走浏览器**：`ssr_state` 的数据在 `__NEXT_DATA__` 这类全局状态里，
   HTML 本身没有卡片；`dom_extract` 又只能出文本，取不到 `innerHTML`。向导点的是渲染后的 DOM，
   硬走 `extract_html` 只会得到 0 条，所以这两类情况都退回 `browser_extract`。
9. **覆盖率是保存硬门槛**：`wizard_save` 先 `measure_coverage()`，任一字段 0 命中或覆盖率
   `< 50%` 直接 400，不进入试运行。前端在「检查覆盖率」返回 `ok=false` 后也会提前拦住保存，
   避免用户填完表单才被拒。
10. **探测串行、会话单线**：同一 profile 不能并发 `launch_persistent_context`（Chromium 会抢锁），
    新探测开始前先关掉旧会话，服务端 `_probe_lock` 对并发探测直接返回 429。
11. **默认拒绝内网地址**：探测只允许公网 http/https，loopback / 私网 / 链路本地一律 403，
    确实要访问本机页面时加 `--allow-private`；重定向后的最终 URL 会再校验一次，
    不合格就停止，不执行注入与候选抽取。
12. **profile 移出 `--runs`**：默认落在 `<runs 的同级>/.wizard_profile`，因为 Chromium 的 profile
    里有 cookie 库，而 `/runs/` 是静态报告服务。配套收紧：`/runs/` 只放行 html/json、
    跳过点开头的路径段；写接口只收 `application/json` 并拒绝跨站 `Origin`。

### 13.3 验证证据

```
ruff check src tests        All checks passed
mypy src                    Success: no issues found in 68 source files
pytest -q                   745 passed, 2 skipped
coverage                    TOTAL 10539 statements, 71%
```

端到端（本地 5 条卡片的静态页，真实 Chrome，headless）：

```
probe        shape=ssr，候选 article.card × 5
confirm item .card → 5 条
confirm      name=.name(text) / link=.more(attr@href)
verify       ok=True，覆盖率 100%
preview      5 条，前 3 条为 {name: 商品1, link: /p/1} …
save         e2e_list.yaml，dry_run count=5
复跑配方      fetch ok → extract ok → guard ok，count=5
```

UI 冒烟（`/wizard` 四步，控制台 0 error）：

```
步骤 1  填 URL → 探测完成，形态 ssr
步骤 2  点候选 article.card → 进入步骤 3
步骤 3  两次字段确认 → 覆盖率 100%
步骤 4  预览 5 条 → 保存 → 「已保存 ui_smoke.yaml（试运行 5 条）」
```

### 13.4 已知缺口

- 选择器生成覆盖 `#id` / `[data-*]` / `tag.class` / `.class` / `parent>tag`，**不做** `:nth-*`；
  深层结构里需要属性选择器时，目前由 `CANDIDATE_JS` 的候选兜底，而不是点选自动生成。
- 字段只能同名覆盖，没有删除/排序；P1.1 再补。核对方式：重名即覆盖，界面会直接刷新那一行。
- iframe、Shadow DOM、Canvas 渲染的内容不支持，理由见 `01-positioning.md` 的边界表。
- 默认不能探测内网地址（含 `127.0.0.1`）。本地调试页面要显式加 `--allow-private`，
  这不是缺省值可以放宽的地方：向导会让浏览器访问任意 URL，等于一个可回显的 SSRF 入口。
- 打开标签页后不操作，会话要等空闲超时（默认 600s）才会被定时线程回收；期间浏览器窗口
  会一直开着。想立刻释放可以点界面上的「关闭浏览器」或直接关窗口。
