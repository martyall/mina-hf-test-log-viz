# Mina Log Viewer

Elasticsearch + Kibana log viewer for Buildkite CI logs from the hardfork test pipeline.

## Prerequisites

- Docker + Docker Compose
- Python 3 with `requests` (`pip install -r requirements.txt`)

## Quick Start

```bash
# 1. Start Elasticsearch + Kibana
make up && make wait

# 2. Ingest a log file (build number is extracted from the filename)
make load LOG_FILE=~/Downloads/hardfork-only-test_build_228_hard-fork-test-auto-mode-only.log

# 3. Open Kibana
make open
```

## Setting Up Kibana

After opening Kibana (`make open`), go to **Discover** at `http://localhost:5601/app/discover`.

1. Click **Create a data view**
2. **Index pattern**: `mina-logs-*` (shows all builds) or `mina-logs-build-228` (single build)
3. **Timestamp field**: `timestamp`
4. Click **Save data view to Kibana**

You can now search and filter logs in the Discover tab.

## Loading Multiple Builds

Each build gets its own ES index, so they're cleanly separated:

```bash
make load LOG_FILE=~/Downloads/hardfork-only-test_build_221_hard-fork-test-auto-mode-only.log
make load LOG_FILE=~/Downloads/hardfork-only-test_build_228_hard-fork-test-auto-mode-only.log

# See what's loaded
make list
```

## Useful Kibana Filters

| Filter | Example |
|--------|---------|
| By actor | `actor: "whale_0"` |
| By log level | `log_level: "Error"` |
| Errors + warnings | `log_level: "Error" OR log_level: "Warn"` |
| Free-text search | `message: "timeout"` |
| Time range | Use the time picker on `timestamp` |

## Cleanup

```bash
# Remove a single build's index (services stay running)
make delete BUILD=228

# Tear down everything
make down
```

Run `make` with no arguments to see all available targets.
# mina-hf-test-log-viz
