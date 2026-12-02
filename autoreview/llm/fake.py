"""Deterministic fake LLM client for tests and local demo mode."""

from __future__ import annotations

import re

from autoreview.llm.base import LLMClient
from autoreview.models import Category, Finding, ReviewResult, Severity

_ADDED_LINE_RE = re.compile(r"^\s*(\d+)\s+\+(.*)$")


class FakeLLM(LLMClient):
    """Deterministic rule-based LLM stand-in requiring no network or API key."""

    def __init__(self, canned_result: ReviewResult | None = None) -> None:
        self._canned_result = canned_result

    def review_file(
        self,
        file_path: str,
        annotated_patch: str,
        language_hint: str | None = None,
    ) -> ReviewResult:
        """Produce deterministic review findings from an annotated unified diff."""
        self.last_validation_error = None
        self.last_model_used = "fake"
        if self._canned_result is not None:
            return self._canned_result

        findings: list[Finding] = []
        for line in annotated_patch.splitlines():
            match = _ADDED_LINE_RE.match(line)
            if match is None:
                continue

            line_num = int(match.group(1))
            code = match.group(2)

            if "eval(" in code or "exec(" in code:
                findings.append(
                    Finding(
                        file=file_path,
                        line=line_num,
                        severity=Severity.CRITICAL,
                        category=Category.SECURITY,
                        title="Avoid dynamic code execution",
                        message=(
                            "Dynamic execution via eval/exec can allow arbitrary code "
                            "execution on untrusted inputs."
                        ),
                        suggestion="Use ast.literal_eval or explicit dispatch instead.",
                    )
                )
            elif "TODO" in code or "FIXME" in code:
                findings.append(
                    Finding(
                        file=file_path,
                        line=line_num,
                        severity=Severity.MINOR,
                        category=Category.MAINTAINABILITY,
                        title="Unresolved TODO/FIXME in added code",
                        message=(
                            "Track deferred work in an issue rather than leaving an "
                            "unresolved TODO/FIXME marker in new code."
                        ),
                    )
                )

        if not findings:
            lang = language_hint or "code"
            summary = f"FakeLLM reviewed {file_path} ({lang}): no issues detected."
        else:
            summary = f"FakeLLM reviewed {file_path}: found {len(findings)} issue(s)."

        return ReviewResult(summary=summary, findings=findings)
