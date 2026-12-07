.PHONY: help install run lint format typecheck test test-live ci docker docker-down

help:       ## List targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-12s %s\n", $$1, $$2}'
install:    ## Install dependencies (Python 3.12 via uv)
	uv sync
run:        ## Run the API with reload on http://localhost:8000 (docs at /docs)
	uv run uvicorn app.main:app --reload
lint:       ## Check style
	uv run ruff check . && uv run ruff format --check .
format:     ## Fix style
	uv run ruff format . && uv run ruff check --fix .
typecheck:  ## Static type check
	uv run mypy
test:       ## Fast test suite (upstream mocked) with coverage
	uv run pytest --cov --cov-report=term-missing
test-live:  ## Tests against the real Hospital Directory API (slow, creates then deletes data)
	uv run pytest -m live -v
ci: lint typecheck test  ## Everything CI runs
docker:     ## Build and run the container on http://localhost:8000
	docker compose up -d --build --wait
docker-down: ## Stop the container
	docker compose down
