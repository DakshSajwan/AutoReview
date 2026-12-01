Project: AutoReview, a GitHub webhook bot that reviews pull requests with an LLM.

Stack: Python 3.12, Flask, gunicorn, SQLAlchemy 2.0 with SQLite, pydantic v2, httpx, pytest, ruff, Docker + docker compose.

Rules:
- Use type hints everywhere. Keep modules small and single-purpose.
- Use an application factory (create_app). No hidden global state.
- All config comes from environment variables via one config.py. Never hardcode secrets and never log them.
- Every external call (GitHub, LLM) has a timeout, bounded retries with backoff, and clear error handling.
- Never add a dependency without telling me why. Pin exact versions in requirements.txt.
- Check the current official SDK docs for any library you use instead of relying on memory.
- Write tests for every module. After every change run pytest and ruff and fix failures before reporting done.
- Keep README.md accurate as features land.
- Explain non-obvious decisions in short comments.

Target layout (repo root folder is AutoReview/):
autoreview/ (app.py, config.py, webhook.py, github_client.py, diff_parser.py, models.py, prompts.py, reviewer.py, worker.py, storage.py, llm/, dashboard/ with templates and static)
tests/, eval/, scripts/, Dockerfile, docker-compose.yml, Makefile, .env.example, README.md