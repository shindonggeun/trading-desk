"""Offline comparison of an entitled option-chain export and independent source samples (#887)."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from . import options_detail as opt

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Count = Annotated[int, Field(ge=0, le=opt.MAX_FIELD_COUNT)]
Delay = Annotated[int, Field(ge=0, le=2**53 - 1)]
Price = Annotated[float, Field(gt=0)]


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Timing(Input):
    trade_date: date | None = None
    as_of: AwareDatetime | None = None
    delay_sec: Delay | None = None

    def metric_time(self) -> opt.MetricTime:
        return opt.MetricTime(self.trade_date, self.as_of, self.delay_sec)


class Spot(Input):
    price: Price | None = None
    as_of: AwareDatetime | None = None
    delay_sec: Delay | None = None


class Contract(Input):
    symbol: Name
    side: opt.Side
    strike: Price
    volume: Count | None
    oi: Count | None
    standard: bool | None

    def contract(self) -> opt.OptionContract:
        return opt.OptionContract(self.symbol, self.side, self.strike, self.volume, self.oi, self.standard)


class Chain(Input):
    expiration: date
    contracts: Annotated[list[Contract], Field(min_length=1, max_length=opt.MAX_CONTRACTS)]
    volume_time: Timing
    oi_time: Timing
    spot: Spot = Field(default_factory=Spot)

    def chain(self) -> opt.OptionChain:
        return opt.OptionChain(self.expiration, tuple(row.contract() for row in self.contracts),
                               self.volume_time.metric_time(), self.oi_time.metric_time(),
                               opt.Underlying(self.spot.price, self.spot.as_of, self.spot.delay_sec))


class Reference(Contract):
    expiration: date
    volume_time: Timing
    oi_time: Timing


class Sample(Input):
    version: Literal[1]
    ticker: Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9.-]{0,19}$")]
    source: Name
    captured_at: AwareDatetime
    expirations: Annotated[list[date], Field(min_length=1, max_length=opt.MAX_EXPIRATIONS)]
    chains: Annotated[list[Chain], Field(min_length=1, max_length=opt.MAX_EXPIRATIONS)]
    references: Annotated[list[Reference], Field(min_length=1)]


class SampleSource:
    """An in-memory OptionSource for one captured catalog, usable with the normal provider injection."""

    def __init__(self, sample: Sample) -> None:
        _validate(sample)
        self.ticker = sample.ticker
        self._catalog = opt.OptionCatalog(sample.source, tuple(sample.expirations))
        self._chains = {chain.expiration: chain.chain() for chain in sample.chains}

    async def catalog(self, ticker: str) -> opt.OptionCatalog:
        if ticker != self.ticker:
            raise ValueError("Ticker does not match the sample")
        return self._catalog

    async def chain(self, ticker: str, expiration: date) -> opt.OptionChain:
        if ticker != self.ticker:
            raise ValueError("Ticker does not match the sample")
        return self._chains[expiration]


def _validate(sample: Sample) -> None:
    captured = sample.captured_at
    capture_day = captured.astimezone(opt.ET).date()
    expirations = set(sample.expirations)
    if len(expirations) != len(sample.expirations) or min(expirations) < capture_day:
        raise ValueError("Catalog contains duplicate or expired expirations")
    chains = {chain.expiration: chain for chain in sample.chains}
    if len(chains) != len(sample.chains) or chains.keys() != expirations:
        raise ValueError("Exactly one chain is required for each catalog expiration")

    contracts: dict[str, tuple[Chain, Contract]] = {}
    for chain in sample.chains:
        for timing in (chain.volume_time, chain.oi_time):
            if timing.as_of is not None and timing.as_of > captured:
                raise ValueError("Metric timestamp is later than capture")
            latest_day = timing.as_of.astimezone(opt.ET).date() if timing.as_of is not None else capture_day
            if timing.trade_date is not None and timing.trade_date > latest_day:
                raise ValueError("Metric trade date is later than its timestamp or capture")
        if chain.spot.as_of is not None and chain.spot.as_of > captured:
            raise ValueError("Underlying timestamp is later than capture")
        for contract in chain.contracts:
            if contract.symbol in contracts:
                raise ValueError("Duplicate contract symbol in the captured catalog")
            contracts[contract.symbol] = chain, contract

    checked_symbols: set[str] = set()
    checked_expirations: set[date] = set()
    for number, reference in enumerate(sample.references, 1):
        matched = contracts.get(reference.symbol)
        if matched is None:
            raise ValueError(f"Reference {number}: contract not in the catalog")
        if reference.symbol in checked_symbols:
            raise ValueError(f"Reference {number}: duplicate contract reference")
        chain, contract = matched
        compare = {
            "expiration": (reference.expiration, chain.expiration),
            "side": (reference.side, contract.side),
            "strike": (reference.strike, contract.strike),
            "volume": (reference.volume, contract.volume),
            "oi": (reference.oi, contract.oi),
            "standard": (reference.standard, contract.standard),
        }
        for name, expected, actual in (("volume_time", reference.volume_time, chain.volume_time),
                                       ("oi_time", reference.oi_time, chain.oi_time)):
            compare[f"{name}.trade_date"] = expected.trade_date, actual.trade_date
            compare[f"{name}.as_of"] = expected.as_of, actual.as_of
            compare[f"{name}.delay_sec"] = expected.delay_sec, actual.delay_sec
        differences = [name for name, (wanted, actual) in compare.items() if wanted != actual]
        if differences:
            raise ValueError(f"Reference {number}: mismatch in {', '.join(differences)}")
        checked_symbols.add(reference.symbol)
        checked_expirations.add(chain.expiration)
    if checked_expirations != expirations:
        raise ValueError("At least one independent reference is required per expiration")


def load(raw: bytes) -> tuple[Sample, SampleSource]:
    sample = Sample.model_validate_json(raw)
    return sample, SampleSource(sample)


async def verify(sample: Sample, source: opt.OptionSource) -> dict:
    """Run the normal aggregation with the frozen capture clock and report timing and coverage only."""
    service = opt.OptionsDetail(source, now=lambda: sample.captured_at)
    default = await service.get(sample.ticker)
    expected = sorted(sample.expirations)
    if default["expiration"] != expected[0].isoformat() or default["expirations"] != [e.isoformat() for e in expected]:
        raise ValueError("Aggregated catalog did not match the replay selection")

    results = []
    timings = {chain.expiration: chain for chain in sample.chains}
    for expiration in expected:
        row = await service.get(sample.ticker, expiration)
        if row["status"] not in ("ok", "no_data"):
            raise ValueError("Option aggregation failed")
        result = {key: row[key] for key in ("expiration", "status", "reason", "excluded_contracts")}
        chain = timings[expiration]
        for name, timing in (("volume", chain.volume_time), ("oi", chain.oi_time)):
            metric = row[name]
            result[name] = {key: metric[key] for key in ("status", "trade_date", "as_of", "delay_sec")}
            result[name]["observed_age_sec"] = (
                (sample.captured_at - timing.as_of).total_seconds() if timing.as_of is not None else None
            )
        results.append(result)
    return {"reference_count": len(sample.references), "default_expiration": default["expiration"], "results": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    args = parser.parse_args()
    try:
        sample, source = load(args.input.read_bytes())
        report = asyncio.run(verify(sample, source))
    except ValidationError as exc:
        parser.exit(1, f"Invalid sample schema ({exc.error_count()} invalid fields)\n")
    except OSError:
        parser.exit(1, "Unable to read sample file\n")
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
