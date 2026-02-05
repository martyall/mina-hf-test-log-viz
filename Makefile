ES_URL       ?= http://localhost:9200
INDEX_PREFIX ?= mina-logs

# Extract build number from LOG_FILE filename:
#   hardfork-only-test_build_<N>_hard-fork-test-auto-mode-only.log
BUILD = $(shell basename '$(LOG_FILE)' | grep -oP '_build_\K[0-9]+')

.DEFAULT_GOAL := help
.PHONY: help up wait load open list delete down clean

## Show this help menu
help:
	@awk 'BEGIN {FS = ":.*##"; printf "\nUsage:\n  make \033[36m<target>\033[0m\n\nTargets:\n"} \
		/^##/ { section = substr($$0, 4); printf "\n\033[1m%s\033[0m\n", section; next } \
		/^[a-zA-Z_-]+:.*?## / { printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2 }' $(MAKEFILE_LIST)
	@echo ""

## Infrastructure

up:        ## Start Elasticsearch + Kibana containers
	docker compose up -d

wait:      ## Wait for Elasticsearch to be healthy
	@echo "Waiting for Elasticsearch…"
	@until curl -sf $(ES_URL)/_cluster/health >/dev/null 2>&1; do \
		sleep 2; \
	done
	@echo "Elasticsearch is ready."

down:      ## Tear down containers and volumes
	docker compose down -v

clean:     ## Tear down containers and volumes
clean: down

open:      ## Open Kibana in browser
	xdg-open http://localhost:5601 2>/dev/null || open http://localhost:5601

## Per-build operations

load:      ## Ingest a log file  (LOG_FILE=<path>)
	@test -n "$(LOG_FILE)" || { echo "ERROR: set LOG_FILE=<path>"; exit 1; }
	@test -f "$$(eval echo $(LOG_FILE))" || { echo "ERROR: $(LOG_FILE) not found"; exit 1; }
	@test -n "$(BUILD)"    || { echo "ERROR: could not extract build number from filename"; exit 1; }
	@echo "Build $(BUILD) — ingesting $(LOG_FILE)…"
	python3 parse_and_ingest.py \
		--file "$$(eval echo $(LOG_FILE))" \
		--es-url $(ES_URL) \
		--index "$(INDEX_PREFIX)-build-$(BUILD)"

list:      ## List all ingested build indices
	@curl -s '$(ES_URL)/_cat/indices/$(INDEX_PREFIX)-*?v&h=index,docs.count,store.size&s=index'

delete:    ## Delete a build's index  (BUILD=<number>)
	@test -n "$(BUILD)" || { echo "ERROR: set BUILD=<number>"; exit 1; }
	curl -XDELETE '$(ES_URL)/$(INDEX_PREFIX)-build-$(BUILD)'
	@echo ""
	@echo "Deleted index $(INDEX_PREFIX)-build-$(BUILD)"
