"""``ack-ui`` —— 本地 Web 控制台。

三块能力：

- **配方**：列配方、填参数、运行、看实时日志。
- **报告**：历史回看、最近两次退化对比。
- **向导**：打开目标页 → 点选列表项和字段 → 预览 → 存成配方（``/wizard``）。

关于点选
--------
早期版本在 docstring 里写着「刻意不做选择器点选」，因为当时定位是
「给 agent 用的库」，点选属于另一个产品。

产品化之后这个判断反转了：**点选恰恰是不会写 YAML 的人唯一能用的入口**。
而选择器候选生成、命中计数、覆盖率统计这些能力本来就已经在包里
（``adaptive_selector`` / ``pick``），缺的只是一层人可操作的界面。

安全边界（不变）：

- 默认只监听 ``127.0.0.1``。
- 配方路径必须落在 ``--recipes`` 目录内，报告只能读 ``--runs`` 目录。
- 日志经 ``redact_mapping`` 脱敏，避免把 cookie / token 打到页面上。
- 向导只操作你自己打开的页面，不绕过任何验证墙。

向导额外收紧了三条（``v0.16``）：

- 浏览器 profile 默认放 ``<runs 的同级>/.wizard_profile``，**不在** ``--runs`` 里，
  避免 ``/runs/`` 静态服务把 cookie 库读出去；``/runs/`` 本身也只放行 html/json。
- 探测默认拒绝 loopback / 私网 / 链路本地地址，防止被当成内网探针；
  确实要访问本机页面时加 ``--allow-private``（仅建议在完全可信的环境用）。
- 写接口要求 ``Content-Type: application/json``，并拒绝跨站 ``Origin``。

用法::

    ack-ui                          # http://127.0.0.1:8766
    ack-ui --headed                 # 浏览器有头运行
    ack-ui --channel msedge         # 用 Edge
    ack-ui --recipes examples/recipes --runs runs
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import queue
import re
import socket
import sys
import threading
import time
import uuid
import webbrowser
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

from .alerts import (
    AlertState,
    decide_alert,
    load_state,
    notify_alert,
    observe,
    recent_counts,
    save_state,
    state_path,
)
from .console import redact_mapping
from .data_out import diff_records, export_records, records_from_report
from .recipe import list_recipes, load_recipe, resume_recipe, run_recipe
from .report import detect_kind, load_json, render_html
from .report_diff import diff_reports
from .runs import AUTO_SKIP_STEMS, persist_run, slug
from .scheduler import Scheduler, next_run_at
from .task_guard import compute_baseline, extract_records, run_guards
from .tasks import Task, TaskError, find_task, load_tasks
from .tasks import save_task as write_task
from .ui_assets import DIFF_HTML, INDEX_HTML, TASKS_HTML, WIZARD_HTML

_FIRST_RUN = object()


class BrowserNotAvailable(RuntimeError):
    """浏览器依赖缺失或无法启动。HTTP 层转 503，让用户看到安装命令。"""


class WizardBusy(RuntimeError):
    """已有探测在跑。同一个 profile 不能并发启动两个浏览器，直接让前端稍后重试。"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_time(text: str) -> datetime | None:
    """解析 ``state.json`` 里的时间戳；坏值当成「没有上次运行」。"""
    try:
        return datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None


def _report_count(data: dict[str, Any]) -> int:
    """从落盘报告里取抽取条数。

    优先看步骤输出的 ``count``（向导生成的配方都有），否则退回 ``items`` 长度。
    """
    for step in data.get("steps") or []:
        if not isinstance(step, dict):
            continue
        output = step.get("output")
        if isinstance(output, dict) and "count" in output:
            try:
                return int(output.get("count") or 0)
            except (TypeError, ValueError):
                continue
    items = data.get("items")
    return len(items) if isinstance(items, list) else 0


def _safe_recipe_id(value: str) -> str:
    """把用户输入收敛成安全的配方 id，顺带防路径穿越。"""
    text = re.sub(r"[^a-z0-9_-]+", "_", (value or "").strip().lower()).strip("_")
    if not text:
        raise ValueError("recipe_id 不能为空，且只能包含字母/数字/下划线/短横线")
    return text[:60]


# 文件名白名单：单段、不以点开头、只允许字母数字和 . _ -，后缀 yaml/yml。
# 不允许 / \ : 是为了在 Windows 上拦住盘符和 UNC（``//host/share/x.yaml`` 会触发 SMB 连接）。
_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}\.(?:ya?ml)$", re.I)


def _safe_filename(value: str, default: str) -> str:
    """校验配方文件名；只接受当前目录下的单段文件名。

    先补后缀再校验，而不是先拼路径再 ``resolve()``——``resolve()`` 在 Windows 上
    会解析 UNC 路径，等于在拒绝之前先发起一次 SMB 连接。
    """
    text = (value or "").strip() or default
    if not text.lower().endswith((".yaml", ".yml")):
        text += ".yaml"
    if Path(text).name != text or not _FILENAME_RE.match(text):
        raise ValueError("配方文件名只能是 xxx.yaml（不能带目录、盘符或 UNC）")
    return text


def _is_private_address(host: str, port: int) -> bool:
    """判断主机是否落在内网/回环/链路本地。解析失败按「无法判定」放行。"""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return True
    return False


def _check_probe_url(url: str, *, allow_private: bool) -> None:
    """探测地址校验：只允许 http/https；默认拒绝内网地址。

    向导会用真实浏览器访问这个 URL，所以它天然是一个 SSRF 面。这里挡的是
    「直接填内网 IP」和「域名解析到内网」，重定向后的最终地址由调用方再查一次。
    """
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("只支持 http/https 地址")
    host = parsed.hostname or ""
    if not host:
        raise ValueError("地址缺少主机名")
    if allow_private:
        return
    default_port = 443 if parsed.scheme.lower() == "https" else 80
    if _is_private_address(host, parsed.port or default_port):
        raise PermissionError(
            f"拒绝访问内网地址: {host}（确需访问本机页面请启动时加 --allow-private）"
        )


@dataclass
class UiJob:
    id: str
    recipe_path: str
    recipe_id: str
    inputs: dict[str, Any] = field(default_factory=dict)
    with_browser: bool = False
    status: str = "queued"          # queued / running / needs_agent / done / failed
    created_at: str = field(default_factory=_now)
    started_at: str = ""
    finished_at: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str = ""
    task_id: str = ""
    late: bool = False
    guard: dict[str, Any] | None = None
    exports: list[dict[str, Any]] = field(default_factory=list)
    # 后处理（四道门 / 告警 / 导出）跑完才置 True；wait_jobs 靠它判断真正结束
    settled: bool = False
    _subscribers: list[queue.Queue] = field(default_factory=list, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class UiService:
    """控制台的业务层，和 HTTP 解耦，方便单独测试。"""

    def __init__(
        self,
        recipes_dir: str | Path,
        runs_dir: str | Path,
        *,
        tasks_dir: str | Path = "",
        headed: bool = False,
        channel: str = "",
        max_jobs: int = 30,
        wizard_timeout: int = 600,
        wizard_profile: str = "",
        allow_private: bool = False,
        tick_s: float = 30.0,
        enable_scheduler: bool = False,
    ) -> None:
        self.recipes_dir = Path(recipes_dir).resolve()
        self.runs_dir = Path(runs_dir).resolve()
        self.tasks_dir = Path(tasks_dir).resolve() if tasks_dir else Path("tasks").resolve()
        self.headed = headed
        self.channel = channel
        self._jobs: dict[str, UiJob] = {}
        self._lock = threading.Lock()
        self._max_jobs = max(1, max_jobs)
        self._http_client: Any = None
        # 向导会话：点选期间独占浏览器，空闲超时自动关闭
        self._picks: dict[str, Any] = {}
        self.wizard_timeout = max(60, int(wizard_timeout))
        self.allow_private = bool(allow_private)
        # profile 不能落在 --runs 里：/runs/ 会把目录下的文件原样返回，
        # 而 Chromium 的 profile 里有 cookie 库。放到 runs 的同级目录。
        self.wizard_profile = (
            str(Path(wizard_profile).resolve())
            if wizard_profile
            else str(self.runs_dir.parent / (self.runs_dir.name + ".wizard_profile"))
        )
        # 同一个 profile 不能并发 launch（Chromium 会抢锁），探测串行化。
        self._probe_lock = threading.Lock()
        # 过期会话必须有定时清扫：只靠请求触发的话，用户关掉标签页就永远不清。
        self._closed = threading.Event()
        self._sweeper = threading.Thread(
            target=self._sweep_picks, daemon=True, name="ack-wizard-sweeper"
        )
        self._sweeper.start()
        self.scheduler = Scheduler(
            self.tasks_dir,
            self.recipes_dir,
            self._run_scheduled,
            runs_dir=self.runs_dir,
            tick_s=tick_s,
        )
        if enable_scheduler:
            self.scheduler.start()

    # ── 配方 ──────────────────────────────────────────
    def recipes(self) -> list[dict[str, Any]]:
        rows = list_recipes(self.recipes_dir)
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            path = Path(row.get("path") or "")
            try:
                item["path"] = path.resolve().relative_to(self.recipes_dir).as_posix()
            except (ValueError, OSError):
                item["path"] = path.name
            out.append(item)
        return out

    def recipe_detail(self, ref: str) -> dict[str, Any]:
        path = self._resolve_recipe(ref)
        recipe = load_recipe(path)
        data = recipe.to_dict()
        # 统一回显相对路径，传 id 时也能拿到真实文件位置
        data["path"] = path.relative_to(self.recipes_dir).as_posix()
        return data

    def _resolve_recipe(self, ref: str) -> Path:
        """解析配方引用：先按相对路径，再按配方 id。

        ``/api/recipes`` 同时返回 ``id`` 和 ``path``，前端如果只传 ``id``，
        这里也能找到对应文件，避免直接 404。
        """
        if not ref:
            raise FileNotFoundError("缺少 recipe 路径")
        target = (self.recipes_dir / ref).resolve()
        try:
            target.relative_to(self.recipes_dir)
        except ValueError as exc:
            raise PermissionError("配方路径越界") from exc
        if target.is_file():
            return target
        for row in list_recipes(self.recipes_dir):
            if row.get("valid") and row.get("id") == ref:
                return Path(row["path"]).resolve()
        raise FileNotFoundError(f"配方不存在: {ref}")

    # ── 报告 ──────────────────────────────────────────
    def runs(self) -> list[dict[str, Any]]:
        """历史报告：每个目录只列最新一份，避免 latest 和时间戳重复。"""
        if not self.runs_dir.is_dir():
            return []
        files = [
            path
            for path in self.runs_dir.rglob("*.html")
            if path.is_file() and path.name.lower() not in {"index.html", "report.html"}
        ]
        groups: dict[Path, list[Path]] = {}
        for path in files:
            groups.setdefault(path.parent, []).append(path)

        # 每个目录只留一份：有 latest.html 就优先用它，否则用最新的时间戳报告。
        # 不能只按 mtime 排序：Windows 的 mtime 精度可能让 latest 和时间戳打平。
        chosen: list[Path] = []
        for parent, members in groups.items():
            latest = parent / "latest.html"
            if latest.is_file():
                chosen.append(latest)
            else:
                chosen.append(max(members, key=lambda path: path.stat().st_mtime))
        chosen.sort(key=lambda path: path.stat().st_mtime, reverse=True)

        rows = []
        for path in chosen[:60]:
            parent = path.parent
            try:
                rel = path.relative_to(self.runs_dir).as_posix()
            except ValueError:
                continue
            if parent == self.runs_dir:
                name = path.stem
                kind = "runs"
                count = 0
                folder = ""
            else:
                name = parent.name
                kind = "recipe" if (parent / "latest.json").is_file() else name
                # 份数以 JSON 为准，和 history 口径一致；latest 是副本不算
                count = len(
                    [
                        item
                        for item in parent.glob("*.json")
                        if item.is_file() and item.stem.lower() not in AUTO_SKIP_STEMS
                    ]
                )
                folder = parent.relative_to(self.runs_dir).as_posix()
            rows.append(
                {
                    "name": name,
                    "kind": kind,
                    "url": "/runs/" + quote(rel, safe="/"),
                    "count": count,
                    "folder": folder,
                }
            )
        return rows

    def history(self, folder: str) -> dict[str, Any]:
        """某个配方目录的历史报告，以及最近两次的对比。

        ``folder`` 是相对 ``runs_dir`` 的路径。越界抛 ``PermissionError``，
        不存在抛 ``FileNotFoundError``，由 HTTP 层转成 403 / 404。
        """
        target = (self.runs_dir / folder).resolve()
        try:
            target.relative_to(self.runs_dir)
        except ValueError as exc:
            raise PermissionError("报告目录越界") from exc
        if not target.is_dir():
            raise FileNotFoundError(f"报告目录不存在: {folder}")

        files = [
            path
            for path in target.glob("*.json")
            if path.is_file() and path.stem.lower() not in AUTO_SKIP_STEMS
        ]
        files.sort(key=lambda path: (path.stat().st_mtime, path.stem), reverse=True)

        history: list[dict[str, Any]] = []
        for path in files[:50]:
            try:
                data = load_json(path)
                rel = path.relative_to(self.runs_dir).as_posix()
            except (OSError, ValueError):
                continue
            history.append(
                {
                    "path": rel,
                    "stem": path.stem,
                    "url": (
                        "/runs/" + quote(rel[:-5] + ".html", safe="/")
                        if (self.runs_dir / (rel[:-5] + ".html")).is_file()
                        else ""
                    ),
                    "finished_at": str(
                        data.get("finished_at") or data.get("started_at") or ""
                    ),
                    "status": str(data.get("status") or data.get("verdict") or ""),
                    "kind": detect_kind(data),
                }
            )

        current = history[0] if history else None
        baseline = history[1] if len(history) > 1 else None
        diff = None
        if current and baseline and current["kind"] == baseline["kind"]:
            try:
                diff = diff_reports(
                    load_json(self.runs_dir / current["path"]),
                    load_json(self.runs_dir / baseline["path"]),
                    current["kind"],
                )
            except (OSError, ValueError):
                diff = None

        return {
            "folder": folder,
            "history": history,
            "current": current,
            "baseline": baseline,
            "diff": diff,
        }

    def _persist_job(self, job: UiJob, status: str) -> dict[str, Path] | None:
        """把终态作业写成 runs/<recipe>/<时间戳>.json|html 和 latest 副本。

        落盘失败只告警，不能把已经跑完的作业改成失败。
        ``status`` 由调用方传入，这样作业的终态可以在落盘完成后才对
        ``snapshot`` 可见，避免页面看到 done 却找不到报告。

        返回落盘路径，供任务门禁排除「本次报告」再算基线。
        """
        if job.result is None or status not in ("done", "failed"):
            return None
        try:
            return persist_run(
                job.result,
                self.runs_dir,
                # 任务报告与 state.json 必须同目录：基线、任务详情、导出都按 task_id 找
                job.task_id or job.recipe_id or job.recipe_path,
                extra={
                    "ui": {
                        "job_id": job.id,
                        "recipe_path": job.recipe_path,
                        "inputs": redact_mapping(job.inputs),
                        "with_browser": job.with_browser,
                        "persisted_at": _now(),
                    }
                },
            )
        except Exception as exc:  # 落盘是附加能力，失败不影响作业结果
            print(
                f"[WARN] 报告落盘失败: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            return None

    # ── 任务（调度 / 四道门 / 数据出口）──────────────
    def _run_scheduled(self, task: Task, late: bool) -> str:
        """调度器回调：和「立即运行」走同一条执行路径。"""
        return self.start_task(task.id, late=late)

    def start_task(self, task_id: str, *, late: bool = False) -> str:
        task = find_task(task_id, self.tasks_dir)
        if not task.enabled:
            raise ValueError(f"任务已停用：{task_id}")
        return self.start(task.recipe, {}, task_id=task.id, late=late)

    def tasks(self) -> list[dict[str, Any]]:
        """任务列表：首页状态灯的唯一数据源。"""
        items, errors = load_tasks(self.tasks_dir, recipes_dir=self.recipes_dir)
        rows: list[dict[str, Any]] = []
        now = datetime.now()
        for task in items:
            state = load_state(state_path(self.runs_dir, task.id), task_id=task.id)
            next_at = None
            if task.enabled:
                next_at = next_run_at(task.schedule, now, _parse_time(state.last_run_at))
            rows.append(
                {
                    "id": task.id,
                    "title": task.title or task.id,
                    "recipe": task.recipe,
                    "enabled": task.enabled,
                    "health": state.health if state.last_run_at else "pending",
                    "never_run": not state.last_run_at,
                    "last_run_at": state.last_run_at,
                    "last_count": state.last_count,
                    "baseline_count": state.baseline_count,
                    "consecutive_failures": state.consecutive_failures,
                    "last_alert_at": state.last_alert_at,
                    "missed": state.missed,
                    "next_run_at": next_at.isoformat(timespec="seconds") if next_at else "",
                    "schedule": task.schedule.to_dict(),
                    "last_exports": list(state.last_exports),
                }
            )
        if errors:
            # 坏掉的任务文件也要让人看见，而不是静默消失
            for message in errors:
                rows.append(
                    {
                        "id": "",
                        "title": message,
                        "health": "broken",
                        "enabled": False,
                        "error": message,
                    }
                )
        return rows

    def task_state(self, task_id: str) -> dict[str, Any]:
        """任务详情：四道门逐条 + 最近几次运行。"""
        task = find_task(task_id, self.tasks_dir)
        state = load_state(state_path(self.runs_dir, task.id), task_id=task.id)
        return {
            "task": task.to_dict(),
            "state": state.to_dict(),
            "recent": self._recent_task_runs(task.id),
            "scheduler": self.scheduler.status(),
        }

    def _report_files(self, task_id: str) -> list[Path]:
        """``runs/<task>/`` 下的运行报告，新→旧，跳过 latest/state 等保留名。"""
        folder = self.runs_dir / slug(task_id)
        if not folder.is_dir():
            return []
        files = [
            path
            for path in folder.glob("*.json")
            if path.is_file() and path.stem.lower() not in AUTO_SKIP_STEMS
        ]
        files.sort(key=lambda path: (path.stat().st_mtime, path.stem), reverse=True)
        return files

    def task_diff(
        self,
        task_id: str,
        *,
        before: str = "",
        after: str = "",
        key: str = "",
    ) -> dict[str, Any]:
        """两次运行之间的字段级 diff。

        ``before`` / ``after`` 是报告文件名（不含后缀）；省略时取最近两份，
        ``after`` 是较新的那份。``key`` 省略时用任务的 ``outputs.key``。
        """
        task = find_task(task_id, self.tasks_dir)
        files = self._report_files(task.id)
        if len(files) < 2:
            raise ValueError("至少需要两次运行才能对比字段变化")
        by_stem = {path.stem: path for path in files}

        def pick(stem: str, fallback: int) -> Path:
            if not stem:
                return files[fallback]
            path = by_stem.get(stem)
            if path is None:
                raise ValueError(f"找不到这次运行：{stem}")
            return path

        after_path = pick(after, 0)
        before_path = pick(before, 1)
        before_records = records_from_report(load_json(before_path))
        after_records = records_from_report(load_json(after_path))
        diff_key = (key or task.outputs.key or "id").strip() or "id"
        diff = diff_records(before_records, after_records, key=diff_key)
        return {
            "task_id": task.id,
            "title": task.title or task.id,
            "key": diff_key,
            "before": {"stem": before_path.stem, "count": len(before_records)},
            "after": {"stem": after_path.stem, "count": len(after_records)},
            "added": diff["added"],
            "removed": diff["removed"],
            "changed": diff["changed"],
            "items": diff["items"],
            "runs": [
                {"stem": path.stem, "count": _report_count(load_json(path))}
                for path in files[:10]
            ],
        }

    def _recent_task_runs(self, task_id: str, limit: int = 6) -> list[dict[str, Any]]:
        files = self._report_files(task_id)
        rows: list[dict[str, Any]] = []
        for path in files[:limit]:
            try:
                data = load_json(path)
            except (OSError, ValueError):
                continue
            rel = path.relative_to(self.runs_dir).as_posix()
            rows.append(
                {
                    "at": path.stem,
                    "count": _report_count(data),
                    "status": str(data.get("status") or ""),
                    "url": "/runs/" + quote(rel[:-5] + ".html", safe="/"),
                }
            )
        return rows

    def save_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        """创建或更新任务。id 不允许路径穿越，recipe 必须存在。"""
        from .tasks import validate_task

        raw = dict(payload)
        if not str(raw.get("id") or "").strip():
            raise TaskError("任务缺少 id")
        task = Task.from_dict(raw)
        existing = self.tasks_dir / f"{task.id}.yaml"
        if "enabled" not in raw and existing.is_file():
            # 改阈值时不该顺手把停用的任务重新启用
            task = task.with_enabled(find_task(task.id, self.tasks_dir).enabled)
        issues = validate_task(task, self.recipes_dir)
        if issues:
            raise TaskError("；".join(issues))
        write_task(task, self.tasks_dir)
        return task.to_dict()

    def enable_task(self, task_id: str, enabled: bool) -> dict[str, Any]:
        task = find_task(task_id, self.tasks_dir)
        updated = task.with_enabled(enabled)
        write_task(updated, self.tasks_dir)
        return {"id": updated.id, "enabled": updated.enabled}

    def scheduler_status(self) -> dict[str, Any]:
        return self.scheduler.status()

    def start_scheduler(self) -> None:
        self.scheduler.start()

    def stop_scheduler(self) -> None:
        self.scheduler.stop()

    def wait_jobs(self, timeout: float = 0.0) -> bool:
        """等手上所有作业跑完；``timeout`` 秒内没等到返回 ``False``。

        ``ack-daemon --once`` 和测试用它确认调度触发的作业真的执行完，
        而不是「启动了」就当成功。
        """
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                busy = any(
                    job.status in ("queued", "running") or not job.settled
                    for job in self._jobs.values()
                )
            if not busy:
                return True
            if timeout > 0 and time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def _after_task_run(
        self,
        job: UiJob,
        run: Any,
        elapsed_s: float,
        *,
        exclude: dict[str, Path] | None = None,
    ) -> None:
        """作业结束后的运营层：四道门 → 告警 → 数据出口 → 状态落盘。

        这一段失败不能把已经跑完的作业改成失败，所以整体包在 try 里。
        """
        try:
            task = find_task(job.task_id, self.tasks_dir)
        except (TaskError, FileNotFoundError) as exc:
            print(
                f"[WARN] 任务已不存在，跳过后处理: {job.task_id}（{exc}）",
                file=sys.stderr,
            )
            return
        try:
            path = state_path(self.runs_dir, task.id)
            state = load_state(path, task_id=task.id)
            counts = recent_counts(
                self.runs_dir,
                task.id,
                task.guard.baseline_window,
                exclude=(exclude or {}).get("json"),
            )
            baseline = compute_baseline(counts, task.guard.baseline_window)
            current = run
            if current is None:
                current = SimpleNamespace(
                    status="failed",
                    error=job.error,
                    steps=[],
                    context={},
                    handoff=None,
                )
            records = extract_records(current)
            report = run_guards(
                task,
                current,
                baseline=baseline,
                baseline_len=state.baseline_len or None,
                elapsed_s=elapsed_s,
                records=records,
            )
            previous = AlertState.from_dict(state.to_dict())
            updated = observe(
                state, report, late=job.late, average_len=report.average_len
            )
            decision = decide_alert(
                previous, updated, cooldown_hours=task.alerts.cooldown_hours
            )
            detail = "runs/" + slug(task.id) + "/latest.html"
            if decision.send:
                results = notify_alert(
                    task, updated, kind=decision.kind, detail_path=detail
                )
                if any(item.ok for item in results):
                    updated.last_alert_at = _now()
            exports = export_records(
                records,
                task_id=task.id,
                config=task.outputs,
                base_dir=self.runs_dir / slug(task.id),
            )
            updated.last_exports = [item.to_dict() for item in exports]
            save_state(updated, path)
            job.guard = report.to_dict()
            job.exports = updated.last_exports
        except Exception as exc:  # 后处理失败只告警，不影响作业终态
            print(
                f"[WARN] 任务后处理失败: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )

    # ── 向导（点选建任务）────────────────────────────
    def wizard_probe(
        self,
        url: str,
        *,
        headless: bool = False,
        wait_ms: int = 1500,
    ) -> dict[str, Any]:
        """探测入口：先校验地址与并发，再把浏览器流程交给 ``_wizard_probe_locked``。"""
        target = (url or "").strip()
        _check_probe_url(target, allow_private=self.allow_private)
        # 同一个 profile 不能并发 launch，否则 Chromium 抢锁后只剩一条 500
        if not self._probe_lock.acquire(blocking=False):
            raise WizardBusy("已有一次探测在进行，请等浏览器窗口出现后再试")
        try:
            # 向导是单线流程：新探测开始前先关掉上一次的浏览器。
            # 同一 profile 上并发 launch 会抢 Chromium 的单实例锁，第二个必然失败。
            with self._lock:
                previous = list(self._picks.values())
                self._picks.clear()
            for old in previous:
                old.close()
            return self._wizard_probe_locked(target, headless=headless, wait_ms=wait_ms)
        finally:
            self._probe_lock.release()

    def _wizard_probe_locked(
        self, target: str, *, headless: bool, wait_ms: int
    ) -> dict[str, Any]:
        """打开目标页并做一次结构探测，返回候选列表项。

        这一步会开一个真实浏览器（默认有头），因为后续点选必须在真实 DOM 上做；
        iframe 嵌入会被站点的 ``X-Frame-Options`` 挡住，截图坐标又会随滚动错位。
        """
        from .page_shape import classify_page_shape
        from .pick import PickError, PickSession

        session = PickSession(
            headless=headless,
            channel=self.channel,
            profile=self.wizard_profile,
            timeout_s=self.wizard_timeout,
        )
        try:
            info = session.open(target, wait_ms=wait_ms)
            # 公网 URL 可能 302 到内网，最终地址必须再查一次；不合格就停止，
            # 不执行 inject / candidates，避免把内网内容读回前端。
            final_url = str(session.url or target)
            try:
                _check_probe_url(final_url, allow_private=self.allow_private)
            except PermissionError as exc:
                raise PickError(f"页面重定向到不允许的地址，已停止：{final_url}") from exc
            session.inject()
            html = str(info.get("html") or "")
            shape = classify_page_shape(html, status=200)
            session.shape = {
                "kind": shape.kind,
                "advice": shape.advice,
                "body_chars": len(html),
            }

            def _candidates(page: Any) -> Any:
                from .tools.dom_probe import CANDIDATE_JS

                return page.evaluate(CANDIDATE_JS)

            rows = session.call(_candidates, timeout=60) or []
            shot = self._wizard_shot(session)
        except RuntimeError as exc:
            session.close()
            message = str(exc)
            if "patchright" in message.lower() or "playwright" in message.lower():
                raise BrowserNotAvailable(
                    "浏览器未安装或无法启动。请运行: pip install 'anti-crawl-kit[browser]'"
                ) from exc
            raise
        except Exception:
            session.close()
            raise

        with self._lock:
            dropped = self._prune_picks_locked()
            self._picks[session.id] = session
        for old in dropped:
            old.close()

        return {
            "session_id": session.id,
            "url": session.url,
            "title": session.title,
            "shape": session.shape,
            "item_candidates": [
                {
                    "selector": str(row.get("selector") or ""),
                    "count": int(row.get("count") or 0),
                    "sample_text": str(row.get("sample") or ""),
                }
                for row in rows
                if isinstance(row, dict) and row.get("selector")
            ][:15],
            "shot": shot,
            "browser_visible": not headless,
        }

    def _wizard_shot(self, session: Any) -> str:
        """无头模式给一张截图；有头模式窗口就在眼前，截图没有意义。"""
        if not session.headless:
            return ""
        try:

            def _shot(page: Any) -> bytes:
                return bytes(page.screenshot(type="jpeg", quality=70))

            data = session.call(_shot, timeout=30)
            return "data:image/jpeg;base64," + base64.b64encode(data).decode()
        except Exception:
            return ""

    def wizard_state(self, sid: str) -> dict[str, Any]:
        session = self._require_pick(sid)
        data = session.state()
        snap = session.snapshot()
        selection = data.get("selection")
        data.update(
            {
                "item_selector": snap["item_selector"],
                "fields": snap["fields"],
                "shape": snap["shape"],
                "pending": selection if isinstance(selection, dict) else None,
            }
        )
        return data

    def wizard_mode(self, sid: str, mode: str) -> dict[str, Any]:
        session = self._require_pick(sid)
        if mode == "field" and not session.item_selector:
            raise ValueError("请先确认列表项，再进入字段点选")
        session.set_mode(mode, session.item_selector or None)
        return {"ok": True, "mode": mode}

    def wizard_confirm(self, sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        from .pick import PickError

        session = self._require_pick(sid)
        target = str(payload.get("target") or "")
        selector = str(payload.get("selector") or "")
        if target == "item":
            count = session.confirm_item(selector)
            return {
                "ok": True,
                "target": "item",
                "item_selector": session.item_selector,
                "item_count": count,
            }
        if target != "field":
            raise PickError("target 只能是 item 或 field")
        item = session.confirm_field(
            str(payload.get("name") or ""),
            selector,
            type=str(payload.get("type") or "text"),
            attr=str(payload.get("attr") or ""),
            multiple=bool(payload.get("multiple")),
        )
        return {"ok": True, "target": "field", "field": item.to_dict()}

    def wizard_verify(self, sid: str) -> dict[str, Any]:
        session = self._require_pick(sid)
        fields = session.measure_coverage()
        warnings: list[str] = []
        ok = True
        for item in fields:
            if item.hits <= 0:
                ok = False
                warnings.append(f"{item.name}: 单条记录内没有命中")
            elif item.coverage < 0.5:
                ok = False
                warnings.append(
                    f"{item.name}: 覆盖率 {item.coverage:.0%}，太低，建议换一个选择器"
                )
            elif item.coverage < 1.0:
                warnings.append(
                    f"{item.name}: 覆盖率 {item.coverage:.0%}，部分记录缺失"
                )
        return {
            "ok": ok,
            "fields": [item.to_dict() for item in fields],
            "warnings": warnings,
        }

    def wizard_preview(self, sid: str, limit: int = 10) -> dict[str, Any]:
        session = self._require_pick(sid)
        result = session.extract(limit=max(1, min(int(limit or 10), 100)))
        rows = result.get("items") or []
        return {"rows": rows, "total": int(result.get("total") or len(rows))}

    def wizard_save(self, sid: str, payload: dict[str, Any]) -> dict[str, Any]:
        """生成配方、试运行、通过后才落盘。

        不允许保存一个没验证过的配方——那等于把这个项目的价值主张
        （「不让它悄悄坏」）从第一步就违背掉。
        """
        from .pick import PickError, build_recipe_yaml
        from .recipe import Recipe, run_recipe, validate_recipe

        session = self._require_pick(sid)
        recipe_id = _safe_recipe_id(str(payload.get("recipe_id") or sid))
        title = str(payload.get("title") or recipe_id).strip() or recipe_id
        # 覆盖率不达标的字段不允许落盘：能跑出几条但每条都缺字段，
        # 正是这个项目要防的「悄悄坏」，不能从向导这一步就放进去。
        coverage = session.measure_coverage()
        bad = [item for item in coverage if item.hits <= 0 or item.coverage < 0.5]
        if bad:
            detail = "、".join(f"{item.name} {item.coverage:.0%}" for item in bad)
            raise PickError(f"字段覆盖率低于 50%，未保存：{detail}")
        filename = _safe_filename(
            str(payload.get("filename") or ""), f"{recipe_id}.yaml"
        )

        target = (self.recipes_dir / filename).resolve()
        try:
            target.relative_to(self.recipes_dir)
        except ValueError as exc:
            raise PermissionError("配方路径越界") from exc
        if target.exists() and not bool(payload.get("overwrite")):
            raise PickError(f"配方已存在：{target.name}（勾选覆盖后重试）")

        yaml_text = build_recipe_yaml(
            session, recipe_id, title, shape_kind=str(session.shape.get("kind") or "")
        )
        try:
            import yaml

            data = yaml.safe_load(yaml_text)
        except ModuleNotFoundError as exc:  # pragma: no cover - 依赖缺失路径
            raise RuntimeError(
                "生成配方需要 PyYAML：pip install 'anti-crawl-kit[config]'"
            ) from exc
        recipe = Recipe.from_dict(data or {})
        issues = validate_recipe(recipe)
        if issues:
            raise PickError("生成的配方校验失败：" + "；".join(issues))

        def _dry(page: Any) -> dict[str, Any]:
            http_client = None
            if any(step.uses.startswith("http_") for step in recipe.steps):
                http_client = self._client()
            return dict(
                run_recipe(
                    recipe,
                    inputs={"url": session.url},
                    page=page,
                    http_client=http_client,
                ).to_dict()
            )

        dry = dict(session.call(_dry, timeout=240))
        if dry.get("status") != "done":
            raise PickError(f"试运行失败，未保存：{dry.get('error') or '未知错误'}")
        extract_step = next(
            (step for step in dry.get("steps", []) if step.get("id") == "extract"), None
        )
        count = int(((extract_step or {}).get("output") or {}).get("count") or 0)
        if count <= 0:
            raise PickError("试运行返回 0 条，未保存")

        target.write_text(yaml_text, encoding="utf-8")
        return {
            "path": target.relative_to(self.recipes_dir).as_posix(),
            "yaml": yaml_text,
            "dry_run": {"ok": True, "count": count},
        }

    def wizard_close(self, sid: str) -> dict[str, Any]:
        with self._lock:
            session = self._picks.pop(sid, None)
        if session is not None:
            session.close()
        return {"ok": True, "closed": bool(session)}

    def _require_pick(self, sid: str) -> Any:
        with self._lock:
            session = self._picks.get(sid)
            if session is None:
                raise KeyError(f"会话不存在或已关闭: {sid}")
            if session.expired():
                self._picks.pop(sid, None)
                expired = True
            else:
                expired = False
        if expired:
            session.close()
            raise KeyError(f"会话已超时关闭: {sid}")
        return session

    def _prune_picks_locked(self) -> list[Any]:
        """清理超时和过多的向导会话。调用方必须已持有 self._lock。

        返回被摘掉的会话，由调用方在**释放锁之后**关闭——关闭要 join 浏览器线程，
        持锁 join 会把其它请求一起卡住。
        """
        dropped: list[Any] = []
        for sid, item in list(self._picks.items()):
            if item.expired():
                dropped.append(self._picks.pop(sid))
        overflow = len(self._picks) - 4
        if overflow > 0:
            # dict 保持插入顺序，从头淘汰的就是最早创建的那个
            for sid in list(self._picks)[:overflow]:
                dropped.append(self._picks.pop(sid))
        return dropped

    def _sweep_picks(self) -> None:
        """每 30 秒清理一次过期会话。daemon 线程，进程退出时自动结束。"""
        while not self._closed.wait(30):
            with self._lock:
                dropped = self._prune_picks_locked()
            for session in dropped:
                try:
                    session.close()
                except Exception:  # 清理失败不能拖垮控制台
                    pass

    # ── 作业 ──────────────────────────────────────────
    def start(
        self,
        ref: str,
        inputs: dict[str, Any] | None = None,
        with_browser: bool = False,
        *,
        task_id: str = "",
        late: bool = False,
    ) -> str:
        path = self._resolve_recipe(ref)
        recipe = load_recipe(path)
        job = UiJob(
            id=uuid.uuid4().hex[:10],
            # 作业里统一存相对路径，恢复执行时不受调用方传的是 id 还是 path 影响
            recipe_path=path.relative_to(self.recipes_dir).as_posix(),
            recipe_id=recipe.id,
            inputs=dict(inputs or {}),
            with_browser=bool(with_browser),
            task_id=task_id,
            late=bool(late),
        )
        with self._lock:
            self._jobs[job.id] = job
            self._prune_locked()
        threading.Thread(target=self._execute, args=(job,), daemon=True).start()
        return job.id

    def resume(self, job_id: str, value: Any) -> None:
        job = self.require(job_id)
        if job.status != "needs_agent":
            raise ValueError(f"当前状态不是 needs_agent: {job.status}")
        job.status = "running"
        threading.Thread(target=self._execute, args=(job, value), daemon=True).start()

    def _execute(self, job: UiJob, resume_value: Any = _FIRST_RUN) -> None:
        job.status = "running"
        job.started_at = _now()
        started = time.monotonic()
        run_obj: Any = None
        done_sent = {"value": False}

        def on_event(event: dict[str, Any]) -> None:
            if event.get("type") == "done":
                done_sent["value"] = True
            self._emit(job.id, event)

        final_status = "failed"
        try:
            recipe = load_recipe(self._resolve_recipe(job.recipe_path))
            need_browser = job.with_browser or any(
                step.uses.startswith("browser_") for step in recipe.steps
            )
            # 纯逻辑配方不应该因为没装 [http] 就失败；只有 http_* 步骤才建客户端
            need_http = any(step.uses.startswith("http_") for step in recipe.steps)
            http_client = self._client() if need_http else None
            context: Any = nullcontext(None)
            if need_browser:
                from .session import BrowserSession

                context = BrowserSession(
                    headless=not self.headed,
                    skip_version_check=True,
                    channel=self.channel or None,
                )
            with context as page:
                if resume_value is _FIRST_RUN:
                    run = run_recipe(
                        recipe,
                        inputs=job.inputs,
                        page=page,
                        http_client=http_client,
                        on_event=on_event,
                    )
                else:
                    run = resume_recipe(
                        job.result or {},
                        resume_value,
                        recipe=recipe,
                        page=page,
                        http_client=http_client,
                        on_event=on_event,
                    )
            run_obj = run
            job.result = redact_mapping(run.to_dict())
            final_status = run.status
            job.error = run.error
        except Exception as exc:  # 作业失败不拖垮控制台
            final_status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            if not done_sent["value"]:
                self._emit(job.id, {"type": "done", "status": "failed", "error": job.error})
        finally:
            job.finished_at = _now()
            # 先落盘再公开终态：前端看到 done 时 latest.* 一定已经写好
            paths = self._persist_job(job, final_status)
            job.status = final_status
            # 任务门禁与告警放在终态之后：通知可能要走 webhook/桌面，不能拖住状态查询
            try:
                if job.task_id:
                    self._after_task_run(
                        job,
                        run_obj,
                        time.monotonic() - started,
                        exclude=paths,
                    )
            finally:
                # 后处理结束才算「真正跑完」，wait_jobs / ack-daemon 依赖这个标记
                job.settled = True

    def _client(self) -> Any:
        if self._http_client is None:
            with self._lock:
                if self._http_client is None:
                    from .http import AntiRiskHttpClient

                    self._http_client = AntiRiskHttpClient(
                        "ui", timeout=30, max_retries=2
                    )
        return self._http_client

    def _emit(self, job_id: str, event: dict[str, Any]) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        payload = redact_mapping(dict(event))
        payload["at"] = _now()
        with job._lock:
            job.events.append(payload)
            subscribers = list(job._subscribers)
        for subscriber in subscribers:
            try:
                subscriber.put_nowait(payload)
            except queue.Full:
                pass

    def events(self, job_id: str, since: int = 0) -> list[dict[str, Any]]:
        job = self.require(job_id)
        with job._lock:
            return job.events[since:]

    def subscribe(self, job_id: str) -> queue.Queue:
        job = self.require(job_id)
        subscriber: queue.Queue = queue.Queue(maxsize=1000)
        with job._lock:
            job._subscribers.append(subscriber)
        return subscriber

    def unsubscribe(self, job_id: str, subscriber: queue.Queue) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        with job._lock:
            if subscriber in job._subscribers:
                job._subscribers.remove(subscriber)

    def require(self, job_id: str) -> UiJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"job 不存在: {job_id}")
        return job

    def snapshot(self, job_id: str) -> dict[str, Any]:
        job = self.require(job_id)
        return {
            "job_id": job.id,
            "recipe_id": job.recipe_id,
            "recipe_path": job.recipe_path,
            "status": job.status,
            "created_at": job.created_at,
            "started_at": job.started_at,
            "finished_at": job.finished_at,
            "error": job.error,
            "has_result": job.result is not None,
            "event_count": len(job.events),
            "task_id": job.task_id,
            "late": job.late,
            "settled": job.settled,
            "guard": job.guard,
            "exports": list(job.exports),
        }

    def recent_jobs(self, limit: int = 20, *, task_id: str = "") -> list[dict[str, Any]]:
        """最近的作业快照（新→旧）。给 ``ack-daemon --once`` 与测试用。"""
        with self._lock:
            jobs = [
                job
                for job in self._jobs.values()
                if not task_id or job.task_id == task_id
            ]
        jobs.sort(key=lambda job: job.created_at, reverse=True)
        return [self.snapshot(job.id) for job in jobs[: max(1, limit)]]

    def report_html(self, job_id: str) -> str:
        job = self.require(job_id)
        if job.result is None:
            raise ValueError("作业还没有结果")
        return render_html(job.result, kind="recipe", title=f"配方 · {job.recipe_id}")

    def _prune_locked(self) -> None:
        if len(self._jobs) <= self._max_jobs:
            return
        finished = [
            (job.finished_at, job_id)
            for job_id, job in self._jobs.items()
            if job.status in ("done", "failed")
        ]
        for _, job_id in sorted(finished)[: max(0, len(self._jobs) - self._max_jobs)]:
            self._jobs.pop(job_id, None)

    def close(self) -> None:
        self._closed.set()
        self.scheduler.stop()
        with self._lock:
            picks = list(self._picks.values())
            self._picks.clear()
        for session in picks:
            try:
                session.close()
            except Exception:  # 关闭失败不能阻止进程退出
                pass
        client = self._http_client
        if client is not None and hasattr(client, "close"):
            client.close()


# ── HTTP 层 ──────────────────────────────────────────


def make_handler(service: UiService):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ack-ui/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            # 默认不刷访问日志；排查时用 --verbose 打开。
            if getattr(self.server, "verbose", False):
                super().log_message(fmt, *args)

        # ── 响应工具 ──
        def _send(self, body: bytes, status: int, content_type: str) -> None:
            try:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                # 关标签页、取消轮询都会走到这里，不值得打一屏堆栈
                pass

        def _json(self, data: Any, status: int = 200) -> None:
            body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
            self._send(body, status, "application/json; charset=utf-8")

        def _text(self, text: str, status: int = 200) -> None:
            self._send(text.encode("utf-8"), status, "text/html; charset=utf-8")

        def _error(self, status: int, message: str) -> None:
            self._json({"error": message}, status)

        # ── GET ──
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    self._text(INDEX_HTML)
                elif path == "/wizard":
                    self._text(WIZARD_HTML)
                elif path == "/tasks":
                    self._text(TASKS_HTML)
                elif path == "/diff":
                    self._text(DIFF_HTML)
                elif path.startswith("/api/wizard/"):
                    self._handle_wizard_get(path)
                elif path == "/api/recipes":
                    self._json(service.recipes())
                elif path == "/api/recipes/detail":
                    self._json(service.recipe_detail((query.get("path") or [""])[0]))
                elif path == "/api/runs":
                    self._json(service.runs())
                elif path == "/api/runs/history":
                    self._json(service.history((query.get("dir") or [""])[0]))
                elif path == "/api/tasks":
                    self._json(service.tasks())
                elif path.startswith("/api/tasks/"):
                    self._handle_task_get(path, query)
                elif path == "/api/scheduler":
                    self._json(service.scheduler_status())
                elif path.startswith("/api/jobs/"):
                    self._handle_job(path)
                elif path.startswith("/runs/"):
                    self._serve_run(path)
                else:
                    self._error(404, "not found")
            except FileNotFoundError as exc:
                self._error(404, str(exc))
            except PermissionError as exc:
                self._error(403, str(exc))
            except ValueError as exc:
                self._error(400, str(exc))
            except KeyError as exc:
                self._error(404, str(exc))
            except Exception as exc:  # pragma: no cover - 兜底
                self._error(500, f"{type(exc).__name__}: {exc}")

        def _handle_wizard_get(self, path: str) -> None:
            """向导的 GET 只有轮询状态一种。"""
            parts = [item for item in path.strip("/").split("/") if item]
            if len(parts) < 4:
                self._error(404, "not found")
                return
            if parts[3] == "state":
                self._json(service.wizard_state(parts[2]))
            else:
                self._error(404, "not found")

        def _handle_task_get(self, path: str, query: dict[str, list[str]]) -> None:
            """任务的 GET：``/state`` 与 ``/diff``。"""
            parts = [item for item in path.strip("/").split("/") if item]
            if len(parts) != 4:
                self._error(404, "not found")
                return
            if parts[3] == "state":
                self._json(service.task_state(parts[2]))
            elif parts[3] == "diff":
                self._json(
                    service.task_diff(
                        parts[2],
                        before=(query.get("before") or [""])[0],
                        after=(query.get("after") or [""])[0],
                        key=(query.get("key") or [""])[0],
                    )
                )
            else:
                self._error(404, "not found")

        def _handle_task_post(self, path: str, data: dict[str, Any]) -> None:
            """任务的动作路由：``/api/tasks/<id>/run`` 与 ``/enable``。"""
            parts = [item for item in path.strip("/").split("/") if item]
            if len(parts) < 4:
                self._error(404, "not found")
                return
            task_id, action = parts[2], parts[3]
            if action == "run":
                job_id = service.start_task(task_id, late=bool(data.get("late")))
                self._json({"job_id": job_id})
            elif action == "enable":
                self._json(service.enable_task(task_id, bool(data.get("enabled", True))))
            else:
                self._error(404, "not found")

        def _handle_wizard_post(self, path: str, data: dict[str, Any]) -> None:
            """向导的动作路由，统一形如 /api/wizard/<sid>/<action>。"""
            parts = [item for item in path.strip("/").split("/") if item]
            if len(parts) < 4:
                self._error(404, "not found")
                return
            sid, action = parts[2], parts[3]
            if action == "mode":
                self._json(service.wizard_mode(sid, str(data.get("mode") or "off")))
            elif action == "confirm":
                self._json(service.wizard_confirm(sid, data))
            elif action == "verify":
                self._json(service.wizard_verify(sid))
            elif action == "preview":
                self._json(service.wizard_preview(sid, int(data.get("limit") or 10)))
            elif action == "save":
                self._json(service.wizard_save(sid, data))
            elif action == "close":
                self._json(service.wizard_close(sid))
            else:
                self._error(404, "not found")

        def _handle_job(self, path: str) -> None:
            parts = [item for item in path.strip("/").split("/") if item]
            job_id = parts[2] if len(parts) > 2 else ""
            action = parts[3] if len(parts) > 3 else ""
            if action == "events":
                self._sse(job_id)
            elif action == "report":
                self._text(service.report_html(job_id))
            else:
                self._json(service.snapshot(job_id))

        def _serve_run(self, path: str) -> None:
            rel = unquote(path[len("/runs/"):])
            # 报告服务不是通用文件服务器：只放行 html/json，且不允许点开头的路径段。
            # 否则 runs 下的任何东西（例如误放到这里的浏览器 profile）都能被读走。
            parts = Path(rel).parts
            if any(part.startswith(".") for part in parts):
                raise PermissionError("报告路径不允许隐藏目录")
            if Path(rel).suffix.lower() not in (".html", ".json"):
                raise FileNotFoundError("只提供 html/json 报告")
            target = (service.runs_dir / rel).resolve()
            try:
                target.relative_to(service.runs_dir)
            except ValueError as exc:
                raise PermissionError("报告路径越界") from exc
            if not target.is_file():
                raise FileNotFoundError(f"报告不存在: {rel}")
            content_type = (
                "text/html; charset=utf-8"
                if target.suffix.lower() == ".html"
                else "application/octet-stream"
            )
            self._send(target.read_bytes(), 200, content_type)

        # ── SSE ──
        def _sse(self, job_id: str) -> None:
            job = service.require(job_id)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()

            subscriber = service.subscribe(job_id)
            try:
                for event in service.events(job_id):
                    self._sse_write(event)
                if job.status in ("done", "failed"):
                    return
                while True:
                    try:
                        event = subscriber.get(timeout=15)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    self._sse_write(event)
                    if event.get("type") == "done":
                        break
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                service.unsubscribe(job_id, subscriber)

        def _sse_write(self, event: dict[str, Any]) -> None:
            payload = json.dumps(event, ensure_ascii=False, default=str)
            self.wfile.write(f"data: {payload}\n\n".encode())
            self.wfile.flush()

        # ── POST ──
        def _self_origin(self) -> str:
            host = (self.headers.get("Host") or "").strip()
            return f"http://{host}" if host else ""

        def _check_write_request(self, *, has_body: bool) -> bool:
            """写接口的最小 CSRF 防线：有 body 时必须 JSON，且 Origin 必须同源。

            跨站表单只能发 text/plain 或 urlencoded，发不出 ``application/json``；
            无 body 的 POST（verify/close）不检查 Content-Type，因为跨站表单
            至少要发一个字段才有攻击价值。
            """
            ctype = (
                (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            )
            if has_body and ctype != "application/json":
                self._error(415, "写接口只接受 application/json")
                return False
            origin = (self.headers.get("Origin") or "").strip().rstrip("/")
            if origin and self._self_origin() and origin != self._self_origin():
                self._error(403, "拒绝跨站请求")
                return False
            return True

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 1_048_576:
                    self.close_connection = True
                    self._error(413, "请求体不能超过 1MB")
                    return
                # 先读完 body 再拒绝，避免客户端还在写时连接被 RST，响应读不到
                raw = self.rfile.read(length) if length else b"{}"
                if not self._check_write_request(has_body=length > 0):
                    return
                data = json.loads(raw.decode("utf-8") or "{}")
                if not isinstance(data, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                if path == "/api/run":
                    job_id = service.start(
                        str(data.get("recipe") or ""),
                        data.get("inputs") or {},
                        bool(data.get("with_browser")),
                    )
                    self._json({"job_id": job_id})
                elif path == "/api/tasks":
                    self._json(service.save_task(data), 201)
                elif path.startswith("/api/tasks/"):
                    self._handle_task_post(path, data)
                elif path == "/api/wizard/probe":
                    self._json(
                        service.wizard_probe(
                            str(data.get("url") or ""),
                            headless=bool(data.get("headless")),
                            wait_ms=int(data.get("wait_ms") or 1500),
                        )
                    )
                elif path.startswith("/api/wizard/"):
                    self._handle_wizard_post(path, data)
                elif path.startswith("/api/jobs/") and path.endswith("/resume"):
                    job_id = [item for item in path.strip("/").split("/") if item][2]
                    service.resume(job_id, data.get("value"))
                    self._json({"ok": True})
                else:
                    self._error(404, "not found")
            except WizardBusy as exc:
                self._error(429, str(exc))
            except BrowserNotAvailable as exc:
                self._error(503, str(exc))
            except FileNotFoundError as exc:
                self._error(404, str(exc))
            except PermissionError as exc:
                self._error(403, str(exc))
            except (ValueError, KeyError) as exc:
                self._error(400, str(exc))
            except Exception as exc:  # pragma: no cover - 兜底
                self._error(500, f"{type(exc).__name__}: {exc}")

    return Handler


def serve(service: UiService, host: str = "127.0.0.1", port: int = 8766) -> None:
    server = ThreadingHTTPServer((host, port), make_handler(service))
    server.daemon_threads = True
    # 后台启动时 stdout 默认有缓冲，flush 后日志才能立即看到
    print(f"[OK] ack-ui 已启动: http://{host}:{port}", flush=True)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("[WARN] 当前监听的不是本机地址，局域网内其他人也能访问。", flush=True)
    print("[INFO] Ctrl+C 停止", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        service.close()


def _default_recipes() -> str:
    """默认配方目录。

    优先仓库里的 ``examples/recipes``，其次是当前目录的 ``recipes``；
    pip 安装后没有 examples，退回随包发布的 ``anti_crawl_kit/recipes``，
    这样内置 demo 开箱就能看到。
    """
    for name in ("examples/recipes", "recipes"):
        if Path(name).is_dir():
            return name
    bundled = Path(__file__).resolve().parent / "recipes"
    if bundled.is_dir():
        return str(bundled)
    return "recipes"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ack-ui",
        description="本地 Web 控制台：列配方、填参数、跑、看日志和报告",
    )
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认只监听本机）")
    parser.add_argument("--port", type=int, default=8766, help="端口（默认 8766）")
    parser.add_argument(
        "--recipes",
        default="",
        help="配方目录（默认 examples/recipes；装成包后回退到内置 recipes）",
    )
    parser.add_argument("--runs", default="runs", help="报告目录（默认 runs）")
    parser.add_argument(
        "--tasks",
        default="tasks",
        help="任务目录（默认 tasks；不存在时调度器空跑）",
    )
    parser.add_argument(
        "--tick",
        type=float,
        default=30.0,
        help="调度器扫描间隔秒数（默认 30）",
    )
    parser.add_argument(
        "--no-scheduler",
        action="store_true",
        help="不启动内嵌调度器（只看界面、手动运行任务）",
    )
    parser.add_argument(
        "--wizard-timeout",
        type=int,
        default=600,
        help="向导会话空闲超时秒数（默认 600）",
    )
    parser.add_argument(
        "--wizard-profile",
        default="",
        help="向导用的浏览器 profile 目录（默认 <runs 的同级>/.wizard_profile）",
    )
    parser.add_argument(
        "--allow-private",
        action="store_true",
        help="允许向导访问回环/内网地址（默认拒绝，防止被当成内网探针）",
    )
    parser.add_argument("--headed", action="store_true", help="浏览器有头运行")
    parser.add_argument(
        "--channel",
        default="",
        choices=["", "chrome", "msedge"],
        help="浏览器通道（默认自动：chrome → msedge）",
    )
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args(argv)

    recipes_dir = args.recipes or _default_recipes()
    if not Path(recipes_dir).is_dir():
        print(f"[FAIL] 配方目录不存在: {recipes_dir}")
        return 2

    service = UiService(
        recipes_dir,
        args.runs,
        tasks_dir=args.tasks,
        headed=args.headed,
        channel=args.channel,
        wizard_timeout=args.wizard_timeout,
        wizard_profile=args.wizard_profile,
        allow_private=args.allow_private,
        tick_s=args.tick,
        enable_scheduler=not args.no_scheduler,
    )
    if args.no_scheduler:
        print("[INFO] 调度器未启用（--no-scheduler），任务只在手动触发时运行", flush=True)
    else:
        status = service.scheduler_status()
        pending = len(status.get("next") or [])
        print(
            f"[INFO] 调度器已启用（每 {args.tick:g}s 扫描），"
            f"接下来 {pending} 个任务排期已就绪；关掉本窗口即停止调度",
            flush=True,
        )
    if args.open:
        threading.Timer(
            0.8, lambda: webbrowser.open(f"http://{args.host}:{args.port}")
        ).start()
    serve(service, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
