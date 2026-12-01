"""任务定义：配方 + 节奏 + 守卫 + 告警 + 数据出口。

任务不是「再写一份配方」，而是给已有配方加一层运营语义：

- 什么时候跑（``schedule``）
- 跑完怎么判断好坏（``guard``）
- 坏了通知谁（``alerts``）
- 数据导到哪里（``outputs``）

配方仍然负责「怎么抓」，任务只负责「什么时候抓、抓完算不算好」。
这样同一个配方可以被多个任务复用，改抓取逻辑不用动调度配置。
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}$")
_SCHEDULE_TYPES = {"interval", "daily", "weekly", "cron"}
_OUTPUT_FORMATS = {"csv", "jsonl", "sqlite", "webhook"}
_CHANNELS = {"console", "desktop", "webhook", "sound"}

# 单个任务最多导出这么多字段列，防止把页面上的垃圾字段全铺进 SQLite
_MAX_COLUMNS = 200

class TaskError(ValueError):
    """任务定义不合法。"""


def _clean_text(value: Any, limit: int = 120) -> str:
    return str(value or "").strip()[:limit]


def _parse_hhmm(text: str) -> tuple[int, int] | None:
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", (text or "").strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


@dataclass(frozen=True)
class Schedule:
    """运行节奏。预设优先，cron 只作为高级选项。"""

    type: str = "daily"              # interval / daily / weekly / cron
    every: str = ""                  # type=interval，例如 6h / 30m / 90s
    at: str = "09:00"                # type=daily/weekly
    weekday: int = 1                 # type=weekly，1=周一 … 7=周日
    tz: str = "Asia/Shanghai"
    cron: str = ""                   # type=cron，5 段表达式

    def validate(self) -> list[str]:
        issues: list[str] = []
        if self.type not in _SCHEDULE_TYPES:
            issues.append(f"schedule.type 必须是 {'/'.join(sorted(_SCHEDULE_TYPES))}")
            return issues
        if self.type == "interval":
            if parse_duration(self.every) <= 0:
                issues.append("schedule.every 需要是可解析的正时长，例如 6h / 30m")
        elif self.type in ("daily", "weekly"):
            if _parse_hhmm(self.at) is None:
                issues.append("schedule.at 需要是 HH:MM")
            if self.type == "weekly" and not 1 <= int(self.weekday) <= 7:
                issues.append("schedule.weekday 需要是 1-7（1=周一）")
        elif self.type == "cron":
            if len(self.cron.split()) != 5:
                issues.append("schedule.cron 需要 5 段（分 时 日 月 周）")
        return issues

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"type": self.type}
        if self.type == "interval":
            data["every"] = self.every
        elif self.type in ("daily", "weekly"):
            data["at"] = self.at
            if self.type == "weekly":
                data["weekday"] = self.weekday
        elif self.type == "cron":
            data["cron"] = self.cron
        if self.tz:
            data["tz"] = self.tz
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> Schedule:
        raw = dict(data or {})
        return cls(
            type=_clean_text(raw.get("type") or "daily", 20).lower(),
            every=_clean_text(raw.get("every"), 20),
            at=_clean_text(raw.get("at") or "09:00", 10),
            weekday=int(raw.get("weekday") or 1),
            tz=_clean_text(raw.get("tz") or "Asia/Shanghai", 60),
            cron=_clean_text(raw.get("cron"), 120),
        )


@dataclass(frozen=True)
class GuardConfig:
    """四道门的阈值。0 表示「不启用这一项」。"""

    min_count: int = 0
    baseline_window: int = 5
    drop_threshold: float = 0.3
    quality: bool = True
    max_duration_s: int = 300

    def validate(self) -> list[str]:
        issues: list[str] = []
        if int(self.min_count) < 0:
            issues.append("guard.min_count 不能为负")
        if int(self.baseline_window) < 1:
            issues.append("guard.baseline_window 至少为 1")
        if not 0 <= float(self.drop_threshold) < 1:
            issues.append("guard.drop_threshold 需要在 [0, 1) 之间")
        if int(self.max_duration_s) <= 0:
            issues.append("guard.max_duration_s 需要是正数")
        return issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "min_count": int(self.min_count),
            "baseline_window": int(self.baseline_window),
            "drop_threshold": float(self.drop_threshold),
            "quality": bool(self.quality),
            "max_duration_s": int(self.max_duration_s),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> GuardConfig:
        raw = dict(data or {})
        return cls(
            min_count=int(raw.get("min_count") or 0),
            baseline_window=int(raw.get("baseline_window") or 5),
            drop_threshold=float(raw.get("drop_threshold", 0.3)),
            quality=bool(raw.get("quality", True)),
            max_duration_s=int(raw.get("max_duration_s") or 300),
        )


@dataclass(frozen=True)
class AlertConfig:
    channels: tuple[str, ...] = ("console",)
    webhook: str = ""
    cooldown_hours: float = 24.0

    def validate(self) -> list[str]:
        issues: list[str] = []
        unknown = [item for item in self.channels if item not in _CHANNELS]
        if unknown:
            issues.append(f"alerts.channels 含未知通道：{', '.join(unknown)}")
        if float(self.cooldown_hours) < 0:
            issues.append("alerts.cooldown_hours 不能为负")
        if self.webhook and urlparse(self.webhook).scheme not in ("http", "https"):
            issues.append("alerts.webhook 只支持 http/https")
        return issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "channels": list(self.channels),
            "webhook": self.webhook,
            "cooldown_hours": float(self.cooldown_hours),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> AlertConfig:
        raw = dict(data or {})
        channels = raw.get("channels")
        if isinstance(channels, str):
            channels = [channels]
        return cls(
            channels=tuple(_clean_text(item, 20).lower() for item in (channels or ["console"])),
            webhook=_clean_text(raw.get("webhook"), 500),
            cooldown_hours=float(raw.get("cooldown_hours", 24) or 0),
        )


@dataclass(frozen=True)
class OutputConfig:
    """数据出口。空 formats 表示只落报告，不导出。"""

    formats: tuple[str, ...] = ()
    dir: str = "exports"
    sqlite: str = "exports/data.db"
    webhook: str = ""
    key: str = "id"                  # 字段级 diff 的主键字段
    webhook_retries: int = 3         # 只对网络错误 / 5xx / 429 重试
    webhook_backoff_s: float = 0.5   # 指数退避的基数

    def validate(self) -> list[str]:
        issues: list[str] = []
        unknown = [item for item in self.formats if item not in _OUTPUT_FORMATS]
        if unknown:
            issues.append(f"outputs.formats 含未知格式：{', '.join(unknown)}")
        if "webhook" in self.formats and not self.webhook:
            issues.append("outputs.formats 含 webhook 时必须配置 outputs.webhook")
        if self.webhook and urlparse(self.webhook).scheme not in ("http", "https"):
            issues.append("outputs.webhook 只支持 http/https")
        if not 0 <= int(self.webhook_retries) <= 10:
            issues.append("outputs.webhook_retries 需要在 0-10 之间")
        if not 0 <= float(self.webhook_backoff_s) <= 30:
            issues.append("outputs.webhook_backoff_s 需要在 0-30 秒之间")
        return issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "formats": list(self.formats),
            "dir": self.dir,
            "sqlite": self.sqlite,
            "webhook": self.webhook,
            "key": self.key,
            "webhook_retries": int(self.webhook_retries),
            "webhook_backoff_s": float(self.webhook_backoff_s),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> OutputConfig:
        raw = dict(data or {})
        formats = raw.get("formats")
        if isinstance(formats, str):
            formats = [formats]
        return cls(
            formats=tuple(_clean_text(item, 20).lower() for item in (formats or [])),
            dir=_clean_text(raw.get("dir") or "exports", 120),
            sqlite=_clean_text(raw.get("sqlite") or "exports/data.db", 200),
            webhook=_clean_text(raw.get("webhook"), 500),
            key=_clean_text(raw.get("key") or "id", 40),
            webhook_retries=int(raw.get("webhook_retries", 3) or 0),
            webhook_backoff_s=float(raw.get("webhook_backoff_s", 0.5) or 0),
        )


@dataclass(frozen=True)
class Task:
    id: str
    title: str = ""
    recipe: str = ""
    enabled: bool = True
    schedule: Schedule = field(default_factory=Schedule)
    guard: GuardConfig = field(default_factory=GuardConfig)
    alerts: AlertConfig = field(default_factory=AlertConfig)
    outputs: OutputConfig = field(default_factory=OutputConfig)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title or self.id,
            "recipe": self.recipe,
            "enabled": bool(self.enabled),
            "schedule": self.schedule.to_dict(),
            "guard": self.guard.to_dict(),
            "alerts": self.alerts.to_dict(),
            "outputs": self.outputs.to_dict(),
            "meta": dict(self.meta),
        }

    def with_enabled(self, enabled: bool) -> Task:
        return replace(self, enabled=bool(enabled))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Task:
        raw = dict(data or {})
        return cls(
            id=_clean_text(raw.get("id"), 200),
            title=_clean_text(raw.get("title"), 120),
            recipe=_clean_text(raw.get("recipe"), 200),
            enabled=bool(raw.get("enabled", True)),
            schedule=Schedule.from_dict(raw.get("schedule")),
            guard=GuardConfig.from_dict(raw.get("guard")),
            alerts=AlertConfig.from_dict(raw.get("alerts")),
            outputs=OutputConfig.from_dict(raw.get("outputs")),
            meta=dict(raw.get("meta") or {}),
        )


def parse_duration(text: str, *, default: int = 0) -> int:
    """把 ``6h`` / ``30m`` / ``90s`` / ``3600`` 解析成秒。

    非法输入返回 ``default``（默认 0），由调用方决定是报错还是跳过。
    """
    value = _clean_text(text, 20).lower().replace(" ", "")
    if not value:
        return default
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", value)
    if not match:
        return default
    number = float(match.group(1))
    unit = match.group(2) or "s"
    factor = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return max(0, int(round(number * factor)))


def _recipe_path(task: Task, recipes_dir: str | Path) -> Path:
    root = Path(recipes_dir).resolve()
    text = (task.recipe or "").strip()
    if not text:
        raise TaskError("recipe 不能为空")
    target = (root / text).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise TaskError("recipe 路径越界") from exc
    if not target.is_file():
        raise TaskError(f"recipe 不存在：{text}")
    return target


def validate_task(task: Task, recipes_dir: str | Path) -> list[str]:
    """返回所有问题；空列表表示可以落盘执行。"""
    issues: list[str] = []
    if not TASK_ID_RE.match(task.id or ""):
        issues.append("id 只能包含小写字母/数字/下划线/短横线，且不超过 60 个字符")
    issues.extend(task.schedule.validate())
    issues.extend(task.guard.validate())
    issues.extend(task.alerts.validate())
    issues.extend(task.outputs.validate())
    try:
        _recipe_path(task, recipes_dir)
    except TaskError as exc:
        issues.append(str(exc))
    return issues


def _yaml() -> Any:
    try:
        import yaml
    except ModuleNotFoundError as exc:  # pragma: no cover - 依赖缺失路径
        raise RuntimeError("任务文件需要 PyYAML：pip install 'anti-crawl-kit[config]'") from exc
    return yaml


def task_from_mapping(data: Mapping[str, Any], *, recipes_dir: str | Path | None = None) -> Task:
    task = Task.from_dict(data)
    if recipes_dir is not None:
        issues = validate_task(task, recipes_dir)
        if issues:
            raise TaskError("；".join(issues))
    return task


def load_task(path: str | Path) -> Task:
    """从单个 YAML 读任务；格式错误抛 ``TaskError``。"""
    source = Path(path)
    try:
        raw = _yaml().safe_load(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise TaskError(f"读取任务失败：{source.name}（{exc}）") from exc
    except Exception as exc:  # yaml.YAMLError 不是固定类型
        raise TaskError(f"解析任务失败：{source.name}（{exc}）") from exc
    if not isinstance(raw, Mapping):
        raise TaskError(f"任务文件必须是 YAML 对象：{source.name}")
    task = Task.from_dict(raw)
    if not task.id:
        task = replace(task, id=source.stem)
    return task


def find_task(task_id: str, tasks_dir: str | Path) -> Task:
    """按 id 找任务文件，找不到抛 ``FileNotFoundError``。"""
    if not TASK_ID_RE.match(task_id or ""):
        raise TaskError("任务 id 不合法")
    root = Path(tasks_dir)
    for name in (f"{task_id}.yaml", f"{task_id}.yml"):
        path = root / name
        if path.is_file():
            return load_task(path)
    raise FileNotFoundError(f"任务不存在：{task_id}")


def load_tasks(
    tasks_dir: str | Path,
    *,
    recipes_dir: str | Path | None = None,
) -> tuple[list[Task], list[str]]:
    """扫描任务目录。

    单个文件坏了不影响其它任务：坏文件进 ``errors``，好文件照常返回。
    这是调度器能长期跑下去的前提——一个手改错的 YAML 不该让全部任务停摆。
    """
    root = Path(tasks_dir)
    tasks: list[Task] = []
    errors: list[str] = []
    if not root.is_dir():
        return tasks, errors
    for path in sorted(root.glob("*.y*ml")):
        if path.suffix.lower() not in (".yaml", ".yml") or not path.is_file():
            continue
        try:
            task = load_task(path)
            if recipes_dir is not None:
                issues = validate_task(task, recipes_dir)
                if issues:
                    errors.append(f"{path.name}: {'；'.join(issues)}")
                    continue
            tasks.append(task)
        except TaskError as exc:
            errors.append(f"{path.name}: {exc}")
    tasks.sort(key=lambda item: item.id)
    return tasks, errors


def save_task(task: Task, tasks_dir: str | Path) -> Path:
    """原子写任务文件。先写 ``.tmp`` 再 ``os.replace``。"""
    root = Path(tasks_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{task.id}.yaml"
    text = _yaml().safe_dump(
        task.to_dict(), allow_unicode=True, sort_keys=False, default_flow_style=False
    )
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, target)
    return target


def delete_task(task_id: str, tasks_dir: str | Path) -> bool:
    """删除任务文件；返回是否真的删了。历史报告不删。"""
    if not TASK_ID_RE.match(task_id or ""):
        raise TaskError("任务 id 不合法")
    root = Path(tasks_dir)
    removed = False
    for name in (f"{task_id}.yaml", f"{task_id}.yml"):
        path = root / name
        if path.is_file():
            path.unlink()
            removed = True
    return removed


def export_columns(records: Sequence[Mapping[str, Any]], limit: int = _MAX_COLUMNS) -> list[str]:
    """按出现顺序收集字段名，限制列数，防止脏页面把表撑爆。"""
    columns: list[str] = []
    for record in records:
        for key in record:
            name = str(key)
            if name and name not in columns:
                columns.append(name)
                if len(columns) >= limit:
                    return columns
    return columns
