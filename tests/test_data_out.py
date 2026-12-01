"""数据出口：CSV / JSONL / SQLite / Webhook 与字段级 diff。

这里不测「文件存在」，测的是能不能被下游直接用：
Excel 打开不乱码、SQLite 重复导入不翻倍、路径不能逃出导出目录。
"""

from __future__ import annotations

import json
import sqlite3
import urllib.error
from pathlib import Path

from anti_crawl_kit.data_out import (
    diff_records,
    export_csv,
    export_jsonl,
    export_records,
    export_sqlite,
    export_webhook,
    records_from_report,
)
from anti_crawl_kit.tasks import OutputConfig

ROWS = [
    {"name": "商品一", "price": "10", "link": "https://example.com/1"},
    {"name": "商品二", "price": "20", "link": "https://example.com/2"},
]


# ── CSV / JSONL ─────────────────────────────────────
def test_export_csv_is_excel_friendly(tmp_path: Path):
    target = tmp_path / "out.csv"
    result = export_csv(ROWS, target)
    assert result.ok and result.count == 2 and result.detail == "3 列"
    raw = target.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    text = raw.decode("utf-8-sig")
    assert text.splitlines()[0] == "name,price,link"
    assert "商品一" in text


def test_export_csv_handles_missing_and_complex_values(tmp_path: Path):
    target = tmp_path / "out.csv"
    export_csv([{"a": None, "b": {"x": 1}, "c": 3}], target)
    body = target.read_text(encoding="utf-8-sig").splitlines()[1]
    assert body.startswith(",")  # None → 空
    assert '"{""x"": 1}"' in body


def test_export_jsonl_one_object_per_line(tmp_path: Path):
    target = tmp_path / "out.jsonl"
    result = export_jsonl(ROWS, target)
    assert result.ok and result.count == 2
    lines = target.read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["name"] for line in lines] == ["商品一", "商品二"]


# ── SQLite ──────────────────────────────────────────
def _rows(target: Path, table: str) -> list[tuple]:
    with sqlite3.connect(target) as conn:
        return list(conn.execute(f"SELECT * FROM {table}"))


def test_export_sqlite_is_idempotent_per_batch(tmp_path: Path):
    target = tmp_path / "data.db"
    first = export_sqlite(ROWS, target, task_id="demo", batch="2026-12-01T09:00:00")
    assert first.ok and first.count == 2
    export_sqlite(ROWS, target, task_id="demo", batch="2026-12-01T09:00:00")
    rows = _rows(target, "records_demo")
    assert len(rows) == 2  # 同批次重跑不翻倍


def test_export_sqlite_accumulates_batches(tmp_path: Path):
    target = tmp_path / "data.db"
    export_sqlite(ROWS, target, task_id="demo", batch="2026-12-01T09:00:00")
    export_sqlite(ROWS[:1], target, task_id="demo", batch="2026-12-02T09:00:00")
    assert len(_rows(target, "records_demo")) == 3


def test_export_sqlite_adds_columns_for_new_fields(tmp_path: Path):
    target = tmp_path / "data.db"
    export_sqlite([{"name": "a"}], target, task_id="demo", batch="b1")
    export_sqlite([{"name": "b", "extra": "x"}], target, task_id="demo", batch="b2")
    with sqlite3.connect(target) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(records_demo)")]
    assert "c_extra" in columns


def test_export_sqlite_sanitizes_task_id_and_collisions(tmp_path: Path):
    target = tmp_path / "data.db"
    result = export_sqlite(
        [{"a-b": "1", "a b": "2"}], target, task_id="my-task", batch="b1"
    )
    assert result.ok
    assert "records_my_task" in result.detail
    with sqlite3.connect(target) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(records_my_task)")]
    assert "c_a_b" in columns and "c_a_b_1" in columns


# ── Webhook ─────────────────────────────────────────
class FakeResponse:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_export_webhook_posts_json(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout=0):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["type"] = request.get_header("Content-type")
        return FakeResponse()

    monkeypatch.setattr("anti_crawl_kit.data_out.urllib.request.urlopen", fake_urlopen)
    result = export_webhook(ROWS, "https://example.com/hook", task_id="demo")
    assert result.ok and result.detail == "HTTP 200"
    assert captured["url"] == "https://example.com/hook"
    assert captured["body"]["task_id"] == "demo"
    assert captured["body"]["count"] == 2
    assert "application/json" in captured["type"]


def test_export_webhook_reports_failure(monkeypatch):
    def boom(request, timeout=0):
        raise OSError("connection refused")

    monkeypatch.setattr("anti_crawl_kit.data_out.urllib.request.urlopen", boom)
    result = export_webhook(
        ROWS, "https://example.com/hook", task_id="demo", retries=0
    )
    assert result.ok is False
    assert "connection refused" in result.detail


def test_export_webhook_retries_server_errors(monkeypatch):
    """5xx 重试，成功后在 detail 里说明是第几次成功。"""
    calls = []

    def flaky(request, timeout=0):
        calls.append(1)
        if len(calls) < 3:
            raise urllib.error.HTTPError(
                request.full_url, 500, "boom", {}, None
            )
        return FakeResponse()

    monkeypatch.setattr("anti_crawl_kit.data_out.urllib.request.urlopen", flaky)
    result = export_webhook(
        ROWS, "https://example.com/hook", task_id="demo", retries=3, backoff=0
    )
    assert result.ok is True
    assert len(calls) == 3
    assert "第 3 次成功" in result.detail


def test_export_webhook_does_not_retry_4xx(monkeypatch):
    calls = []

    def reject(request, timeout=0):
        calls.append(1)
        raise urllib.error.HTTPError(
            request.full_url, 404, "not found", {}, None
        )

    monkeypatch.setattr("anti_crawl_kit.data_out.urllib.request.urlopen", reject)
    result = export_webhook(
        ROWS, "https://example.com/hook", task_id="demo", retries=3, backoff=0
    )
    assert result.ok is False
    assert result.detail == "HTTP 404"
    assert len(calls) == 1


def test_export_webhook_reports_attempt_count_after_giving_up(monkeypatch):
    calls = []

    def down(request, timeout=0):
        calls.append(1)
        raise OSError("down")

    monkeypatch.setattr("anti_crawl_kit.data_out.urllib.request.urlopen", down)
    result = export_webhook(
        ROWS, "https://example.com/hook", task_id="demo", retries=2, backoff=0
    )
    assert result.ok is False
    assert "（3 次尝试）" in result.detail
    assert len(calls) == 3


# ── export_records ──────────────────────────────────
def test_export_records_runs_each_format(tmp_path: Path):
    config = OutputConfig(formats=("csv", "jsonl"))
    results = export_records(ROWS, task_id="demo", config=config, base_dir=tmp_path)
    assert [item.format for item in results] == ["csv", "jsonl"]
    assert all(item.ok for item in results)
    assert len(list((tmp_path / "exports").glob("demo-*.csv"))) == 1


def test_export_records_blocks_path_escape(tmp_path: Path):
    config = OutputConfig(formats=("csv",), dir="../escape")
    results = export_records(ROWS, task_id="demo", config=config, base_dir=tmp_path)
    assert results[0].ok is False
    assert "越界" in results[0].detail
    assert not (tmp_path.parent / "escape").exists()


def test_export_records_unknown_format_does_not_block_others(tmp_path: Path):
    config = OutputConfig(formats=("parquet", "jsonl"))
    results = export_records(ROWS, task_id="demo", config=config, base_dir=tmp_path)
    assert results[0].ok is False and results[0].detail == "未知格式"
    assert results[1].ok is True


def test_export_records_unique_names_within_same_second(tmp_path: Path):
    config = OutputConfig(formats=("csv",))
    from datetime import datetime

    moment = datetime(2026, 12, 1, 9, 0, 0)
    export_records(ROWS, task_id="demo", config=config, base_dir=tmp_path, at=moment)
    export_records(ROWS, task_id="demo", config=config, base_dir=tmp_path, at=moment)
    assert len(list((tmp_path / "exports").glob("demo-*.csv"))) == 2


# ── diff_records ────────────────────────────────────
def test_diff_records_added_removed_changed():
    before = [{"id": "1", "name": "a"}, {"id": "2", "name": "b"}]
    after = [{"id": "1", "name": "A"}, {"id": "3", "name": "c"}]
    result = diff_records(before, after, key="id")
    assert (result["added"], result["removed"], result["changed"]) == (1, 1, 1)
    assert result["items"]["changed"][0]["fields"]["name"] == {"before": "a", "after": "A"}


def test_diff_records_falls_back_to_position_without_key():
    result = diff_records([{"name": "a"}], [{"name": "b"}], key="id")
    assert result["changed"] == 1


def test_diff_records_limits_samples_but_not_counts():
    before = [{"id": str(index)} for index in range(10)]
    after = []
    result = diff_records(before, after, key="id", limit=3)
    assert result["removed"] == 10
    assert len(result["items"]["removed"]) == 3


def test_diff_records_ignores_identical_input():
    rows = [{"id": "1", "name": "a"}]
    result = diff_records(rows, rows)
    assert (result["added"], result["removed"], result["changed"]) == (0, 0, 0)


# ── records_from_report ─────────────────────────────
def test_records_from_report_reads_step_output():
    report = {
        "status": "done",
        "steps": [
            {"id": "fetch", "output": {"text": "<html>", "count": 0}},
            {"id": "extract", "output": {"count": 2, "items": [{"id": "1"}, {"id": "2"}]}},
        ],
    }
    assert records_from_report(report) == [{"id": "1"}, {"id": "2"}]


def test_records_from_report_falls_back_to_top_level_items():
    assert records_from_report({"items": [{"id": "1"}]}) == [{"id": "1"}]


def test_records_from_report_ignores_broken_entries():
    report = {"steps": [{"output": {"items": [{"id": "1"}, "x", None]}}]}
    assert records_from_report(report) == [{"id": "1"}]


def test_records_from_report_empty_when_missing():
    assert records_from_report({"status": "done"}) == []
