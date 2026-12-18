CONFIG ?= baseline
CONCURRENCY ?= 1 4 8
EVAL_CONCURRENCY ?= 4
PYTHON ?= python

.PHONY: up health seed test eval load down clean release
up:
	$(PYTHON) tools/bootstrap_env.py
	AGENT_CONFIG=$(CONFIG) docker compose up -d --build
health:
	docker compose exec -T agent python -m tools.health
seed:
	docker compose exec -T agent python -m tools.seed_domain
	docker compose exec -T agent python -m tools.init_agent_storage
	docker compose exec -T agent python -m tools.index_knowledge
test:
	docker compose exec -T agent python -m pytest -q
eval:
	docker compose run --rm agent python -m tools.evaluate --config $(CONFIG) --concurrency $(EVAL_CONCURRENCY)
load:
	docker compose run --rm agent python -m tools.load_test --config $(CONFIG) --levels $(CONCURRENCY)
release:
	docker compose exec -T agent python -m pytest -q tests/test_chat_api.py tests/test_memory.py tests/test_proposals.py tests/test_retrieval.py tests/test_llm_failures.py
down:
	docker compose down
clean:
	docker compose down --volumes
