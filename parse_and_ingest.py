#!/usr/bin/env python3
"""Parse Buildkite CI logs and stream-ingest into Elasticsearch via the _bulk API.

The log file is never read entirely into memory. Lines are read one at a time,
parsed, accumulated into fixed-size bulk batches, and flushed to ES.
"""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import requests

# ---------------------------------------------------------------------------
# Regex patterns
# ---------------------------------------------------------------------------

# Buildkite escape prefix:  ESC _ bk;t=<epoch_ms> BEL
BK_PREFIX_RE = re.compile(r"^\x1b_bk;t=(\d+)\x07")

# ANSI escape codes (SGR, erase-in-line, etc.)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\[K")

# Structured log line:  [actor] YYYY-MM-DD HH:MM:SS UTC [Level] message
STRUCTURED_RE = re.compile(
    r"^\[([^\]]+)\]\s+"
    r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+UTC\s+"
    r"\[(Debug|Info|Warn|Error|Fatal)\]\s+"
    r"(.*)"
)

# Continuation line that belongs to an actor but has no timestamp/level
CONTINUATION_RE = re.compile(r"^\[([^\]]+)\]\s{2,}(.*)")

# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def strip_bk_prefix(line: str) -> tuple[str | None, str]:
    m = BK_PREFIX_RE.match(line)
    if m:
        return m.group(1), line[m.end():]
    return None, line


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def parse_line(raw: str) -> dict | None:
    raw = raw.rstrip("\r\n")
    if not raw:
        return None

    bk_ts, rest = strip_bk_prefix(raw)
    rest = strip_ansi(rest)
    rest = rest.strip()
    if not rest:
        return None

    doc: dict = {}
    if bk_ts is not None:
        doc["bk_timestamp"] = int(bk_ts)

    m = STRUCTURED_RE.match(rest)
    if m:
        actor, ts_str, level, message = m.groups()
        doc["actor"] = actor
        try:
            dt = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            doc["timestamp"] = dt.isoformat()
        except ValueError:
            pass
        doc["log_level"] = level
        doc["message"] = message
        doc["_is_head"] = True
        return doc

    m = CONTINUATION_RE.match(rest)
    if m:
        actor, message = m.groups()
        doc["actor"] = actor
        doc["log_level"] = "_none"
        doc["message"] = message
        doc["_is_head"] = False
        return doc

    doc["actor"] = "_system"
    doc["log_level"] = "_none"
    doc["message"] = rest
    doc["_is_head"] = True
    return doc

# ---------------------------------------------------------------------------
# Streaming ingest
# ---------------------------------------------------------------------------

BATCH_SIZE = 2_000  # documents per _bulk request

# Pre-compute the action line once — same for every doc in an index
def _make_action(index: str) -> str:
    return json.dumps({"index": {"_index": index}})


def flush_batch(batch: list[dict], session: requests.Session,
                es_url: str, action_line: str, stats: dict) -> None:
    if not batch:
        return
    # Build NDJSON payload
    parts: list[str] = []
    for doc in batch:
        parts.append(action_line)
        parts.append(json.dumps(doc, separators=(",", ":")))
    body = "\n".join(parts) + "\n"

    resp = session.post(
        f"{es_url}/_bulk",
        data=body.encode("utf-8"),
        headers={"Content-Type": "application/x-ndjson"},
    )
    resp.raise_for_status()
    result = resp.json()
    if result.get("errors"):
        err_count = sum(1 for item in result["items"] if "error" in item.get("index", {}))
        stats["errors"] += err_count
    stats["indexed"] += len(batch)


def create_index(session: requests.Session, es_url: str, index: str) -> None:
    session.delete(f"{es_url}/{index}")
    mapping = {
        "settings": {
            "number_of_shards": 1,
            "number_of_replicas": 0,
            "refresh_interval": "-1",       # disable refresh during bulk ingest
            "translog.durability": "async",  # async translog for speed
        },
        "mappings": {
            "properties": {
                "bk_timestamp": {"type": "long"},
                "actor":        {"type": "keyword"},
                "timestamp":    {"type": "date"},
                "log_level":    {"type": "keyword"},
                "message":      {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 8191}}},
            }
        },
    }
    resp = session.put(f"{es_url}/{index}", json=mapping)
    resp.raise_for_status()


def finalize_index(session: requests.Session, es_url: str, index: str) -> None:
    """Re-enable refresh and force a refresh so data is searchable."""
    session.put(
        f"{es_url}/{index}/_settings",
        json={"index": {"refresh_interval": "1s", "translog.durability": "request"}},
    )
    session.post(f"{es_url}/{index}/_refresh")


def progress_bar(fraction: float, width: int = 30) -> str:
    filled = int(width * fraction)
    return "█" * filled + "░" * (width - filled)


def ingest(filepath: str, es_url: str, index: str) -> None:
    session = requests.Session()

    create_index(session, es_url, index)
    action_line = _make_action(index)

    file_size = os.path.getsize(filepath)
    bytes_read = 0
    t0 = time.monotonic()

    stats = {"indexed": 0, "errors": 0, "lines": 0, "skipped": 0}
    batch: list[dict] = []
    prev_doc: dict | None = None

    print(f"  {progress_bar(0)} {0:5.1%}  parsing…", end="\r", flush=True)
    last_print = t0

    with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
        for raw_line in fh:
            bytes_read += len(raw_line.encode("utf-8", errors="replace"))
            stats["lines"] += 1
            doc = parse_line(raw_line)

            if doc is None:
                stats["skipped"] += 1
                continue

            is_head = doc.pop("_is_head")

            if is_head:
                if prev_doc is not None:
                    batch.append(prev_doc)
                    if len(batch) >= BATCH_SIZE:
                        flush_batch(batch, session, es_url, action_line, stats)
                        batch = []
                now = time.monotonic()
                if now - last_print >= 0.5:
                    last_print = now
                    pct = bytes_read / file_size if file_size else 0
                    elapsed = now - t0
                    rate = stats["indexed"] / elapsed if elapsed > 0 else 0
                    print(f"  {progress_bar(pct)} {pct:5.1%}  "
                          f"{stats['indexed']:,} docs  "
                          f"{stats['lines']:,} lines  "
                          f"{rate:,.0f} docs/s", end="\r", flush=True)
                prev_doc = doc
            else:
                if prev_doc is not None:
                    prev_doc["message"] += "\n" + doc.get("message", "")
                else:
                    batch.append(doc)

    # Flush remaining
    if prev_doc is not None:
        batch.append(prev_doc)
    flush_batch(batch, session, es_url, action_line, stats)

    finalize_index(session, es_url, index)

    elapsed = time.monotonic() - t0
    print(f"  {progress_bar(1.0)} 100.0%  "
          f"{stats['indexed']:,} docs  "
          f"done in {elapsed:.1f}s" + " " * 20)
    print(f"\n{stats['indexed']:,} documents indexed from "
          f"{stats['lines']:,} lines ({stats['skipped']:,} blank skipped, "
          f"{stats['errors']:,} ES errors).")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Parse Buildkite logs and ingest into Elasticsearch")
    parser.add_argument("--file", required=True, help="Path to the log file")
    parser.add_argument("--es-url", default="http://localhost:9200", help="Elasticsearch URL")
    parser.add_argument("--index", default="mina-logs", help="ES index name")
    args = parser.parse_args()

    print(f"Ingesting {args.file} → {args.es_url}/{args.index}")
    ingest(args.file, args.es_url, args.index)


if __name__ == "__main__":
    main()
