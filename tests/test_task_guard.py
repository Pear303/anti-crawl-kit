"""四道门：把「跑完了」翻译成「数据还可信吗」。

这里刻意不测 JSON 序列化，只测判定本身：每道门在什么输入下该
ok / warn / fail / skip，以及前置门失败后后续门是否老实跳过。
"""

from __future__ import annotations

from types import SimpleNamespace

from anti_crawl_kit.task_guard import (
    GateResult,
    compute_baseline,
    extract_records,
    run_guards,
)
from anti_crawl_kit.tasks import GuardConfig, Task


def make_task(**guard) -> Task:
    return Task(id="demo", recipe="demo.yaml", guard=GuardConfig(**guard))


def make_run(
    *,
    status: str = "done",
    items: list[dict] | None = None,
    html: str = "",
    error: str = "",
    handoff: object = None,
) -> SimpleNamespace:
    steps = []
    if items is not None:
        steps.append(
            SimpleNamespace(
                id="extract",
                uses="extract_html",
                output={"count": len(items), "items": items},
            )
        )
    if html:
        steps.append(SimpleNamespace(id="fetch", uses="http_get", output={"text": html}))
    return SimpleNamespace(
        status=status, error=error, steps=steps, context={}, handoff=handoff
    )


def records(count: int, **fields) -> list[dict]:
    return [{"name": f"item-{index}", **fields} for index in range(count)]


# ── GateResult ──────────────────────────────────────
def test_gate_result_levels():
    assert GateResult("G1", "执行", "ok").ok is True
    assert GateResult("G1", "执行", "warn").ok is True
    assert GateResult("G1", "执行", "fail").ok is False
    assert GateResult("G1", "执行", "skip").ok is None


# ── extract_records / compute_baseline ──────────────
def test_extract_records_prefers_items():
    run = make_run(items=[{"a": 1}, {"a": 2}])
    assert extract_records(run) == [{"a": 1}, {"a": 2}]


def test_extract_records_finds_items_in_context():
    run = SimpleNamespace(
        status="done",
        steps=[],
        context={"extract": {"count": 2, "items": [{"a": 1}, {"a": 2}]}},
        handoff=None,
    )
    assert len(extract_records(run)) == 2


def test_extract_records_ignores_non_mapping_items():
    run = SimpleNamespace(
        status="done",
        steps=[SimpleNamespace(output={"items": [{"a": 1}, "x", 3]})],
        context={},
        handoff=None,
    )
    assert extract_records(run) == [{"a": 1}]


def test_compute_baseline_uses_median_and_window():
    assert compute_baseline([10, 12, 11]) == 11.0
    # 窗口只取最后 N 个，早期异常值不参与
    assert compute_baseline([1000, 10, 10, 12], window=3) == 10.0
    assert compute_baseline([]) is None


# ── G1 执行门 ───────────────────────────────────────
def test_g1_passes_finished_run():
    task = make_task()
    report = run_guards(task, make_run(items=records(3)), elapsed_s=1.0)
    assert report.gates[0].level == "ok"
    assert report.health == "healthy"


def test_g1_fails_unfinished_run():
    task = make_task()
    report = run_guards(task, make_run(status="failed", error="boom"), elapsed_s=1.0)
    assert report.gates[0].level == "fail"
    assert "boom" in report.gates[0].detail
    assert report.health == "degraded"


def test_g1_fails_on_timeout():
    task = make_task(max_duration_s=10)
    report = run_guards(task, make_run(items=records(1)), elapsed_s=11.0)
    assert report.gates[0].level == "fail"
    assert "耗时" in report.gates[0].detail


def test_g1_challenge_is_broken_and_not_retried():
    task = make_task()
    report = run_guards(task, make_run(status="needs_agent"), elapsed_s=1.0)
    assert report.challenge is True
    assert report.health == "broken"
    assert report.gates[0].level == "fail"


def test_g1_fail_skips_later_gates():
    task = make_task()
    report = run_guards(task, make_run(status="failed"), elapsed_s=1.0)
    assert [gate.level for gate in report.gates[1:]] == ["skip", "skip", "skip"]
    assert all(gate.ok is None for gate in report.gates[1:])


# ── G2 空结果门 ─────────────────────────────────────
def test_g2_fails_below_min_count():
    task = make_task(min_count=5)
    report = run_guards(task, make_run(items=records(2)), elapsed_s=1.0)
    assert report.gates[1].level == "fail"
    assert report.health == "degraded"


def test_g2_baseline_raises_floor():
    task = make_task(min_count=0)
    report = run_guards(task, make_run(items=records(2)), baseline=10.0, elapsed_s=1.0)
    # 中位数的 50% 是 5 条，2 条不够
    assert report.gates[1].level == "fail"


def test_g2_detects_empty_shell_page():
    task = make_task()
    run = make_run(items=records(1), html="<html><body>加载中</body></html>")
    report = run_guards(task, run, elapsed_s=1.0)
    assert report.gates[1].level == "fail"
    assert "空壳" in report.gates[1].detail


def test_g2_warns_when_most_records_empty():
    task = make_task()
    items = [{"name": ""}, {"name": ""}, {"name": "ok"}]
    report = run_guards(task, make_run(items=items), elapsed_s=1.0)
    assert report.gates[1].level == "warn"
    assert report.health == "warning"


def test_g2_passes_with_enough_records():
    task = make_task(min_count=2)
    report = run_guards(task, make_run(items=records(3)), elapsed_s=1.0)
    assert report.gates[1].level == "ok"


# ── G3 基线门 ───────────────────────────────────────
def test_g3_skips_without_baseline():
    task = make_task()
    report = run_guards(task, make_run(items=records(3)), elapsed_s=1.0)
    assert report.gates[2].level == "skip"


def test_g3_fails_on_collapse():
    # 正常路径下 G2 的 50% 门槛会先挡住（2 条 < 5 条），G3 的 fail 分支是
    # 防御性冗余；这里直接调 _g3，确保单独判定时它真的会 fail。
    from anti_crawl_kit.task_guard import _g3

    assert _g3(make_task(), 1, 10.0).level == "fail"


def test_g3_warns_on_moderate_drop():
    task = make_task(drop_threshold=0.3)
    report = run_guards(
        task, make_run(items=records(5)), baseline=10.0, elapsed_s=1.0
    )
    assert report.gates[2].level == "warn"
    assert "下降" in report.gates[2].detail


def test_g3_passes_near_baseline():
    task = make_task()
    report = run_guards(
        task, make_run(items=records(9)), baseline=10.0, elapsed_s=1.0
    )
    assert report.gates[2].level == "ok"


# ── G4 质量门 ───────────────────────────────────────
def test_g4_skips_when_disabled():
    task = make_task(quality=False)
    report = run_guards(task, make_run(items=records(3)), elapsed_s=1.0)
    assert report.gates[3].level == "skip"


def test_g4_warns_on_missing_field():
    task = make_task()
    items = [{"name": "a", "price": ""}, {"name": "b", "price": "1"}]
    report = run_guards(task, make_run(items=items), elapsed_s=1.0)
    assert report.gates[3].level == "warn"
    assert "缺失" in report.gates[3].detail


def test_g4_warns_on_repeated_values():
    task = make_task()
    items = [{"name": "same"} for _ in range(6)]
    report = run_guards(task, make_run(items=items), elapsed_s=1.0)
    assert report.gates[3].level == "warn"
    assert "重复" in report.gates[3].detail


def test_g4_warns_on_length_shift():
    task = make_task()
    items = [{"name": "x" * 200}]
    report = run_guards(
        task, make_run(items=items), baseline_len=10.0, elapsed_s=1.0
    )
    assert report.gates[3].level == "warn"
    assert "平均文本长度" in report.gates[3].detail


def test_g4_passes_clean_records():
    task = make_task()
    report = run_guards(task, make_run(items=records(5)), elapsed_s=1.0)
    assert report.gates[3].level == "ok"


def test_report_reason_takes_first_failure():
    task = make_task()
    report = run_guards(task, make_run(status="failed", error="boom"), elapsed_s=1.0)
    assert "执行未完成" in report.reason
