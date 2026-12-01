"""向导点选与配方生成的纯逻辑测试（不启动浏览器）。

这里只覆盖「不碰 DOM 也能验证」的部分：选择器/字段名校验、字段契约转换、
配方骨架的两条分支（SSR 走 HTTP、SPA 走浏览器）以及 YAML 能否被引擎读回。
真实的点选行为靠 ``ACK_BROWSER=1`` 的端到端手工验收，不放进单测。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

import pytest

from anti_crawl_kit.pick import (
    PickError,
    PickField,
    PickSession,
    _check_field_name,
    _check_selector,
    build_recipe_dict,
    build_recipe_yaml,
)
from anti_crawl_kit.recipe import Recipe, validate_recipe

pytest.importorskip("yaml", reason="配方生成需要 [config] extra")


@dataclass
class FakeSession:
    """只满足 build_recipe_* 所需的最小接口。"""

    url: str = "https://example.com/list"
    item_selector: str = ".card"
    fields: list[PickField] = field(default_factory=list)
    shape: dict[str, Any] = field(default_factory=dict)


def _session(shape_kind: str = "ssr") -> FakeSession:
    return FakeSession(
        fields=[
            PickField(name="title", selector="h2", type="text"),
            PickField(name="link", selector="a", type="attr", attr="href"),
        ],
        shape={"kind": shape_kind},
    )


# ── 选择器与字段名校验 ─────────────────────────────


def test_check_selector_trims_and_accepts_plain_css():
    assert _check_selector("  .card > h2  ") == ".card > h2"


@pytest.mark.parametrize(
    "selector",
    ["", "   ", ".card:nth-child(2)", "li:nth-of-type(3)", "x" * 301],
)
def test_check_selector_rejects_fragile_input(selector: str):
    with pytest.raises(PickError):
        _check_selector(selector)


@pytest.mark.parametrize("name", ["title", "link_2", "_private", "a" * 40])
def test_check_field_name_accepts_identifier(name: str):
    assert _check_field_name(name) == name


@pytest.mark.parametrize("name", ["", "2title", "标题", "with space", "a" * 41])
def test_check_field_name_rejects_non_identifier(name: str):
    with pytest.raises(PickError):
        _check_field_name(name)


# ── 字段契约 ──────────────────────────────────────


def test_pick_field_to_spec_keeps_only_recipe_keys():
    text = PickField(name="title", selector="h2", hits=3, coverage=0.8)
    assert text.to_spec() == {"selector": "h2", "type": "text"}

    attr = PickField(name="link", selector="a", type="attr", attr="href")
    assert attr.to_spec() == {"selector": "a", "type": "attr", "attr": "href"}

    multi = PickField(name="tags", selector=".tag", multiple=True)
    assert multi.to_spec()["multiple"] is True


def test_pick_field_attr_defaults_to_href():
    """type=attr 但没填 attr 时给 href，避免生成空属性名。"""
    assert PickField(name="link", selector="a", type="attr").to_spec()["attr"] == "href"


# ── 配方骨架 ──────────────────────────────────────


def test_build_recipe_requires_item_and_fields():
    empty = FakeSession()
    with pytest.raises(PickError):
        build_recipe_dict(empty, "demo", "演示")

    no_fields = FakeSession(item_selector=".card")
    with pytest.raises(PickError):
        build_recipe_dict(no_fields, "demo", "演示")


def test_build_recipe_ssr_uses_http_not_browser():
    data = build_recipe_dict(_session("ssr"), "demo", "演示")

    assert [s["uses"] for s in data["steps"]] == [
        "http_get",
        "extract_html",
        "assert_non_empty",
    ]
    assert data["steps"][0]["with"]["url"] == "${inputs.url}"
    assert data["steps"][1]["with"]["item"] == ".card"
    assert data["inputs"]["url"]["default"] == "https://example.com/list"
    # 向导生成的配方只允许探测时的域名，换 URL 不能当通用抓取器用
    assert data["allow_hosts"] == ["example.com"]


@pytest.mark.parametrize("kind", ["spa_shell", "unknown", ""])
def test_build_recipe_non_ssr_opens_browser(kind: str):
    data = build_recipe_dict(_session(kind), "demo", "演示")

    assert [s["uses"] for s in data["steps"]] == [
        "browser_goto",
        "browser_wait_count",
        "browser_extract",
        "assert_non_empty",
    ]
    wait = data["steps"][1]["with"]
    assert wait["selector"] == ".card"
    assert wait["min"] == 1


def test_build_recipe_always_appends_guard():
    """守卫不可关闭：它是「不让采集悄悄失效」的落地，不是可选项。"""
    for kind in ("ssr", "spa_shell"):
        steps = build_recipe_dict(_session(kind), "demo", "演示")["steps"]
        guard = steps[-1]
        assert guard["uses"] == "assert_non_empty"
        assert guard["with"]["value"] == "${steps.extract.items}"
        assert guard["with"]["min"] == 1
        assert guard["with"]["label"] == "演示"


def test_build_recipe_outputs_point_at_extract_step():
    data = build_recipe_dict(_session(), "demo", "演示")
    assert data["outputs"] == {
        "count": "${steps.extract.count}",
        "items": "${steps.extract.items}",
    }


@pytest.mark.parametrize(
    "selector",
    ["article.card > h2", ".more[href]", "li:first-child", "h2 + p"],
)
def test_build_recipe_falls_back_to_browser_for_unsupported_selector(selector: str):
    """dom_extract 不认 > / [] / 伪类，SSR 页面也必须走浏览器，不能静默抽 0 条。"""
    session = FakeSession(
        item_selector="article.card",
        fields=[PickField(name="title", selector=selector)],
        shape={"kind": "ssr"},
    )
    steps = build_recipe_dict(session, "demo", "演示")["steps"]
    assert steps[1]["uses"] == "browser_wait_count"
    assert steps[2]["uses"] == "browser_extract"


@pytest.mark.parametrize("kind", ["ssr_state", "spa_shell"])
def test_build_recipe_ssr_state_uses_browser(kind: str):
    """``ssr_state`` 的数据在 __NEXT_DATA__ 里，HTML 没有卡片，必须走浏览器。"""
    steps = build_recipe_dict(_session(kind), "demo", "演示")["steps"]
    assert steps[0]["uses"] == "browser_goto"
    assert steps[2]["uses"] == "browser_extract"


def test_build_recipe_html_field_uses_browser():
    """type=html 要 innerHTML，dom_extract 只出文本，走浏览器语义才一致。"""
    session = FakeSession(
        item_selector=".card",
        fields=[PickField(name="body", selector=".desc", type="html")],
        shape={"kind": "ssr"},
    )
    steps = build_recipe_dict(session, "demo", "演示")["steps"]
    assert steps[0]["uses"] == "browser_goto"
    assert steps[2]["uses"] == "browser_extract"


def test_confirm_field_falls_back_to_page_wide_hits(monkeypatch: pytest.MonkeyPatch):
    """首条是置顶广告、没有该字段时，全页有命中就先接受，别让用户点不动。"""
    session = object.__new__(PickSession)
    session.item_selector = ".card"
    session.fields = []
    session._state_lock = threading.Lock()
    calls: list[tuple[str, str]] = []

    def fake_count(selector: str, root: str = "") -> int:
        calls.append((selector, root))
        return 0 if root else 3

    monkeypatch.setattr(session, "count", fake_count)
    item = session.confirm_field("title", "h2")
    assert item.hits == 3
    assert calls == [("h2", ".card"), ("h2", "")]


def test_build_recipe_yaml_roundtrips_through_engine():
    """生成的 YAML 必须能被引擎读回并通过校验，否则向导存的就是废文件。"""
    text = build_recipe_yaml(_session("ssr"), "demo_list", "示例列表")
    assert "demo_list" in text

    import yaml

    recipe = Recipe.from_dict(yaml.safe_load(text))
    assert recipe.id == "demo_list"
    assert validate_recipe(recipe) == []


# ── 会话对象本身 ──────────────────────────────────


def test_open_rejects_non_http_url():
    """URL 校验发生在启动浏览器之前，所以可以不建实例直接调。"""
    session = object.__new__(PickSession)
    for bad in ("file:///etc/passwd", "ftp://example.com", "javascript:alert(1)"):
        with pytest.raises(PickError):
            session.open(bad)


def test_set_mode_rejects_unknown_mode():
    session = object.__new__(PickSession)
    with pytest.raises(PickError):
        session.set_mode("drag")
