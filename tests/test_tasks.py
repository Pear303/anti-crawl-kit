"""任务定义：解析、校验、落盘。

重点不是「字段能不能读出来」，而是**坏输入必须被挡在落盘之前**：
id 路径穿越、recipe 越界、cron 写错、输出路径逃逸。
这些一旦放进调度器，就是每晚跑一次的事故。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from anti_crawl_kit.tasks import (
    AlertConfig,
    GuardConfig,
    OutputConfig,
    Schedule,
    Task,
    TaskError,
    delete_task,
    export_columns,
    find_task,
    load_task,
    load_tasks,
    parse_duration,
    save_task,
    validate_task,
)

pytest.importorskip("yaml", reason="任务文件读写需要 [config] extra")


def _recipe(root: Path, name: str = "demo.yaml") -> Path:
    path = root / name
    path.write_text("id: demo\nsteps: []\n", encoding="utf-8")
    return path


def _task(root: Path, **overrides) -> Task:
    _recipe(Path(root))
    base = Task(id="demo_task", title="示例任务", recipe="demo.yaml")
    return Task.from_dict({**base.to_dict(), **overrides})


# ── parse_duration ──────────────────────────────────
@pytest.mark.parametrize(
    ("text", "expected"),
    [("6h", 21600), ("30m", 1800), ("90s", 90), ("3600", 3600), ("1.5h", 5400), (" 2 H ", 7200)],
)
def test_parse_duration_accepts_units(text, expected):
    assert parse_duration(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "6x", "-1h", "h"])
def test_parse_duration_rejects_garbage(text):
    assert parse_duration(text, default=-1) == -1


# ── Schedule ────────────────────────────────────────
def test_schedule_daily_roundtrip():
    schedule = Schedule.from_dict({"type": "daily", "at": "09:30", "tz": "Asia/Shanghai"})
    assert schedule.validate() == []
    assert schedule.to_dict() == {"type": "daily", "at": "09:30", "tz": "Asia/Shanghai"}


def test_schedule_interval_requires_duration():
    issues = Schedule(type="interval", every="").validate()
    assert any("every" in item for item in issues)


def test_schedule_rejects_bad_time_and_weekday():
    assert any("HH:MM" in item for item in Schedule(type="daily", at="25:00").validate())
    assert any("weekday" in item for item in Schedule(type="weekly", weekday=0).validate())


def test_schedule_cron_needs_five_fields():
    assert any("5 段" in item for item in Schedule(type="cron", cron="* * *").validate())


def test_schedule_rejects_unknown_type():
    assert any("schedule.type" in item for item in Schedule(type="hourly").validate())


# ── GuardConfig / AlertConfig / OutputConfig ────────
def test_guard_rejects_negative_and_out_of_range():
    issues = GuardConfig(min_count=-1, baseline_window=0, drop_threshold=1.0).validate()
    assert any("min_count" in item for item in issues)
    assert any("baseline_window" in item for item in issues)
    assert any("drop_threshold" in item for item in issues)


def test_guard_accepts_zero_threshold():
    assert GuardConfig(drop_threshold=0.0).validate() == []


def test_alert_rejects_unknown_channel_and_bad_webhook():
    issues = AlertConfig(channels=("email",), webhook="ftp://x").validate()
    assert any("未知通道" in item for item in issues)
    assert any("http/https" in item for item in issues)


def test_output_requires_webhook_url_and_known_format():
    issues = OutputConfig(formats=("webhook", "parquet"), webhook="").validate()
    assert any("webhook" in item for item in issues)
    assert any("parquet" in item for item in issues)


def test_output_accepts_https_webhook():
    assert OutputConfig(formats=("webhook",), webhook="https://example.com/hook").validate() == []


def test_output_retry_bounds():
    issues = OutputConfig(
        webhook="https://example.com/hook",
        webhook_retries=11,
        webhook_backoff_s=-1,
    ).validate()
    assert any("webhook_retries" in item for item in issues)
    assert any("webhook_backoff_s" in item for item in issues)


def test_output_retry_roundtrip():
    config = OutputConfig(
        formats=("webhook",),
        webhook="https://x",
        webhook_retries=5,
        webhook_backoff_s=2.0,
    )
    again = OutputConfig.from_dict(config.to_dict())
    assert again.webhook_retries == 5
    assert again.webhook_backoff_s == 2.0


# ── Task 与整任务校验 ───────────────────────────────
def test_task_roundtrip_keeps_nested_config(tmp_path: Path):
    task = _task(
        tmp_path,
        schedule={"type": "interval", "every": "6h"},
        guard={"min_count": 10, "quality": False},
        alerts={"channels": ["console", "desktop"]},
        outputs={"formats": ["csv"], "dir": "exports"},
    )
    again = Task.from_dict(task.to_dict())
    assert again == task
    assert again.schedule.every == "6h"
    assert again.guard.min_count == 10
    assert again.alerts.channels == ("console", "desktop")
    assert again.outputs.formats == ("csv",)


def test_task_id_rejects_traversal_and_uppercase(tmp_path: Path):
    task = _task(tmp_path)
    for bad in ("../escape", "Demo", "a" * 61, ""):
        issues = validate_task(Task.from_dict({**task.to_dict(), "id": bad}), tmp_path)
        assert any("id 只能" in item for item in issues), bad


def test_task_recipe_must_stay_inside_recipes_dir(tmp_path: Path):
    _recipe(tmp_path)
    outside = tmp_path.parent / "outside.yaml"
    outside.write_text("id: x\n", encoding="utf-8")
    task = Task.from_dict(
        {"id": "demo", "recipe": "../outside.yaml", "schedule": {"type": "daily"}}
    )
    issues = validate_task(task, tmp_path)
    assert any("越界" in item for item in issues)


def test_task_recipe_must_exist(tmp_path: Path):
    task = Task.from_dict({"id": "demo", "recipe": "missing.yaml"})
    assert any("不存在" in item for item in validate_task(task, tmp_path))


def test_task_with_disabled_stays_disabled_on_threshold_change(tmp_path: Path):
    task = _task(tmp_path, enabled=False)
    save_task(task, tmp_path)
    assert find_task("demo_task", tmp_path).enabled is False


# ── 读写 ────────────────────────────────────────────
def test_load_task_uses_filename_when_id_missing(tmp_path: Path):
    path = tmp_path / "from_name.yaml"
    path.write_text("recipe: demo.yaml\n", encoding="utf-8")
    assert load_task(path).id == "from_name"


def test_load_task_rejects_non_mapping(tmp_path: Path):
    path = tmp_path / "bad.yaml"
    path.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(TaskError):
        load_task(path)


def test_load_task_reports_broken_yaml(tmp_path: Path):
    path = tmp_path / "broken.yaml"
    path.write_text("id: [unclosed\n", encoding="utf-8")
    with pytest.raises(TaskError):
        load_task(path)


def test_load_tasks_keeps_good_files_when_one_is_broken(tmp_path: Path):
    recipes = tmp_path
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    _recipe(recipes)
    save_task(Task(id="good", recipe="demo.yaml"), tasks_dir)
    (tasks_dir / "bad.yaml").write_text("id: [unclosed\n", encoding="utf-8")
    tasks, errors = load_tasks(tasks_dir, recipes_dir=recipes)
    assert [task.id for task in tasks] == ["good"]
    assert len(errors) == 1 and "bad.yaml" in errors[0]


def test_load_tasks_missing_dir_is_empty(tmp_path: Path):
    tasks, errors = load_tasks(tmp_path / "nope")
    assert tasks == [] and errors == []


def test_save_task_writes_atomically_and_deletes(tmp_path: Path):
    target = save_task(Task(id="demo_task", recipe="demo.yaml"), tmp_path)
    assert target.is_file()
    assert not list(tmp_path.glob("*.tmp"))
    assert delete_task("demo_task", tmp_path) is True
    assert delete_task("demo_task", tmp_path) is False


def test_delete_task_rejects_bad_id(tmp_path: Path):
    with pytest.raises(TaskError):
        delete_task("../x", tmp_path)


def test_find_task_rejects_bad_id(tmp_path: Path):
    with pytest.raises(TaskError):
        find_task("Bad/Id", tmp_path)


# ── export_columns ──────────────────────────────────
def test_export_columns_dedupes_and_limits():
    records = [{"a": 1, "b": 2}, {"b": 3, "c": 4}]
    assert export_columns(records) == ["a", "b", "c"]
    assert export_columns([{"a": 1}, {"b": 2}], limit=1) == ["a"]
