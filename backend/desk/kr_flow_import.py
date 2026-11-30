"""Validate a complete, authorized KRX daily-stock JSON saved out of band (#916)."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import delete, insert, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from . import market_calendar
from .db import krx_daily, krx_days, make_engine
from .kr_flow_board import Publication, RankingDay, Turnover, ranked_tickers
from .kr_flow_data import MAX_LISTINGS, STOCK_APIS, parsed_stock, stock_scope_error

MAX_BYTES = 4 * 1024 * 1024


def validate(
    market: str, day: date, data: object, now: datetime, *, expected_rows: int | None = None,
) -> dict[str, Turnover]:
    if not market_calendar.is_open("kr", day) or now < market_calendar.session_close("kr", day):
        raise ValueError("not_closed_session")
    rows = data.get("OutBlock_1") if isinstance(data, dict) else None
    if not isinstance(rows, list) or len(rows) > MAX_LISTINGS:
        raise ValueError("invalid_outblock")
    if not rows:
        raise ValueError("empty_snapshot")
    valid: dict[str, Turnover] = {}
    for position, row in enumerate(rows, start=1):
        record = parsed_stock(row, market, day)
        if record is None:
            reason = "invalid_row"
            if isinstance(row, dict):
                reason = stock_scope_error(row, market, day) or "invalid_stock_code"
            raise ValueError(f"{reason} at row {position}")
        if record.value_krw is None:
            raise ValueError(f"invalid_turnover at row {position}")
        if record.ticker in valid:
            raise ValueError(f"duplicate_stock at row {position}")
        valid[record.ticker] = record
    if expected_rows is not None:
        if not 0 < expected_rows <= MAX_LISTINGS:
            raise ValueError("invalid_expected_rows")
        if len(valid) != expected_rows:
            raise ValueError(f"row_count_mismatch: got {len(valid)}, expected {expected_rows}")
    return valid


def save(
    engine: Engine, market: str, day: date, data: object, now: datetime, *, expected_rows: int | None = None,
) -> int:
    return _store(engine, market, day, validate(market, day, data, now, expected_rows=expected_rows), now)


def _store(engine: Engine, market: str, day: date, records: dict[str, Turnover], now: datetime) -> int:
    api = STOCK_APIS[market]
    marker = {"api": api, "bas_dd": day, "rows": len(records), "fetched_at": now}
    with engine.begin() as conn:
        count = conn.execute(update(krx_days).where(
            krx_days.c.api == api, krx_days.c.bas_dd == day,
        ).values(rows=marker["rows"], fetched_at=now)).rowcount
        if not count:
            # A concurrent first import will lose the unique key and roll back.
            conn.execute(insert(krx_days), marker)
        conn.execute(delete(krx_daily).where(krx_daily.c.api == api, krx_daily.c.bas_dd == day))
        conn.execute(insert(krx_daily), [
            {"api": api, "bas_dd": day, "code": code, "fetched_at": now,
             "payload": {"BAS_DD": day.isoformat(), "ISU_CD": code, "ISU_NM": record.name,
                         "MKT_NM": market.upper(), "ACC_TRDVAL": str(record.value_krw)}}
            for code, record in records.items()
        ])
    return len(records)


def _preview(market: str, day: date, records: dict[str, Turnover], now: datetime) -> str:
    rows = list(records.values())
    amounts = Counter(row.value_krw for row in rows)
    tied = sum(count > 1 for count in amounts.values())
    publication = Publication(turnover=rows, rankings=[RankingDay(market, day, rows[0].source)])
    ranked = ranked_tickers(publication, market, day, now)
    return (f"coverage_count_matched; zero_turnover_rows={amounts[0]}; tied_turnover_groups={tied}; "
            f"top={','.join(ranked)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=tuple(STOCK_APIS), required=True)
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--expected-rows", type=int, help="independent full-market row count for this KRX session")
    parser.add_argument("--apply", action="store_true", help="store the validated market day in the desk database")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    if args.apply and args.expected_rows is None:
        print("KRX snapshot rejected: coverage_unverified: --apply requires --expected-rows")
        return 1
    try:
        with args.input.open("rb") as path:
            raw = path.read(MAX_BYTES + 1)
    except FileNotFoundError:
        print("KRX snapshot rejected: source_unavailable")
        return 1
    except OSError:
        print("KRX snapshot rejected: input_unreadable")
        return 1
    if len(raw) > MAX_BYTES:
        print("KRX snapshot rejected: snapshot_too_large")
        return 1
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        print("KRX snapshot rejected: invalid_json")
        return 1
    try:
        records = validate(args.market, args.date, data, now, expected_rows=args.expected_rows)
    except ValueError as exc:
        print(f"KRX snapshot rejected: {exc}")
        return 1
    if args.apply:
        from .settings import Settings

        try:
            engine = make_engine(Settings().database_url)
            try:
                count = _store(engine, args.market, args.date, records, now)
            finally:
                engine.dispose()
        except (OSError, ValueError, SQLAlchemyError):
            print("KRX snapshot rejected: storage_unavailable")
            return 1
        print(f"stored {args.market} {args.date}: {count} rows")
    else:
        summary = "coverage_unverified" if args.expected_rows is None else _preview(
            args.market, args.date, records, now,
        )
        print(f"validated {args.market} {args.date}: {len(records)} rows; {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
