"""四道门：判断一次运行到底算不算「成功」。

配方自己只会说 ``status=done``——HTTP 200、选择器没报错、流程跑完，
但页面可能已经改版成空壳，或者接口返回了 0 条。四道门就是把这句
「跑完了」翻译成「数据还可信吗」：

- **G1 执行门**：异常、超时、验证墙
- **G2 空结果门**：条数不足、空壳页、整条记录全空
- **G3 基线门**：和中位数基线比，跌太多就是退化
- **G4 质量门**：字段缺失、文本重复、长度突变（只出黄灯）

命名用 ``task_guard`` 而不是 ``guard``：后者是既有的风控模块，
两者职责完全不同（一个判断请求该不该发，一个判断结果该不该信）。
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .tasks import Task

# 单条记录里字段全空，超过这个比例就提醒（不一定阻断）
_EMPTY_RECORD_RATIO = 0.5
# G4 字段缺失率阈值
_MISSING_FIELD_RATIO = 0.3
# G4 文本重复率 / 长度突变阈值
_REPEAT_RATIO = 0.5
_LENGTH_SHIFT_RATIO = 0.5


@dataclass(frozen=True)
class GateResult:
    """单道门的结果。

    ``level`` 比 ``ok`` 表达力强：``skip`` 表示前置门失败、没有判定，
    和「通过了」是两回事；``warn`` 是黄灯，需要人看但不阻断。
    """

    gate: str
    name: str
    level: str = "ok"                # ok / warn / fail / skip
    detail: str = ""

    @property
    def ok(self) -> bool | None:
        if self.level == "skip":
            return None
        return self.level != "fail"

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "name": self.name,
            "level": self.level,
            "ok": self.ok,
            "detail": self.detail,
        }


@dataclass
class GuardReport:
    gates: list[GateResult] = field(default_factory=list)
    health: str = "healthy"          # healthy / warning / degraded / broken
    count: int = 0
    baseline: float | None = None
    reason: str = ""
    challenge: bool = False
    average_len: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "gates": [gate.to_dict() for gate in self.gates],
            "health": self.health,
            "count": self.count,
            "baseline": self.baseline,
            "reason": self.reason,
            "challenge": self.challenge,
            "average_len": self.average_len,
        }


def _mapping(value: Any) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _step_outputs(run: Any) -> list[Mapping[str, Any]]:
    """收集所有步骤输出（``run.steps[*].output`` 与 ``run.context``）。"""
    outputs: list[Mapping[str, Any]] = []
    for step in getattr(run, "steps", []) or []:
        output = _mapping(getattr(step, "output", None))
        if output:
            outputs.append(output)
    context = _mapping(getattr(run, "context", None))
    if context:
        for value in context.values():
            output = _mapping(value)
            if output:
                outputs.append(output)
    return outputs


def extract_records(run: Any) -> list[dict[str, Any]]:
    """从运行结果里找记录列表。

    优先认 ``items``：``extract_html`` 与 ``browser_extract`` 都输出这个键。
    找不到就返回空列表，由 G2 判空——而不是在这里抛异常。
    """
    for output in _step_outputs(run):
        items = output.get("items")
        if isinstance(items, list):
            return [dict(item) for item in items if isinstance(item, Mapping)]
    return []


def extract_html(run: Any) -> str:
    """取页面 HTML，用于空壳检测。HTTP 步骤的键是 ``text``。"""
    for output in _step_outputs(run):
        for key in ("text", "html"):
            value = output.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


def detect_challenge(run: Any) -> bool:
    """验证墙/需要人工介入的标记。

    ``RecipeRun.status == "needs_agent"`` 是最可靠的信号；其次看步骤输出里
    有没有 ``challenge.detected``。两种都认，避免某条路径漏标。
    """
    if str(getattr(run, "status", "")) == "needs_agent":
        return True
    if getattr(run, "handoff", None):
        return True
    for output in _step_outputs(run):
        challenge = _mapping(output.get("challenge"))
        if challenge and bool(challenge.get("detected")):
            return True
    return False


def compute_baseline(counts: Iterable[int], window: int = 5) -> float | None:
    """最近 N 次成功运行的条数中位数。

    用中位数而不是均值/上次：单次抖动（节假日、临时置顶）不该触发告警。
    """
    values = [int(item) for item in counts][-max(1, int(window)):]
    values = [item for item in values if item >= 0]
    if not values:
        return None
    return float(statistics.median(values))


def _empty_record_ratio(records: Sequence[Mapping[str, Any]]) -> float:
    if not records:
        return 0.0
    empty = 0
    for record in records:
        values = [value for value in record.values() if value is not None and str(value).strip()]
        if not values:
            empty += 1
    return empty / len(records)


def _field_missing_ratio(records: Sequence[Mapping[str, Any]]) -> tuple[str, float]:
    """返回缺失最严重的字段名与缺失率。"""
    if not records:
        return "", 0.0
    names: list[str] = []
    for record in records:
        for key in record:
            if str(key) not in names:
                names.append(str(key))
    worst_name, worst_ratio = "", 0.0
    for name in names:
        missing = sum(
            1
            for record in records
            if record.get(name) is None or not str(record.get(name, "")).strip()
        )
        ratio = missing / len(records)
        if ratio > worst_ratio:
            worst_name, worst_ratio = name, ratio
    return worst_name, worst_ratio


def _text_stats(records: Sequence[Mapping[str, Any]]) -> tuple[float, float]:
    """返回（最大字段重复率, 平均文本长度）。"""
    values_by_field: dict[str, list[str]] = {}
    all_texts: list[str] = []
    for record in records:
        for key, value in record.items():
            if isinstance(value, str) and value.strip():
                values_by_field.setdefault(str(key), []).append(value.strip())
                all_texts.append(value.strip())
    worst_repeat = 0.0
    for values in values_by_field.values():
        if len(values) >= 2:
            repeat = 1.0 - len(set(values)) / len(values)
            worst_repeat = max(worst_repeat, repeat)
    average_len = sum(len(text) for text in all_texts) / len(all_texts) if all_texts else 0.0
    return worst_repeat, average_len


def _g1(run: Any, task: Task, elapsed_s: float) -> tuple[GateResult, bool]:
    challenge = detect_challenge(run)
    status = str(getattr(run, "status", ""))
    if challenge:
        return (
            GateResult(
                "G1",
                "执行",
                "fail",
                "验证墙：需要人工介入，本次不重试",
            ),
            True,
        )
    if status != "done":
        error = str(getattr(run, "error", "") or "")
        detail = f"执行未完成：{status or 'unknown'}"
        if error:
            detail += f"（{error}）"
        return GateResult("G1", "执行", "fail", detail), False
    if elapsed_s > float(task.guard.max_duration_s):
        return (
            GateResult(
                "G1",
                "执行",
                "fail",
                f"耗时 {elapsed_s:.1f}s > 上限 {task.guard.max_duration_s}s",
            ),
            False,
        )
    return GateResult("G1", "执行", "ok", f"耗时 {elapsed_s:.1f}s"), False


def _g2(
    task: Task,
    count: int,
    records: Sequence[Mapping[str, Any]],
    html: str,
    baseline: float | None,
) -> GateResult:
    effective_min = int(task.guard.min_count)
    if baseline is not None:
        effective_min = max(effective_min, int(baseline * 0.5))
    if count < effective_min:
        return GateResult("G2", "空结果", "fail", f"{count} 条 < 要求 {effective_min} 条")

    if html:
        from .empty_shell import detect_empty_shell

        shell = detect_empty_shell(html)
        if shell.is_empty:
            reason = "、".join(shell.reasons[:2]) or "页面像空壳"
            return GateResult("G2", "空结果", "fail", f"空壳页：{reason}")

    empty_ratio = _empty_record_ratio(records)
    if records and empty_ratio >= _EMPTY_RECORD_RATIO:
        return GateResult(
            "G2",
            "空结果",
            "warn",
            f"{empty_ratio:.0%} 的记录所有字段都为空",
        )
    return GateResult("G2", "空结果", "ok", f"{count} 条（要求 ≥ {effective_min}）")


def _g3(task: Task, count: int, baseline: float | None) -> GateResult:
    if baseline is None or baseline <= 0:
        return GateResult("G3", "基线", "skip", "已跳过（还没有可用的历史基线）")
    ratio = count / baseline
    if ratio < 0.2:
        return GateResult(
            "G3",
            "基线",
            "fail",
            f"近 {task.guard.baseline_window} 次中位数 {baseline:.0f} 条，"
            f"本次 {count} 条（{ratio:.0%}）",
        )
    if ratio < 1 - float(task.guard.drop_threshold):
        return GateResult(
            "G3",
            "基线",
            "warn",
            f"比基线 {baseline:.0f} 条下降 {(1 - ratio):.0%}",
        )
    return GateResult("G3", "基线", "ok", f"基线 {baseline:.0f} 条，本次 {count} 条")


def _g4(
    task: Task,
    records: Sequence[Mapping[str, Any]],
    baseline_len: float | None,
) -> GateResult:
    if not task.guard.quality:
        return GateResult("G4", "质量", "skip", "已关闭（guard.quality=false）")
    if not records:
        return GateResult("G4", "质量", "skip", "已跳过（没有记录）")

    issues: list[str] = []
    name, missing = _field_missing_ratio(records)
    if name and missing > _MISSING_FIELD_RATIO:
        issues.append(f"字段 {name} 缺失 {missing:.0%}")

    repeat, average_len = _text_stats(records)
    if repeat > _REPEAT_RATIO:
        issues.append(f"字段值重复率 {repeat:.0%}")
    if baseline_len and baseline_len > 0:
        shift = abs(average_len - baseline_len) / baseline_len
        if shift > _LENGTH_SHIFT_RATIO:
            issues.append(
                f"平均文本长度 {average_len:.0f} 相比基线 {baseline_len:.0f} "
                f"变化 {shift:.0%}"
            )

    if issues:
        return GateResult("G4", "质量", "warn", "；".join(issues))
    return GateResult("G4", "质量", "ok", f"平均文本长度 {average_len:.0f}")


def run_guards(
    task: Task,
    run: Any,
    *,
    baseline: float | None = None,
    baseline_len: float | None = None,
    elapsed_s: float = 0.0,
    records: list[dict[str, Any]] | None = None,
    html: str = "",
) -> GuardReport:
    """按 G1→G4 顺序判定。前置门硬失败时后续门标 ``skip``。"""
    items = records if records is not None else extract_records(run)
    page_html = html or extract_html(run)
    count = len(items)

    g1, challenge = _g1(run, task, elapsed_s)
    gates = [g1]
    if g1.level == "fail":
        gates.extend(
            [
                GateResult("G2", "空结果", "skip", "已跳过（G1 失败）"),
                GateResult("G3", "基线", "skip", "已跳过（G1 失败）"),
                GateResult("G4", "质量", "skip", "已跳过（G1 失败）"),
            ]
        )
    else:
        g2 = _g2(task, count, items, page_html, baseline)
        gates.append(g2)
        if g2.level == "fail":
            gates.extend(
                [
                    GateResult("G3", "基线", "skip", "已跳过（G2 失败）"),
                    GateResult("G4", "质量", "skip", "已跳过（G2 失败）"),
                ]
            )
        else:
            gates.append(_g3(task, count, baseline))
            gates.append(_g4(task, items, baseline_len))

    failed = [gate for gate in gates if gate.level == "fail"]
    warned = [gate for gate in gates if gate.level == "warn"]
    if challenge:
        health = "broken"
    elif failed:
        health = "degraded"
    elif warned:
        health = "warning"
    else:
        health = "healthy"
    reason = (failed or warned or [GateResult("", "", "ok", "")])[0].detail

    return GuardReport(
        gates=gates,
        health=health,
        count=count,
        baseline=baseline,
        reason=reason,
        challenge=challenge,
        average_len=_text_stats(items)[1] if items else 0.0,
    )
