"""告警状态机：只在「该说话」的时候说话。

告警系统最容易犯的错不是漏报，是刷屏——用户第三天就会把通知关掉，
然后第四十五天出事时什么也收不到。所以这里把「状态」独立持久化：

- ``runs/<task>/<时间戳>.json`` 是每次运行的事实，只追加
- ``runs/<task>/state.json`` 是告警状态，跨运行保留

状态文件必须原子写。进程在写一半时被杀，下次启动读到半截 JSON，
就会把「已经提醒过」忘掉，重新轰炸一遍。
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .notify import Notifier, NotifyResult
from .report import load_json
from .runs import AUTO_SKIP_STEMS, slug
from .task_guard import GuardReport
from .tasks import Task


def _now_text(now: datetime | None = None) -> str:
    return (now or datetime.now()).isoformat(timespec="seconds")


def _parse_dt(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None


@dataclass
class AlertState:
    """跨运行保留的告警状态。字段名和 ``state.json`` 一一对应。"""

    task_id: str = ""
    health: str = "healthy"          # healthy / warning / degraded / broken
    since: str = ""
    last_alert_at: str = ""
    last_run_at: str = ""
    last_ok_at: str = ""
    last_ok_count: int = 0
    last_count: int = 0
    baseline_count: float = 0.0
    baseline_len: float = 0.0
    consecutive_failures: int = 0
    missed: int = 0
    last_late: bool = False
    last_error: str = ""
    last_gates: list[dict[str, Any]] = field(default_factory=list)
    last_exports: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "health": self.health,
            "since": self.since,
            "last_alert_at": self.last_alert_at,
            "last_run_at": self.last_run_at,
            "last_ok_at": self.last_ok_at,
            "last_ok_count": int(self.last_ok_count),
            "last_count": int(self.last_count),
            "baseline_count": float(self.baseline_count),
            "baseline_len": float(self.baseline_len),
            "consecutive_failures": int(self.consecutive_failures),
            "missed": int(self.missed),
            "last_late": bool(self.last_late),
            "last_error": self.last_error,
            "last_gates": list(self.last_gates),
            "last_exports": list(self.last_exports),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> AlertState:
        raw = dict(data or {})
        state = cls(
            task_id=str(raw.get("task_id") or ""),
            health=str(raw.get("health") or "healthy"),
            since=str(raw.get("since") or ""),
            last_alert_at=str(raw.get("last_alert_at") or ""),
            last_run_at=str(raw.get("last_run_at") or ""),
            last_ok_at=str(raw.get("last_ok_at") or ""),
            last_ok_count=int(raw.get("last_ok_count") or 0),
            last_count=int(raw.get("last_count") or 0),
            baseline_count=float(raw.get("baseline_count") or 0),
            baseline_len=float(raw.get("baseline_len") or 0),
            consecutive_failures=int(raw.get("consecutive_failures") or 0),
            missed=int(raw.get("missed") or 0),
            last_late=bool(raw.get("last_late")),
            last_error=str(raw.get("last_error") or ""),
        )
        gates = raw.get("last_gates")
        if isinstance(gates, list):
            state.last_gates = [dict(item) for item in gates if isinstance(item, Mapping)]
        exports = raw.get("last_exports")
        if isinstance(exports, list):
            state.last_exports = [dict(item) for item in exports if isinstance(item, Mapping)]
        return state


def state_path(runs_dir: str | Path, task_id: str) -> Path:
    return Path(runs_dir) / slug(task_id) / "state.json"


def load_state(path: str | Path, *, task_id: str = "") -> AlertState:
    """读状态；文件缺失或损坏都返回一个干净状态，不阻塞任务。"""
    source = Path(path)
    try:
        data = load_json(source)
    except (OSError, ValueError):
        state = AlertState(task_id=task_id)
        return state
    state = AlertState.from_dict(data)
    if task_id:
        state.task_id = task_id
    return state


def save_state(state: AlertState, path: str | Path) -> Path:
    """原子写：临时文件 + ``os.replace``。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(state.to_dict(), ensure_ascii=False, indent=2)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, target)
    return target


def observe(
    state: AlertState,
    report: GuardReport,
    *,
    now: datetime | None = None,
    late: bool = False,
    average_len: float = 0.0,
) -> AlertState:
    """把一次四道门的结果并入状态，返回新状态（不修改入参）。

    升级规则：连续 3 次 ``degraded`` 升级为 ``broken``。``warning`` 不累计，
    因为「数据量下降」和「抓不到」是两种事故，不能混成一个计数器。
    """
    moment = now or datetime.now()
    stamp = _now_text(moment)
    health = report.health
    failures = int(state.consecutive_failures)

    if health in ("degraded", "broken"):
        failures += 1
    elif health == "healthy":
        failures = 0
    # warning 保持原计数

    if health == "degraded" and failures >= 3:
        health = "broken"

    changed = health != state.health
    updated = AlertState.from_dict(state.to_dict())
    updated.task_id = state.task_id
    updated.health = health
    updated.consecutive_failures = failures
    updated.last_run_at = stamp
    updated.last_count = int(report.count)
    updated.baseline_count = float(report.baseline or 0)
    updated.last_error = "" if health == "healthy" else report.reason
    updated.last_late = bool(late)
    updated.last_gates = [gate.to_dict() for gate in report.gates]
    if changed:
        updated.since = stamp
    if health == "healthy":
        updated.last_ok_at = stamp
        updated.last_ok_count = int(report.count)
        if average_len > 0:
            # 滑动平均，避免单次异常把基线长度带偏
            updated.baseline_len = (
                float(state.baseline_len) * 0.7 + float(average_len) * 0.3
                if state.baseline_len > 0
                else float(average_len)
            )
    return updated


@dataclass(frozen=True)
class AlertDecision:
    send: bool
    kind: str                        # recovered / first / escalated / repeat / quiet

    def to_dict(self) -> dict[str, Any]:
        return {"send": self.send, "kind": self.kind}


def decide_alert(
    previous: AlertState,
    current: AlertState,
    *,
    now: datetime | None = None,
    cooldown_hours: float = 24.0,
) -> AlertDecision:
    """判断这次运行该不该发通知。

    ``previous`` 是运行前的状态，``current`` 是 ``observe`` 之后的状态。
    状态没变且还在冷却期内，一律不发。
    """
    moment = now or datetime.now()
    if current.health == "healthy":
        if previous.health != "healthy":
            return AlertDecision(True, "recovered")
        return AlertDecision(False, "quiet")

    if previous.health != current.health:
        if previous.health == "healthy":
            return AlertDecision(True, "first")
        return AlertDecision(True, "escalated")

    last = _parse_dt(current.last_alert_at)
    if last is None:
        return AlertDecision(True, "first")
    if cooldown_hours <= 0:
        return AlertDecision(True, "repeat")
    elapsed_hours = (moment - last).total_seconds() / 3600
    if elapsed_hours >= cooldown_hours:
        return AlertDecision(True, "repeat")
    return AlertDecision(False, "quiet")


def _short_time(text: str) -> str:
    moment = _parse_dt(text)
    if moment is None:
        return "还没有记录"
    return moment.strftime("%m-%d %H:%M")


def build_alert(
    task: Task,
    state: AlertState,
    *,
    kind: str = "first",
    detail_path: str = "",
) -> tuple[str, str]:
    """生成人能看懂的通知标题与正文。

    正文必须包含「上次正常是什么时候、多少条」——这是用户判断严重性的
    唯一依据，比任何错误码都有用。
    """
    title = task.title or task.id
    if kind == "recovered":
        head = f"✅ {title} 已恢复"
    elif state.health == "broken":
        head = f"🔴 {title} 连续 {state.consecutive_failures} 次失败"
    elif state.health == "warning":
        head = f"⚠️ {title} 数据量下降"
    else:
        head = f"⚠️ {title} 可能失效"

    if state.last_ok_at:
        normal = f"上次正常：{_short_time(state.last_ok_at)}，{state.last_ok_count} 条"
    else:
        normal = "上次正常：还没有成功记录"
    lines = [normal, f"本次结果：{state.last_count} 条"]
    if state.last_late:
        lines.append("本次为延迟补跑")
    if state.health != "healthy" and state.last_error:
        lines.append(f"判定原因：{state.last_error}")
    if kind == "recovered":
        lines.append("数据已恢复正常，不需要处理。")
    else:
        lines.append("可能原因：页面结构变了，或数据被拦截。")
        if any(str(gate.get("detail", "")).startswith("验证墙") for gate in state.last_gates):
            lines.append("自动化已停止，不会自动重试。请手动完成验证后重新运行。")
    if detail_path:
        lines.append(f"详情：{detail_path}")
    return head, "\n".join(lines)


def notify_alert(
    task: Task,
    state: AlertState,
    *,
    kind: str = "first",
    detail_path: str = "",
    notifier: Notifier | None = None,
) -> list[NotifyResult]:
    """按任务配置的通道发通知。通知失败不影响任务本身。"""
    channels = set(task.alerts.channels)
    if notifier is None:
        notifier = Notifier(
            webhook=task.alerts.webhook or None,
            desktop="desktop" in channels,
            sound="sound" in channels,
        )
    title, message = build_alert(task, state, kind=kind, detail_path=detail_path)
    return notifier.send(title, message)


def _count_from_report(data: Mapping[str, Any]) -> int | None:
    """从一份运行报告里取抽取条数。"""
    for step in data.get("steps") or []:
        if not isinstance(step, Mapping):
            continue
        output = step.get("output")
        if isinstance(output, Mapping) and "count" in output:
            try:
                return int(output.get("count") or 0)
            except (TypeError, ValueError):
                continue
    items = data.get("items")
    if isinstance(items, list):
        return len(items)
    return None


def recent_counts(
    runs_dir: str | Path,
    task_id: str,
    window: int = 5,
    *,
    exclude: Path | None = None,
) -> list[int]:
    """最近 N 次运行的条数，按时间正序返回（给 G3 算中位数）。

    ``exclude`` 用于排除刚落盘的本次报告——基线必须只看历史，
    否则「本次 vs 含本次的中位数」会把退化信号稀释掉。
    """
    folder = Path(runs_dir) / slug(task_id)
    if not folder.is_dir():
        return []
    excluded = exclude.resolve() if exclude is not None else None
    files = [
        path
        for path in folder.glob("*.json")
        if path.is_file()
        and path.stem.lower() not in AUTO_SKIP_STEMS
        and (excluded is None or path.resolve() != excluded)
    ]
    files.sort(key=lambda path: (path.stat().st_mtime, path.stem), reverse=True)
    counts: list[int] = []
    for path in files:
        try:
            data = load_json(path)
        except (OSError, ValueError):
            continue
        count = _count_from_report(data)
        if count is not None:
            counts.append(count)
        if len(counts) >= max(1, int(window)):
            break
    return list(reversed(counts))
