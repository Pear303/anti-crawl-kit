"""数据出口：把抽到的记录导成能直接用的文件。

支持四种出口，全部零新增依赖：

- ``csv``：UTF-8 BOM，Excel 双击就能打开
- ``jsonl``：每行一条，方便喂给下游脚本
- ``sqlite``：动态建表，按批次幂等写入
- ``webhook``：POST 给外部系统，失败不影响任务

另带一个字段级 ``diff_records``：同一个任务两次抓取之间，哪些记录新增、
删除、哪些字段变了。这是「数据可比」的最小实现。
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import time
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .tasks import OutputConfig, export_columns


@dataclass(frozen=True)
class ExportResult:
    format: str
    ok: bool
    path: str = ""
    count: int = 0
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "ok": bool(self.ok),
            "path": self.path,
            "count": int(self.count),
            "detail": self.detail,
        }


def _safe_base(base_dir: str | Path) -> Path:
    return Path(base_dir).resolve()


def _resolve_inside(base: Path, relative: str) -> Path:
    """相对路径解析，越界直接抛 ``PermissionError``。"""
    target = (base / relative).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise PermissionError(f"导出路径越界：{relative}") from exc
    return target


def _unique_path(folder: Path, stem: str, suffix: str) -> Path:
    candidate = folder / f"{stem}{suffix}"
    index = 1
    while candidate.exists():
        index += 1
        candidate = folder / f"{stem}-{index}{suffix}"
    return candidate


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, default=str)


def _records(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [dict(item) for item in records if isinstance(item, Mapping)]


def records_from_report(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """从落盘报告里取记录列表。

    主路径是 ``steps[*].output.items``（``extract_html`` / ``browser_extract``
    都输出这个键）；顶层 ``items`` 作为兜底，兼容手工构造的报告。
    """
    steps = data.get("steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, Mapping):
                continue
            output = step.get("output")
            if not isinstance(output, Mapping):
                continue
            items = output.get("items")
            if isinstance(items, list):
                return [dict(item) for item in items if isinstance(item, Mapping)]
    items = data.get("items")
    if isinstance(items, list):
        return [dict(item) for item in items if isinstance(item, Mapping)]
    return []


def export_csv(
    records: list[dict[str, Any]], target: Path
) -> ExportResult:
    columns = export_columns(records)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for record in records:
            writer.writerow({name: _cell(record.get(name)) for name in columns})
    return ExportResult("csv", True, str(target), len(records), f"{len(columns)} 列")


def export_jsonl(records: list[dict[str, Any]], target: Path) -> ExportResult:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return ExportResult("jsonl", True, str(target), len(records))


def _column_name(name: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_]+", "_", str(name)).strip("_") or "field"
    return ("c_" + cleaned)[:64]


def export_sqlite(
    records: list[dict[str, Any]],
    target: Path,
    *,
    task_id: str,
    batch: str,
) -> ExportResult:
    """写 SQLite。表名按任务区分，``_batch`` 列保证同一批次重复导入幂等。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    table = "records_" + re.sub(r"[^0-9A-Za-z_]+", "_", task_id)[:40]
    columns = export_columns(records)
    names = [_column_name(name) for name in columns]
    # 两个不同字段清洗后可能撞名，加序号去重
    seen: dict[str, int] = {}
    for index, name in enumerate(names):
        if name in seen:
            seen[name] += 1
            names[index] = f"{name}_{seen[name]}"
        else:
            seen[name] = 0

    with sqlite3.connect(target) as conn:
        cursor = conn.cursor()
        cursor.execute(
            f'CREATE TABLE IF NOT EXISTS {table} (_batch TEXT NOT NULL, _task TEXT NOT NULL, '
            f'_exported_at TEXT NOT NULL)'
        )
        existing = {str(row[1]) for row in cursor.execute(f"PRAGMA table_info({table})")}
        for name in names:
            if name not in existing:
                cursor.execute(f"ALTER TABLE {table} ADD COLUMN {name} TEXT")
        # 同一批次重跑时先清掉旧行，保证幂等；不同批次继续累积
        cursor.execute(
            f"DELETE FROM {table} WHERE _batch = ? AND _task = ?",
            (batch, task_id),
        )
        placeholders = ", ".join("?" for _ in range(3 + len(names)))
        sql = (
            f"INSERT INTO {table} (_batch, _task, _exported_at, "
            + ", ".join(names)
            + f") VALUES ({placeholders})"
        )
        cursor.executemany(
            sql,
            [
                [batch, task_id, batch, *(_cell(record.get(name)) for name in columns)]
                for record in records
            ],
        )
        conn.commit()
    return ExportResult("sqlite", True, str(target), len(records), f"表 {table}")


def _retryable_status(code: int) -> bool:
    """5xx 与 429 值得重试；其余 4xx 说明请求本身有问题，重试只会更糟。"""
    return code >= 500 or code == 429


def export_webhook(
    records: list[dict[str, Any]],
    url: str,
    *,
    task_id: str,
    timeout: float = 10.0,
    retries: int = 3,
    backoff: float = 0.5,
) -> ExportResult:
    """POST 给外部系统，失败按指数退避重试。

    只重试网络错误、5xx 与 429；4xx（除 429）立刻返回，避免把「地址写错了」
    变成一次 8 秒的等待。最终失败仍只记一条导出结果，不抛异常。
    """
    body = json.dumps(
        {"task_id": task_id, "count": len(records), "items": records},
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "anti-crawl-kit/0.17",
        },
    )
    attempts = max(0, int(retries)) + 1
    pause = max(0.0, float(backoff))
    detail = ""
    for attempt in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if 200 <= response.status < 300:
                    note = f"HTTP {response.status}"
                    if attempt > 1:
                        note += f"（第 {attempt} 次成功）"
                    return ExportResult("webhook", True, url, len(records), note)
                detail = f"HTTP {response.status}"
        except urllib.error.HTTPError as exc:
            detail = f"HTTP {exc.code}"
            if not _retryable_status(exc.code):
                return ExportResult("webhook", False, url, len(records), detail)
        except Exception as exc:
            detail = repr(exc)[:160]
        if attempt < attempts and pause > 0:
            time.sleep(pause * (2 ** (attempt - 1)))
    suffix = f"（{attempts} 次尝试）" if attempts > 1 else ""
    return ExportResult("webhook", False, url, len(records), detail + suffix)


def export_records(
    records: Iterable[Mapping[str, Any]],
    *,
    task_id: str,
    config: OutputConfig,
    base_dir: str | Path,
    at: datetime | None = None,
) -> list[ExportResult]:
    """按配置导出。单个格式失败不阻止其它格式。"""
    items = _records(records)
    moment = at or datetime.now()
    stamp = moment.strftime("%Y%m%d-%H%M%S")
    batch = moment.isoformat(timespec="seconds")
    base = _safe_base(base_dir)
    results: list[ExportResult] = []

    for fmt in config.formats:
        try:
            if fmt == "csv":
                target = _unique_path(
                    _resolve_inside(base, config.dir), f"{task_id}-{stamp}", ".csv"
                )
                results.append(export_csv(items, target))
            elif fmt == "jsonl":
                target = _unique_path(
                    _resolve_inside(base, config.dir), f"{task_id}-{stamp}", ".jsonl"
                )
                results.append(export_jsonl(items, target))
            elif fmt == "sqlite":
                target = _resolve_inside(base, config.sqlite)
                results.append(export_sqlite(items, target, task_id=task_id, batch=batch))
            elif fmt == "webhook":
                results.append(
                    export_webhook(
                        items,
                        config.webhook,
                        task_id=task_id,
                        retries=config.webhook_retries,
                        backoff=config.webhook_backoff_s,
                    )
                )
            else:
                results.append(ExportResult(fmt, False, detail="未知格式"))
        except (OSError, PermissionError, sqlite3.Error) as exc:
            results.append(ExportResult(fmt, False, detail=f"{type(exc).__name__}: {exc}"))
    return results


def _index(records: Sequence[Mapping[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    """按主键建索引；缺主键时用序号，重复主键追加后缀避免覆盖。"""
    indexed: dict[str, dict[str, Any]] = {}
    for position, record in enumerate(records):
        value = record.get(key)
        identity = str(value) if value is not None and str(value).strip() else f"#{position}"
        if identity in indexed:
            identity = f"{identity}#{position}"
        indexed[identity] = dict(record)
    return indexed


def diff_records(
    before: Iterable[Mapping[str, Any]],
    after: Iterable[Mapping[str, Any]],
    *,
    key: str = "id",
    limit: int = 200,
) -> dict[str, Any]:
    """字段级 diff：新增、删除、字段变化。

    以 ``key`` 为身份，没有这个字段时退化为「第几条」。返回的列表有上限，
    但计数是全量的——页面上先给结论，再给样本。
    """
    old = _index(_records(before), key)
    new = _index(_records(after), key)
    added = [new[item] for item in new.keys() - old.keys()]
    removed = [old[item] for item in old.keys() - new.keys()]
    changed: list[dict[str, Any]] = []
    for identity in old.keys() & new.keys():
        left, right = old[identity], new[identity]
        fields: dict[str, dict[str, Any]] = {}
        for name in set(left) | set(right):
            if left.get(name) != right.get(name):
                fields[str(name)] = {
                    "before": left.get(name),
                    "after": right.get(name),
                }
        if fields:
            changed.append({"key": identity, "fields": fields})
    return {
        "key": key,
        "added": len(added),
        "removed": len(removed),
        "changed": len(changed),
        "items": {
            "added": added[:limit],
            "removed": removed[:limit],
            "changed": changed[:limit],
        },
    }
