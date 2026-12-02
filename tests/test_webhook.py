"""Tests for POST /webhook signature verification, filtering, and dispatch."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

import pytest

from autoreview.app import create_app
from autoreview.config import load_config
from autoreview.worker import ReviewJob, ReviewWorker

WEBHOOK_SECRET = "test-webhook-secret"
GITHUB_TOKEN = "ghp_test_token"


def _sign_body(raw_body: bytes, secret: str = WEBHOOK_SECRET) -> str:
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def _make_pr_payload(
    *,
    action: str = "opened",
    draft: bool = False,
    sender_type: str = "User",
    sender_login: str = "octocat",
    pr_number: int = 17,
    title: str = "Add webhook handler",
    head_sha: str = "deadbeef1234567890",
    repo_full_name: str = "acme/autoreview",
    installation_id: int | None = 555,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "action": action,
        "number": pr_number,
        "repository": {
            "id": 1001,
            "name": repo_full_name.split("/")[-1],
            "full_name": repo_full_name,
            "private": False,
        },
        "pull_request": {
            "id": 2002,
            "number": pr_number,
            "state": "open",
            "title": title,
            "draft": draft,
            "user": {
                "login": sender_login,
                "id": 1,
                "type": sender_type,
            },
            "head": {
                "ref": "feature/webhook",
                "sha": head_sha,
            },
            "base": {
                "ref": "main",
                "sha": "0000000000000000",
            },
        },
        "sender": {
            "login": sender_login,
            "id": 1,
            "type": sender_type,
        },
    }
    if installation_id is not None:
        payload["installation"] = {"id": installation_id}
    return payload


@pytest.fixture()
def webhook_app():
    recorded_jobs: list[ReviewJob] = []
    config = load_config(
        {
            "LLM_PROVIDER": "fake",
            "GITHUB_TOKEN": GITHUB_TOKEN,
            "GITHUB_WEBHOOK_SECRET": WEBHOOK_SECRET,
        },
        testing=True,
    )
    app = create_app(config=config, testing=True)
    # Replace default worker so tests capture submitted ReviewJobs synchronously.
    old_worker: ReviewWorker = app.extensions["autoreview_worker"]
    old_worker.shutdown(wait=True)

    test_worker = ReviewWorker(max_workers=2, handler=recorded_jobs.append)
    app.extensions["autoreview_worker"] = test_worker
    try:
        yield app, recorded_jobs
    finally:
        test_worker.shutdown(wait=True)


def _post_webhook(
    client,
    raw_body: bytes,
    *,
    event: str | None = "pull_request",
    delivery_id: str | None = "delivery-1",
    signature: str | None = None,
    sign: bool = True,
):
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if event is not None:
        headers["X-GitHub-Event"] = event
    if delivery_id is not None:
        headers["X-GitHub-Delivery"] = delivery_id
    if signature is not None:
        headers["X-Hub-Signature-256"] = signature
    elif sign:
        headers["X-Hub-Signature-256"] = _sign_body(raw_body)
    return client.post("/webhook", data=raw_body, headers=headers)


def test_valid_signature_queues_review_job(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    payload = _make_pr_payload(action="opened", installation_id=777)
    raw = json.dumps(payload).encode("utf-8")

    response = _post_webhook(client, raw, delivery_id="deliv-valid-1")
    app.extensions["autoreview_worker"].shutdown(wait=True)

    assert response.status_code == 202
    assert response.get_json() == {"msg": "accepted", "delivery_id": "deliv-valid-1"}
    assert len(jobs) == 1
    assert jobs[0] == ReviewJob(
        delivery_id="deliv-valid-1",
        repo_full_name="acme/autoreview",
        pr_number=17,
        head_sha="deadbeef1234567890",
        github_token=GITHUB_TOKEN,
        title="Add webhook handler",
        author="octocat",
        installation_id=777,
    )


def test_bad_signature_rejected_before_json_parse(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    # Invalid JSON body proves signature verification runs before JSON parsing.
    raw = b"{not-valid-json"

    response = _post_webhook(client, raw, signature="sha256=deadbeef")

    assert response.status_code == 401
    assert "error" in response.get_json()
    assert jobs == []


def test_missing_signature_rejected_before_json_parse(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = b"{not-valid-json"

    response = _post_webhook(client, raw, sign=False)

    assert response.status_code == 401
    assert "error" in response.get_json()
    assert jobs == []


def test_ping_event_returns_pong(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps({"zen": "Keep it logically awesome."}).encode("utf-8")

    response = _post_webhook(client, raw, event="ping", delivery_id="deliv-ping")

    assert response.status_code == 200
    assert response.get_json() == {"msg": "pong"}
    assert jobs == []


@pytest.mark.parametrize("event_name", ["push", "issues", "issue_comment", "check_run"])
def test_non_pull_request_events_are_ignored(webhook_app, event_name: str) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps({"ref": "refs/heads/main"}).encode("utf-8")

    response = _post_webhook(client, raw, event=event_name, delivery_id="deliv-ign")

    assert response.status_code == 202
    assert response.get_json() == {"msg": "ignored"}
    assert jobs == []


def test_draft_pr_is_skipped(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps(_make_pr_payload(draft=True)).encode("utf-8")

    response = _post_webhook(client, raw, delivery_id="deliv-draft")

    assert response.status_code == 202
    assert response.get_json() == {"msg": "ignored"}
    assert jobs == []


def test_bot_sender_is_skipped(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps(
        _make_pr_payload(sender_type="Bot", sender_login="autoreview[bot]")
    ).encode("utf-8")

    response = _post_webhook(client, raw, delivery_id="deliv-bot")

    assert response.status_code == 202
    assert response.get_json() == {"msg": "ignored"}
    assert jobs == []


@pytest.mark.parametrize(
    "action",
    ["opened", "synchronize", "reopened", "ready_for_review"],
)
def test_supported_actions_queue_review_job(webhook_app, action: str) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps(_make_pr_payload(action=action, installation_id=None)).encode(
        "utf-8"
    )

    response = _post_webhook(client, raw, delivery_id=f"deliv-{action}")
    app.extensions["autoreview_worker"].shutdown(wait=True)

    assert response.status_code == 202
    assert response.get_json() == {
        "msg": "accepted",
        "delivery_id": f"deliv-{action}",
    }
    assert len(jobs) == 1
    assert jobs[0].delivery_id == f"deliv-{action}"
    assert jobs[0].installation_id is None


@pytest.mark.parametrize("action", ["closed", "labeled", "edited", "assigned"])
def test_unsupported_pr_actions_are_ignored(webhook_app, action: str) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps(_make_pr_payload(action=action)).encode("utf-8")

    response = _post_webhook(client, raw, delivery_id=f"deliv-{action}")

    assert response.status_code == 202
    assert response.get_json() == {"msg": "ignored"}
    assert jobs == []


def test_duplicate_delivery_does_not_trigger_second_review(webhook_app) -> None:
    app, jobs = webhook_app
    client = app.test_client()
    raw = json.dumps(_make_pr_payload(action="opened")).encode("utf-8")

    first = _post_webhook(client, raw, delivery_id="deliv-dup-1")
    second = _post_webhook(client, raw, delivery_id="deliv-dup-1")
    app.extensions["autoreview_worker"].shutdown(wait=True)

    assert first.status_code == 202
    assert first.get_json() == {"msg": "accepted", "delivery_id": "deliv-dup-1"}
    assert second.status_code == 202
    assert second.get_json() == {"msg": "duplicate"}
    assert len(jobs) == 1


@pytest.mark.parametrize(
    ("raw_body", "event", "delivery_id"),
    [
        (b"{bad json", "pull_request", "deliv-bad-1"),
        (b'["not", "an", "object"]', "pull_request", "deliv-bad-2"),
        (b'{"action": "opened"}', "pull_request", "deliv-bad-3"),
        (b'{"action": "opened"}', None, "deliv-bad-4"),
        (b'{"action": "opened"}', "pull_request", None),
    ],
)
def test_malformed_payloads_and_headers_return_400(
    webhook_app,
    raw_body: bytes,
    event: str | None,
    delivery_id: str | None,
) -> None:
    app, jobs = webhook_app
    client = app.test_client()

    response = _post_webhook(client, raw_body, event=event, delivery_id=delivery_id)

    assert response.status_code == 400
    body = response.get_json()
    assert isinstance(body, dict)
    assert "error" in body
    assert jobs == []


@pytest.mark.parametrize(
    ("env_overrides", "expected_missing"),
    [
        ({}, ("GITHUB_TOKEN", "GITHUB_WEBHOOK_SECRET")),
        ({"GITHUB_WEBHOOK_SECRET": WEBHOOK_SECRET}, ("GITHUB_TOKEN",)),
        ({"GITHUB_TOKEN": GITHUB_TOKEN}, ("GITHUB_WEBHOOK_SECRET",)),
    ],
)
def test_webhook_returns_503_when_github_creds_missing(
    env_overrides: dict[str, str],
    expected_missing: tuple[str, ...],
) -> None:
    recorded_jobs: list[ReviewJob] = []
    config = load_config({"LLM_PROVIDER": "fake", **env_overrides}, testing=True)
    app = create_app(config=config, testing=True)
    old_worker: ReviewWorker = app.extensions["autoreview_worker"]
    old_worker.shutdown(wait=True)

    test_worker = ReviewWorker(max_workers=1, handler=recorded_jobs.append)
    app.extensions["autoreview_worker"] = test_worker
    try:
        client = app.test_client()
        raw = json.dumps(_make_pr_payload(action="opened")).encode("utf-8")
        # Include a valid signature when secret is present to confirm 503 runs first.
        signature = (
            _sign_body(raw, WEBHOOK_SECRET)
            if "GITHUB_WEBHOOK_SECRET" in env_overrides
            else None
        )
        response = _post_webhook(
            client,
            raw,
            delivery_id="deliv-unconfigured",
            signature=signature,
            sign=signature is not None,
        )

        assert response.status_code == 503
        body = response.get_json()
        assert "webhook not configured" in body["error"].lower()
        for var_name in expected_missing:
            assert var_name in body["error"]
        assert recorded_jobs == []
    finally:
        test_worker.shutdown(wait=True)
