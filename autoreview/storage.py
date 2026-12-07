"""SQLAlchemy 2.0 SQLite persistence layer, review queries, and in-memory store."""

from __future__ import annotations

import logging
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Protocol

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    event,
    func,
    select,
)
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    relationship,
    sessionmaker,
)
from sqlalchemy.pool import StaticPool

from autoreview.models import Category, Finding, Severity

logger = logging.getLogger(__name__)

ReviewStatus = Literal["success", "failed"]
DemoDataMode = Literal["none", "all", "mixed"]
DEMO_DELIVERY_PREFIX = "demo-seed-"
SUPPORTED_DATE_RANGES: tuple[int, ...] = (7, 30, 90)
_SEVERITIES_ORDERED: tuple[str, ...] = ("critical", "major", "minor", "info")
_SEVERITY_RANK: dict[str, int] = {
    "critical": 4,
    "major": 3,
    "minor": 2,
    "info": 1,
}


def _as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class Base(DeclarativeBase):
    """Declarative base for AutoReview ORM tables."""


class ReviewRow(Base):
    """Persisted pull request review record."""

    __tablename__ = "reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    delivery_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    repo: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    pr_number: Mapped[int] = mapped_column(Integer, nullable=False)
    pr_title: Mapped[str] = mapped_column(String(500), nullable=False)
    pr_author: Mapped[str] = mapped_column(String(255), nullable=False)
    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    files_reviewed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    files_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )

    findings: Mapped[list[FindingRow]] = relationship(
        back_populates="review",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class FindingRow(Base):
    """Individual code review finding linked to a ReviewRow."""

    __tablename__ = "findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    review_id: Mapped[int] = mapped_column(
        ForeignKey("reviews.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    file: Mapped[str] = mapped_column(String(1024), nullable=False)
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    severity: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    suggestion: Mapped[str | None] = mapped_column(Text, nullable=True)

    review: Mapped[ReviewRow] = relationship(back_populates="findings")


@dataclass(frozen=True)
class ReviewRecord:
    """Domain payload representing a pull request review attempt."""

    delivery_id: str
    repo_full_name: str
    pr_number: int
    head_sha: str
    title: str
    author: str
    status: ReviewStatus
    summary: str | None = None
    error_message: str | None = None
    findings: tuple[Finding, ...] = ()
    model_used: str | None = None
    duration_seconds: float = 0.0
    reviewed_files_count: int = 0
    skipped_files_count: int = 0
    failed_files_count: int = 0
    inline_comments_count: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    id: int | None = None


@dataclass(frozen=True)
class StoredFinding:
    """Persisted finding returned for detail views."""

    id: int
    file: str
    line: int
    severity: str
    category: str
    title: str
    message: str
    suggestion: str | None = None


@dataclass(frozen=True)
class ReviewDetail:
    """Full review row plus its findings for GET /review/<id>."""

    id: int
    delivery_id: str
    repo: str
    pr_number: int
    pr_title: str
    pr_author: str
    pr_url: str
    head_sha: str
    status: str
    model: str | None
    files_reviewed: int
    files_skipped: int
    duration_ms: int
    error: str | None
    created_at: datetime
    findings: tuple[StoredFinding, ...]


@dataclass(frozen=True)
class DashboardKPIs:
    """Top-level KPI metrics for the dashboard."""

    total_reviews: int
    prs_reviewed: int
    total_findings: int
    avg_findings_per_pr: float
    avg_review_time_ms: float


@dataclass(frozen=True)
class FindingsPerDaySeries:
    """Daily stacked counts of findings broken down by severity."""

    labels: tuple[str, ...]
    critical: tuple[int, ...]
    major: tuple[int, ...]
    minor: tuple[int, ...]
    info: tuple[int, ...]


@dataclass(frozen=True)
class CategoryBreakdown:
    """Finding counts grouped by category."""

    labels: tuple[str, ...]
    counts: tuple[int, ...]


@dataclass(frozen=True)
class TopRepoStat:
    """Aggregate review and finding counts for a repository."""

    repo: str
    finding_count: int
    review_count: int


@dataclass(frozen=True)
class RecentReviewSummary:
    """Compact review row for the dashboard recent reviews table."""

    id: int
    repo: str
    pr_number: int
    pr_title: str
    pr_author: str
    pr_url: str
    head_sha: str
    status: str
    model: str | None
    files_reviewed: int
    files_skipped: int
    duration_ms: int
    finding_count: int
    created_at: datetime


@dataclass(frozen=True)
class DashboardStats:
    """Complete dashboard aggregate payload returned by GET /api/stats."""

    repo_filter: str | None
    days: int
    available_repos: tuple[str, ...]
    kpis: DashboardKPIs
    findings_per_day: FindingsPerDaySeries
    findings_by_category: CategoryBreakdown
    top_repos: tuple[TopRepoStat, ...]
    recent_reviews: tuple[RecentReviewSummary, ...]


class ReviewStorage(Protocol):
    """Storage interface for persisting and querying pull request reviews."""

    def has_successful_review(
        self,
        repo_full_name: str,
        pr_number: int,
        head_sha: str,
    ) -> bool:
        """Return True if (repo, PR, head_sha) was already reviewed successfully."""

    def save_review(self, record: ReviewRecord) -> None:
        """Persist a review outcome record."""

    def list_reviews(self) -> list[ReviewRecord]:
        """Return persisted review records ordered newest-first."""

    def get_review_detail(self, review_id: int) -> ReviewDetail | None:
        """Return a single review with its findings, or None if missing."""

    def list_repos(self) -> list[str]:
        """Return distinct repository names sorted alphabetically."""

    def get_demo_data_mode(self) -> DemoDataMode:
        """Return whether stored reviews are none, all, or mixed demo-seeded rows."""

    def get_dashboard_stats(
        self,
        *,
        repo: str | None = None,
        days: int = 30,
        now: datetime | None = None,
    ) -> DashboardStats:
        """Compute KPIs, charts, top repos, and recent reviews for the dashboard."""


def _pr_url(repo: str, pr_number: int) -> str:
    return f"https://github.com/{repo}/pull/{pr_number}"


def _build_date_labels(end_day: date, days: int) -> list[str]:
    start_day = end_day - timedelta(days=days - 1)
    return [(start_day + timedelta(days=offset)).isoformat() for offset in range(days)]


def _normalize_days(days: int) -> int:
    return days if days in SUPPORTED_DATE_RANGES else 30


def _normalize_repo(repo: str | None) -> str | None:
    if repo is None:
        return None
    cleaned = repo.strip()
    if not cleaned or cleaned.lower() == "all":
        return None
    return cleaned


def _row_to_record(row: ReviewRow) -> ReviewRecord:
    findings = tuple(
        Finding(
            file=f.file,
            line=f.line,
            severity=Severity(f.severity),
            category=Category(f.category),
            title=f.title,
            message=f.message,
            suggestion=f.suggestion,
        )
        for f in row.findings
    )
    status_val: ReviewStatus = "success" if row.status == "success" else "failed"
    return ReviewRecord(
        id=row.id,
        delivery_id=row.delivery_id,
        repo_full_name=row.repo,
        pr_number=row.pr_number,
        head_sha=row.head_sha,
        title=row.pr_title,
        author=row.pr_author,
        status=status_val,
        error_message=row.error,
        findings=findings,
        model_used=row.model,
        duration_seconds=row.duration_ms / 1000.0,
        reviewed_files_count=row.files_reviewed,
        skipped_files_count=row.files_skipped,
        created_at=_as_utc(row.created_at),
    )


class SQLiteReviewStorage:
    """SQLAlchemy 2.0 persistence backed by SQLite with WAL mode enabled."""

    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        self._engine = self._create_sqlite_engine(database_url)
        self._session_factory = sessionmaker(
            bind=self._engine,
            expire_on_commit=False,
        )
        Base.metadata.create_all(self._engine)

    @property
    def engine(self) -> Engine:
        """Return the underlying SQLAlchemy Engine."""
        return self._engine

    def close(self) -> None:
        """Dispose of the underlying SQLAlchemy engine connection pool."""
        self._engine.dispose()

    @staticmethod
    def _create_sqlite_engine(database_url: str) -> Engine:
        url = make_url(database_url)
        is_sqlite = url.drivername.startswith("sqlite")
        is_memory = is_sqlite and (url.database in (None, "", ":memory:"))

        if is_sqlite and not is_memory and url.database is not None:
            db_path = Path(url.database)
            db_path.parent.mkdir(parents=True, exist_ok=True)

        engine_kwargs: dict[str, Any] = {}
        if is_sqlite:
            engine_kwargs["connect_args"] = {"check_same_thread": False}
            if is_memory:
                engine_kwargs["poolclass"] = StaticPool

        engine = create_engine(database_url, **engine_kwargs)

        if is_sqlite:

            @event.listens_for(engine, "connect")
            def _configure_sqlite_connection(
                dbapi_connection: Any,
                _connection_record: Any,
            ) -> None:
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON;")
                if not is_memory:
                    # WAL allows concurrent dashboard reads alongside worker writes.
                    cursor.execute("PRAGMA journal_mode=WAL;")
                    cursor.execute("PRAGMA synchronous=NORMAL;")
                    cursor.execute("PRAGMA busy_timeout=5000;")
                cursor.close()

        return engine

    def has_successful_review(
        self,
        repo_full_name: str,
        pr_number: int,
        head_sha: str,
    ) -> bool:
        stmt = (
            select(ReviewRow.id)
            .where(
                ReviewRow.repo == repo_full_name,
                ReviewRow.pr_number == pr_number,
                ReviewRow.head_sha == head_sha,
                ReviewRow.status == "success",
            )
            .limit(1)
        )
        with self._session_factory() as session:
            return session.scalar(stmt) is not None

    def save_review(self, record: ReviewRecord) -> None:
        duration_ms = max(0, round(record.duration_seconds * 1000))
        review_row = ReviewRow(
            delivery_id=record.delivery_id,
            repo=record.repo_full_name,
            pr_number=record.pr_number,
            pr_title=record.title,
            pr_author=record.author,
            head_sha=record.head_sha,
            status=record.status,
            model=record.model_used,
            files_reviewed=record.reviewed_files_count,
            files_skipped=record.skipped_files_count,
            duration_ms=duration_ms,
            error=record.error_message,
            created_at=_as_utc(record.created_at),
            findings=[
                FindingRow(
                    file=finding.file,
                    line=finding.line,
                    severity=finding.severity.value,
                    category=finding.category.value,
                    title=finding.title,
                    message=finding.message,
                    suggestion=finding.suggestion,
                )
                for finding in record.findings
            ],
        )
        with self._session_factory() as session:
            try:
                session.add(review_row)
                session.commit()
            except IntegrityError:
                session.rollback()
                logger.warning(
                    "Duplicate delivery_id=%s ignored during persistence",
                    record.delivery_id,
                )

    def list_reviews(self) -> list[ReviewRecord]:
        stmt = select(ReviewRow).order_by(
            ReviewRow.created_at.desc(), ReviewRow.id.desc()
        )
        with self._session_factory() as session:
            rows = session.scalars(stmt).all()
            # Force load findings before session closes.
            for row in rows:
                _ = list(row.findings)
            return [_row_to_record(row) for row in rows]

    def get_review_detail(self, review_id: int) -> ReviewDetail | None:
        with self._session_factory() as session:
            row = session.get(ReviewRow, review_id)
            if row is None:
                return None

            findings_stmt = (
                select(FindingRow)
                .where(FindingRow.review_id == review_id)
                .order_by(
                    FindingRow.file.asc(), FindingRow.line.asc(), FindingRow.id.asc()
                )
            )
            finding_rows = session.scalars(findings_stmt).all()
            sorted_findings = sorted(
                finding_rows,
                key=lambda f: (
                    f.file,
                    -_SEVERITY_RANK.get(f.severity, 0),
                    f.line,
                    f.id,
                ),
            )
            return ReviewDetail(
                id=row.id,
                delivery_id=row.delivery_id,
                repo=row.repo,
                pr_number=row.pr_number,
                pr_title=row.pr_title,
                pr_author=row.pr_author,
                pr_url=_pr_url(row.repo, row.pr_number),
                head_sha=row.head_sha,
                status=row.status,
                model=row.model,
                files_reviewed=row.files_reviewed,
                files_skipped=row.files_skipped,
                duration_ms=row.duration_ms,
                error=row.error,
                created_at=_as_utc(row.created_at),
                findings=tuple(
                    StoredFinding(
                        id=f.id,
                        file=f.file,
                        line=f.line,
                        severity=f.severity,
                        category=f.category,
                        title=f.title,
                        message=f.message,
                        suggestion=f.suggestion,
                    )
                    for f in sorted_findings
                ),
            )

    def list_repos(self) -> list[str]:
        stmt = select(ReviewRow.repo).distinct().order_by(ReviewRow.repo.asc())
        with self._session_factory() as session:
            return list(session.scalars(stmt).all())

    def get_demo_data_mode(self) -> DemoDataMode:
        with self._session_factory() as session:
            total_count = int(session.scalar(select(func.count(ReviewRow.id))) or 0)
            if total_count == 0:
                return "none"
            demo_count = int(
                session.scalar(
                    select(func.count(ReviewRow.id)).where(
                        ReviewRow.delivery_id.startswith(DEMO_DELIVERY_PREFIX)
                    )
                )
                or 0
            )
        if demo_count == 0:
            return "none"
        if demo_count == total_count:
            return "all"
        return "mixed"

    def get_dashboard_stats(
        self,
        *,
        repo: str | None = None,
        days: int = 30,
        now: datetime | None = None,
    ) -> DashboardStats:
        resolved_days = _normalize_days(days)
        resolved_repo = _normalize_repo(repo)
        reference_now = _as_utc(now) if now is not None else datetime.now(UTC)
        cutoff = reference_now - timedelta(days=resolved_days)

        review_conditions: list[Any] = [ReviewRow.created_at >= cutoff]
        if resolved_repo is not None:
            review_conditions.append(ReviewRow.repo == resolved_repo)

        with self._session_factory() as session:
            available_repos = tuple(
                session.scalars(
                    select(ReviewRow.repo).distinct().order_by(ReviewRow.repo.asc())
                ).all()
            )

            kpi_row = session.execute(
                select(
                    func.count(ReviewRow.id),
                    func.coalesce(func.avg(ReviewRow.duration_ms), 0.0),
                ).where(*review_conditions)
            ).one()
            total_reviews = int(kpi_row[0] or 0)
            avg_review_time_ms = round(float(kpi_row[1] or 0.0), 1)

            distinct_prs_subq = (
                select(ReviewRow.repo, ReviewRow.pr_number)
                .where(*review_conditions, ReviewRow.status == "success")
                .distinct()
                .subquery()
            )
            prs_reviewed = int(
                session.scalar(select(func.count()).select_from(distinct_prs_subq)) or 0
            )

            total_findings = int(
                session.scalar(
                    select(func.count(FindingRow.id))
                    .select_from(FindingRow)
                    .join(ReviewRow, FindingRow.review_id == ReviewRow.id)
                    .where(*review_conditions)
                )
                or 0
            )
            avg_findings_per_pr = (
                round(total_findings / prs_reviewed, 2) if prs_reviewed > 0 else 0.0
            )

            day_expr = func.date(ReviewRow.created_at)
            daily_rows = session.execute(
                select(
                    day_expr.label("day"),
                    FindingRow.severity,
                    func.count(FindingRow.id),
                )
                .select_from(FindingRow)
                .join(ReviewRow, FindingRow.review_id == ReviewRow.id)
                .where(*review_conditions)
                .group_by(day_expr, FindingRow.severity)
            ).all()

            daily_counts: dict[str, dict[str, int]] = defaultdict(
                lambda: {sev: 0 for sev in _SEVERITIES_ORDERED}
            )
            for day_str, severity_val, count_val in daily_rows:
                if isinstance(day_str, str) and severity_val in _SEVERITIES_ORDERED:
                    daily_counts[day_str][severity_val] = int(count_val)

            labels = _build_date_labels(reference_now.date(), resolved_days)
            findings_per_day = FindingsPerDaySeries(
                labels=tuple(labels),
                critical=tuple(daily_counts[day]["critical"] for day in labels),
                major=tuple(daily_counts[day]["major"] for day in labels),
                minor=tuple(daily_counts[day]["minor"] for day in labels),
                info=tuple(daily_counts[day]["info"] for day in labels),
            )

            category_rows = session.execute(
                select(FindingRow.category, func.count(FindingRow.id))
                .select_from(FindingRow)
                .join(ReviewRow, FindingRow.review_id == ReviewRow.id)
                .where(*review_conditions)
                .group_by(FindingRow.category)
                .order_by(func.count(FindingRow.id).desc(), FindingRow.category.asc())
            ).all()
            findings_by_category = CategoryBreakdown(
                labels=tuple(str(row[0]) for row in category_rows),
                counts=tuple(int(row[1]) for row in category_rows),
            )

            finding_count_col = func.count(FindingRow.id).label("finding_count")
            review_count_col = func.count(func.distinct(ReviewRow.id)).label(
                "review_count"
            )
            top_repo_rows = session.execute(
                select(
                    ReviewRow.repo,
                    finding_count_col,
                    review_count_col,
                )
                .select_from(ReviewRow)
                .outerjoin(FindingRow, FindingRow.review_id == ReviewRow.id)
                .where(*review_conditions)
                .group_by(ReviewRow.repo)
                .order_by(finding_count_col.desc(), ReviewRow.repo.asc())
                .limit(10)
            ).all()
            top_repos = tuple(
                TopRepoStat(
                    repo=str(row[0]),
                    finding_count=int(row[1]),
                    review_count=int(row[2]),
                )
                for row in top_repo_rows
            )

            recent_rows = session.execute(
                select(ReviewRow, func.count(FindingRow.id).label("finding_count"))
                .outerjoin(FindingRow, FindingRow.review_id == ReviewRow.id)
                .where(*review_conditions)
                .group_by(ReviewRow.id)
                .order_by(ReviewRow.created_at.desc(), ReviewRow.id.desc())
                .limit(20)
            ).all()
            recent_reviews = tuple(
                RecentReviewSummary(
                    id=review_row.id,
                    repo=review_row.repo,
                    pr_number=review_row.pr_number,
                    pr_title=review_row.pr_title,
                    pr_author=review_row.pr_author,
                    pr_url=_pr_url(review_row.repo, review_row.pr_number),
                    head_sha=review_row.head_sha,
                    status=review_row.status,
                    model=review_row.model,
                    files_reviewed=review_row.files_reviewed,
                    files_skipped=review_row.files_skipped,
                    duration_ms=review_row.duration_ms,
                    finding_count=int(finding_cnt),
                    created_at=_as_utc(review_row.created_at),
                )
                for review_row, finding_cnt in recent_rows
            )

        return DashboardStats(
            repo_filter=resolved_repo,
            days=resolved_days,
            available_repos=available_repos,
            kpis=DashboardKPIs(
                total_reviews=total_reviews,
                prs_reviewed=prs_reviewed,
                total_findings=total_findings,
                avg_findings_per_pr=avg_findings_per_pr,
                avg_review_time_ms=avg_review_time_ms,
            ),
            findings_per_day=findings_per_day,
            findings_by_category=findings_by_category,
            top_repos=top_repos,
            recent_reviews=recent_reviews,
        )


class InMemoryReviewStorage:
    """Thread-safe in-memory ReviewStorage for isolated unit tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[ReviewRecord] = []
        self._successful_keys: set[tuple[str, int, str]] = set()
        self._next_id = 1

    def has_successful_review(
        self,
        repo_full_name: str,
        pr_number: int,
        head_sha: str,
    ) -> bool:
        key = (repo_full_name, pr_number, head_sha)
        with self._lock:
            return key in self._successful_keys

    def save_review(self, record: ReviewRecord) -> None:
        with self._lock:
            assigned_id = record.id if record.id is not None else self._next_id
            self._next_id = max(self._next_id, assigned_id + 1)
            stored = ReviewRecord(
                id=assigned_id,
                delivery_id=record.delivery_id,
                repo_full_name=record.repo_full_name,
                pr_number=record.pr_number,
                head_sha=record.head_sha,
                title=record.title,
                author=record.author,
                status=record.status,
                summary=record.summary,
                error_message=record.error_message,
                findings=record.findings,
                model_used=record.model_used,
                duration_seconds=record.duration_seconds,
                reviewed_files_count=record.reviewed_files_count,
                skipped_files_count=record.skipped_files_count,
                failed_files_count=record.failed_files_count,
                inline_comments_count=record.inline_comments_count,
                created_at=_as_utc(record.created_at),
            )
            self._records.append(stored)
            if record.status == "success":
                self._successful_keys.add(
                    (record.repo_full_name, record.pr_number, record.head_sha)
                )

    def list_reviews(self) -> list[ReviewRecord]:
        with self._lock:
            return list(reversed(self._records))

    def get_review_detail(self, review_id: int) -> ReviewDetail | None:
        with self._lock:
            match = next((r for r in self._records if r.id == review_id), None)
        if match is None:
            return None
        sorted_findings = sorted(
            enumerate(match.findings, start=1),
            key=lambda item: (
                item[1].file,
                -_SEVERITY_RANK.get(item[1].severity.value, 0),
                item[1].line,
                item[0],
            ),
        )
        return ReviewDetail(
            id=match.id or 0,
            delivery_id=match.delivery_id,
            repo=match.repo_full_name,
            pr_number=match.pr_number,
            pr_title=match.title,
            pr_author=match.author,
            pr_url=_pr_url(match.repo_full_name, match.pr_number),
            head_sha=match.head_sha,
            status=match.status,
            model=match.model_used,
            files_reviewed=match.reviewed_files_count,
            files_skipped=match.skipped_files_count,
            duration_ms=max(0, round(match.duration_seconds * 1000)),
            error=match.error_message,
            created_at=match.created_at,
            findings=tuple(
                StoredFinding(
                    id=idx,
                    file=f.file,
                    line=f.line,
                    severity=f.severity.value,
                    category=f.category.value,
                    title=f.title,
                    message=f.message,
                    suggestion=f.suggestion,
                )
                for idx, f in sorted_findings
            ),
        )

    def list_repos(self) -> list[str]:
        with self._lock:
            return sorted({r.repo_full_name for r in self._records})

    def get_demo_data_mode(self) -> DemoDataMode:
        with self._lock:
            total_count = len(self._records)
            if total_count == 0:
                return "none"
            demo_count = sum(
                1
                for record in self._records
                if record.delivery_id.startswith(DEMO_DELIVERY_PREFIX)
            )
        if demo_count == 0:
            return "none"
        if demo_count == total_count:
            return "all"
        return "mixed"

    def get_dashboard_stats(
        self,
        *,
        repo: str | None = None,
        days: int = 30,
        now: datetime | None = None,
    ) -> DashboardStats:
        resolved_days = _normalize_days(days)
        resolved_repo = _normalize_repo(repo)
        reference_now = _as_utc(now) if now is not None else datetime.now(UTC)
        cutoff = reference_now - timedelta(days=resolved_days)

        with self._lock:
            all_records = list(self._records)

        available_repos = tuple(sorted({r.repo_full_name for r in all_records}))
        filtered = [
            r
            for r in all_records
            if _as_utc(r.created_at) >= cutoff
            and (resolved_repo is None or r.repo_full_name == resolved_repo)
        ]

        total_reviews = len(filtered)
        prs_reviewed = len(
            {(r.repo_full_name, r.pr_number) for r in filtered if r.status == "success"}
        )
        all_findings = [(r, f) for r in filtered for f in r.findings]
        total_findings = len(all_findings)
        avg_findings_per_pr = (
            round(total_findings / prs_reviewed, 2) if prs_reviewed > 0 else 0.0
        )
        durations = [max(0, round(r.duration_seconds * 1000)) for r in filtered]
        avg_review_time_ms = (
            round(sum(durations) / total_reviews, 1) if total_reviews > 0 else 0.0
        )

        daily_counts: dict[str, dict[str, int]] = defaultdict(
            lambda: {sev: 0 for sev in _SEVERITIES_ORDERED}
        )
        category_counts: Counter[str] = Counter()
        repo_findings: Counter[str] = Counter()
        repo_reviews: Counter[str] = Counter()

        for rec in filtered:
            repo_reviews[rec.repo_full_name] += 1
            repo_findings[rec.repo_full_name] += len(rec.findings)

        for rec, finding in all_findings:
            day_str = _as_utc(rec.created_at).date().isoformat()
            if finding.severity.value in _SEVERITIES_ORDERED:
                daily_counts[day_str][finding.severity.value] += 1
            category_counts[finding.category.value] += 1

        labels = _build_date_labels(reference_now.date(), resolved_days)
        findings_per_day = FindingsPerDaySeries(
            labels=tuple(labels),
            critical=tuple(daily_counts[day]["critical"] for day in labels),
            major=tuple(daily_counts[day]["major"] for day in labels),
            minor=tuple(daily_counts[day]["minor"] for day in labels),
            info=tuple(daily_counts[day]["info"] for day in labels),
        )

        sorted_cats = sorted(
            category_counts.items(),
            key=lambda item: (-item[1], item[0]),
        )
        findings_by_category = CategoryBreakdown(
            labels=tuple(k for k, _ in sorted_cats),
            counts=tuple(v for _, v in sorted_cats),
        )

        top_repos = tuple(
            TopRepoStat(
                repo=repo_name,
                finding_count=repo_findings[repo_name],
                review_count=repo_reviews[repo_name],
            )
            for repo_name in sorted(
                repo_reviews.keys(),
                key=lambda name: (-repo_findings[name], name),
            )[:10]
        )

        sorted_recent = sorted(
            filtered,
            key=lambda r: (_as_utc(r.created_at), r.id or 0),
            reverse=True,
        )[:20]
        recent_reviews = tuple(
            RecentReviewSummary(
                id=r.id or 0,
                repo=r.repo_full_name,
                pr_number=r.pr_number,
                pr_title=r.title,
                pr_author=r.author,
                pr_url=_pr_url(r.repo_full_name, r.pr_number),
                head_sha=r.head_sha,
                status=r.status,
                model=r.model_used,
                files_reviewed=r.reviewed_files_count,
                files_skipped=r.skipped_files_count,
                duration_ms=max(0, round(r.duration_seconds * 1000)),
                finding_count=len(r.findings),
                created_at=_as_utc(r.created_at),
            )
            for r in sorted_recent
        )

        return DashboardStats(
            repo_filter=resolved_repo,
            days=resolved_days,
            available_repos=available_repos,
            kpis=DashboardKPIs(
                total_reviews=total_reviews,
                prs_reviewed=prs_reviewed,
                total_findings=total_findings,
                avg_findings_per_pr=avg_findings_per_pr,
                avg_review_time_ms=avg_review_time_ms,
            ),
            findings_per_day=findings_per_day,
            findings_by_category=findings_by_category,
            top_repos=top_repos,
            recent_reviews=recent_reviews,
        )
