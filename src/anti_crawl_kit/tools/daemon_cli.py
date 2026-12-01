#!/usr/bin/env python3
"""``ack-daemon`` —— 无界面的常驻调度进程。

只做三件事：到点跑配方、跑完过四道门、该喊的时候喊人。不起 HTTP 服务，
适合挂到 systemd user unit / Windows 任务计划 / launchd。

用法::

    ack-daemon --recipes examples/recipes --tasks tasks --runs runs
    ack-daemon --once --timeout 120        # 扫一遍、等作业跑完、按结果退出
    ack-daemon --tick 10                   # 调试时把扫描间隔调短

注意：``ack-ui`` 内嵌的也是同一个调度器，两边只开一个，否则同一个任务会
被跑两次。``ack-daemon`` 适合长期挂机，``ack-ui`` 适合边看边手动点。

退出码：
    0  正常退出；``--once`` 时表示本轮全部通过
    1  ``--once`` 时存在失败作业或 degraded/broken 的任务
    2  配方目录不存在
"""
from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path
from typing import Any

from anti_crawl_kit.ui import UiService, _default_recipes


def _report_line(service: UiService, task_id: str, result: Any) -> str:
    """把「调度器刚触发了谁」翻译成一行可读日志。"""
    job_id = str(result or "")
    if not job_id:
        return f"[RUN] {task_id}: 已交给执行器"
    try:
        job = service.snapshot(job_id)
    except (KeyError, FileNotFoundError):
        return f"[RUN] {task_id}: job {job_id}"
    parts = [f"[RUN] {task_id}: {job.get('status') or 'unknown'}"]
    guard = job.get("guard") or {}
    if guard:
        parts.append(f"{guard.get('count', 0)} 条")
        if guard.get("health"):
            parts.append(f"health={guard['health']}")
    if job.get("error"):
        parts.append(f"error={job['error']}")
    return "，".join(parts)


def _once_failed(jobs: list[dict[str, Any]]) -> bool:
    """``--once`` 的成败判定：作业失败，或四道门判成 degraded/broken。"""
    for job in jobs:
        if job.get("status") == "failed":
            return True
        health = (job.get("guard") or {}).get("health")
        if health in ("degraded", "broken"):
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ack-daemon",
        description="无界面的常驻调度：到点跑配方、过四道门、按需告警",
    )
    parser.add_argument(
        "--recipes",
        default="",
        help="配方目录（默认 examples/recipes；装成包后回退到内置 recipes）",
    )
    parser.add_argument("--tasks", default="tasks", help="任务目录（默认 tasks）")
    parser.add_argument("--runs", default="runs", help="报告与状态目录（默认 runs）")
    parser.add_argument(
        "--tick",
        type=float,
        default=30.0,
        help="扫描间隔秒数（默认 30）",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="只扫一遍，等作业跑完后退出（调试 / CI 用）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="--once 等作业结束的最长秒数（默认 600）",
    )
    args = parser.parse_args(argv)

    recipes_dir = args.recipes or _default_recipes()
    if not Path(recipes_dir).is_dir():
        print(f"[FAIL] 配方目录不存在: {recipes_dir}", flush=True)
        return 2

    service = UiService(
        recipes_dir,
        args.runs,
        tasks_dir=args.tasks,
        tick_s=args.tick,
        enable_scheduler=False,
    )
    stop = threading.Event()

    def _stop(signum: int, frame: Any) -> None:
        stop.set()

    for name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):  # 非主线程或平台不支持
            pass

    status = service.scheduler_status()
    for message in status.get("errors") or []:
        print(f"[WARN] 任务文件有问题：{message}", flush=True)
    print(
        f"[OK] ack-daemon 启动：{len(status.get('next') or [])} 个任务排期就绪，"
        f"每 {args.tick:g}s 扫描",
        flush=True,
    )

    failed = False
    try:
        while not stop.is_set():
            service.scheduler.tick()
            for task_id, result in service.scheduler.last_results:
                print(_report_line(service, task_id, result), flush=True)
            for message in service.scheduler.last_errors:
                print(f"[WARN] {message}", flush=True)
            if args.once:
                break
            stop.wait(max(1.0, float(args.tick)))

        if args.once:
            if not service.wait_jobs(args.timeout):
                print(f"[WARN] 等待作业超时（{args.timeout:g}s）", flush=True)
                failed = True
            jobs = service.recent_jobs(limit=50)
            for job in jobs:
                health = (job.get("guard") or {}).get("health") or "-"
                print(
                    f"[DONE] {job.get('task_id') or job.get('recipe_id')}: "
                    f"{job.get('status')}，health={health}",
                    flush=True,
                )
            failed = failed or _once_failed(jobs)
    finally:
        service.close()

    if args.once:
        print("[OK] 本轮结束" if not failed else "[FAIL] 本轮存在失败任务", flush=True)
        return 1 if failed else 0

    print("[OK] ack-daemon 已停止", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
