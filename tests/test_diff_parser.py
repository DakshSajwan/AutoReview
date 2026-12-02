"""Tests for unified diff parsing, line mapping, and file filtering."""

from __future__ import annotations

import pytest

from autoreview.diff_parser import (
    DiffParseError,
    filter_and_parse_files,
    parse_patch,
    should_skip_file,
)
from autoreview.github_client import PRFile

MULTI_HUNK_PATCH = """\
@@ -10,6 +10,7 @@ def greet(name: str) -> str:
     cleaned = name.strip()
-    if not cleaned:
-        return "hello"
+    if cleaned == "":
+        return "hello, stranger"
+    # Keep greeting polite
     return f"hello, {cleaned}"
@@ -40,4 +41,5 @@ def farewell(name: str) -> str:
     if not name:
         return "bye"
+    # Added trailing exclamation
     return f"bye, {name}!"
\\ No newline at end of file"""


def test_parse_multi_hunk_patch_line_numbers_and_text() -> None:
    parsed = parse_patch(MULTI_HUNK_PATCH)

    assert len(parsed.hunks) == 2
    assert parsed.hunks[0].old_start == 10
    assert parsed.hunks[0].new_start == 10
    assert parsed.hunks[1].old_start == 40
    assert parsed.hunks[1].new_start == 41

    # Hunk 1 new-side lines:
    # 10: context ("    cleaned = name.strip()")
    # (2 deleted lines do NOT advance new_line)
    # 11: added ("    if cleaned == \"\":")
    # 12: added ("        return \"hello, stranger\"")
    # 13: added ("    # Keep greeting polite")
    # 14: context ("    return f\"hello, {cleaned}\"")
    #
    # Hunk 2 new-side lines:
    # 41: context ("    if not name:")
    # 42: context ("        return \"bye\"")
    # 43: added ("    # Added trailing exclamation")
    # 44: context ("    return f\"bye, {name}!\"")
    # ("\ No newline at end of file" does NOT advance line count)
    assert parsed.valid_lines == frozenset({10, 11, 12, 13, 14, 41, 42, 43, 44})
    assert parsed.line_map == {
        10: "    cleaned = name.strip()",
        11: '    if cleaned == "":',
        12: '        return "hello, stranger"',
        13: "    # Keep greeting polite",
        14: '    return f"hello, {cleaned}"',
        41: "    if not name:",
        42: '        return "bye"',
        43: "    # Added trailing exclamation",
        44: '    return f"bye, {name}!"',
    }


def test_parse_patch_annotated_output_prefixes_real_line_numbers() -> None:
    parsed = parse_patch(MULTI_HUNK_PATCH)
    lines = parsed.annotated_patch.splitlines()

    assert lines[0] == "@@ -10,6 +10,7 @@ def greet(name: str) -> str:"
    assert lines[1] == "  10      cleaned = name.strip()"
    assert lines[2] == "     -    if not cleaned:"
    assert lines[3] == '     -        return "hello"'
    assert lines[4] == '  11 +    if cleaned == "":'
    assert lines[5] == '  12 +        return "hello, stranger"'
    assert lines[6] == "  13 +    # Keep greeting polite"
    assert lines[7] == '  14      return f"hello, {cleaned}"'
    assert lines[8] == "@@ -40,4 +41,5 @@ def farewell(name: str) -> str:"
    assert lines[11] == "  43 +    # Added trailing exclamation"
    assert lines[12] == '  44      return f"bye, {name}!"'
    assert lines[13] == "\\ No newline at end of file"


def test_parse_patch_handles_git_headers_and_single_line_hunk() -> None:
    patch = """\
diff --git a/old_name.py b/new_name.py
rename from old_name.py
rename to new_name.py
--- a/old_name.py
+++ b/new_name.py
@@ -1 +1 @@
-VERSION = "0.1"
+VERSION = "0.2"
\\ No newline at end of file"""

    parsed = parse_patch(patch)

    assert len(parsed.hunks) == 1
    assert parsed.hunks[0].old_count == 1
    assert parsed.hunks[0].new_count == 1
    assert parsed.valid_lines == frozenset({1})
    assert parsed.line_map == {1: 'VERSION = "0.2"'}


def test_parse_patch_raises_on_invalid_hunk_header() -> None:
    with pytest.raises(DiffParseError, match="Invalid unified diff hunk header"):
        parse_patch("@@ malformed @@\n+line")


@pytest.mark.parametrize(
    ("filename", "status", "patch", "expected_fragment"),
    [
        ("package-lock.json", "modified", "@@ -1 +1 @@\n+a", "lockfile"),
        ("frontend/yarn.lock", "modified", "@@ -1 +1 @@\n+a", "lockfile"),
        ("poetry.lock", "modified", "@@ -1 +1 @@\n+a", "lockfile"),
        ("uv.lock", "modified", "@@ -1 +1 @@\n+a", "lockfile"),
        ("static/app.min.js", "added", "@@ -0,0 +1 @@\n+x", "minified"),
        ("static/site.min.css", "added", "@@ -0,0 +1 @@\n+x", "minified"),
        ("node_modules/pkg/index.js", "added", "@@ -0,0 +1 @@\n+x", "node_modules"),
        ("web/dist/bundle.js", "modified", "@@ -1 +1 @@\n+x", "dist"),
        ("build/output.py", "added", "@@ -0,0 +1 @@\n+x", "build"),
        ("assets/logo.png", "added", None, "binary or image"),
        ("docs/manual.pdf", "added", None, "binary or image"),
        ("autoreview/old.py", "removed", "@@ -1 +0,0 @@\n-x", "deleted"),
        ("autoreview/big.py", "modified", None, "missing or empty patch"),
    ],
)
def test_should_skip_file_reasons(
    filename: str,
    status: str,
    patch: str | None,
    expected_fragment: str,
) -> None:
    reason = should_skip_file(filename, status, patch, max_patch_lines=600)
    assert reason is not None
    assert expected_fragment in reason


def test_should_skip_file_respects_max_patch_lines() -> None:
    patch_5 = "@@ -1,4 +1,4 @@\n" + "\n".join(["+line"] * 4)
    assert should_skip_file("app.py", "modified", patch_5, max_patch_lines=5) is None

    reason = should_skip_file("app.py", "modified", patch_5, max_patch_lines=4)
    assert reason is not None
    assert "MAX_PATCH_LINES" in reason


def test_should_not_skip_root_build_py() -> None:
    assert should_skip_file("build.py", "modified", "@@ -1 +1 @@\n+x", 600) is None


def test_filter_and_parse_files_handles_renamed_and_deleted_files() -> None:
    files = [
        PRFile(
            filename="autoreview/renamed_mod.py",
            status="renamed",
            previous_filename="autoreview/old_mod.py",
            patch="@@ -1,2 +1,2 @@\n def ok():\n-    return 1\n+    return 2",
            additions=1,
            deletions=1,
        ),
        PRFile(
            filename="autoreview/pure_rename.py",
            status="renamed",
            previous_filename="autoreview/prev.py",
            patch=None,
        ),
        PRFile(
            filename="autoreview/gone.py",
            status="removed",
            patch="@@ -1 +0,0 @@\n-old",
            deletions=1,
        ),
        PRFile(
            filename="package-lock.json",
            status="modified",
            patch="@@ -1 +1 @@\n+{}",
            additions=1,
        ),
    ]

    parsed, skipped = filter_and_parse_files(files, max_patch_lines=600)

    assert len(parsed) == 1
    assert parsed[0].filename == "autoreview/renamed_mod.py"
    assert parsed[0].previous_filename == "autoreview/old_mod.py"
    assert parsed[0].parsed_patch.valid_lines == frozenset({1, 2})

    assert [(s.filename, s.reason) for s in skipped] == [
        ("autoreview/pure_rename.py", "missing or empty patch"),
        ("autoreview/gone.py", "deleted file"),
        ("package-lock.json", "lockfile"),
    ]
