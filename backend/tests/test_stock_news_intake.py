import json
import subprocess
import sys
from pathlib import Path

import pytest

from desk import stock_news_intake

BACKEND = Path(__file__).resolve().parents[1]
NOW = "2026-11-24T14:00:00+00:00"
FETCHED = "2026-11-24T13:00:00+00:00"
PUBLISHED = "2026-11-24T12:00:00+00:00"


def _approval(issuer):
    return {"issuer": issuer, "hosts": [f"ir.{issuer.lower()}.example.com"],
            "approval_ref": "synthetic-approval", "allow_offline_review": True}


def _row(issuer, title, path="notice", **changes):
    return {"issuer": issuer, "title": title, "url": f"https://ir.{issuer.lower()}.example.com/{path}",
            "published_at": PUBLISHED, **changes}


def _feed(source, items=(), **changes):
    return {"source": source, "items": list(items), "fetched_at": FETCHED, "http_status": 200, **changes}


def _sample(*feeds):
    return {"schema_version": 1, "as_of": NOW, "tickers": ["SOXX", "SOXL", "NVDA", "AMD"], "feeds": list(feeds)}


def _run(tmp_path, approvals, sample):
    approval_file = tmp_path / "approved.json"
    sample_file = tmp_path / "sample.json"
    approval_file.write_text(json.dumps(approvals), encoding="utf-8")
    sample_file.write_text(sample if isinstance(sample, str) else json.dumps(sample), encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "desk.stock_news_intake", "--approvals", str(approval_file),
         "--sample", str(sample_file)],
        cwd=BACKEND, capture_output=True, encoding="utf-8", check=False,
    )


def test_batch_cli_reuses_ticker_matching_and_keeps_unapproved_content_out(tmp_path):
    approvals = {"schema_version": 1, "sources": {"fund": _approval("SOXX"), "issuer": _approval("NVDA")}}
    sample = _sample(
        _feed("fund", [_row("SOXX", "  SOXX  synthetic fund notice  ", "notice?utm_source=fixture#link"),
                       _row("SOXX", "SOXX duplicate", published_at="2026-11-24T11:00:00+00:00")]),
        _feed("issuer", [
            _row("NVDA", "NVIDIA synthetic report"),
            _row("NVDA", "Unrelated synthetic article", "unrelated"),
            _row("AMD", "AMD invalid issuer"),
            _row("NVDA", "NVIDIA malicious host", url="https://ir.nvda.example.com.other.example.com/story"),
            _row("NVDA", "NVIDIA unpublished at capture", published_at=NOW),
            _row("NVDA", "NVIDIA protected link", "notice?token=synthetic-secret"),
            _row("NVDA", "NVIDIA unexpected field", body="synthetic-body"),
        ]),
        _feed("unknown", [_row("NVDA", "unapproved-headline")], http_status={"opaque": "unapproved-status"}),
    )
    call = _run(tmp_path, approvals, sample)
    assert call.returncode == 0 and not call.stderr
    assert all(marker not in call.stdout for marker in
               ("synthetic-secret", "synthetic-body", "unapproved-headline", "unapproved-status"))
    out = json.loads(call.stdout)
    assert out["sources"]["fund"]["status"] == "available"
    assert out["sources"]["issuer"]["status"] == "partial"
    assert out["sources"]["unknown"]["reason"] == "approval_missing"
    fund, duplicate, issuer, unrelated, *invalid = out["rows"]
    assert fund["tickers"]["SOXX"] == {
        "status": "accepted", "relevance": "direct", "title": "SOXX synthetic fund notice",
        "url": "https://ir.soxx.example.com/notice", "published_at": PUBLISHED,
    }
    assert duplicate["tickers"]["SOXX"] == {"status": "duplicate", "relevance": "direct"}
    assert issuer["tickers"]["SOXX"]["relevance"] == issuer["tickers"]["SOXL"]["relevance"] == "indirect"
    assert issuer["tickers"]["NVDA"]["relevance"] == "direct"
    assert issuer["tickers"]["AMD"]["status"] == unrelated["tickers"]["NVDA"]["status"] == "ticker_unmatched"
    assert [row["reason"] for row in invalid] == [
        "issuer_mismatch", "host_not_allowed", "invalid_publication_time", "invalid_link", "invalid_metadata_fields",
    ]


@pytest.mark.parametrize(("changes", "status", "reason"), [
    ({"http_status": 403}, "unavailable", "access_denied"),
    ({"http_status": 404}, "unavailable", "not_found"),
    ({"http_status": 429}, "unavailable", "rate_limited"),
    ({"http_status": 503}, "unavailable", "source_error"),
    ({"http_status": None, "failure": "source_timeout"}, "unavailable", "source_timeout"),
    ({"fetched_at": "2026-11-24T07:00:00+00:00"}, "stale", "stale_snapshot"),
    ({"fetched_at": "2026-11-24T13:00:00"}, "unavailable", "invalid_capture_time"),
    ({}, "no_data", "empty_sample"),
])
def test_failure_and_empty_success_are_distinct(changes, status, reason):
    approvals = {"sources": {"feed": _approval("NVDA")}}
    result = stock_news_intake.review(approvals, _sample(_feed("feed", **changes)))
    assert result["sources"]["feed"]["status"] == status
    assert result["sources"]["feed"]["reason"] == reason
    assert result["rows"] == []


def test_duplicate_keys_fail_the_whole_batch_before_results(tmp_path):
    approvals = {"schema_version": 1, "sources": {}}
    sample = '{"schema_version":1,"tickers":["SOXX"],"tickers":["NVDA"],"feeds":[]}'
    result = _run(tmp_path, approvals, sample)
    assert result.returncode == 2
    assert not result.stdout and "invalid approval or sample file" in result.stderr
