"""Flask application factory and core HTTP routes."""

from __future__ import annotations

import logging

from flask import Flask, Response, jsonify

from autoreview.config import AppConfig, load_config


def create_app(
    config: AppConfig | None = None,
    *,
    testing: bool = False,
) -> Flask:
    """Create and configure the AutoReview Flask application."""
    resolved_config = config if config is not None else load_config(testing=testing)

    app = Flask(__name__)
    app.config["TESTING"] = testing or resolved_config.testing
    app.extensions["autoreview_config"] = resolved_config

    logging.basicConfig(
        level=getattr(logging, resolved_config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    @app.get("/healthz")
    def healthz() -> tuple[Response, int]:
        return jsonify({"status": "ok"}), 200

    return app
