"""向导 API 的路由与失败路径测试。

用假会话替掉 ``PickSession``：这一段要验证的是「HTTP 层怎么翻译错误」
（400/403/404/415/429/503）和「保存前的覆盖率与试运行拦截」，不是浏览器本身。
真实点选流程靠手工端到端验收。
"""

from __future__ import annotations

import http.client
import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import anti_crawl_kit.pick as pick_module
from anti_crawl_kit.pick import PickError, PickField
from anti_crawl_kit.ui import UiService, make_handler

pytest.importorskip("yaml", reason="向导落盘需要 [config] extra")


class FakeSession:
    """尽量贴近 PickSession 的对外形状，内部行为由测试指定。"""

    instances: list[FakeSession] = []
    # 类属性而非实例属性：探测流程里实例是服务端新建的，测试只能提前改类
    open_error = ""

    def __init__(self, *, headless=False, channel="", profile="", timeout_s=600):
        self.id = "pk_test0001"
        self.headless = headless
        self.timeout_s = timeout_s
        self.url = ""
        self.title = ""
        self.item_selector = ""
        self.fields: list[PickField] = []
        self.shape: dict = {}
        self.error = ""
        self.closed = False
        self.dry_result: dict = {
            "status": "done",
            "steps": [{"id": "extract", "output": {"count": 3}}],
        }
        FakeSession.instances.append(self)

    # 模拟 worker 线程里的成功路径
    def open(self, url: str, wait_ms: int = 1500) -> dict:
        if type(self).open_error:
            raise RuntimeError(type(self).open_error)
        self.url = url
        self.title = "示例列表"
        return {"url": url, "title": self.title, "html": "<html><body>x</body></html>"}

    def inject(self) -> str:
        return "ok"

    def call(self, fn, *args, timeout: float = 90.0):
        name = getattr(fn, "__name__", "")
        if name == "_candidates":
            return [{"selector": ".card", "count": 3, "sample": "第一条"}]
        if name == "_dry":
            return dict(self.dry_result)
        if name == "_shot":
            return b""
        return None

    def state(self) -> dict:
        return {"closed": False, "selection": None, "mode": "off", "reloaded": False}

    def snapshot(self) -> dict:
        return {
            "session_id": self.id,
            "url": self.url,
            "title": self.title,
            "shape": self.shape,
            "item_selector": self.item_selector,
            "fields": [f.to_dict() for f in self.fields],
            "error": self.error,
        }

    def set_mode(self, mode: str, item_selector=None) -> dict:
        if mode not in ("off", "item", "field"):
            raise PickError(f"未知模式：{mode}")
        return {"mode": mode}

    def confirm_item(self, selector: str) -> int:
        if not selector.strip():
            raise PickError("选择器不能为空")
        self.item_selector = selector
        return 3

    def confirm_field(self, name, selector, *, type="text", attr="", multiple=False):
        item = PickField(
            name=name, selector=selector, type=type, attr=attr,
            multiple=multiple, hits=1, coverage=1.0,
        )
        self.fields = [f for f in self.fields if f.name != name] + [item]
        return item

    def measure_coverage(self, sample: int = 50):
        return self.fields

    def extract(self, limit: int = 0) -> dict:
        return {"total": 3, "items": [{"title": "第一条", "link": "/a/1"}]}

    def expired(self) -> bool:
        return False

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> UiService:
    FakeSession.instances.clear()
    FakeSession.open_error = ""
    monkeypatch.setattr(pick_module, "PickSession", FakeSession)
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    (tmp_path / "runs").mkdir()
    instance = UiService(recipes, tmp_path / "runs", allow_private=True)
    yield instance
    instance.close()


@pytest.fixture()
def port(service: UiService):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def _http(port: int, method: str, path: str, payload: dict | None = None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body else {}
    connection.request(method, path, body=body, headers=headers)
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, data


def _probe(port: int) -> str:
    status, body = _http(
        port, "POST", "/api/wizard/probe", {"url": "https://example.com/list"}
    )
    assert status == 200, body
    return json.loads(body)["session_id"]


# ── 页面与探测 ────────────────────────────────────


def test_wizard_page_is_served(port: int):
    status, body = _http(port, "GET", "/wizard")
    assert status == 200
    html = body.decode("utf-8")
    assert "新建任务" in html
    assert "/api/wizard/probe" in html


def test_probe_rejects_non_http_url(port: int):
    status, body = _http(port, "POST", "/api/wizard/probe", {"url": "ftp://x"})
    assert status == 400
    assert "http" in json.loads(body)["error"]


def test_probe_returns_candidates_and_session(port: int):
    status, body = _http(
        port, "POST", "/api/wizard/probe", {"url": "https://example.com/list"}
    )
    assert status == 200
    data = json.loads(body)
    assert data["session_id"] == "pk_test0001"
    assert data["item_candidates"][0]["selector"] == ".card"
    assert data["browser_visible"] is True
    assert data["shape"]["kind"]


def test_probe_reports_missing_browser_as_503(port: int):
    FakeSession.open_error = "patchright 未安装"
    status, body = _http(
        port, "POST", "/api/wizard/probe", {"url": "https://example.com/list"}
    )
    assert status == 503
    assert "browser" in json.loads(body)["error"].lower()


# ── 状态与点选 ────────────────────────────────────


def test_state_unknown_session_is_404(port: int):
    status, _ = _http(port, "GET", "/api/wizard/pk_nope/state")
    assert status == 404


def test_state_returns_pending_and_fields(port: int):
    sid = _probe(port)
    status, body = _http(port, "GET", f"/api/wizard/{sid}/state")
    assert status == 200
    data = json.loads(body)
    assert data["fields"] == []
    assert "pending" in data


def test_field_mode_before_item_confirmed_is_400(port: int):
    sid = _probe(port)
    status, body = _http(
        port, "POST", f"/api/wizard/{sid}/mode", {"mode": "field"}
    )
    assert status == 400
    assert "列表项" in json.loads(body)["error"]


def test_confirm_rejects_unknown_target(port: int):
    sid = _probe(port)
    status, body = _http(
        port, "POST", f"/api/wizard/{sid}/confirm", {"target": "row", "selector": ".x"}
    )
    assert status == 400
    assert "item" in json.loads(body)["error"]


def test_confirm_item_then_field(port: int):
    sid = _probe(port)
    status, body = _http(
        port,
        "POST",
        f"/api/wizard/{sid}/confirm",
        {"target": "item", "selector": ".card"},
    )
    assert status == 200
    assert json.loads(body)["item_count"] == 3

    status, body = _http(
        port,
        "POST",
        f"/api/wizard/{sid}/confirm",
        {"target": "field", "selector": "h2", "name": "title", "type": "text"},
    )
    assert status == 200
    assert json.loads(body)["field"]["name"] == "title"


def test_preview_returns_rows(port: int):
    sid = _probe(port)
    status, body = _http(port, "POST", f"/api/wizard/{sid}/preview", {"limit": 5})
    assert status == 200
    data = json.loads(body)
    assert data["total"] == 3
    assert data["rows"][0]["title"] == "第一条"


def test_verify_flags_low_coverage(port: int):
    sid = _probe(port)
    FakeSession.instances[-1].fields = [
        PickField(name="title", selector="h2", hits=1, coverage=0.3)
    ]
    status, body = _http(port, "POST", f"/api/wizard/{sid}/verify")
    assert status == 200
    data = json.loads(body)
    assert data["ok"] is False
    assert "覆盖率" in data["warnings"][0]


# ── 保存 ──────────────────────────────────────────


def _prepare_save(port: int) -> str:
    sid = _probe(port)
    _http(port, "POST", f"/api/wizard/{sid}/confirm", {"target": "item", "selector": ".card"})
    _http(
        port,
        "POST",
        f"/api/wizard/{sid}/confirm",
        {"target": "field", "selector": "h2", "name": "title", "type": "text"},
    )
    return sid


def test_save_writes_yaml_after_dry_run(port: int, service: UiService):
    sid = _prepare_save(port)
    status, body = _http(
        port, "POST", f"/api/wizard/{sid}/save", {"recipe_id": "demo_list", "title": "示例"}
    )
    assert status == 200, body
    data = json.loads(body)
    assert data["dry_run"] == {"ok": True, "count": 3}
    assert data["path"] == "demo_list.yaml"

    text = (service.recipes_dir / "demo_list.yaml").read_text(encoding="utf-8")
    assert "demo_list" in text
    assert "assert_non_empty" in text


def test_save_refuses_when_dry_run_finds_nothing(port: int, service: UiService):
    sid = _prepare_save(port)
    FakeSession.instances[-1].dry_result = {
        "status": "done",
        "steps": [{"id": "extract", "output": {"count": 0}}],
    }
    status, body = _http(port, "POST", f"/api/wizard/{sid}/save", {"recipe_id": "empty"})
    assert status == 400
    assert "0 条" in json.loads(body)["error"]
    assert not (service.recipes_dir / "empty.yaml").exists()


def test_save_refuses_when_dry_run_fails(port: int, service: UiService):
    sid = _prepare_save(port)
    FakeSession.instances[-1].dry_result = {"status": "failed", "error": "HTTP 403"}
    status, body = _http(port, "POST", f"/api/wizard/{sid}/save", {"recipe_id": "boom"})
    assert status == 400
    assert "403" in json.loads(body)["error"]
    assert not (service.recipes_dir / "boom.yaml").exists()


def test_save_requires_overwrite_for_existing_recipe(port: int, service: UiService):
    (service.recipes_dir / "demo_list.yaml").write_text("id: old\n", encoding="utf-8")
    sid = _prepare_save(port)

    status, body = _http(port, "POST", f"/api/wizard/{sid}/save", {"recipe_id": "demo_list"})
    assert status == 400
    assert "已存在" in json.loads(body)["error"]

    status, _ = _http(
        port,
        "POST",
        f"/api/wizard/{sid}/save",
        {"recipe_id": "demo_list", "overwrite": True},
    )
    assert status == 200


def test_save_blocks_path_traversal(port: int):
    sid = _prepare_save(port)
    status, body = _http(
        port,
        "POST",
        f"/api/wizard/{sid}/save",
        {"recipe_id": "demo", "filename": "../escape.yaml"},
    )
    # 白名单在拼路径之前就拒绝，不再靠 resolve 后的越界判断
    assert status == 400
    assert "文件名" in json.loads(body)["error"]


@pytest.mark.parametrize(
    "filename",
    [
        "sub/escape.yaml",
        "C:/escape.yaml",
        "//attacker/share/escape.yaml",
        ".hidden.yaml",
    ],
)
def test_save_rejects_unsafe_filename(port: int, filename: str):
    sid = _prepare_save(port)
    status, body = _http(
        port,
        "POST",
        f"/api/wizard/{sid}/save",
        {"recipe_id": "demo", "filename": filename},
    )
    assert status == 400
    assert "文件名" in json.loads(body)["error"]


def test_wizard_profile_is_outside_runs(service: UiService):
    """profile 里有 cookie 库，不能落在 /runs/ 会被静态服务读到的地方。"""
    profile = Path(service.wizard_profile).resolve()
    assert Path(service.runs_dir).resolve() not in profile.parents


def test_runs_serve_blocks_hidden_paths(port: int, service: UiService):
    profile = Path(service.wizard_profile)
    profile.mkdir(parents=True, exist_ok=True)
    (profile / "Cookies").write_bytes(b"sqlite")
    status, _ = _http(port, "GET", "/runs/.wizard_profile/Cookies")
    assert status == 403


def test_runs_serve_only_report_suffixes(port: int, service: UiService):
    (Path(service.runs_dir) / "secret.txt").write_text("x", encoding="utf-8")
    status, _ = _http(port, "GET", "/runs/secret.txt")
    assert status == 404


def test_post_requires_json_content_type(port: int):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        connection.request(
            "POST",
            "/api/wizard/probe",
            body=b"url=https://example.com",
            headers={"Content-Type": "text/plain"},
        )
        response = connection.getresponse()
        assert response.status == 415
        response.read()
    finally:
        connection.close()


def test_post_rejects_cross_site_origin(port: int):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        connection.request(
            "POST",
            "/api/wizard/probe",
            body=json.dumps({"url": "https://example.com"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": "https://evil.example",
            },
        )
        response = connection.getresponse()
        assert response.status == 403
        response.read()
    finally:
        connection.close()


def test_probe_rejects_private_address_without_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(pick_module, "PickSession", FakeSession)
    recipes = tmp_path / "recipes"
    recipes.mkdir()
    (tmp_path / "runs").mkdir()
    svc = UiService(recipes, tmp_path / "runs")
    try:
        with pytest.raises(PermissionError):
            svc.wizard_probe("http://127.0.0.1/list")
        with pytest.raises(PermissionError):
            svc.wizard_probe("http://169.254.169.254/latest/meta-data/")
    finally:
        svc.close()


def test_probe_allows_private_address_with_flag(service: UiService):
    data = service.wizard_probe("http://127.0.0.1/list")
    assert data["session_id"]


def test_probe_closes_previous_session(port: int):
    """向导是单线流程：换地址重新探测时，旧浏览器必须先关，否则同一 profile 会抢锁。"""
    _probe(port)
    second = _probe(port)
    assert isinstance(second, str)
    assert FakeSession.instances[0].closed is True


def test_save_rejects_low_coverage(port: int):
    sid = _prepare_save(port)
    FakeSession.instances[-1].fields[0].coverage = 0.2
    status, body = _http(
        port, "POST", f"/api/wizard/{sid}/save", {"recipe_id": "low_cov"}
    )
    assert status == 400
    assert "覆盖率" in json.loads(body)["error"]


def test_close_then_state_is_404(port: int):
    sid = _probe(port)
    status, body = _http(port, "POST", f"/api/wizard/{sid}/close")
    assert status == 200
    assert json.loads(body)["closed"] is True
    assert FakeSession.instances[-1].closed is True

    status, _ = _http(port, "GET", f"/api/wizard/{sid}/state")
    assert status == 404


def test_unknown_wizard_action_is_404(port: int):
    sid = _probe(port)
    status, _ = _http(port, "POST", f"/api/wizard/{sid}/teleport")
    assert status == 404
