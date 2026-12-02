"""Tests for dashboard routes, JSON stats API, empty state, and Basic Auth."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from autoreview.app import create_app
from autoreview.config import load_config
from autoreview.models import Category, Finding, Severity
from autoreview.storage import ReviewRecord, ReviewStorage


def _basic_auth_header(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _seed_sample_reviews(storage: ReviewStorage) -> list[int]:
    now = datetime.now(UTC)
    storage.save_review(
        ReviewRecord(
            delivery_id="dash-1",
            repo_full_name="acme/backend",
            pr_number=101,
            head_sha="deadbeef1111",
            title="Harden SQL queries",
            author="alice",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.5,
            reviewed_files_count=3,
            skipped_files_count=1,
            created_at=now - timedelta(hours=3),
            findings=(
                Finding(
                    file="db/queries.py",
                    line=18,
                    severity=Severity.CRITICAL,
                    category=Category.SECURITY,
                    title="SQL injection",
                    message="Use parameterized queries.",
                    suggestion="cursor.execute(sql, (user_id,))",
                ),
                Finding(
                    file="db/queries.py",
                    line=42,
                    severity=Severity.MINOR,
                    category=Category.MAINTAINABILITY,
                    title="Remove TODO",
                    message="Track TODO in issue tracker.",
                ),
                Finding(
                    file="api/views.py",
                    line=9,
                    severity=Severity.MAJOR,
                    category=Category.ERROR_HANDLING,
                    title="Bare except clause",
                    message="Catch specific exceptions.",
                ),
            ),
        )
    )
    storage.save_review(
        ReviewRecord(
            delivery_id="dash-2",
            repo_full_name="acme/frontend",
            pr_number=24,
            head_sha="cafebabe2222",
            title="Update navbar styles",
            author="bob",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=0.8,
            reviewed_files_count=1,
            skipped_files_count=0,
            created_at=now - timedelta(days=15),
            findings=(
                Finding(
                    file="src/nav.ts",
                    line=5,
                    severity=Severity.INFO,
                    category=Category.STYLE,
                    title="Consistent spacing",
                    message="Align margin tokens.",
                ),
            ),
        )
    )
    return [r.id for r in storage.list_reviews() if r.id is not None]


def test_dashboard_empty_state_and_api_stats() -> None:
    app = create_app(testing=True)
    client = app.test_client()

    page = client.get("/")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "No reviews recorded yet" in html

    stats_resp = client.get("/api/stats")
    assert stats_resp.status_code == 200
    payload = stats_resp.get_json()
    assert payload["kpis"]["total_reviews"] == 0
    assert payload["kpis"]["prs_reviewed"] == 0
    assert payload["kpis"]["total_findings"] == 0
    assert payload["recent_reviews"] == []


def test_dashboard_views_and_stats_filtering() -> None:
    app = create_app(testing=True)
    storage: ReviewStorage = app.extensions["autoreview_storage"]
    review_ids = _seed_sample_reviews(storage)
    client = app.test_client()

    # Main dashboard renders KPIs, Chart.js pinned CDN, PR links, and detail links
    home = client.get("/")
    assert home.status_code == 200
    html = home.get_data(as_text=True)
    assert "chart.js@4.6.2" in html
    assert "Harden SQL queries" in html
    assert "https://github.com/acme/backend/pull/101" in html
    assert f"/review/{review_ids[1]}" in html

    # Stats endpoint with repo + 7-day filters excludes the 15-day-old frontend review
    stats_7 = client.get("/api/stats?days=7").get_json()
    assert stats_7["filters"]["days"] == 7
    assert stats_7["kpis"]["total_reviews"] == 1
    assert stats_7["kpis"]["total_findings"] == 3
    assert stats_7["top_repos"][0]["repo"] == "acme/backend"

    stats_frontend = client.get("/api/stats?repo=acme/frontend&days=30").get_json()
    assert stats_frontend["filters"]["repo"] == "acme/frontend"
    assert stats_frontend["kpis"]["total_reviews"] == 1
    assert stats_frontend["kpis"]["total_findings"] == 1
    assert stats_frontend["findings_by_category"] == {
        "labels": ["style"],
        "counts": [1],
    }

    # Review detail groups findings by file and severity
    backend_review_id = next(
        r.id for r in storage.list_reviews() if r.repo_full_name == "acme/backend"
    )
    detail_resp = client.get(f"/review/{backend_review_id}")
    assert detail_resp.status_code == 200
    detail_html = detail_resp.get_data(as_text=True)
    assert "db/queries.py" in detail_html
    assert "api/views.py" in detail_html
    assert "SQL injection" in detail_html
    assert "cursor.execute(sql, (user_id,))" in detail_html

    missing_resp = client.get("/review/999999")
    assert missing_resp.status_code == 404


def test_dashboard_basic_auth_protects_dashboard_only() -> None:
    webhook_secret = "hook-secret"
    config = load_config(
        {
            "LLM_PROVIDER": "fake",
            "GITHUB_TOKEN": "ghp_test_token",
            "GITHUB_WEBHOOK_SECRET": webhook_secret,
            "DASHBOARD_PASSWORD": "super-secret-dashboard-pw",
        },
        testing=True,
    )
    app = create_app(config=config, testing=True)
    storage: ReviewStorage = app.extensions["autoreview_storage"]
    ids = _seed_sample_reviews(storage)
    client = app.test_client()

    # Dashboard routes reject missing or wrong credentials
    for path in ("/", f"/review/{ids[0]}", "/api/stats"):
        unauth = client.get(path)
        assert unauth.status_code == 401
        assert "Basic" in unauth.headers.get("WWW-Authenticate", "")

        wrong = client.get(path, headers=_basic_auth_header("admin", "wrong-pw"))
        assert wrong.status_code == 401

        authed = client.get(
            path,
            headers=_basic_auth_header("admin", "super-secret-dashboard-pw"),
        )
        assert authed.status_code == 200

    # /healthz remains public without Basic Auth
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.get_json() == {"status": "ok"}

    # /webhook remains public (authenticated by HMAC signature, not Basic Auth)
    body = json.dumps({"zen": "Keep it logically awesome."}).encode("utf-8")
    sig = (
        "sha256="
        + hmac.new(
            webhook_secret.encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()
    )
    ping = client.post(
        "/webhook",
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "ping",
            "X-Hub-Signature-256": sig,
        },
    )
    assert ping.status_code == 200
    assert ping.get_json() == {"msg": "pong"}


def test_dashboard_header_shows_demo_badge_when_all_rows_seeded() -> None:
    app = create_app(testing=True)
    storage: ReviewStorage = app.extensions["autoreview_storage"]
    storage.save_review(
        ReviewRecord(
            delivery_id="demo-seed-001",
            repo_full_name="acme/demo",
            pr_number=12,
            head_sha="abc123456789",
            title="Seeded PR",
            author="alice",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.1,
            reviewed_files_count=2,
            skipped_files_count=0,
        )
    )
    review_id = storage.list_reviews()[0].id
    client = app.test_client()

    home_html = client.get("/").get_data(as_text=True)
    assert ">Demo data</span>" in home_html
    assert "Includes demo data" not in home_html

    detail_html = client.get(f"/review/{review_id}").get_data(as_text=True)
    assert ">Demo data</span>" in detail_html
    assert "Includes demo data" not in detail_html


def test_dashboard_header_shows_mixed_badge_and_none_for_live_only() -> None:
    app = create_app(testing=True)
    storage: ReviewStorage = app.extensions["autoreview_storage"]
    client = app.test_client()

    # Empty DB: no demo badge
    empty_html = client.get("/").get_data(as_text=True)
    assert "demo-badge" not in empty_html

    # Live review only: no demo badge
    storage.save_review(
        ReviewRecord(
            delivery_id="gh-live-delivery-1",
            repo_full_name="acme/live",
            pr_number=5,
            head_sha="live12345678",
            title="Live PR",
            author="bob",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.0,
            reviewed_files_count=1,
            skipped_files_count=0,
        )
    )
    live_html = client.get("/").get_data(as_text=True)
    assert "demo-badge" not in live_html

    # Add a seeded row alongside the live row: mixed badge
    storage.save_review(
        ReviewRecord(
            delivery_id="demo-seed-002",
            repo_full_name="acme/demo",
            pr_number=6,
            head_sha="demo12345678",
            title="Demo PR",
            author="alice",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.2,
            reviewed_files_count=1,
            skipped_files_count=0,
        )
    )
    mixed_html = client.get("/").get_data(as_text=True)
    assert ">Includes demo data</span>" in mixed_html
    assert ">Demo data</span>" not in mixed_html


def test_category_doughnut_palette_excludes_severity_colors() -> None:
    js_path = (
        Path(__file__).resolve().parent.parent
        / "autoreview"
        / "dashboard"
        / "static"
        / "dashboard.js"
    )
    js_source = js_path.read_text(encoding="utf-8")
    category_section = js_source.split("findingsByCategoryChart", maxsplit=1)[1]

    for severity_hex in ("#ef4444", "#f97316", "#eab308", "#3b82f6", "#2563eb"):
        assert severity_hex not in category_section


def test_dashboard_header_shows_demo_badge_when_all_rows_seeded() -> None:
    app = create_app(testing=True)
    storage: ReviewStorage = app.extensions["autoreview_storage"]
    storage.save_review(
        ReviewRecord(
            delivery_id="demo-seed-001",
            repo_full_name="acme/demo",
            pr_number=12,
            head_sha="abc123456789",
            title="Seeded PR",
            author="alice",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.1,
            reviewed_files_count=2,
            skipped_files_count=0,
        )
    )
    review_id = storage.list_reviews()[0].id
    client = app.test_client()

    home_html = client.get("/").get_data(as_text=True)
    assert ">Demo data</span>" in home_html
    assert "Includes demo data" not in home_html

    detail_html = client.get(f"/review/{review_id}").get_data(as_text=True)
    assert ">Demo data</span>" in detail_html
    assert "Includes demo data" not in detail_html


def test_dashboard_header_shows_mixed_badge_and_none_for_live_only() -> None:
    app = create_app(testing=True)
    storage: ReviewStorage = app.extensions["autoreview_storage"]
    client = app.test_client()

    # Empty DB: no demo badge
    empty_html = client.get("/").get_data(as_text=True)
    assert "demo-badge" not in empty_html

    # Live review only: no demo badge
    storage.save_review(
        ReviewRecord(
            delivery_id="gh-live-delivery-1",
            repo_full_name="acme/live",
            pr_number=5,
            head_sha="live12345678",
            title="Live PR",
            author="bob",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.0,
            reviewed_files_count=1,
            skipped_files_count=0,
        )
    )
    live_html = client.get("/").get_data(as_text=True)
    assert "demo-badge" not in live_html

    # Add a seeded row alongside the live row: mixed badge
    storage.save_review(
        ReviewRecord(
            delivery_id="demo-seed-002",
            repo_full_name="acme/demo",
            pr_number=6,
            head_sha="demo12345678",
            title="Demo PR",
            author="alice",
            status="success",
            model_used="gemini-4-hydrogen",
            duration_seconds=1.2,
            reviewed_files_count=1,
            skipped_files_count=0,
        )
    )
    mixed_html = client.get("/").get_data(as_text=True)
    assert ">Includes demo data</span>" in mixed_html
    assert ">Demo data</span>" not in mixed_html


def test_category_doughnut_palette_excludes_severity_colors() -> None:
    js_path = (
        Path(__file__).resolve().parent.parent
        / "autoreview"
        / "dashboard"
        / "static"
        / "dashboard.js"
    )
    js_source = js_path.read_text(encoding="utf-8")
    category_section = js_source.split("findingsByCategoryChart", maxsplit=1)[1]

    for severity_hex in ("#ef4444", "#f97316", "#eab308", "#3b82f6", "#2563eb"):
        assert severity_hex not in category_section

