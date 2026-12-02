"""Manual smoke-test script to run the real LLM reviewer against a sample diff."""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

# Allow running directly as `python scripts/try_llm.py` without PYTHONPATH=.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from autoreview.config import AppConfig, ConfigError, load_config  # noqa: E402
from autoreview.diff_parser import filter_and_parse_files  # noqa: E402
from autoreview.github_client import PRFile  # noqa: E402
from autoreview.llm import (  # noqa: E402
    LLMAuthError,
    LLMClient,
    LLMInvalidResponseError,
    LLMModelNotFoundError,
    LLMRateLimitError,
    LLMTimeoutError,
    create_llm_client,
)
from autoreview.models import Finding  # noqa: E402

SAMPLE_DB_PATCH = "\n".join(
    [
        "@@ -1,8 +1,15 @@",
        " import sqlite3",
        " ",
        '-DB_PATH = "app.db"',
        '+DB_PATH = "app.db"',
        '+DB_PASSWORD = "prod-db-password-9941"',
        " ",
        " ",
        " def get_user_by_email(conn: sqlite3.Connection, email: str) -> tuple | None:",
        "     cursor = conn.cursor()",
        '-    cursor.execute("SELECT id, email FROM users WHERE email = ?", (email,))',
        "-    return cursor.fetchone()",
        "+    try:",
        "+        query = f\"SELECT id, email FROM users WHERE email = '{email}'\"",
        "+        cursor.execute(query)",
        "+        return cursor.fetchone()",
        "+    except:",
        "+        pass",
        "+    return None",
    ]
)


def parse_dotenv(dotenv_path: Path) -> dict[str, str]:
    """Parse key=value pairs from a .env file using stdlib only."""
    if not dotenv_path.is_file():
        return {}

    parsed: dict[str, str] = {}
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            parsed[key] = value
    return parsed


def load_real_provider_config(
    dotenv_path: Path,
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    """Load config from .env + environ and require a non-fake LLM provider."""
    dotenv_values = parse_dotenv(dotenv_path)
    base_env = dict(os.environ if environ is None else environ)
    merged: dict[str, str] = {**dotenv_values, **base_env}

    # try-llm only calls the LLM provider, so GitHub secrets are optional here.
    if not merged.get("GITHUB_TOKEN", "").strip():
        merged["GITHUB_TOKEN"] = "unused-in-try-llm"
    if not merged.get("GITHUB_WEBHOOK_SECRET", "").strip():
        merged["GITHUB_WEBHOOK_SECRET"] = "unused-in-try-llm"

    config = load_config(merged)
    if config.llm_provider == "fake":
        raise ConfigError(
            "LLM_PROVIDER is set to 'fake'. Set LLM_PROVIDER to a real provider "
            "(for example 'gemini') in .env to run try-llm."
        )
    return config


def redact_secret(text: str, secret: str) -> str:
    """Ensure the API key never appears in printed output or error messages."""
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def format_findings_table(findings: list[Finding]) -> str:
    """Format validated findings into a readable fixed-width table."""
    if not findings:
        return "No findings returned."

    headers = ("Line", "Severity", "Category", "Title", "Message")
    rows = [
        (
            str(f.line),
            f.severity.value,
            f.category.value,
            f.title,
            f.message.replace("\n", " "),
        )
        for f in findings
    ]

    widths = [
        max(len(headers[col]), *(len(row[col]) for row in rows))
        for col in range(len(headers))
    ]
    # Keep title and message readable without blowing out wide terminals.
    widths[3] = min(widths[3], 40)
    widths[4] = min(widths[4], 70)

    def _clip(value: str, width: int) -> str:
        if len(value) <= width:
            return value.ljust(width)
        return (value[: width - 3] + "...").ljust(width)

    def _fmt_row(values: tuple[str, ...]) -> str:
        return " | ".join(_clip(values[i], widths[i]) for i in range(len(headers)))

    separator = "-+-".join("-" * w for w in widths)
    lines = [_fmt_row(headers), separator, *(_fmt_row(row) for row in rows)]
    return "\n".join(lines)


def classify_error(exc: Exception) -> tuple[str, str]:
    """Map an exception to one of the explicit diagnostic failure categories."""
    if isinstance(exc, LLMAuthError):
        return "Invalid API Key", str(exc)
    if isinstance(exc, LLMModelNotFoundError):
        return "Wrong Model Name", str(exc)
    if isinstance(exc, LLMRateLimitError):
        return "Rate Limit", str(exc)
    if isinstance(exc, LLMTimeoutError):
        return "Timeout", str(exc)
    if isinstance(exc, LLMInvalidResponseError):
        return "Invalid JSON from Model", str(exc)
    if isinstance(exc, ConfigError):
        msg = str(exc)
        if "LLM_API_KEY" in msg:
            return "Invalid API Key", msg
        if "LLM_MODEL" in msg:
            return "Wrong Model Name", msg
        return "Configuration Error", msg
    return "LLM Error", str(exc)


def run_try_llm(
    *,
    dotenv_path: Path | None = None,
    client: LLMClient | None = None,
    config: AppConfig | None = None,
) -> int:
    """Execute the real LLM smoke test and print table, raw output, and timing."""
    resolved_dotenv = dotenv_path or (_REPO_ROOT / ".env")
    api_key = ""

    try:
        resolved_config = (
            config if config is not None else load_real_provider_config(resolved_dotenv)
        )
        api_key = resolved_config.llm_api_key
        resolved_client = (
            client if client is not None else create_llm_client(resolved_config)
        )
    except Exception as exc:
        label, detail = classify_error(exc)
        print(f"ERROR [{label}]: {redact_secret(detail, api_key)}", file=sys.stderr)
        return 1

    sample_file = PRFile(
        filename="app/db.py",
        status="modified",
        patch=SAMPLE_DB_PATCH,
        additions=10,
        deletions=3,
    )
    parsed_files, skipped_files = filter_and_parse_files(
        [sample_file],
        max_patch_lines=resolved_config.max_patch_lines,
    )
    if skipped_files or not parsed_files:
        reason = skipped_files[0].reason if skipped_files else "empty patch"
        print(f"ERROR [Diff Parser]: Sample patch skipped ({reason})", file=sys.stderr)
        return 1

    annotated_patch = parsed_files[0].parsed_patch.annotated_patch
    print(
        f"Provider: {resolved_config.llm_provider} | Model: {resolved_config.llm_model}"
    )
    print("\n--- Annotated Patch (app/db.py) ---")
    print(annotated_patch)

    start = time.perf_counter()
    try:
        result = resolved_client.review_file(
            "app/db.py",
            annotated_patch,
            language_hint="python",
        )
        elapsed = time.perf_counter() - start
    except Exception as exc:
        elapsed = time.perf_counter() - start
        label, detail = classify_error(exc)
        print(f"\nElapsed time: {elapsed:.2f}s")
        print(f"ERROR [{label}]: {redact_secret(detail, api_key)}", file=sys.stderr)
        return 1

    raw_response = redact_secret(resolved_client.last_raw_response or "", api_key)
    model_used = getattr(resolved_client, "last_model_used", None)

    print(f"\nElapsed time: {elapsed:.2f}s")
    if model_used:
        print(f"Model used: {model_used}")
    print("\n--- Raw Model Response ---")
    print(raw_response or "(empty)")

    if resolved_client.last_validation_error is not None:
        err_msg = redact_secret(resolved_client.last_validation_error, api_key)
        print(
            f"\nERROR [Invalid JSON from Model]: {err_msg}",
            file=sys.stderr,
        )
        return 1

    print(f"\nSummary: {result.summary}")
    print("\n--- Validated Findings ---")
    print(format_findings_table(result.findings))
    return 0


def main() -> int:
    """CLI entrypoint for scripts/try_llm.py."""
    return run_try_llm()


if __name__ == "__main__":
    raise SystemExit(main())
