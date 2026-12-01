"""任务在控制台这一层的行为：建任务、跑任务、四道门落状态、导出。

浏览器不在这里：用 ``extract_html`` 的内联 HTML 跑一条纯逻辑配方，
这样测的是「调度/门禁/告警/导出」的接线，而不是网页抓取。
"""

from __future__ import annotations

import http.client
import json
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from anti_crawl_kit.tasks import GuardConfig, OutputConfig, Task, TaskError, save_task
from anti_crawl_kit.ui import UiService, make_handler

pytest.importorskip("yaml", reason="任务与配方都依赖 [config] extra")

RECIPE = """\
id: demo_extract
title: 示例抽取
steps:
  - id: extract
    uses: extract_html
    with:
      html: '<div class="card"><h3>A</h3></div><div class="card"><h3>B</h3></div>'
      item: ".card"
      fields:
        name:
          selector: "h3"
"""


@pytest.fixture()
def service(tmp_path: Path):
    recipes = tmp_path / "recipes"
    runs = tmp_path / "runs"
    tasks = tmp_path / "tasks"
    for folder in (recipes, runs, tasks):
        folder.mkdir()
    (recipes / "demo.yaml").write_text(RECIPE, encoding="utf-8")
    svc = UiService(recipes, runs, tasks_dir=tasks)
    yield svc
    svc.close()


def _task(service: UiService, **overrides) -> Task:
    data = {
        "id": "demo",
        "title": "示例任务",
        "recipe": "demo.yaml",
        "schedule": {"type": "daily", "at": "09:00"},
        "guard": GuardConfig(min_count=1).to_dict(),
    }
    data.update(overrides)
    return Task.from_dict(data)


def _save(service: UiService, **overrides) -> Task:
    task = _task(service, **overrides)
    save_task(task, service.tasks_dir)
    return task


# ── 建任务 ──────────────────────────────────────────
def test_save_task_rejects_bad_id(service: UiService):
    with pytest.raises(TaskError):
        service.save_task({"id": "../escape", "recipe": "demo.yaml"})


def test_save_task_rejects_missing_recipe(service: UiService):
    with pytest.raises(TaskError):
        service.save_task({"id": "demo", "recipe": "missing.yaml"})


def test_save_task_keeps_disabled_state(service: UiService):
    _save(service, enabled=False)
    service.save_task(
        {
            "id": "demo",
            "recipe": "demo.yaml",
            "schedule": {"type": "daily", "at": "10:00"},
        }
    )
    from anti_crawl_kit.tasks import find_task

    assert find_task("demo", service.tasks_dir).enabled is False


def test_tasks_lists_pending_before_first_run(service: UiService):
    _save(service)
    rows = service.tasks()
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == "demo"
    assert row["health"] == "pending"
    assert row["never_run"] is True
    assert row["next_run_at"]  # 有排期，前端才能显示「下次 09:00」


def test_tasks_surfaces_broken_task_file(service: UiService):
    (service.tasks_dir / "broken.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    rows = service.tasks()
    assert any(row.get("error") and row["health"] == "broken" for row in rows)


def test_enable_task_roundtrip(service: UiService):
    _save(service)
    assert service.enable_task("demo", False) == {"id": "demo", "enabled": False}
    from anti_crawl_kit.tasks import find_task

    assert find_task("demo", service.tasks_dir).enabled is False


# ── 跑任务 ──────────────────────────────────────────
def test_start_task_passes_gates_and_exports(service: UiService):
    _save(service, outputs=OutputConfig(formats=("csv",)).to_dict())
    job_id = service.start_task("demo")
    assert service.wait_jobs(30) is True
    job = service.snapshot(job_id)
    assert job["status"] == "done"
    assert job["settled"] is True
    assert job["task_id"] == "demo"
    guard = job["guard"]
    assert guard["health"] == "healthy"
    assert guard["count"] == 2
    assert [gate["gate"] for gate in guard["gates"]] == ["G1", "G2", "G3", "G4"]
    assert job["exports"][0]["format"] == "csv" and job["exports"][0]["ok"] is True
    # 报告与 state 必须同目录，基线才找得到
    assert (service.runs_dir / "demo" / "state.json").is_file()
    assert list((service.runs_dir / "demo").glob("*.json"))


def test_start_task_records_degraded_when_below_min_count(service: UiService):
    _save(
        service,
        guard=GuardConfig(min_count=10, quality=False).to_dict(),
        alerts={"channels": ["console"], "cooldown_hours": 0},
    )
    job_id = service.start_task("demo")
    assert service.wait_jobs(30) is True
    job = service.snapshot(job_id)
    assert job["guard"]["health"] == "degraded"
    state = json.loads((service.runs_dir / "demo" / "state.json").read_text("utf-8"))
    assert state["health"] == "degraded"
    assert state["consecutive_failures"] == 1
    assert state["last_alert_at"]  # console 渠道算一次成功告警
    assert "2 条" in state["last_error"]  # 文案来自 G2 的实际条数


def test_start_task_refuses_disabled_task(service: UiService):
    _save(service, enabled=False)
    with pytest.raises(ValueError):
        service.start_task("demo")


def test_task_state_returns_recent_runs(service: UiService):
    _save(service)
    job_id = service.start_task("demo")
    assert service.wait_jobs(30) is True
    detail = service.task_state("demo")
    assert detail["task"]["id"] == "demo"
    assert detail["state"]["health"] == "healthy"
    recent = detail["recent"]
    assert len(recent) == 1
    assert recent[0]["count"] == 2
    assert recent[0]["url"].endswith(".html")
    assert "job_id" in detail["scheduler"] or "running" in detail["scheduler"]
    assert job_id


# ── 字段级 diff ─────────────────────────────────────
def _write_report(service: UiService, stem: str, items: list[dict], mtime: float) -> None:
    folder = service.runs_dir / "demo"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}.json"
    path.write_text(
        json.dumps(
            {
                "status": "done",
                "steps": [
                    {"id": "extract", "output": {"count": len(items), "items": items}}
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    os.utime(path, (mtime, mtime))


def test_task_diff_defaults_to_latest_two(service: UiService):
    _save(service)
    _write_report(
        service,
        "20261201-090000",
        [{"id": "1", "name": "A"}, {"id": "2", "name": "B"}],
        1000,
    )
    _write_report(
        service,
        "20261202-090000",
        [{"id": "1", "name": "A2"}, {"id": "3", "name": "C"}],
        2000,
    )
    data = service.task_diff("demo")
    assert data["before"] == {"stem": "20261201-090000", "count": 2}
    assert data["after"] == {"stem": "20261202-090000", "count": 2}
    assert (data["added"], data["removed"], data["changed"]) == (1, 1, 1)
    assert data["items"]["changed"][0]["fields"]["name"] == {
        "before": "A",
        "after": "A2",
    }
    assert [run["stem"] for run in data["runs"]] == [
        "20261202-090000",
        "20261201-090000",
    ]


def test_task_diff_respects_explicit_runs_and_key(service: UiService):
    _save(service)
    _write_report(service, "20261201-090000", [{"name": "A"}, {"name": "B"}], 1000)
    _write_report(service, "20261202-090000", [{"name": "A"}, {"name": "C"}], 2000)
    data = service.task_diff(
        "demo", before="20261201-090000", after="20261202-090000", key="name"
    )
    assert data["key"] == "name"
    assert (data["added"], data["removed"], data["changed"]) == (1, 1, 0)


def test_task_diff_rejects_unknown_run(service: UiService):
    _save(service)
    _write_report(service, "20261201-090000", [{"id": "1"}], 1000)
    _write_report(service, "20261202-090000", [{"id": "2"}], 2000)
    try:
        service.task_diff("demo", before="nope")
    except ValueError as exc:
        assert "找不到这次运行" in str(exc)
    else:  # pragma: no cover - 失败路径
        raise AssertionError("应当拒绝不存在的运行")


def test_task_diff_requires_two_runs(service: UiService):
    _save(service)
    _write_report(service, "20261201-090000", [{"id": "1"}], 1000)
    try:
        service.task_diff("demo")
    except ValueError as exc:
        assert "至少需要两次运行" in str(exc)
    else:  # pragma: no cover - 失败路径
        raise AssertionError("只有一次运行时应拒绝对比")


# ── HTTP 路由 ───────────────────────────────────────
@pytest.fixture()
def server(service: UiService):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def request(server, method: str, path: str, payload=None):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(str(host), int(port), timeout=15)
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    conn.request(method, path, body=body, headers=headers)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    return response.status, json.loads(raw.decode("utf-8") or "null")


def test_http_create_and_list_tasks(server):
    status, data = request(
        server,
        "POST",
        "/api/tasks",
        {"id": "demo", "title": "示例", "recipe": "demo.yaml"},
    )
    assert status == 201 and data["id"] == "demo"
    status, rows = request(server, "GET", "/api/tasks")
    assert status == 200
    assert rows[0]["id"] == "demo" and rows[0]["health"] == "pending"


def test_http_run_task_and_read_state(server, service: UiService):
    request(server, "POST", "/api/tasks", {"id": "demo", "recipe": "demo.yaml"})
    status, data = request(server, "POST", "/api/tasks/demo/run", {})
    assert status == 200 and data["job_id"]
    assert service.wait_jobs(30) is True
    status, detail = request(server, "GET", "/api/tasks/demo/state")
    assert status == 200
    assert detail["state"]["health"] == "healthy"
    status, sched = request(server, "GET", "/api/scheduler")
    assert status == 200 and sched["running"] is False


def test_http_enable_task(server):
    request(server, "POST", "/api/tasks", {"id": "demo", "recipe": "demo.yaml"})
    status, data = request(server, "POST", "/api/tasks/demo/enable", {"enabled": False})
    assert status == 200 and data == {"id": "demo", "enabled": False}


def test_http_task_errors_map_to_4xx(server):
    status, _ = request(server, "POST", "/api/tasks", {"id": "Bad/Id"})
    assert status == 400
    status, _ = request(server, "POST", "/api/tasks/nope/run", {})
    assert status == 404
    status, _ = request(server, "GET", "/api/tasks/nope/state")
    assert status == 404
    status, _ = request(server, "GET", "/api/tasks/demo/unknown")
    assert status == 404


def request_text(server, path: str):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(str(host), int(port), timeout=15)
    conn.request("GET", path)
    response = conn.getresponse()
    raw = response.read()
    conn.close()
    return response.status, raw.decode("utf-8", errors="replace")


def test_http_task_diff_and_page(server, service: UiService):
    _save(service)
    _write_report(service, "20261201-090000", [{"id": "1"}], 1000)
    _write_report(service, "20261202-090000", [{"id": "2"}], 2000)
    status, data = request(server, "GET", "/api/tasks/demo/diff")
    assert status == 200
    assert data["key"] == "id" and data["added"] == 1
    status, _ = request(server, "GET", "/api/tasks/demo/diff?before=nope")
    assert status == 400
    status, page = request_text(server, "/diff?task=demo")
    assert status == 200 and "字段级对比" in page
