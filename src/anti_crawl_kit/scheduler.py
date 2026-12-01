"""调度器：什么时候跑、错过怎么办。

时间计算全是纯函数，方便单测；线程只负责「每 30 秒调一次 tick」。
P2a 内嵌在 ``ack-ui`` 里，关掉控制台就不跑了——这一点必须在界面和
启动日志里说清楚，不能让用户以为这是常驻服务。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .alerts import AlertState, load_state, save_state, state_path
from .tasks import Schedule, Task, load_tasks, parse_duration

# 错过超过这个时长就不补跑，等下一个周期
CATCHUP_HOURS = 24
# 超过这个时长的补跑要在报告里标「延迟运行」
LATE_AFTER_S = 300
# cron 最多往后找一年，避免非法表达式把 tick 卡死
CRON_HORIZON_DAYS = 366


@dataclass(frozen=True)
class CronSpec:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]     # 0=周日 … 6=周六


def _cron_set(text: str, low: int, high: int) -> frozenset[int] | None:
    values: set[int] = set()
    for part in str(text or "").split(","):
        part = part.strip()
        if not part:
            return None
        step = 1
        if "/" in part:
            part, _, step_text = part.partition("/")
            try:
                step = int(step_text)
            except ValueError:
                return None
            if step <= 0:
                return None
        if part == "*":
            start, end = low, high
        elif "-" in part:
            left, _, right = part.partition("-")
            try:
                start, end = int(left), int(right)
            except ValueError:
                return None
        else:
            try:
                start = end = int(part)
            except ValueError:
                return None
        if start < low or end > high or start > end:
            return None
        values.update(range(start, end + 1, step))
    return frozenset(values) if values else None


def parse_cron(expr: str) -> CronSpec | None:
    """解析 5 段 cron；非法表达式返回 ``None``。

    日（DOM）和周（DOW）同时指定时按 **AND** 处理，比标准 cron 的 OR
    更符合「每周一和每月 1 号都要」的直觉歧义——本项目选择可预测。
    """
    parts = str(expr or "").split()
    if len(parts) != 5:
        return None
    minutes = _cron_set(parts[0], 0, 59)
    hours = _cron_set(parts[1], 0, 23)
    days = _cron_set(parts[2], 1, 31)
    months = _cron_set(parts[3], 1, 12)
    raw_weekdays = _cron_set(parts[4], 0, 7)
    if None in (minutes, hours, days, months, raw_weekdays):
        return None
    assert minutes and hours and days and months and raw_weekdays
    weekdays = frozenset(0 if item == 7 else item for item in raw_weekdays)
    return CronSpec(minutes, hours, days, months, weekdays)


def next_cron(spec: CronSpec, after: datetime) -> datetime | None:
    """从 ``after`` 之后找下一个匹配时间。"""
    moment = (after + timedelta(minutes=1)).replace(second=0, microsecond=0)
    day: date = moment.date()
    limit = day + timedelta(days=CRON_HORIZON_DAYS)
    while day <= limit:
        weekday = (day.weekday() + 1) % 7
        if day.month in spec.months and day.day in spec.days and weekday in spec.weekdays:
            for hour in sorted(spec.hours):
                for minute in sorted(spec.minutes):
                    candidate = datetime.combine(day, time(hour, minute))
                    if candidate >= moment:
                        return candidate
        day += timedelta(days=1)
    return None


def _at_time(day: date, at: str) -> datetime | None:
    try:
        hour, minute = (int(item) for item in at.split(":", 1))
    except (ValueError, TypeError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return datetime.combine(day, time(hour, minute))


def next_run_at(
    schedule: Schedule,
    now: datetime,
    last_run: datetime | None = None,
) -> datetime | None:
    """下一次应该运行的时间。

    返回的时间可能 **早于 now**：那是「已经到点但还没跑」，调用方按补跑
    策略处理，不要在这里偷偷跳过。
    """
    kind = (schedule.type or "daily").lower()
    if kind == "interval":
        every = parse_duration(schedule.every)
        if every <= 0:
            return None
        if last_run is None:
            return now
        return last_run + timedelta(seconds=every)

    if kind == "daily":
        candidate = _at_time(now.date(), schedule.at)
        if candidate is None:
            return None
        if last_run is not None and last_run >= candidate:
            return candidate + timedelta(days=1)
        return candidate

    if kind == "weekly":
        target = max(1, min(7, int(schedule.weekday))) - 1
        monday = now.date() - timedelta(days=now.weekday())
        candidate = _at_time(monday + timedelta(days=target), schedule.at)
        if candidate is None:
            return None
        if last_run is not None and last_run >= candidate:
            return candidate + timedelta(days=7)
        return candidate

    if kind == "cron":
        spec = parse_cron(schedule.cron)
        if spec is None:
            return None
        anchor = last_run if last_run is not None else now - timedelta(hours=CATCHUP_HOURS)
        return next_cron(spec, anchor)

    return None


def due_action(next_at: datetime | None, now: datetime) -> str:
    """``wait`` / ``run`` / ``missed``。"""
    if next_at is None:
        return "wait"
    if now < next_at:
        return "wait"
    if (now - next_at).total_seconds() > CATCHUP_HOURS * 3600:
        return "missed"
    return "run"


@dataclass
class _Due:
    task: Task
    state: AlertState
    late: bool


class Scheduler:
    """扫描任务目录，把到点的任务交给 ``runner``。

    ``runner`` 的签名是 ``(task, late) -> Any``。调度器不关心它返回
    job_id 还是直接同步执行——那是 ``UiService`` 的事。
    """

    def __init__(
        self,
        tasks_dir: str | Path,
        recipes_dir: str | Path,
        runner: Callable[[Task, bool], Any],
        *,
        runs_dir: str | Path,
        tick_s: float = 30.0,
        max_catchup: int = 3,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> None:
        self.tasks_dir = Path(tasks_dir)
        self.recipes_dir = Path(recipes_dir)
        self.runs_dir = Path(runs_dir)
        self.runner = runner
        self.tick_s = max(1.0, float(tick_s))
        self.max_catchup = max(1, int(max_catchup))
        self._now = now_fn
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._tick_lock = threading.Lock()
        self.last_tick = ""
        self.last_started: list[str] = []
        self.last_results: list[tuple[str, Any]] = []
        self.last_errors: list[str] = []

    # ── 线程 ────────────────────────────────────────
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="ack-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_s):
            try:
                self.tick()
            except Exception as exc:  # 调度线程不能因为一个任务挂掉
                self.last_errors = [f"{type(exc).__name__}: {exc}"]

    # ── 单次扫描 ────────────────────────────────────
    def tick(self, *, now: datetime | None = None) -> list[str]:
        """扫一遍任务目录，返回本次触发的任务 id。"""
        moment = now or self._now()
        with self._tick_lock:
            tasks, errors = load_tasks(self.tasks_dir, recipes_dir=self.recipes_dir)
            due: list[_Due] = []
            for task in tasks:
                if not task.enabled:
                    continue
                path = state_path(self.runs_dir, task.id)
                state = load_state(path, task_id=task.id)
                last = _parse_dt(state.last_run_at)
                next_at = next_run_at(task.schedule, moment, last)
                action = due_action(next_at, moment)
                if action == "missed":
                    state.missed += 1
                    state.last_run_at = moment.isoformat(timespec="seconds")
                    save_state(state, path)
                elif action == "run":
                    assert next_at is not None
                    late = (moment - next_at).total_seconds() > LATE_AFTER_S
                    due.append(_Due(task, state, late))

            started: list[str] = []
            results: list[tuple[str, Any]] = []
            for index, item in enumerate(due):
                if index >= self.max_catchup:
                    # 一次启动最多补跑 N 个，其余记为错过，避免关机后惊群
                    item.state.missed += 1
                    item.state.last_run_at = moment.isoformat(timespec="seconds")
                    save_state(item.state, state_path(self.runs_dir, item.task.id))
                    continue
                try:
                    result = self.runner(item.task, item.late)
                except Exception as exc:
                    errors.append(f"{item.task.id}: {type(exc).__name__}: {exc}")
                    continue
                item.state.last_run_at = moment.isoformat(timespec="seconds")
                item.state.last_late = item.late
                save_state(item.state, state_path(self.runs_dir, item.task.id))
                started.append(item.task.id)
                results.append((item.task.id, result))

            self.last_tick = moment.isoformat(timespec="seconds")
            self.last_started = started
            self.last_results = results
            self.last_errors = errors
            return started

    # ── 状态 ────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        tasks, errors = load_tasks(self.tasks_dir, recipes_dir=self.recipes_dir)
        now = self._now()
        upcoming: list[tuple[datetime, str]] = []
        for task in tasks:
            if not task.enabled:
                continue
            state = load_state(state_path(self.runs_dir, task.id), task_id=task.id)
            next_at = next_run_at(task.schedule, now, _parse_dt(state.last_run_at))
            if next_at is not None:
                upcoming.append((next_at, task.id))
        upcoming.sort()
        return {
            "running": self.running,
            "tick_seconds": self.tick_s,
            "last_tick": self.last_tick,
            "last_started": list(self.last_started),
            "errors": list(errors) + list(self.last_errors),
            "next": [
                {"at": moment.isoformat(timespec="seconds"), "task_id": task_id}
                for moment, task_id in upcoming[:5]
            ],
        }


def _parse_dt(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
