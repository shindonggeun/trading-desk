"""Review locally supplied publisher metadata against a separate approval record."""

from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from . import dart_rss, stock_social

_MAX_BYTES = 512_000
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_ROW_FIELDS = {"issuer", "title", "url", "published_at"}


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _load(path: Path) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("file exceeds size limit")
    doc = json.loads(raw, object_pairs_hook=_unique_object)
    if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int or doc["schema_version"] != 1:
        raise ValueError("expected schema_version 1")
    return doc


def _id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _approvals(document: dict) -> dict:
    sources = document["sources"]
    if not isinstance(sources, dict) or len(sources) > 20:
        raise ValueError("expected up to 20 approval records")
    for source, record in sources.items():
        if (not _id(source) or not isinstance(record, dict)
                or not _id(record.get("issuer")) or not _id(record.get("approval_ref"))
                or type(record.get("allow_offline_review")) is not bool
                or not isinstance(record.get("hosts"), list) or not 1 <= len(record["hosts"]) <= 20
                or any(not isinstance(host, str) or not stock_social._HOST.fullmatch(host)
                       for host in record["hosts"])):
            raise ValueError("invalid approval record")
    return sources


def _screen(row: object, approval: dict, fetched_at: datetime) -> tuple[tuple | None, str | None]:
    if not isinstance(row, dict) or row.keys() != _ROW_FIELDS:
        return None, "invalid_metadata_fields"
    if row["issuer"] != approval["issuer"]:
        return None, "issuer_mismatch"
    published_at = stock_social._at(row["published_at"])
    if published_at is None or published_at > fetched_at:
        return None, "invalid_publication_time"
    link = stock_social._link(row["url"])
    if link is None:
        return None, "invalid_link"
    parts = urlsplit(link[0])
    if parts.scheme != "https" or parts.hostname not in approval["hosts"]:
        return None, "host_not_allowed"
    title = stock_social._clean_title(row["title"])
    if not title or dart_rss.receipt_number(link[0]):
        return None, "invalid_headline"
    return (published_at, title, link), None


def _feed_status(feed: dict, approval: dict | None, now: datetime) -> tuple[str, str | None]:
    if approval is None or not approval["allow_offline_review"]:
        return "unavailable", "approval_missing"
    http_status = feed["http_status"]
    if http_status is None:
        reason = feed.get("failure")
        if reason not in ("source_timeout", "source_error"):
            raise ValueError("missing HTTP status requires a transport failure")
        return "unavailable", reason
    if type(http_status) is not int or not 100 <= http_status <= 599 or "failure" in feed:
        raise ValueError("invalid HTTP outcome")
    if http_status != 200:
        return "unavailable", dart_rss._HTTP_REASONS.get(http_status, "source_error")
    stamp = stock_social._at(feed["fetched_at"])
    if stamp is None or stamp > now:
        return "unavailable", "invalid_capture_time"
    if now - stamp > stock_social.MAX_FEED_AGE:
        return "stale", "stale_snapshot"
    return "available", None


def review(approval_doc: dict, sample: dict) -> dict:
    approvals = _approvals(approval_doc)
    tickers, feeds = sample["tickers"], sample["feeds"]
    now = stock_social._at(sample["as_of"])
    if (now is None or not isinstance(tickers, list) or not 1 <= len(tickers) <= 20
            or any(not _id(ticker) or ticker != ticker.upper() for ticker in tickers)
            or len(set(tickers)) != len(tickers)
            or not isinstance(feeds, list) or not 1 <= len(feeds) <= 20):
        raise ValueError("invalid batch scope")
    since = now - timedelta(days=7)
    candidates = {ticker: [] for ticker in tickers}
    sources, rows = {}, []
    for feed in feeds:
        source, items = feed["source"], feed["items"]
        if not _id(source) or source in sources or not isinstance(items, list) or len(items) > 100:
            raise ValueError("invalid or duplicate feed")
        approval = approvals.get(source)
        status, reason = _feed_status(feed, approval, now)
        fetched_at = stock_social._at(feed.get("fetched_at")) if reason != "approval_missing" else None
        source_result = {
            "status": status, "reason": reason, "approval_ref": approval["approval_ref"] if approval else None,
            "fetched_at": stock_social._time(fetched_at),
            "http_status": feed["http_status"] if reason != "approval_missing" else None,
        }
        sources[source] = source_result
        if status != "available":
            continue
        invalid = 0
        for index, raw in enumerate(items):
            row = {"source": source, "index": index, "reason": None, "tickers": {}}
            rows.append(row)
            observation, issue = _screen(raw, approval, fetched_at)
            if issue:
                row["reason"] = issue
                invalid += 1
                continue
            stamp = observation[0]
            if stamp < since:
                row["reason"] = "outside_window"
                continue
            for ticker in tickers:
                item = stock_social._item(ticker, observation, fetched_at, since, now)
                if item is None:
                    row["tickers"][ticker] = {"status": "ticker_unmatched"}
                    continue
                match = {"status": "duplicate", "relevance": item["relevance"]}
                row["tickers"][ticker] = match
                candidates[ticker].append((item, match))
        if invalid:
            source_result.update(status="partial" if invalid < len(items) else "unavailable", reason="invalid_metadata")
        elif not items:
            source_result.update(status="no_data", reason="empty_sample")

    for items in candidates.values():
        kept = {id(item) for item in stock_social._dedup([item for item, _ in items])}
        for item, match in items:
            if id(item) in kept:
                match.update(status="accepted", title=item["title"], url=item["url"], published_at=item["at"])
    return {"schema_version": 1, "as_of": stock_social._time(now), "sources": sources, "rows": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--approvals", required=True, type=Path)
    parser.add_argument("--sample", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = review(_load(args.approvals), _load(args.sample))
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        parser.error("invalid approval or sample file")
    print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
