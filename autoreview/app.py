"""Flask application factory and core HTTP routes."""

from __future__ import annotations

import logging

from flask import Flask, Response, jsonify

from autoreview.config import AppConfig, load_config, warn_if_webhook_unconfigured
from autoreview.dashboard import dashboard_bp
from autoreview.storage import SQLiteReviewStorage
from autoreview.webhook import DeliveryDeduplicator, webhook_bp
from autoreview.worker import ReviewWorker, process_review_job

_DEFAULT_DATABASE_URL = "sqlite:///data/autoreview.db"


def create_app(
    config: AppConfig | None = None,
    *,
    testing: bool = False,
) -> Flask:
    """Create and configure the AutoReview Flask application."""
    resolved_config = config if config is not None else load_config(testing=testing)

    # In testing mode with the default DB path, use an isolated in-memory SQLite DB
    # unless an explicit DATABASE_URL was configured.
    if (testing or resolved_config.testing) and (
        resolved_config.database_url == _DEFAULT_DATABASE_URL
    ):
        db_url = "sqlite:///:memory:"
    else:
        db_url = resolved_config.database_url

    storage = SQLiteReviewStorage(db_url)

    app = Flask(__name__)
    app.config["TESTING"] = testing or resolved_config.testing
    app.extensions["autoreview_config"] = resolved_config
    app.extensions["autoreview_storage"] = storage
    app.extensions["autoreview_dedup"] = DeliveryDeduplicator()
    app.extensions["autoreview_worker"] = ReviewWorker(
        max_workers=2,
        handler=lambda job: process_review_job(
            job,
            config=resolved_config,
            storage=storage,
        ),
    )

    logging.basicConfig(
        level=getattr(logging, resolved_config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # load_config already warns when config is loaded internally; warn here when
    # a caller supplies an AppConfig object directly.
    if config is not None and not (testing or resolved_config.testing):
        warn_if_webhook_unconfigured(resolved_config)

    app.register_blueprint(webhook_bp)
    app.register_blueprint(dashboard_bp)

    @app.get("/healthz")
    def healthz() -> tuple[Response, int]:
        return jsonify({"status": "ok"}), 200

    return app
