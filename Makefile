.PHONY: bootstrap lint typecheck test db-up db-down migrate api

bootstrap:
	uv sync --locked --all-groups

lint:
	uv run --locked ruff check .

typecheck:
	uv run --locked mypy

test:
	uv run --locked pytest

db-up:
	docker compose up -d postgres

db-down:
	docker compose down

migrate:
	uv run --locked alembic upgrade head

api:
	uv run --locked uvicorn eeo.main:app --reload --host 127.0.0.1 --port 8000
