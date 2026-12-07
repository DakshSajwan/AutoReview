"""Evaluation harness running labeled diff cases through AutoReview's pipeline."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Allow running directly as `python eval/run_eval.py` without PYTHONPATH=.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from autoreview.config import AppConfig, load_config  # noqa: E402
from autoreview.github_client import PRFile  # noqa: E402
from autoreview.llm import LLMClient, create_llm_client  # noqa: E402
from autoreview.models import Category, Finding  # noqa: E402
from autoreview.prompts import build_review_prompt  # noqa: E402
from autoreview.reviewer import review_pr_files  # noqa: E402
from scripts.try_llm import parse_dotenv, redact_secret  # noqa: E402

DEFAULT_DATASET_DIR = _REPO_ROOT / "eval" / "dataset"
DEFAULT_RESULTS_PATH = _REPO_ROOT / "eval" / "RESULTS.md"
DEFAULT_LINE_TOLERANCE = 2

CategoryGroup = Literal[
    "security",
    "error_handling",
    "bug",
    "performance",
    "maintainability",
]

CATEGORY_GROUPS: dict[CategoryGroup, frozenset[Category]] = {
    "security": frozenset({Category.SECURITY}),
    "error_handling": frozenset({Category.ERROR_HANDLING, Category.BUG}),
    "bug": frozenset({Category.BUG, Category.ERROR_HANDLING}),
    "performance": frozenset({Category.PERFORMANCE, Category.BUG}),
    "maintainability": frozenset(
        {Category.MAINTAINABILITY, Category.READABILITY, Category.STYLE}
    ),
}


class ExpectedFinding(BaseModel):
    """Ground-truth smell location and category group for an eval case."""

    model_config = ConfigDict(frozen=True)

    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    category_group: CategoryGroup
    description: str = ""

    @model_validator(mode="after")
    def _validate_range(self) -> ExpectedFinding:
        if self.line_end < self.line_start:
            raise ValueError("line_end must be >= line_start")
        return self


class EvalCase(BaseModel):
    """Single labeled unified-diff evaluation case."""

    model_config = ConfigDict(frozen=True)

    id: str = Field(min_length=1)
    filename: str = Field(min_length=1)
    language: str = Field(min_length=1)
    smell_type: str = Field(min_length=1)
    patch: str = Field(min_length=1)
    expected_findings: list[ExpectedFinding] = Field(default_factory=list)


@dataclass(frozen=True)
class CaseResult:
    """Pipeline execution and scoring outcome for one EvalCase."""

    case: EvalCase
    findings: tuple[Finding, ...]
    detected_indices: frozenset[int]
    matched_finding_indices: frozenset[int]
    latency_ms: float
    model_used: str
    error: str | None = None

    @property
    def is_clean(self) -> bool:
        return not self.case.expected_findings

    @property
    def expected_count(self) -> int:
        return len(self.case.expected_findings)

    @property
    def detected_count(self) -> int:
        return len(self.detected_indices)

    @property
    def matched_findings_count(self) -> int:
        return len(self.matched_finding_indices)

    @property
    def clean_false_positives(self) -> int:
        return len(self.findings) if self.is_clean else 0


@dataclass(frozen=True)
class CategoryRecallStat:
    """Recall breakdown for one expected category group."""

    category_group: CategoryGroup
    detected: int
    expected: int

    @property
    def recall(self) -> float | None:
        if self.expected == 0:
            return None
        return self.detected / self.expected


@dataclass(frozen=True)
class EvalSummary:
    """Aggregate evaluation metrics across all evaluated cases."""

    case_results: tuple[CaseResult, ...]
    total_cases: int
    clean_cases: int
    clean_cases_with_fp: int
    clean_false_positives: int
    total_expected: int
    total_detected: int
    total_findings: int
    total_matched_findings: int
    avg_latency_ms: float
    per_category: tuple[CategoryRecallStat, ...]

    @property
    def recall(self) -> float | None:
        if self.total_expected == 0:
            return None
        return self.total_detected / self.total_expected

    @property
    def precision(self) -> float | None:
        if self.total_findings == 0:
            return None
        return self.total_matched_findings / self.total_findings


def load_dataset(dataset_dir: Path = DEFAULT_DATASET_DIR) -> list[EvalCase]:
    """Load and validate all JSON evaluation cases from dataset_dir."""
    if not dataset_dir.is_dir():
        raise FileNotFoundError(
            f"Evaluation dataset directory not found: {dataset_dir}"
        )

    cases: list[EvalCase] = []
    seen_ids: set[str] = set()

    for json_path in sorted(dataset_dir.glob("*.json")):
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        entries = raw if isinstance(raw, list) else [raw]
        for entry in entries:
            case = EvalCase.model_validate(entry)
            if case.id in seen_ids:
                raise ValueError(f"Duplicate eval case id: {case.id!r}")
            seen_ids.add(case.id)
            cases.append(case)

    if not cases:
        raise ValueError(f"No evaluation cases found in {dataset_dir}")

    return cases


def load_eval_config(
    *,
    dotenv_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    provider_override: str | None = None,
    model_override: str | None = None,
    min_severity_override: str | None = None,
) -> AppConfig:
    """Build AppConfig from .env and environment without requiring GitHub secrets."""
    resolved_dotenv = dotenv_path or (_REPO_ROOT / ".env")
    dotenv_values = parse_dotenv(resolved_dotenv)
    base_env = dict(os.environ if environ is None else environ)
    merged: dict[str, str] = {**dotenv_values, **base_env}

    if provider_override:
        merged["LLM_PROVIDER"] = provider_override
    elif not merged.get("LLM_PROVIDER", "").strip():
        # Default to fake mode so `make eval` works out-of-the-box without keys.
        merged["LLM_PROVIDER"] = "fake"

    if model_override:
        merged["LLM_MODEL"] = model_override
    if min_severity_override:
        merged["MIN_SEVERITY_TO_POST"] = min_severity_override

    # GitHub is never called during evaluation.
    if not merged.get("GITHUB_TOKEN", "").strip():
        merged["GITHUB_TOKEN"] = "unused-in-eval"
    if not merged.get("GITHUB_WEBHOOK_SECRET", "").strip():
        merged["GITHUB_WEBHOOK_SECRET"] = "unused-in-eval"

    return load_config(merged)


def line_distance(line: int, expected: ExpectedFinding) -> int:
    """Return 0 if line is within [line_start, line_end], else minimum distance."""
    if expected.line_start <= line <= expected.line_end:
        return 0
    if line < expected.line_start:
        return expected.line_start - line
    return line - expected.line_end


def matches_expected(
    finding: Finding,
    expected: ExpectedFinding,
    *,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> bool:
    """Return True when finding is within line_tolerance and category_group."""
    if line_distance(finding.line, expected) > line_tolerance:
        return False
    return finding.category in CATEGORY_GROUPS[expected.category_group]


def match_findings_to_expected(
    findings: Sequence[Finding],
    expected_findings: Sequence[ExpectedFinding],
    *,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> tuple[frozenset[int], frozenset[int]]:
    """Match findings to expected smells (1-to-1 greedy by closest line distance)."""
    candidates: list[tuple[int, int, int]] = []
    for f_idx, finding in enumerate(findings):
        for e_idx, expected in enumerate(expected_findings):
            if matches_expected(finding, expected, line_tolerance=line_tolerance):
                dist = line_distance(finding.line, expected)
                candidates.append((dist, f_idx, e_idx))

    candidates.sort()
    matched_findings: set[int] = set()
    detected_expected: set[int] = set()

    for _, f_idx, e_idx in candidates:
        if f_idx in matched_findings or e_idx in detected_expected:
            continue
        matched_findings.add(f_idx)
        detected_expected.add(e_idx)

    return frozenset(detected_expected), frozenset(matched_findings)


def _count_patch_changes(patch: str) -> tuple[int, int]:
    additions = 0
    deletions = 0
    for line in patch.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            additions += 1
        elif line.startswith("-") and not line.startswith("---"):
            deletions += 1
    return additions, deletions


def evaluate_case(
    case: EvalCase,
    llm: LLMClient,
    config: AppConfig,
    *,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
) -> CaseResult:
    """Run one EvalCase through diff parser, prompt builder, LLM, and review."""
    additions, deletions = _count_patch_changes(case.patch)
    pr_file = PRFile(
        filename=case.filename,
        status="modified",
        patch=case.patch,
        additions=additions,
        deletions=deletions,
    )

    # Exercise build_review_prompt directly in addition to LLM client invocation.
    _ = build_review_prompt(case.filename, case.patch, language_hint=case.language)

    started = time.perf_counter()
    outcome = review_pr_files(
        [pr_file],
        llm,
        config,
        max_concurrency=1,
    )
    latency_ms = (time.perf_counter() - started) * 1000.0

    error_msg: str | None = None
    if outcome.failed_files:
        error_msg = redact_secret(
            "; ".join(f.reason for f in outcome.failed_files),
            config.llm_api_key,
        )

    detected, matched = match_findings_to_expected(
        outcome.findings,
        case.expected_findings,
        line_tolerance=line_tolerance,
    )
    return CaseResult(
        case=case,
        findings=tuple(outcome.findings),
        detected_indices=detected,
        matched_finding_indices=matched,
        latency_ms=latency_ms,
        model_used=outcome.model_used,
        error=error_msg,
    )


def summarize_results(results: Sequence[CaseResult]) -> EvalSummary:
    """Aggregate case results into recall, precision, clean FPs, and latency."""
    clean_cases = 0
    clean_cases_with_fp = 0
    clean_false_positives = 0
    total_expected = 0
    total_detected = 0
    total_findings = 0
    total_matched = 0
    total_latency_ms = 0.0

    cat_expected: dict[CategoryGroup, int] = defaultdict(int)
    cat_detected: dict[CategoryGroup, int] = defaultdict(int)

    for res in results:
        total_latency_ms += res.latency_ms
        total_expected += res.expected_count
        total_detected += res.detected_count
        total_findings += len(res.findings)
        total_matched += res.matched_findings_count

        if res.is_clean:
            clean_cases += 1
            if res.findings:
                clean_cases_with_fp += 1
                clean_false_positives += len(res.findings)

        for idx, exp in enumerate(res.case.expected_findings):
            cat_expected[exp.category_group] += 1
            if idx in res.detected_indices:
                cat_detected[exp.category_group] += 1

    per_category: list[CategoryRecallStat] = []
    for group in CATEGORY_GROUPS:
        expected_n = cat_expected.get(group, 0)
        if expected_n > 0:
            per_category.append(
                CategoryRecallStat(
                    category_group=group,
                    detected=cat_detected.get(group, 0),
                    expected=expected_n,
                )
            )

    avg_latency_ms = total_latency_ms / len(results) if results else 0.0

    return EvalSummary(
        case_results=tuple(results),
        total_cases=len(results),
        clean_cases=clean_cases,
        clean_cases_with_fp=clean_cases_with_fp,
        clean_false_positives=clean_false_positives,
        total_expected=total_expected,
        total_detected=total_detected,
        total_findings=total_findings,
        total_matched_findings=total_matched,
        avg_latency_ms=avg_latency_ms,
        per_category=tuple(per_category),
    )


def _format_ratio(numerator: int, denominator: int) -> str:
    if denominator == 0:
        return "0/0 (N/A)"
    pct = (numerator / denominator) * 100.0
    return f"{numerator}/{denominator} ({pct:.1f}%)"


def format_console_report(summary: EvalSummary, *, provider: str, model: str) -> str:
    """Format a compact evaluation table for stdout."""
    recall_str = _format_ratio(summary.total_detected, summary.total_expected)
    precision_str = _format_ratio(
        summary.total_matched_findings,
        summary.total_findings,
    )
    clean_fp_str = (
        f"{summary.clean_false_positives} finding(s) across "
        f"{summary.clean_cases_with_fp}/{summary.clean_cases} clean case(s)"
    )

    lines = [
        (
            f"AutoReview Eval Report | provider={provider} | "
            f"model={model} | cases={summary.total_cases}"
        ),
        "-" * 78,
        f"Recall (detected/expected)      : {recall_str}",
        f"Precision (matched/all)         : {precision_str}",
        f"False positives on clean cases  : {clean_fp_str}",
        f"Average latency per case        : {summary.avg_latency_ms:.1f} ms",
        "",
        "Per-Category Recall:",
        f"  {'Category Group':<18} {'Detected':>8} {'Expected':>8} {'Recall':>10}",
        f"  {'-' * 18} {'-' * 8} {'-' * 8} {'-' * 10}",
    ]
    for stat in summary.per_category:
        pct_str = f"{stat.recall * 100:.1f}%" if stat.recall is not None else "N/A"
        lines.append(
            f"  {stat.category_group:<18} {stat.detected:>8} "
            f"{stat.expected:>8} {pct_str:>10}"
        )

    lines.extend(
        [
            "",
            (
                f"  {'Case ID':<32} {'Lang':<10} {'Exp':>3} {'Det':>3} "
                f"{'Fnd':>3} {'Latency':>9}  {'Status'}"
            ),
            (
                f"  {'-' * 32} {'-' * 10} {'-' * 3} {'-' * 3} "
                f"{'-' * 3} {'-' * 9}  {'-' * 12}"
            ),
        ]
    )
    for res in summary.case_results:
        if res.error:
            status = "ERROR"
        elif res.is_clean:
            status = "FP" if res.findings else "PASS (clean)"
        elif res.detected_count == res.expected_count:
            status = "DETECTED"
        elif res.detected_count > 0:
            status = "PARTIAL"
        else:
            status = "MISSED"

        lines.append(
            f"  {res.case.id:<32} {res.case.language:<10} "
            f"{res.expected_count:>3} {res.detected_count:>3} {len(res.findings):>3} "
            f"{res.latency_ms:>7.1f}ms  {status}"
        )
    return "\n".join(lines)


def render_markdown_report(
    summary: EvalSummary,
    *,
    provider: str,
    model: str,
    min_severity: str,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    generated_at: datetime | None = None,
) -> str:
    """Render the full evaluation report as Markdown for eval/RESULTS.md."""
    timestamp = (generated_at or datetime.now(UTC)).isoformat(timespec="seconds")
    recall_str = _format_ratio(summary.total_detected, summary.total_expected)
    precision_str = _format_ratio(
        summary.total_matched_findings,
        summary.total_findings,
    )
    clean_fp_str = (
        f"{summary.clean_false_positives} finding(s) across "
        f"{summary.clean_cases_with_fp}/{summary.clean_cases} clean case(s)"
    )

    lines = [
        "# AutoReview Evaluation Results",
        "",
        f"- **Generated:** `{timestamp}`",
        f"- **Provider:** `{provider}`",
        f"- **Model:** `{model}`",
        f"- **Min severity:** `{min_severity}`",
        f"- **Line tolerance:** `±{line_tolerance}` lines",
        f"- **Dataset size:** {summary.total_cases} cases "
        f"({summary.clean_cases} clean)",
        "",
        "## Aggregate Metrics",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Recall (`detected / expected`) | {recall_str} |",
        f"| Precision (`matched / all`) | {precision_str} |",
        f"| False positives on clean cases | {clean_fp_str} |",
        f"| Average latency | {summary.avg_latency_ms:.1f} ms |",
        "",
        "## Per-Category Recall",
        "",
        "| Category Group | Detected | Expected | Recall |",
        "| --- | ---: | ---: | ---: |",
    ]
    for stat in summary.per_category:
        pct = f"{stat.recall * 100:.1f}%" if stat.recall is not None else "N/A"
        lines.append(
            f"| `{stat.category_group}` | {stat.detected} | {stat.expected} | {pct} |"
        )

    lines.extend(
        [
            "",
            "## Per-Case Results",
            "",
            (
                "| Case ID | Language | Smell Type | Expected | Detected | "
                "Findings | Latency (ms) | Outcome | Details |"
            ),
            "| --- | --- | --- | ---: | ---: | ---: | ---: | --- | --- |",
        ]
    )
    for res in summary.case_results:
        if res.error:
            outcome_label = "ERROR"
            detail = res.error
        elif res.is_clean:
            outcome_label = "FALSE POSITIVE" if res.findings else "PASS"
            detail = (
                "; ".join(
                    f"L{f.line} [{f.category.value}] {f.title}" for f in res.findings
                )
                if res.findings
                else "No false positives"
            )
        else:
            outcome_label = (
                "DETECTED" if res.detected_count == res.expected_count else "MISSED"
            )
            if res.findings:
                detail = "; ".join(
                    f"L{f.line} [{f.category.value}/{f.severity.value}] {f.title}"
                    for f in res.findings
                )
            else:
                detail = "No findings returned"

        safe_detail = detail.replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{res.case.id}` | `{res.case.language}` | `{res.case.smell_type}` | "
            f"{res.expected_count} | {res.detected_count} | {len(res.findings)} | "
            f"{res.latency_ms:.1f} | {outcome_label} | {safe_detail} |"
        )

    lines.append("")
    return "\n".join(lines)


def run_evaluation(
    *,
    dataset_dir: Path = DEFAULT_DATASET_DIR,
    results_path: Path = DEFAULT_RESULTS_PATH,
    provider_override: str | None = None,
    model_override: str | None = None,
    min_severity_override: str | None = None,
    line_tolerance: int = DEFAULT_LINE_TOLERANCE,
    llm_client: LLMClient | None = None,
) -> EvalSummary:
    """Execute evaluation over dataset_dir and write report to results_path."""
    cases = load_dataset(dataset_dir)
    config = load_eval_config(
        provider_override=provider_override,
        model_override=model_override,
        min_severity_override=min_severity_override,
    )
    client = llm_client if llm_client is not None else create_llm_client(config)

    results = [
        evaluate_case(case, client, config, line_tolerance=line_tolerance)
        for case in cases
    ]
    summary = summarize_results(results)

    model_name = config.llm_model or config.llm_provider
    markdown = render_markdown_report(
        summary,
        provider=config.llm_provider,
        model=model_name,
        min_severity=config.min_severity_to_post,
        line_tolerance=line_tolerance,
    )
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(markdown, encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint for eval/run_eval.py."""
    parser = argparse.ArgumentParser(
        description="Run AutoReview evaluation harness on labeled diff cases.",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=DEFAULT_DATASET_DIR,
        help="Directory containing labeled *.json eval cases.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_RESULTS_PATH,
        help="Output path for the markdown evaluation report.",
    )
    parser.add_argument(
        "--provider",
        default=None,
        help="Override LLM_PROVIDER (e.g. gemini or fake).",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override LLM_MODEL.",
    )
    parser.add_argument(
        "--min-severity",
        default=None,
        help="Override MIN_SEVERITY_TO_POST (critical|major|minor|nit|info).",
    )
    parser.add_argument(
        "--line-tolerance",
        type=int,
        default=DEFAULT_LINE_TOLERANCE,
        help="Line proximity tolerance for matching expected findings (default: 2).",
    )
    args = parser.parse_args(argv)

    config = load_eval_config(
        provider_override=args.provider,
        model_override=args.model,
        min_severity_override=args.min_severity,
    )
    summary = run_evaluation(
        dataset_dir=args.dataset_dir,
        results_path=args.output,
        provider_override=args.provider,
        model_override=args.model,
        min_severity_override=args.min_severity,
        line_tolerance=args.line_tolerance,
    )
    model_name = config.llm_model or config.llm_provider
    print(
        format_console_report(
            summary,
            provider=config.llm_provider,
            model=model_name,
        )
    )
    print(f"\nWrote markdown report to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
