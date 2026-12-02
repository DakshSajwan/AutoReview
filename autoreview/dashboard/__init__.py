"""Web dashboard blueprint, HTTP Basic Auth guard, and JSON stats endpoint."""

from __future__ import annotations

import hmac
from collections import Counter, defaultdict
from typing import Any

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    render_template,
    request,
)

from autoreview.config import AppConfig
from autoreview.storage import (
    SUPPORTED_DATE_RANGES,
    DashboardStats,
    ReviewStorage,
    StoredFinding,
)

dashboard_bp = Blueprint(
    "dashboard",
    __name__,
    template_folder="templates",
    static_folder="static",
    static_url_path="/dashboard/static",
)


def _unauthorized_response() -> Response:
    return Response(
        "Authentication required",
        status=401,
        headers={"WWW-Authenticate": 'Basic realm="AutoReview Dashboard"'},
    )


@dashboard_bp.before_request
def _require_dashboard_auth() -> Response | None:
    """Enforce HTTP Basic Auth on dashboard routes when DASHBOARD_PASSWORD is set."""
    config: AppConfig = current_app.extensions["autoreview_config"]
    expected_password = config.dashboard_password
    if not expected_password:
        return None

    auth = request.authorization
    if auth is None or auth.type != "basic" or auth.password is None:
        return _unauthorized_response()

    if not hmac.compare_digest(
        auth.password.encode("utf-8"),
        expected_password.encode("utf-8"),
    ):
        return _unauthorized_response()

    return None


@dashboard_bp.context_processor
def _inject_demo_data_mode() -> dict[str, str]:
    storage: ReviewStorage = current_app.extensions["autoreview_storage"]
    return {"demo_data_mode": storage.get_demo_data_mode()}


def _parse_filter_params() -> tuple[str | None, int]:
    raw_repo = request.args.get("repo", "").strip()
    repo = raw_repo if raw_repo and raw_repo.lower() != "all" else None

    raw_days = request.args.get("days", "30").strip()
    try:
        parsed_days = int(raw_days)
    except ValueError:
        parsed_days = 30
    days = parsed_days if parsed_days in SUPPORTED_DATE_RANGES else 30
    return repo, days


def _format_duration_ms(duration_ms: float) -> str:
    if duration_ms <= 0:
        return "0 ms"
    if duration_ms < 1000:
        return f"{round(duration_ms)} ms"
    return f"{duration_ms / 1000:.2f} s"


def _serialize_stats(stats: DashboardStats) -> dict[str, Any]:
    return {
        "filters": {
            "repo": stats.repo_filter,
            "days": stats.days,
            "available_repos": list(stats.available_repos),
        },
        "kpis": {
            "total_reviews": stats.kpis.total_reviews,
            "prs_reviewed": stats.kpis.prs_reviewed,
            "total_findings": stats.kpis.total_findings,
            "avg_findings_per_pr": stats.kpis.avg_findings_per_pr,
            "avg_review_time_ms": stats.kpis.avg_review_time_ms,
        },
        "findings_per_day": {
            "labels": list(stats.findings_per_day.labels),
            "series": {
                "critical": list(stats.findings_per_day.critical),
                "major": list(stats.findings_per_day.major),
                "minor": list(stats.findings_per_day.minor),
                "info": list(stats.findings_per_day.info),
            },
        },
        "findings_by_category": {
            "labels": list(stats.findings_by_category.labels),
            "counts": list(stats.findings_by_category.counts),
        },
        "top_repos": [
            {
                "repo": item.repo,
                "finding_count": item.finding_count,
                "review_count": item.review_count,
            }
            for item in stats.top_repos
        ],
        "recent_reviews": [
            {
                "id": item.id,
                "repo": item.repo,
                "pr_number": item.pr_number,
                "pr_title": item.pr_title,
                "pr_author": item.pr_author,
                "pr_url": item.pr_url,
                "head_sha": item.head_sha,
                "status": item.status,
                "model": item.model,
                "files_reviewed": item.files_reviewed,
                "files_skipped": item.files_skipped,
                "duration_ms": item.duration_ms,
                "finding_count": item.finding_count,
                "created_at": item.created_at.isoformat(),
            }
            for item in stats.recent_reviews
        ],
    }


@dashboard_bp.get("/")
def index() -> tuple[str, int]:
    """Render the main AutoReview analytics dashboard."""
    storage: ReviewStorage = current_app.extensions["autoreview_storage"]
    config: AppConfig = current_app.extensions["autoreview_config"]
    repo, days = _parse_filter_params()
    stats = storage.get_dashboard_stats(repo=repo, days=days)
    return (
        render_template(
            "index.html",
            stats=stats,
            selected_repo=stats.repo_filter or "",
            selected_days=stats.days,
            supported_days=SUPPORTED_DATE_RANGES,
            auth_enabled=bool(config.dashboard_password),
            format_duration=_format_duration_ms,
        ),
        200,
    )


@dashboard_bp.get("/review/<int:review_id>")
def review_detail(review_id: int) -> tuple[str, int]:
    """Render detailed findings for a single pull request review."""
    storage: ReviewStorage = current_app.extensions["autoreview_storage"]
    detail = storage.get_review_detail(review_id)
    if detail is None:
        return (
            render_template("review_not_found.html", review_id=review_id),
            404,
        )

    grouped: dict[str, list[StoredFinding]] = defaultdict(list)
    severity_counts: Counter[str] = Counter()
    for finding in detail.findings:
        grouped[finding.file].append(finding)
        severity_counts[finding.severity] += 1

    return (
        render_template(
            "review_detail.html",
            detail=detail,
            grouped_findings=list(grouped.items()),
            severity_counts=severity_counts,
            format_duration=_format_duration_ms,
        ),
        200,
    )


@dashboard_bp.get("/api/stats")
def api_stats() -> tuple[Response, int]:
    """Return aggregate dashboard metrics and chart series as JSON."""
    storage: ReviewStorage = current_app.extensions["autoreview_storage"]
    repo, days = _parse_filter_params()
    stats = storage.get_dashboard_stats(repo=repo, days=days)
    return jsonify(_serialize_stats(stats)), 200
