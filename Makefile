.PHONY: up down seed test test-unit lint fmt ui evals

up:
	docker compose up -d --wait

down:
	docker compose down

seed:
	uv run seed-db

test:
	uv run pytest

test-unit:
	uv run pytest -m "not integration"

lint:
	uv run ruff check .
	uv run ruff format --check .

fmt:
	uv run ruff check --fix .
	uv run ruff format .

ui: seed
	uv run streamlit run ui/app.py

evals:
	uv run python -m evals.run
