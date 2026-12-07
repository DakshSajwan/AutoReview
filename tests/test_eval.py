"""Tests for the evaluation dataset integrity and eval/run_eval.py harness."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from autoreview.diff_parser import parse_patch
from autoreview.llm.fake import FakeLLM
from autoreview.models import Category, Finding, ReviewResult, Severity
from eval.run_eval import (
    CATEGORY_GROUPS,
    DEFAULT_DATASET_DIR,
    EvalCase,
    ExpectedFinding,
    format_console_report,
    load_dataset,
    load_eval_config,
    match_findings_to_expected,
    render_markdown_report,
    run_evaluation,
)


def test_eval_dataset_has_30_valid_cases_and_8_clean_cases() -> None:
    cases = load_dataset(DEFAULT_DATASET_DIR)

    assert len(cases) == 30
    clean_cases = [c for c in cases if not c.expected_findings]
    assert len(clean_cases) == 8

    languages = {c.language for c in cases}
    assert "python" in languages
    assert "javascript" in languages

    smell_types = {c.smell_type for c in cases}
    expected_smells = {
        "sql_injection",
        "hardcoded_secret",
        "bare_except",
        "swallowed_exception",
        "mutable_default_arg",
        "n_plus_one_query",
        "god_function",
        "deep_nesting",
        "magic_numbers",
        "duplicated_code",
        "missing_input_validation",
        "resource_leak",
        "unused_variable",
        "blocking_in_async",
        "clean",
    }
    assert expected_smells.issubset(smell_types)

    for case in cases:
        parsed = parse_patch(case.patch)
        assert parsed.hunks, f"{case.id} produced no hunks"
        for expected in case.expected_findings:
            assert expected.category_group in CATEGORY_GROUPS
            lines_in_range = set(range(expected.line_start, expected.line_end + 1))
            assert lines_in_range & parsed.valid_lines, (
                f"{case.id}: expected range {expected.line_start}-{expected.line_end} "
                f"does not intersect valid_lines {sorted(parsed.valid_lines)}"
            )


def test_matching_respects_line_tolerance_and_category_group() -> None:
    expected = [
        ExpectedFinding(
            line_start=10,
            line_end=11,
            category_group="security",
            description="SQLi",
        )
    ]
    within_two = Finding(
        file="a.py",
        line=13,
        severity=Severity.CRITICAL,
        category=Category.SECURITY,
        title="SQL injection",
        message="Use parameters",
    )
    too_far = Finding(
        file="a.py",
        line=14,
        severity=Severity.CRITICAL,
        category=Category.SECURITY,
        title="SQL injection",
        message="Use parameters",
    )
    wrong_category = Finding(
        file="a.py",
        line=10,
        severity=Severity.MINOR,
        category=Category.STYLE,
        title="Formatting",
        message="Rename variable",
    )

    det_ok, match_ok = match_findings_to_expected([within_two], expected)
    assert det_ok == frozenset({0})
    assert match_ok == frozenset({0})

    det_far, match_far = match_findings_to_expected([too_far], expected)
    assert det_far == frozenset()
    assert match_far == frozenset()

    det_cat, match_cat = match_findings_to_expected([wrong_category], expected)
    assert det_cat == frozenset()
    assert match_cat == frozenset()


def test_load_dataset_supports_list_json_and_rejects_duplicates(tmp_path: Path) -> None:
    case_a = {
        "id": "case_a",
        "filename": "a.py",
        "language": "python",
        "smell_type": "clean",
        "patch": "@@ -1,0 +1,1 @@\n+x = 1",
        "expected_findings": [],
    }
    case_b = {
        "id": "case_b",
        "filename": "b.py",
        "language": "python",
        "smell_type": "clean",
        "patch": "@@ -1,0 +1,1 @@\n+y = 2",
        "expected_findings": [],
    }
    (tmp_path / "batch.json").write_text(json.dumps([case_a, case_b]), encoding="utf-8")

    loaded = load_dataset(tmp_path)
    assert [c.id for c in loaded] == ["case_a", "case_b"]

    (tmp_path / "dup.json").write_text(json.dumps(case_a), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate eval case id"):
        load_dataset(tmp_path)


def test_run_evaluation_with_fake_llm_writes_markdown_and_scores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    dataset_dir = tmp_path / "dataset"
    dataset_dir.mkdir()

    smelly = EvalCase(
        id="01_eval",
        filename="app/eval_unsafe.py",
        language="python",
        smell_type="security",
        patch="@@ -1,0 +1,2 @@\n+def run(x: str) -> object:\n+    return eval(x)",
        expected_findings=[
            ExpectedFinding(
                line_start=2,
                line_end=2,
                category_group="security",
                description="eval usage",
            )
        ],
    )
    clean = EvalCase(
        id="02_clean",
        filename="app/safe.py",
        language="python",
        smell_type="clean",
        patch="@@ -1,0 +1,2 @@\n+def add(a: int, b: int) -> int:\n+    return a + b",
        expected_findings=[],
    )
    (dataset_dir / "01.json").write_text(smelly.model_dump_json(), encoding="utf-8")
    (dataset_dir / "02.json").write_text(clean.model_dump_json(), encoding="utf-8")

    class _StubLLM(FakeLLM):
        def review_file(
            self,
            file_path: str,
            annotated_patch: str,
            language_hint: str | None = None,
        ) -> ReviewResult:
            self.last_model_used = "fake"
            if "eval" in file_path:
                return ReviewResult(
                    summary="Found eval",
                    findings=[
                        Finding(
                            file=file_path,
                            line=2,
                            severity=Severity.CRITICAL,
                            category=Category.SECURITY,
                            title="Avoid eval",
                            message="Do not call eval on untrusted input.",
                        )
                    ],
                )
            return ReviewResult(summary="Clean", findings=[])

    results_md = tmp_path / "RESULTS.md"
    summary = run_evaluation(
        dataset_dir=dataset_dir,
        results_path=results_md,
        provider_override="fake",
        llm_client=_StubLLM(),
    )

    assert summary.total_cases == 2
    assert summary.total_expected == 1
    assert summary.total_detected == 1
    assert summary.total_findings == 1
    assert summary.total_matched_findings == 1
    assert summary.clean_false_positives == 0
    assert summary.recall == pytest.approx(1.0)
    assert summary.precision == pytest.approx(1.0)

    report_text = results_md.read_text(encoding="utf-8")
    assert "# AutoReview Evaluation Results" in report_text
    assert "`01_eval`" in report_text
    assert "`02_clean`" in report_text

    console = format_console_report(summary, provider="fake", model="fake")
    assert "Recall (detected/expected)" in console
    assert "Per-Category Recall" in console

    rendered = render_markdown_report(
        summary, provider="fake", model="fake", min_severity="minor"
    )
    assert "Per-Category Recall" in rendered


def test_load_eval_config_defaults_to_fake_when_unset(tmp_path: Path) -> None:
    cfg = load_eval_config(dotenv_path=tmp_path / "missing.env", environ={})
    assert cfg.llm_provider == "fake"
