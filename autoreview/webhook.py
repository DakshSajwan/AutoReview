"""GitHub webhook signature verification, filtering, and job dispatch."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from collections import OrderedDict
from typing import Any

from flask import Blueprint, Response, current_app, jsonify, request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
)

from autoreview.config import AppConfig
from autoreview.worker import ReviewJob, ReviewWorker

SUPPORTED_PR_ACTIONS: frozenset[str] = frozenset(
    {"opened", "synchronize", "reopened", "ready_for_review"}
)

webhook_bp = Blueprint("webhook", __name__)


class DeliveryDeduplicator:
    """Thread-safe bounded cache of seen GitHub delivery IDs."""

    def __init__(self, max_entries: int = 10_000) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self._max_entries = max_entries
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._lock = threading.Lock()

    def mark_seen(self, delivery_id: str) -> bool:
        """Record delivery_id if new. Returns True if new, False if duplicate."""
        with self._lock:
            if delivery_id in self._seen:
                self._seen.move_to_end(delivery_id)
                return False
            self._seen[delivery_id] = None
            if len(self._seen) > self._max_entries:
                self._seen.popitem(last=False)
            return True


class _GitHubUser(BaseModel):
    model_config = ConfigDict(extra="ignore")

    login: StrictStr = Field(min_length=1)
    type: StrictStr | None = None


class _GitHubHead(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sha: StrictStr = Field(min_length=1)


class _GitHubRepository(BaseModel):
    model_config = ConfigDict(extra="ignore")

    full_name: StrictStr = Field(min_length=1)


class _GitHubPullRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    number: StrictInt = Field(gt=0)
    title: StrictStr
    draft: StrictBool = False
    user: _GitHubUser
    head: _GitHubHead


class _GitHubInstallation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictInt = Field(gt=0)


class _PullRequestPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    action: StrictStr = Field(min_length=1)
    repository: _GitHubRepository
    pull_request: _GitHubPullRequest
    sender: _GitHubUser
    installation: _GitHubInstallation | None = None


def verify_signature(
    raw_body: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify X-Hub-Signature-256 using HMAC-SHA256 and constant-time compare."""
    # Reject empty secrets so misconfigured deployments never accept forged payloads.
    if not secret or not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False

    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    expected = f"sha256={digest}"
    return hmac.compare_digest(expected, signature_header)


def _error_response(message: str, status_code: int) -> tuple[Response, int]:
    return jsonify({"error": message}), status_code


def _parse_json_object(raw_body: bytes) -> dict[str, Any] | None:
    try:
        decoded = raw_body.decode("utf-8")
        parsed = json.loads(decoded)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


@webhook_bp.post("/webhook")
def handle_webhook() -> tuple[Response, int]:
    """Handle incoming GitHub webhook deliveries."""
    config: AppConfig = current_app.extensions["autoreview_config"]

    missing_vars = config.missing_webhook_vars()
    if missing_vars:
        return _error_response(
            f"webhook not configured (missing {', '.join(missing_vars)})",
            503,
        )

    # Read raw bytes and verify HMAC before parsing any JSON.
    raw_body = request.get_data(cache=False, as_text=False)
    signature_header = request.headers.get("X-Hub-Signature-256")
    if not verify_signature(raw_body, signature_header, config.github_webhook_secret):
        return _error_response("Invalid or missing webhook signature", 401)

    event = request.headers.get("X-GitHub-Event", "").strip()
    if not event:
        return _error_response("Missing X-GitHub-Event header", 400)

    if event == "ping":
        return jsonify({"msg": "pong"}), 200

    if event != "pull_request":
        return jsonify({"msg": "ignored"}), 202

    delivery_id = request.headers.get("X-GitHub-Delivery", "").strip()
    if not delivery_id:
        return _error_response("Missing X-GitHub-Delivery header", 400)

    payload_dict = _parse_json_object(raw_body)
    if payload_dict is None:
        return _error_response("Malformed JSON payload", 400)

    try:
        payload = _PullRequestPayload.model_validate(payload_dict)
    except ValidationError:
        return _error_response("Malformed pull_request payload", 400)

    if payload.sender.type == "Bot":
        return jsonify({"msg": "ignored"}), 202

    if payload.action not in SUPPORTED_PR_ACTIONS:
        return jsonify({"msg": "ignored"}), 202

    if payload.pull_request.draft:
        return jsonify({"msg": "ignored"}), 202

    deduplicator: DeliveryDeduplicator = current_app.extensions["autoreview_dedup"]
    if not deduplicator.mark_seen(delivery_id):
        return jsonify({"msg": "duplicate"}), 202

    job = ReviewJob(
        delivery_id=delivery_id,
        repo_full_name=payload.repository.full_name,
        pr_number=payload.pull_request.number,
        head_sha=payload.pull_request.head.sha,
        github_token=config.github_token,
        title=payload.pull_request.title,
        author=payload.pull_request.user.login,
        installation_id=(
            payload.installation.id if payload.installation is not None else None
        ),
    )

    worker: ReviewWorker = current_app.extensions["autoreview_worker"]
    worker.submit(job)

    return jsonify({"msg": "accepted", "delivery_id": delivery_id}), 202
