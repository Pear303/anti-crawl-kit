"""向导式建任务：在真实浏览器里点选元素，生成可执行的 recipe。

为什么需要专属线程
------------------
patchright 的 ``page`` 对象绑定在创建它的线程上，跨线程调用会抛错。
而 ``ThreadingHTTPServer`` 每个请求一个线程，不能直接在请求线程里操作 page。

所以 ``PickSession`` 起一个 worker 线程独占 ``BrowserSession``，
所有页面操作经 :meth:`PickSession.call` 排进队列串行执行：

    HTTP 线程 ──put(cmd)──> [queue] ──> worker 线程 ──> page.evaluate(...)
    HTTP 返回 <──Future───  [result]

为什么选择器在浏览器里生成
--------------------------
只有浏览器能直接 ``querySelectorAll`` 实测命中数。Python 侧解析 HTML 虽然也能
数，但和用户眼前看到的 DOM（JS 渲染后）不是同一份，容易对不上。

用法::

    session = PickSession()
    session.open("https://example.com/list")
    session.inject()
    session.set_mode("item")
    # 用户在浏览器里点一下 → 前端轮询 state 拿到 selection
    session.confirm_item(".article-card")
    session.set_mode("field", ".article-card")
    # 用户点字段 → confirm_field("title", "h2")
    rows = session.extract(session.fields, limit=10)
    yaml_text = build_recipe_yaml(session, "example_list", "示例", shape_kind="ssr")
"""

from __future__ import annotations

import queue
import re
import threading
import uuid
from concurrent.futures import Future
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlparse

from .pick_overlay import COUNT_JS, EXTRACT_JS, OVERLAY_JS, SET_MODE_JS, STATE_JS

# 字段名要能直接当 YAML 键和模板变量，限制成标识符最省事。
_FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")

# 绝对不允许出现的选择器：改版必挂，而且会掩盖"应当复用列表项"这件事。
_BANNED_SELECTOR = (":nth-child(", ":nth-of-type(")

_MODES = ("off", "item", "field")


class PickError(ValueError):
    """点选流程里的可预期错误，HTTP 层直接转 400。"""


@dataclass
class PickField:
    """一个字段：相对列表项的选择器 + 取值方式。"""

    name: str
    selector: str
    type: str = "text"          # text / attr / html
    attr: str = ""              # type=attr 时使用
    multiple: bool = False
    hits: int = 0               # 单条记录内的命中数
    coverage: float = 0.0       # 全部记录中取到值的比例

    def to_spec(self) -> dict[str, Any]:
        """转成 recipe 的 fields 结构（去掉统计字段）。"""
        spec: dict[str, Any] = {"selector": self.selector, "type": self.type}
        if self.type == "attr":
            spec["attr"] = self.attr or "href"
        if self.multiple:
            spec["multiple"] = True
        return spec

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _check_selector(selector: str) -> str:
    text = (selector or "").strip()
    if not text:
        raise PickError("选择器不能为空")
    for bad in _BANNED_SELECTOR:
        if bad in text:
            raise PickError(
                f"选择器不能包含 {bad}——改版后必然失效，请选择更稳定的父级或类名"
            )
    if len(text) > 300:
        raise PickError("选择器过长（> 300 字符），通常是结构过深，请换一个元素")
    return text


def _check_field_name(name: str) -> str:
    text = (name or "").strip()
    if not _FIELD_NAME_RE.match(text):
        raise PickError("字段名只能是字母/数字/下划线，且不能以数字开头")
    return text


class PickSession:
    """一次点选会话：独占浏览器 + 已确认的列表项和字段。"""

    def __init__(
        self,
        *,
        headless: bool = False,
        channel: str = "",
        profile: str = "",
        timeout_s: int = 600,
    ) -> None:
        self.id = "pk_" + uuid.uuid4().hex[:8]
        self.headless = headless
        self.channel = channel
        self.profile = profile
        self.timeout_s = max(60, int(timeout_s))

        self.url = ""
        self.title = ""
        self.item_selector = ""
        self.fields: list[PickField] = []
        self.shape: dict[str, Any] = {}
        self.error = ""

        self._cmds: queue.Queue[Any] = queue.Queue()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._state_lock = threading.Lock()
        self._last_used = 0.0
        self._page: Any = None

        self._thread = threading.Thread(
            target=self._run, name=f"pick-{self.id}", daemon=True
        )
        self._thread.start()

    # ── worker ────────────────────────────────────────
    def _run(self) -> None:
        try:
            from .session import BrowserSession

            with BrowserSession(
                headless=self.headless,
                data_dir=self.profile or None,
                channel=self.channel or None,
                skip_version_check=True,
                # 点选是人工操作，不需要自动限频和风控重试
                anti_crawl=False,
            ) as page:
                self._page = page
                self._ready.set()
                while True:
                    cmd = self._cmds.get()
                    if cmd is None:
                        break
                    fn, args, fut = cmd
                    try:
                        fut.set_result(fn(page, *args))
                    except Exception as exc:  # 单个命令失败不能杀死 worker
                        fut.set_exception(exc)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self._ready.set()
            # 唤醒所有还在等结果的调用方，避免 HTTP 线程永久阻塞
            while True:
                try:
                    _, _, fut = self._cmds.get_nowait()
                except queue.Empty:
                    break
                fut.set_exception(RuntimeError(self.error))
        finally:
            self._closed.set()
            self._page = None

    def call(self, fn: Any, *args: Any, timeout: float = 90.0) -> Any:
        """把一次 page 操作送进 worker 线程，同步等结果。"""
        if self.error:
            raise RuntimeError(f"浏览器会话不可用：{self.error}")
        if not self._ready.wait(45):
            raise RuntimeError("浏览器启动超时（45s）")
        if self._closed.is_set():
            raise RuntimeError("浏览器会话已关闭")
        fut: Future[Any] = Future()
        self._cmds.put((fn, args, fut))
        import time

        self._last_used = time.time()
        return fut.result(timeout=timeout)

    def idle_seconds(self) -> float:
        import time

        return time.time() - (self._last_used or 0)

    def expired(self) -> bool:
        return self.idle_seconds() > self.timeout_s

    def close(self) -> None:
        """幂等关闭；worker 的 finally 保证浏览器一定被释放。"""
        if self._closed.is_set():
            return
        self._cmds.put(None)
        self._thread.join(timeout=15)

    # ── 页面操作 ──────────────────────────────────────
    def open(self, url: str, wait_ms: int = 1500) -> dict[str, Any]:
        if not re.match(r"^https?://", url, re.I):
            raise PickError("只支持 http/https 地址")
        self.url = url

        def _do(page: Any) -> dict[str, Any]:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(max(0, int(wait_ms)))
            html = page.content()
            title = ""
            try:
                title = page.title() or ""
            except Exception:
                title = ""
            return {"url": page.url, "title": title, "html": html}

        info = self.call(_do, timeout=120)
        # 站点可能重定向；配方默认地址要记最终地址，不然用户下次跑可能绕一圈
        self.url = str(info.get("url") or url)
        self.title = str(info.get("title") or "")
        return info

    def inject(self) -> str:
        """注入覆盖层。必须在主世界执行，否则 window 状态互相看不见。"""
        return str(
            self.call(lambda page: page.evaluate(OVERLAY_JS, isolated_context=False))
        )

    def state(self) -> dict[str, Any]:
        """读当前点选状态；页面导航导致 overlay 丢失时自动重注入。"""

        def _do(page: Any) -> dict[str, Any]:
            raw = getattr(page, "raw", None)
            if raw is not None and hasattr(raw, "is_closed") and raw.is_closed():
                return {"closed": True}
            try:
                data = page.evaluate(STATE_JS, isolated_context=False)
            except Exception:
                data = None
            if not data:
                page.evaluate(OVERLAY_JS, isolated_context=False)
                return {"reloaded": True, "selection": None, "mode": "off"}
            data["reloaded"] = False
            return data

        return dict(self.call(_do, timeout=30))

    def set_mode(self, mode: str, item_selector: str | None = None) -> dict[str, Any]:
        if mode not in _MODES:
            raise PickError(f"未知模式：{mode}")
        payload: dict[str, Any] = {"mode": mode}
        if item_selector is not None:
            payload["itemSelector"] = item_selector

        def _do(page: Any) -> dict[str, Any]:
            result = page.evaluate(SET_MODE_JS, payload, isolated_context=False)
            if result == "missing":
                page.evaluate(OVERLAY_JS, isolated_context=False)
                page.evaluate(SET_MODE_JS, payload, isolated_context=False)
            return {"mode": mode}

        return dict(self.call(_do, timeout=30))

    def count(self, selector: str, root: str = "") -> int:
        def _do(page: Any) -> int:
            return int(
                page.evaluate(
                    COUNT_JS,
                    {"selector": selector, "root": root},
                    isolated_context=False,
                )
                or 0
            )

        return int(self.call(_do, timeout=30))

    def confirm_item(self, selector: str) -> int:
        selector = _check_selector(selector)
        count = self.count(selector)
        if count < 0:
            raise PickError("选择器语法错误，浏览器无法解析")
        if count < 2:
            raise PickError(f"只命中 {count} 个元素，不像列表项；请选一条记录本身")
        with self._state_lock:
            self.item_selector = selector
        self.set_mode("field", selector)
        return count

    def confirm_field(
        self,
        name: str,
        selector: str,
        *,
        type: str = "text",
        attr: str = "",
        multiple: bool = False,
    ) -> PickField:
        name = _check_field_name(name)
        selector = _check_selector(selector)
        if not self.item_selector:
            raise PickError("请先确认列表项，再添加字段")
        if type not in ("text", "attr", "html"):
            raise PickError("type 只能是 text / attr / html")
        if type == "attr" and not attr:
            raise PickError("type=attr 时必须指定 attr（例如 href）")

        hits = self.count(selector, root=self.item_selector)
        if hits <= 0:
            # 置顶、广告位常让首条和其它条结构不同。首条没命中不代表选择器错，
            # 只要全页有命中就先收下，覆盖率交给 verify / save 判定，
            # 否则用户点第三条卡片的字段会被直接驳回，且不知道为什么。
            hits = self.count(selector)
            if hits <= 0:
                raise PickError(f"选择器没有命中任何元素：{selector}")

        item = PickField(
            name=name,
            selector=selector,
            type=type,
            attr=attr,
            multiple=multiple,
            hits=int(hits),
        )
        with self._state_lock:
            # 同名字段是覆盖，不是追加，避免用户重复点选产生脏数据
            self.fields = [f for f in self.fields if f.name != name] + [item]
        return item

    def extract(self, limit: int = 0) -> dict[str, Any]:
        if not self.item_selector:
            raise PickError("请先确认列表项")
        with self._state_lock:
            fields = {f.name: f.to_spec() for f in self.fields}
        if not fields:
            raise PickError("请先添加至少一个字段")
        payload = {"item": self.item_selector, "fields": fields, "limit": int(limit)}

        def _do(page: Any) -> dict[str, Any]:
            return dict(
                page.evaluate(EXTRACT_JS, payload, isolated_context=False) or {}
            )

        return dict(self.call(_do, timeout=120))

    def measure_coverage(self, sample: int = 50) -> list[PickField]:
        """统计每个字段在真实记录里的覆盖率。

        覆盖率比命中数有用得多：命中数只说明选择器能选中东西，
        覆盖率说明「有多少条记录真的取到了值」。
        """
        result = self.extract(limit=sample)
        rows = result.get("items") or []
        with self._state_lock:
            fields = list(self.fields)
        if not rows:
            return fields
        for item in fields:
            filled = sum(
                1 for row in rows if str(row.get(item.name) or "").strip() != ""
            )
            item.coverage = round(filled / len(rows), 3)
        return fields

    def snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            fields = [f.to_dict() for f in self.fields]
            item_selector = self.item_selector
        return {
            "session_id": self.id,
            "url": self.url,
            "title": self.title,
            "shape": self.shape,
            "item_selector": item_selector,
            "fields": fields,
            "error": self.error,
        }


# ── 配方生成 ─────────────────────────────────────────


def _fields_block(fields: list[PickField]) -> dict[str, Any]:
    return {item.name: item.to_spec() for item in fields}


# dom_extract 只支持 tag / .class / #id 和后代组合（用空格分隔）。
# 出现 > + ~ [ : 时必须走浏览器，否则 SSR 配方会静默抽出 0 条。
_SIMPLE_SELECTOR_RE = re.compile(r"^[A-Za-z0-9_.#\-\s]+$")


def _dom_extract_compatible(session: PickSession) -> bool:
    # type=html 要取 innerHTML，dom_extract 只出文本，走浏览器语义才一致
    if any(item.type == "html" for item in session.fields):
        return False
    selectors = [session.item_selector] + [item.selector for item in session.fields]
    return all(_SIMPLE_SELECTOR_RE.match(selector or "") for selector in selectors)


def build_recipe_dict(
    session: PickSession,
    recipe_id: str,
    title: str,
    *,
    shape_kind: str = "",
) -> dict[str, Any]:
    """按探测到的页面形态生成配方骨架。

    SSR 页面走 HTTP（快 10 倍，不需要浏览器）；SPA 或形态不明才开浏览器。
    这个决定不给用户选——用户没有判断依据，选错了只会得到慢且脆的配方。

    例外：即使判成 SSR，只要选择器用了 dom_extract 不支持的语法（``>``、属性选择器、
    伪类），也必须走浏览器——纯 HTML 解析器认不出来，硬走 HTTP 会静默抽 0 条。

    ``ssr_state`` 不走 HTTP：它表示数据在 ``__NEXT_DATA__`` 这类全局状态里，
    HTML 本身没有卡片。向导点的是渲染后的 DOM，硬走 ``extract_html`` 只会得到 0 条。
    """
    if not session.item_selector:
        raise PickError("缺少列表项选择器")
    if not session.fields:
        raise PickError("缺少字段")

    fields = _fields_block(session.fields)
    kind = shape_kind or str(session.shape.get("kind") or "")

    if kind == "ssr" and _dom_extract_compatible(session):
        steps: list[dict[str, Any]] = [
            {"id": "fetch", "uses": "http_get", "with": {"url": "${inputs.url}"}},
            {
                "id": "extract",
                "uses": "extract_html",
                "with": {
                    "html": "${steps.fetch.text}",
                    "item": session.item_selector,
                    "fields": fields,
                },
            },
        ]
    else:
        steps = [
            {"id": "open", "uses": "browser_goto", "with": {"url": "${inputs.url}"}},
            {
                "id": "wait",
                "uses": "browser_wait_count",
                "with": {"selector": session.item_selector, "min": 1, "timeout_ms": 20000},
            },
            {
                "id": "extract",
                "uses": "browser_extract",
                "with": {"item": session.item_selector, "fields": fields},
            },
        ]

    # 守卫步骤无条件追加：它就是这个项目「防静默失效」主张的落地。
    steps.append(
        {
            "id": "guard",
            "uses": "assert_non_empty",
            "with": {
                "value": "${steps.extract.items}",
                "min": 1,
                "label": title or recipe_id,
            },
        }
    )

    data: dict[str, Any] = {
        "id": recipe_id,
        "title": title,
        "description": "由 ack-ui 向导生成",
        "version": "1",
        "inputs": {
            "url": {"type": "string", "required": True, "default": session.url}
        },
        "steps": steps,
        "outputs": {
            "count": "${steps.extract.count}",
            "items": "${steps.extract.items}",
        },
    }
    # 站点白名单跟着向导一起生成：默认只允许这个域名，
    # 免得后续有人改了 inputs.url 就把配方当通用抓取器用。
    host = urlparse(session.url).hostname or ""
    if host:
        data["allow_hosts"] = [host]
    return data


def build_recipe_yaml(
    session: PickSession,
    recipe_id: str,
    title: str,
    *,
    shape_kind: str = "",
) -> str:
    """生成 YAML 文本。依赖 PyYAML（``.[config]`` 可选依赖）。"""
    try:
        import yaml
    except ModuleNotFoundError as exc:  # pragma: no cover - 依赖缺失路径
        raise RuntimeError(
            "生成配方需要 PyYAML：pip install 'anti-crawl-kit[config]'"
        ) from exc

    data = build_recipe_dict(
        session, recipe_id, title, shape_kind=shape_kind
    )
    return str(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100)
    )


__all__ = [
    "PickError",
    "PickField",
    "PickSession",
    "build_recipe_dict",
    "build_recipe_yaml",
]
