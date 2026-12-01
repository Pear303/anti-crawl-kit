"""``extract_html`` 步骤与字段契约转换测试。

向导生成的 SSR 配方只走这条路径，所以它必须和 ``browser_extract``
对字段的语义完全一致，否则同一个页面在两种形态下会抽出不同的数据。
"""

from __future__ import annotations

import pytest

from anti_crawl_kit.recipe import Recipe, _to_record_fields, run_recipe

pytest.importorskip("yaml", reason="配方测试需要 [config] extra")

HTML = """
<ul class="list">
  <li class="card" data-id="11">
    <h2 class="title">第一条</h2>
    <a class="more" href="/a/11">详情</a>
    <span class="tag">甲</span><span class="tag">乙</span>
  </li>
  <li class="card" data-id="12">
    <h2 class="title">第二条</h2>
    <a class="more" href="/a/12">详情</a>
    <span class="tag">丙</span>
  </li>
  <li class="card" data-id="13">
    <h2 class="title">第三条</h2>
    <a class="more" href="/a/13">详情</a>
  </li>
</ul>
"""


def _run(fields: dict, item: str = ".card") -> dict:
    recipe = Recipe.from_dict(
        {
            "id": "extract_demo",
            "steps": [
                {
                    "id": "extract",
                    "uses": "extract_html",
                    "with": {"html": HTML, "item": item, "fields": fields},
                }
            ],
        }
    )
    run = run_recipe(recipe)
    assert run.status == "done", run.error
    return run.to_dict()["steps"][0]["output"]


def test_extract_html_counts_records():
    out = _run({"title": {"selector": ".title", "type": "text"}})
    assert out["count"] == 3
    assert out["item"] == ".card"
    assert len(out["items"]) == 3


def test_extract_html_reads_text_and_attr():
    out = _run(
        {
            "title": {"selector": ".title", "type": "text"},
            "link": {"selector": ".more", "type": "attr", "attr": "href"},
            "id": {"selector": "", "type": "attr", "attr": "data-id"},
        }
    )
    first = out["items"][0]
    assert first["title"] == "第一条"
    assert first["link"] == "/a/11"
    # 空选择器表示「取列表项自身」
    assert first["id"] == "11"


def test_extract_html_multiple_collects_all_values():
    out = _run({"tags": {"selector": ".tag", "type": "text", "multiple": True}})
    tags = out["items"]
    assert tags[0]["tags"] == ["甲", "乙"]
    assert tags[1]["tags"] == ["丙"]
    assert tags[2]["tags"] == []


def test_extract_html_type_html_degrades_to_text():
    """纯 HTML 解析器没有 innerHTML 能力，降级取文本好过整条配方失败。"""
    out = _run({"title": {"selector": ".title", "type": "html"}})
    assert out["items"][0]["title"] == "第一条"


def test_extract_html_missing_field_is_empty_not_error():
    out = _run({"nope": {"selector": ".nope", "type": "text"}})
    assert out["count"] == 3
    assert out["items"][0]["nope"] == ""


def test_extract_html_zero_match_is_zero_not_exception():
    out = _run({"title": {"selector": ".title"}}, item=".nothing")
    assert out["count"] == 0
    assert out["items"] == []


def test_to_record_fields_maps_contract():
    fields = _to_record_fields(
        {
            "title": {"selector": "h2", "type": "text"},
            "link": {"selector": "a", "type": "attr"},
            "tags": {"selector": ".tag", "multiple": True},
        }
    )
    assert fields["title"] == {"selector": "h2"}
    assert fields["link"] == {"selector": "a", "attr": "href"}
    assert fields["tags"]["all"] is True
    # 统计字段和向导专用键不能漏进 dom_extract
    assert "type" not in fields["title"]
    assert "multiple" not in fields["tags"]


def test_to_record_fields_accepts_bare_selector_string():
    fields = _to_record_fields({"title": "h2"})
    assert fields == {"title": {"selector": "h2"}}
