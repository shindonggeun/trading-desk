"""Compare fixed Korean short-sale samples offline using the positioning adapter."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from datetime import date, datetime
from pathlib import Path

from . import market_calendar
from .kr_short_sales import BalanceRow, KrxShortSales, Publication, TradeRow, is_kr_ticker, parse_kis_trades

_MAX_BYTES = 2 * 1024 * 1024
_WON = {"KRW": 1, "thousand_KRW": 1_000, "million_KRW": 1_000_000}
_TRADE_SCOPES = {"krx_regular", "krx_all", "krx_nxt_all"}
_BALANCE_SCOPES = {"reportable_net_short"}
_RATIO_TOLERANCE_PP = 0.005000000001  # half the last place of a two-decimal percentage


def _day(value: str) -> date:
    result = date.fromisoformat(value)
    if result.isoformat() != value:
        raise ValueError("expected an ISO calendar date")
    return result


def _ratio(value: object) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 100:
        raise ValueError("expected a percentage from 0 to 100")
    return float(value)


def _basis(ticker: str, captured_scope: str | None, reference: dict, scopes: set[str]) -> str | None:
    if reference["ticker"] != ticker:
        return "ticker_mismatch"
    if captured_scope not in scopes or reference["scope"] not in scopes:
        return "scope_unconfirmed"
    if captured_scope != reference["scope"]:
        return "scope_mismatch"
    return None


def _compare_point(series: dict, reference: dict | None) -> dict:
    point = series["latest"]
    result = {"adapter_status": series["status"], "adapter_stale": series["stale"], "adapter_latest": point}
    if reference is None:
        return {**result, "comparison": "reference_missing"}
    result["reference_as_of"] = _day(reference["as_of"]).isoformat()
    if point is None:
        return {**result, "comparison": "adapter_unavailable"}
    if point["as_of"] != result["reference_as_of"]:
        return {**result, "comparison": "date_mismatch"}
    if series["stale"]:
        return {**result, "comparison": "adapter_unavailable"}
    return {**result, "comparison": "ready"}


def _compare_ratio(result: dict, reference: dict) -> dict:
    ratio = _ratio(reference["ratio_pct"])
    delta = result["adapter_latest"]["ratio_pct"] - ratio
    return {**result, "reference_ratio_pct": ratio, "delta_pct_points": round(delta, 12),
            "comparison": "match" if abs(delta) <= _RATIO_TOLERANCE_PP else "ratio_mismatch"}


def _publication_issue(observed_at: datetime, earliest: datetime, *timestamps: object) -> str | None:
    for raw in timestamps:
        if not isinstance(raw, str):
            return "publication_unconfirmed"
        try:
            published_at = datetime.fromisoformat(raw)
        except ValueError:
            return "publication_unconfirmed"
        if published_at.utcoffset() is None:
            return "publication_unconfirmed"
        if published_at < earliest:
            return "publication_before_as_of"
        if published_at > observed_at:
            return "publication_after_observation"
    return None


def _compare_trade(result: dict, sample: dict, reference: dict, trades: list[TradeRow], observed_at: datetime) -> dict:
    reason = _basis(sample["ticker"], sample.get("kis_scope"), reference, _TRADE_SCOPES)
    unit = _WON.get(reference["unit"])
    if reason or unit is None:
        return {**result, "comparison": reason or "unit_unconfirmed"}
    short, total = reference["short_value"], reference["total_value"]
    if type(short) is not int or type(total) is not int or not 0 <= short <= total:
        raise ValueError("invalid reference turnover")
    if total == 0:
        return {**result, "comparison": "reference_zero_denominator"}
    earliest = market_calendar.session_close("kr", _day(reference["as_of"]))
    if issue := _publication_issue(observed_at, earliest, sample.get("kis_published_at"), reference.get("published_at")):
        return {**result, "comparison": issue}
    row = next(row for row in trades if row.as_of.isoformat() == result["reference_as_of"])
    amounts = {"adapter_won": {"short": row.short_value_krw, "total": row.total_value_krw},
               "reference_won": {"short": short * unit, "total": total * unit}}
    result = _compare_ratio({**result, **amounts}, reference)
    if amounts["adapter_won"] != amounts["reference_won"]:
        result["comparison"] = "turnover_mismatch"
    return result


async def compare(sample: dict) -> dict:
    ticker = sample["ticker"]
    if not is_kr_ticker(ticker) or ticker != ticker.strip().upper():
        raise ValueError("expected a canonical Korean ticker")
    now = datetime.fromisoformat(sample["observed_at"])
    if now.utcoffset() is None:
        raise ValueError("observed_at requires a time zone")
    response = sample["kis_response"]
    failed = "rt_cd" in response and str(response["rt_cd"]) != "0"
    trades = None if failed else parse_kis_trades(response)
    balance = sample.get("balance_input")
    balance_issue = None
    balances = []
    if balance is not None:
        if balance["unit"] != "percent" or type(balance["published"]) is not bool:
            raise ValueError("balance_input requires a percentage and a publication flag")
        balance_ticker = balance.get("ticker")
        if balance_ticker is None:
            balance_issue = "ticker_unconfirmed"
        elif balance_ticker != ticker:
            balance_issue = "ticker_mismatch"
        else:
            ratio = balance["ratio_pct"]
            balances.append(BalanceRow(
                _day(balance["as_of"]), None if ratio is None else _ratio(ratio), balance["published"],
            ))

    async def fixed_source(_ticker: str, _start: date, _end: date) -> Publication:
        return Publication(trades, balances)

    async def read_adapter() -> dict:
        return await KrxShortSales(fixed_source, balances=bool(balances), name="kis").get(ticker, now)

    adapter = await read_adapter()
    trade_ref = sample.get("krx_trade")
    trade = _compare_point(adapter["trade"], trade_ref)
    if trade["comparison"] == "ready" and trades is not None:
        trade = _compare_trade(trade, sample, trade_ref, trades, now)

    balance_ref = sample.get("krx_balance")
    net = _compare_point(adapter["balance"], balance_ref)
    if balance_ref is not None and balance_issue is not None:
        net["comparison"] = balance_issue
    elif net["comparison"] == "ready":
        reason = _basis(ticker, balance.get("scope"), balance_ref, _BALANCE_SCOPES)
        if reason or balance_ref["unit"] != "percent":
            net["comparison"] = reason or "unit_unconfirmed"
        else:
            earliest = datetime.combine(_day(balance_ref["as_of"]), datetime.min.time(), market_calendar.KST)
            issue = _publication_issue(now, earliest, balance.get("published_at"), balance_ref.get("published_at"))
            net = {**net, "comparison": issue} if issue else _compare_ratio(net, balance_ref)

    # A reference-side timestamp failure makes the comparison inconclusive.
    # An input-side failure also invalidates the adapter's observation of that row.
    hide_trade = False
    if trade_ref is not None and trades:
        trade_day = _day(trade_ref["as_of"])
        trade_start = market_calendar.session_close("kr", trade_day)
        if issue := _publication_issue(now, trade_start, sample.get("kis_published_at")):
            hide_trade = True
            trades = [TradeRow(row.as_of, None, None, issue != "publication_after_observation")
                      if row.as_of == trade_day else row for row in trades]
    hide_balance = False
    if balances and balance["published"]:
        balance_day = balances[0].as_of
        balance_start = datetime.combine(balance_day, datetime.min.time(), market_calendar.KST)
        if issue := _publication_issue(now, balance_start, balance.get("published_at")):
            hide_balance = True
            balances = [BalanceRow(balance_day, None, issue != "publication_after_observation")]
    if hide_trade or hide_balance:
        adapter = await read_adapter()
        for series, result, hidden in (("trade", trade, hide_trade), ("balance", net, hide_balance)):
            if hidden:
                revised = adapter[series]
                result.update(adapter_status=revised["status"], adapter_stale=revised["stale"],
                              adapter_latest=revised["latest"])
    return {"ticker": ticker, "market": adapter["market"], "observed_at": now.isoformat(),
            "trade": trade, "balance": net}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("sample exceeds size limit")
        result = asyncio.run(compare(json.loads(raw)))
    except (AttributeError, KeyError, OSError, OverflowError, RecursionError, TypeError, ValueError):
        print("invalid sample file")
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return int(any(result[series]["comparison"] != "match" for series in ("trade", "balance")))


if __name__ == "__main__":
    raise SystemExit(main())
