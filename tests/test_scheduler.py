"""调度器：时间计算与到点扫描。

时间函数全部是纯函数，用固定 ``now`` 断言，不依赖真实时钟。
扫描部分用临时目录 + 假 runner，验证「到点、停用、错过、补跑上限」四条路径。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from anti_crawl_kit.scheduler import (
    Scheduler,
    due_action,
    next_cron,
    next_run_at,
    parse_cron,
)
from anti_crawl_kit.tasks import Schedule, Task

pytest.importorskip("yaml", reason="任务文件读写需要 [config] extra")

NOW = datetime(2026, 12, 1, 8, 0, 0)  # 周二


# ── cron 解析 ───────────────────────────────────────
def test_parse_cron_basic():
    spec = parse_cron("*/15 9-10 * * 1-5")
    assert spec is not None
    assert sorted(spec.minutes) == [0, 15, 30, 45]
    assert sorted(spec.hours) == [9, 10]
    assert sorted(spec.weekdays) == [1, 2, 3, 4, 5]


def test_parse_cron_maps_sunday_seven_to_zero():
    spec = parse_cron("0 9 * * 7")
    assert spec is not None and spec.weekdays == frozenset({0})


@pytest.mark.parametrize("expr", ["* * *", "60 * * * *", "* 24 * * *", "*/0 * * * *", "a b c d e"])
def test_parse_cron_rejects_invalid(expr):
    assert parse_cron(expr) is None


def test_next_cron_finds_next_matching_minute():
    spec = parse_cron("0 9 * * *")
    assert spec is not None
    assert next_cron(spec, NOW) == datetime(2026, 12, 1, 9, 0)


def test_next_cron_rolls_to_next_day():
    spec = parse_cron("30 6 * * *")
    assert spec is not None
    assert next_cron(spec, NOW) == datetime(2026, 12, 2, 6, 30)


# ── next_run_at ─────────────────────────────────────
def test_daily_returns_today_when_not_yet_due():
    schedule = Schedule(type="daily", at="09:00")
    assert next_run_at(schedule, NOW) == datetime(2026, 12, 1, 9, 0)


def test_daily_rolls_to_tomorrow_after_run():
    schedule = Schedule(type="daily", at="09:00")
    run_at = datetime(2026, 12, 1, 9, 5)
    assert next_run_at(schedule, NOW, run_at) == datetime(2026, 12, 2, 9, 0)


def test_weekly_targets_requested_weekday():
    schedule = Schedule(type="weekly", at="09:00", weekday=1)
    # 本周一 11-30 09:00 已过，没有运行记录时返回它，交给补跑策略
    assert next_run_at(schedule, NOW) == datetime(2026, 11, 30, 9, 0)
    assert next_run_at(schedule, NOW, datetime(2026, 11, 30, 9, 1)) == datetime(
        2026, 12, 7, 9, 0
    )


def test_interval_anchors_on_last_run():
    schedule = Schedule(type="interval", every="6h")
    assert next_run_at(schedule, NOW) == NOW
    assert next_run_at(schedule, NOW, NOW - timedelta(hours=1)) == (
        NOW + timedelta(hours=5)
    )


def test_cron_schedule_uses_last_run():
    schedule = Schedule(type="cron", cron="0 9 * * *")
    assert next_run_at(schedule, NOW, datetime(2026, 11, 30, 9, 0)) == datetime(
        2026, 12, 1, 9, 0
    )


def test_invalid_schedule_returns_none():
    assert next_run_at(Schedule(type="interval", every="abc"), NOW) is None
    assert next_run_at(Schedule(type="daily", at="99:99"), NOW) is None
    assert next_run_at(Schedule(type="cron", cron="bad"), NOW) is None


# ── due_action ──────────────────────────────────────
def test_due_action_wait_run_missed():
    assert due_action(NOW, NOW) == "run"
    assert due_action(NOW + timedelta(minutes=1), NOW) == "wait"
    late = NOW - timedelta(hours=25)
    assert due_action(late, NOW) == "missed"
    assert due_action(None, NOW) == "wait"


# ── Scheduler.tick ──────────────────────────────────
def _workspace(tmp_path: Path, *, enabled: bool = True, schedule=None):
    tasks = tmp_path / "tasks"
    recipes = tmp_path / "recipes"
    tasks.mkdir()
    recipes.mkdir()
    (recipes / "demo.yaml").write_text("id: demo\nsteps: []\n", encoding="utf-8")
    task = {
        "id": "demo",
        "title": "示例",
        "recipe": "demo.yaml",
        "enabled": enabled,
        "schedule": schedule or {"type": "daily", "at": "09:00"},
    }
    import yaml

    (tasks / "demo.yaml").write_text(yaml.safe_dump(task), encoding="utf-8")
    return tasks, recipes


def test_tick_runs_due_task(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path)
    calls: list[tuple[str, bool]] = []

    def runner(task: Task, late: bool):
        calls.append((task.id, late))
        return "job-1"

    scheduler = Scheduler(tasks, recipes, runner, runs_dir=tmp_path / "runs")
    started = scheduler.tick(now=datetime(2026, 12, 1, 9, 1))
    assert started == ["demo"]
    assert calls == [("demo", False)]
    assert scheduler.last_results == [("demo", "job-1")]
    assert (tmp_path / "runs" / "demo" / "state.json").is_file()


def test_tick_marks_late_run(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path)
    seen: list[bool] = []
    scheduler = Scheduler(
        tasks, recipes, lambda task, late: seen.append(late), runs_dir=tmp_path / "runs"
    )
    scheduler.tick(now=datetime(2026, 12, 1, 10, 0))
    assert seen == [True]


def test_tick_skips_disabled_task(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path, enabled=False)
    calls: list[str] = []
    scheduler = Scheduler(
        tasks, recipes, lambda task, late: calls.append(task.id), runs_dir=tmp_path / "runs"
    )
    assert scheduler.tick(now=datetime(2026, 12, 1, 9, 1)) == []
    assert calls == []


def test_tick_records_missed_without_running(tmp_path: Path):
    # interval 才可能出现「错过」：daily 永远返回今天/明天的 at。
    tasks, recipes = _workspace(tmp_path, schedule={"type": "interval", "every": "1h"})
    state_file = tmp_path / "runs" / "demo" / "state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        json.dumps({"task_id": "demo", "last_run_at": "2026-12-01T09:00:00"}),
        encoding="utf-8",
    )
    calls: list[str] = []
    scheduler = Scheduler(
        tasks, recipes, lambda task, late: calls.append(task.id), runs_dir=tmp_path / "runs"
    )
    started = scheduler.tick(now=datetime(2026, 12, 3, 10, 0))
    assert started == [] and calls == []
    state = json.loads(state_file.read_text("utf-8"))
    assert state["missed"] == 1


def test_tick_limits_catchup(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path)
    import yaml

    for name in ("second", "third"):
        (tasks / f"{name}.yaml").write_text(
            yaml.safe_dump(
                {
                    "id": name,
                    "recipe": "demo.yaml",
                    "enabled": True,
                    "schedule": {"type": "daily", "at": "09:00"},
                }
            ),
            encoding="utf-8",
        )
    calls: list[str] = []
    scheduler = Scheduler(
        tasks,
        recipes,
        lambda task, late: calls.append(task.id),
        runs_dir=tmp_path / "runs",
        max_catchup=1,
    )
    scheduler.tick(now=datetime(2026, 12, 1, 9, 1))
    assert len(calls) == 1
    # 被跳过的任务记 missed，不会悄悄消失
    missed = [
        json.loads((tmp_path / "runs" / name / "state.json").read_text("utf-8"))["missed"]
        for name in ("second", "third")
    ]
    assert sorted(missed) == [1, 1]


def test_tick_reports_runner_error_and_keeps_last_run(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path)

    def runner(task: Task, late: bool):
        raise RuntimeError("浏览器没装")

    scheduler = Scheduler(tasks, recipes, runner, runs_dir=tmp_path / "runs")
    started = scheduler.tick(now=datetime(2026, 12, 1, 9, 1))
    assert started == []
    assert any("浏览器没装" in item for item in scheduler.last_errors)
    # runner 失败不写 last_run_at，下一轮还会重试
    assert not (tmp_path / "runs" / "demo" / "state.json").exists()


def test_tick_reports_broken_task_files(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path)
    (tasks / "broken.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    scheduler = Scheduler(
        tasks, recipes, lambda task, late: "job", runs_dir=tmp_path / "runs"
    )
    scheduler.tick(now=datetime(2026, 12, 1, 9, 1))
    assert any("broken.yaml" in item for item in scheduler.last_errors)


def test_status_lists_upcoming_tasks(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path)
    scheduler = Scheduler(
        tasks,
        recipes,
        lambda task, late: "job",
        runs_dir=tmp_path / "runs",
        now_fn=lambda: datetime(2026, 12, 1, 9, 1),
    )
    status = scheduler.status()
    assert status["running"] is False
    assert status["next"][0]["task_id"] == "demo"


def test_scheduler_start_and_stop(tmp_path: Path):
    tasks, recipes = _workspace(tmp_path, enabled=False)
    scheduler = Scheduler(
        tasks, recipes, lambda task, late: "job", runs_dir=tmp_path / "runs", tick_s=3600
    )
    scheduler.start()
    assert scheduler.running is True
    scheduler.stop()
    assert scheduler.running is False
