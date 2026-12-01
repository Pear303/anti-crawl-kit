"""告警状态机：什么时候该说话、什么时候必须闭嘴。

这是 P2 最容易做错的一块——不是漏报，是刷屏。所以每个跃迁都单独钉住：
首次失败要报、连续失败升级要报、恢复要报、同状态冷却期内不许重复报。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from anti_crawl_kit.alerts import (
    AlertState,
    build_alert,
    decide_alert,
    load_state,
    observe,
    recent_counts,
    save_state,
    state_path,
)
from anti_crawl_kit.task_guard import GateResult, GuardReport
from anti_crawl_kit.tasks import Task


def report(health: str, *, count: int = 10, reason: str = "", gates=None) -> GuardReport:
    return GuardReport(
        gates=list(gates or []), health=health, count=count, reason=reason
    )


def _task(**overrides) -> Task:
    data = Task(id="demo", title="示例任务").to_dict()
    data.update(overrides)
    return Task.from_dict(data)


# ── observe ─────────────────────────────────────────
def test_observe_counts_failures_and_sets_since():
    state = AlertState(task_id="demo")
    now = datetime(2026, 12, 1, 9, 0, 0)
    updated = observe(state, report("degraded", count=0, reason="0 条"), now=now)
    assert updated.health == "degraded"
    assert updated.consecutive_failures == 1
    assert updated.since == now.isoformat(timespec="seconds")
    assert updated.last_error == "0 条"
    assert state.health == "healthy"  # 入参不被修改


def test_observe_escalates_to_broken_after_three_failures():
    state = AlertState(task_id="demo")
    for _ in range(3):
        state = observe(state, report("degraded"))
    assert state.health == "broken"
    assert state.consecutive_failures == 3


def test_observe_resets_failures_when_healthy():
    state = AlertState(task_id="demo", health="degraded", consecutive_failures=2)
    updated = observe(state, report("healthy", count=24), average_len=30.0)
    assert updated.health == "healthy"
    assert updated.consecutive_failures == 0
    assert updated.last_ok_count == 24
    assert updated.last_ok_at != ""


def test_observe_does_not_count_warning_as_failure():
    state = AlertState(task_id="demo", health="degraded", consecutive_failures=1)
    updated = observe(state, report("warning"))
    assert updated.health == "warning"
    assert updated.consecutive_failures == 1


def test_observe_smooths_baseline_length():
    state = AlertState(task_id="demo", baseline_len=100.0)
    updated = observe(state, report("healthy"), average_len=200.0)
    assert updated.baseline_len == 130.0


# ── decide_alert ────────────────────────────────────
def test_decide_quiet_when_still_healthy():
    decision = decide_alert(AlertState(health="healthy"), AlertState(health="healthy"))
    assert decision.send is False
    assert decision.kind == "quiet"


def test_decide_recovered_when_back_to_healthy():
    decision = decide_alert(AlertState(health="degraded"), AlertState(health="healthy"))
    assert (decision.send, decision.kind) == (True, "recovered")


def test_decide_first_when_leaving_healthy():
    decision = decide_alert(AlertState(health="healthy"), AlertState(health="warning"))
    assert (decision.send, decision.kind) == (True, "first")


def test_decide_escalated_when_state_worsens():
    decision = decide_alert(AlertState(health="warning"), AlertState(health="broken"))
    assert (decision.send, decision.kind) == (True, "escalated")


def test_decide_repeat_only_after_cooldown():
    now = datetime(2026, 12, 1, 12, 0, 0)
    recent = AlertState(
        health="degraded", last_alert_at=(now - timedelta(hours=3)).isoformat()
    )
    stale = (
        now - timedelta(hours=30)
    ).isoformat()
    old = AlertState(health="degraded", last_alert_at=stale)
    assert decide_alert(recent, recent, now=now, cooldown_hours=24).send is False
    decision = decide_alert(old, old, now=now, cooldown_hours=24)
    assert (decision.send, decision.kind) == (True, "repeat")


def test_decide_repeat_when_cooldown_disabled():
    state = AlertState(health="degraded", last_alert_at=datetime.now().isoformat())
    decision = decide_alert(state, state, cooldown_hours=0)
    assert (decision.send, decision.kind) == (True, "repeat")


def test_decide_first_when_never_alerted():
    state = AlertState(health="broken", last_alert_at="")
    decision = decide_alert(state, state, cooldown_hours=24)
    assert (decision.send, decision.kind) == (True, "first")


# ── build_alert ─────────────────────────────────────
def test_build_alert_mentions_last_success_and_count():
    task = _task()
    state = AlertState(
        task_id="demo",
        health="degraded",
        last_count=0,
        last_ok_at="2026-11-30T09:00:00",
        last_ok_count=24,
        last_error="0 条 < 要求 10 条",
    )
    title, message = build_alert(task, state, kind="first")
    assert "示例任务" in title
    assert "上次正常：11-30 09:00，24 条" in message
    assert "本次结果：0 条" in message
    assert "判定原因" in message


def test_build_alert_for_broken_counts_failures():
    task = _task()
    state = AlertState(health="broken", consecutive_failures=3)
    title, _ = build_alert(task, state, kind="escalated")
    assert "连续 3 次失败" in title


def test_build_alert_recovered_is_reassuring():
    task = _task()
    state = AlertState(health="healthy", last_ok_count=24)
    title, message = build_alert(task, state, kind="recovered")
    assert "已恢复" in title
    assert "不需要处理" in message


def test_build_alert_handles_challenge():
    task = _task()
    gates = [GateResult("G1", "执行", "fail", "验证墙：需要人工介入，本次不重试").to_dict()]
    state = AlertState(health="broken", last_count=0, last_gates=gates)
    _, message = build_alert(task, state, kind="first")
    assert "不会自动重试" in message


# ── 持久化 ──────────────────────────────────────────
def test_state_roundtrip(tmp_path: Path):
    path = state_path(tmp_path, "demo")
    state = AlertState(
        task_id="demo",
        health="warning",
        last_count=8,
        baseline_count=12.0,
        consecutive_failures=1,
        last_gates=[{"gate": "G3"}],
        last_exports=[{"format": "csv", "ok": True}],
    )
    save_state(state, path)
    loaded = load_state(path, task_id="demo")
    assert loaded.health == "warning"
    assert loaded.last_count == 8
    assert loaded.last_gates == [{"gate": "G3"}]
    assert loaded.last_exports == [{"format": "csv", "ok": True}]


def test_load_state_tolerates_broken_json(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text("{not json", encoding="utf-8")
    loaded = load_state(path, task_id="demo")
    assert loaded.task_id == "demo"
    assert loaded.health == "healthy"


def test_load_state_missing_file_is_clean(tmp_path: Path):
    loaded = load_state(tmp_path / "none.json", task_id="demo")
    assert loaded.last_run_at == ""
    assert loaded.consecutive_failures == 0


# ── recent_counts ───────────────────────────────────
def _write_run(path: Path, count: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"status": "done", "steps": [{"output": {"count": count}}]}
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_recent_counts_skips_latest_and_bad_files(tmp_path: Path):
    folder = tmp_path / "demo"
    _write_run(folder / "20261201-090000.json", 10)
    _write_run(folder / "20261202-090000.json", 12)
    _write_run(folder / "latest.json", 99)
    (folder / "20261203-090000.json").write_text("broken", encoding="utf-8")
    assert recent_counts(tmp_path, "demo", window=5) == [10, 12]


def test_recent_counts_honours_window_and_exclude(tmp_path: Path):
    folder = tmp_path / "demo"
    for day, count in enumerate((10, 11, 12, 13, 14), start=1):
        _write_run(folder / f"202612{day:02d}-090000.json", count)
    assert recent_counts(tmp_path, "demo", window=2) == [13, 14]
    excluded = folder / "20261205-090000.json"
    assert recent_counts(tmp_path, "demo", window=5, exclude=excluded) == [10, 11, 12, 13]


def test_recent_counts_missing_dir(tmp_path: Path):
    assert recent_counts(tmp_path, "nope") == []
