"""Unified diff parser, line mapper, and file filter utilities."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Protocol

_HUNK_HEADER_RE = re.compile(
    r"^@@ -(?P<old_start>\d+)(?:,(?P<old_count>\d+))? "
    r"\+(?P<new_start>\d+)(?:,(?P<new_count>\d+))? @@(?P<context>.*)$"
)

_IGNORED_DIR_PARTS: frozenset[str] = frozenset(
    {
        "node_modules",
        "dist",
        "build",
        "vendor",
        ".venv",
        "venv",
        "__pycache__",
        ".next",
        "coverage",
    }
)

_LOCKFILE_NAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pipfile.lock",
        "cargo.lock",
        "composer.lock",
        "gemfile.lock",
        "uv.lock",
        "bun.lock",
        "bun.lockb",
        "shrinkwrap.json",
        "npm-shrinkwrap.json",
    }
)

_MINIFIED_SUFFIXES: tuple[str, ...] = (
    ".min.js",
    ".min.mjs",
    ".min.cjs",
    ".min.css",
    ".bundle.js",
    ".chunk.js",
    ".js.map",
    ".css.map",
)

_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".tiff",
        ".tif",
        ".avif",
        ".svg",
        ".psd",
        ".ai",
        ".woff",
        ".woff2",
        ".ttf",
        ".otf",
        ".eot",
        ".pdf",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".jar",
        ".war",
        ".whl",
        ".so",
        ".dylib",
        ".dll",
        ".exe",
        ".bin",
        ".pyc",
        ".pyo",
        ".class",
        ".o",
        ".a",
        ".mp3",
        ".mp4",
        ".mov",
        ".avi",
        ".wav",
        ".sqlite",
        ".db",
    }
)


class DiffParseError(ValueError):
    """Raised when a unified diff hunk header cannot be parsed."""


class PRFileLike(Protocol):
    """Structural type for PR file entries passed to filter_and_parse_files."""

    filename: str
    status: str
    patch: str | None
    additions: int
    deletions: int


@dataclass(frozen=True)
class DiffHunk:
    """Single hunk extracted from a unified diff patch."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class ParsedPatch:
    """Parsed unified diff with new-side line mapping and LLM-annotated text."""

    hunks: tuple[DiffHunk, ...]
    valid_lines: frozenset[int]
    line_map: dict[int, str]
    annotated_patch: str


@dataclass(frozen=True)
class SkippedFile:
    """File excluded from LLM review along with the skip reason."""

    filename: str
    reason: str


@dataclass(frozen=True)
class ParsedFileDiff:
    """Parsed PR file diff ready for LLM review."""

    filename: str
    status: str
    additions: int
    deletions: int
    parsed_patch: ParsedPatch
    previous_filename: str | None = None


def parse_patch(patch: str) -> ParsedPatch:
    """Parse a unified-diff patch string into hunks and new-side line mappings.

    Tracks added (`+`) and context (` `) lines on the right (new) side of the
    diff, ignoring removed (`-`) lines and `\\ No newline at end of file`
    markers when incrementing new-side line numbers.
    """
    if not patch:
        return ParsedPatch(
            hunks=(),
            valid_lines=frozenset(),
            line_map={},
            annotated_patch="",
        )

    hunks: list[DiffHunk] = []
    valid_lines: set[int] = set()
    line_map: dict[int, str] = {}
    annotated_lines: list[str] = []

    current_header: str | None = None
    current_old_start = 0
    current_old_count = 0
    current_new_start = 0
    current_new_count = 0
    current_hunk_lines: list[str] = []
    new_line = 0

    def _flush_hunk() -> None:
        if current_header is None:
            return
        hunks.append(
            DiffHunk(
                old_start=current_old_start,
                old_count=current_old_count,
                new_start=current_new_start,
                new_count=current_new_count,
                header=current_header,
                lines=tuple(current_hunk_lines),
            )
        )

    for raw_line in patch.splitlines():
        if raw_line.startswith("@@"):
            match = _HUNK_HEADER_RE.match(raw_line)
            if match is None:
                raise DiffParseError(f"Invalid unified diff hunk header: {raw_line!r}")

            _flush_hunk()
            current_header = raw_line
            current_old_start = int(match.group("old_start"))
            current_old_count = (
                int(match.group("old_count"))
                if match.group("old_count") is not None
                else 1
            )
            current_new_start = int(match.group("new_start"))
            current_new_count = (
                int(match.group("new_count"))
                if match.group("new_count") is not None
                else 1
            )
            current_hunk_lines = []
            new_line = current_new_start
            annotated_lines.append(raw_line)
            continue

        if current_header is None:
            # Skip git diff headers (diff --git, ---, +++, rename from/to) before hunks.
            continue

        current_hunk_lines.append(raw_line)

        if raw_line.startswith("\\"):
            # "\ No newline at end of file" does not advance line counters.
            annotated_lines.append(raw_line)
        elif raw_line.startswith("+"):
            text = raw_line[1:]
            valid_lines.add(new_line)
            line_map[new_line] = text
            annotated_lines.append(f"{new_line:>4} +{text}")
            new_line += 1
        elif raw_line.startswith("-"):
            text = raw_line[1:]
            annotated_lines.append(f"     -{text}")
        elif raw_line.startswith(" ") or raw_line == "":
            text = raw_line[1:] if raw_line.startswith(" ") else ""
            valid_lines.add(new_line)
            line_map[new_line] = text
            annotated_lines.append(f"{new_line:>4}  {text}")
            new_line += 1
        else:
            raise DiffParseError(f"Unexpected diff line prefix: {raw_line!r}")

    _flush_hunk()

    return ParsedPatch(
        hunks=tuple(hunks),
        valid_lines=frozenset(valid_lines),
        line_map=line_map,
        annotated_patch="\n".join(annotated_lines),
    )


def should_skip_file(
    filename: str,
    status: str,
    patch: str | None,
    max_patch_lines: int,
) -> str | None:
    """Return a human-readable skip reason if a PR file should not be reviewed."""
    normalized_status = status.strip().lower()
    if normalized_status in {"removed", "deleted"}:
        return "deleted file"

    path = PurePosixPath(filename)
    lower_parts = [part.lower() for part in path.parts]
    dir_parts = lower_parts[:-1]
    basename = lower_parts[-1] if lower_parts else ""

    for dir_part in dir_parts:
        if dir_part in _IGNORED_DIR_PARTS:
            return f"generated or vendored path ({dir_part})"

    if basename in _LOCKFILE_NAMES or basename.endswith(".lock"):
        return "lockfile"

    if basename.endswith(_MINIFIED_SUFFIXES):
        return "minified or source-map file"

    suffix = path.suffix.lower()
    if suffix in _BINARY_EXTENSIONS:
        return f"binary or image file ({suffix})"

    if patch is None or not patch.strip():
        return "missing or empty patch"

    patch_line_count = len(patch.splitlines())
    if patch_line_count > max_patch_lines:
        return f"patch exceeds MAX_PATCH_LINES ({patch_line_count} > {max_patch_lines})"

    return None


def _extract_file_fields(
    entry: PRFileLike | Mapping[str, Any],
) -> tuple[str, str, str | None, int, int, str | None]:
    if isinstance(entry, Mapping):
        return (
            str(entry["filename"]),
            str(entry["status"]),
            entry.get("patch"),
            int(entry.get("additions", 0)),
            int(entry.get("deletions", 0)),
            entry.get("previous_filename"),
        )
    return (
        entry.filename,
        entry.status,
        entry.patch,
        entry.additions,
        entry.deletions,
        getattr(entry, "previous_filename", None),
    )


def filter_and_parse_files(
    files: Sequence[PRFileLike | Mapping[str, Any]],
    max_patch_lines: int,
) -> tuple[list[ParsedFileDiff], list[SkippedFile]]:
    """Filter PR files and parse remaining patches into ParsedFileDiff entries."""
    parsed_files: list[ParsedFileDiff] = []
    skipped_files: list[SkippedFile] = []

    for entry in files:
        filename, status, patch, additions, deletions, prev_filename = (
            _extract_file_fields(entry)
        )
        reason = should_skip_file(filename, status, patch, max_patch_lines)
        if reason is not None:
            skipped_files.append(SkippedFile(filename=filename, reason=reason))
            continue

        assert patch is not None  # Guaranteed by should_skip_file.
        parsed_patch = parse_patch(patch)
        if not parsed_patch.hunks:
            skipped_files.append(
                SkippedFile(filename=filename, reason="no diff hunks in patch")
            )
            continue

        parsed_files.append(
            ParsedFileDiff(
                filename=filename,
                status=status,
                additions=additions,
                deletions=deletions,
                parsed_patch=parsed_patch,
                previous_filename=prev_filename,
            )
        )

    return parsed_files, skipped_files
