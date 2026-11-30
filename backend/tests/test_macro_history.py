"""#485: the live macro_news pass's GDELT tone and article counts, kept by day in news_history's format."""

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from desk import macro_history as mh
from desk import macro_news as m
from desk import news_history

NOW = datetime(2026, 11, 17, 2, 30, tzinfo=UTC)          # Tue 11:30 KST: the Korean session is open


def _hours(start: datetime, n: int, value):
    return [{"date": (start + timedelta(hours=i)).strftime("%Y%m%dT%H%M%SZ"), "value": value(i)} for i in range(n)]


def test_hours_fold_into_days_and_use_each_requests_utc_cutoff():
    volume_edge = [{"date": "20261110T230000Z", "value": 100}]
    vol = volume_edge + _hours(datetime(2026, 11, 14, 20, tzinfo=UTC), 30, lambda i: 10)
    tone = _hours(datetime(2026, 11, 14, 20, tzinfo=UTC), 30, lambda i: -2.0 if i < 16 else -4.0)
    at = datetime(2026, 11, 18, 5, tzinfo=timezone(timedelta(hours=9)))  # Nov 17 at 20:00 UTC
    v, t = mh.daily(vol, tone, at=at)
    assert v == {"2026-11-14": 40.0, "2026-11-15": 240.0, "2026-11-16": 20.0}
    # 15th: 12 h at -2 and 12 h at -4, weighted by the equal counts -> -3
    assert t == {"2026-11-15": -3.0, "2026-11-16": -4.0}
    assert mh.daily([], [], at=at) == ({}, {})


def test_tone_is_weighted_by_the_hours_article_counts():
    start = datetime(2026, 11, 15, tzinfo=UTC)
    vol = [{"date": "20261114T230000Z", "value": 1}] + _hours(start, 2, lambda i: [30, 10][i])
    tone = [{"date": "20261114T230000Z", "value": 0}] + _hours(start, 2, lambda i: [-1.0, -5.0][i])
    assert mh.daily(vol, tone, at=NOW)[1] == {"2026-11-15": -2.0}          # (30x-1 + 10x-5) / 40


def test_record_upserts_by_day_in_the_files_news_history_reads(tmp_path):
    points_start = datetime(2026, 12, 31, tzinfo=UTC)
    vol = _hours(points_start, 26, lambda i: 5)
    tone = _hours(points_start, 26, lambda i: 1.5)
    assert mh.record(tmp_path, "fed", vol, tone, at=datetime(2027, 1, 2, 2, tzinfo=UTC)) == 4
    assert json.loads((tmp_path / "fed.vol.2026.json").read_text()) == {"2026-12-31": 120.0}
    assert json.loads((tmp_path / "fed.vol.2027.json").read_text()) == {"2027-01-01": 10.0}
    # The later pass corrects Jan 1 without overwriting Dec 31 with a single cutoff-day hour.
    later = _hours(datetime(2026, 12, 31, 23, tzinfo=UTC), 25, lambda i: 2)
    mh.record(tmp_path, "fed", later, [], at=datetime(2027, 1, 7, 23, tzinfo=UTC))
    assert json.loads((tmp_path / "fed.vol.2027.json").read_text()) == {"2027-01-01": 48.0}
    assert json.loads((tmp_path / "fed.vol.2026.json").read_text()) == {"2026-12-31": 120.0}
    loaded = news_history.load(tmp_path, first_year=2026)
    assert loaded["fed"]["vol"]["2026-12-31"] == 120.0 and loaded["fed"]["tone"]["2026-12-31"] == 1.5
    assert mh.path_for(tmp_path, "fed", "vol", 2026) == news_history.path_for(tmp_path, "fed", "vol", 2026)


def test_a_previously_missing_day_can_be_sparse_and_today_can_grow(tmp_path):
    today = NOW.replace(hour=0, minute=0)
    first = _hours(today - timedelta(hours=1), 2, lambda i: i + 1)
    assert mh.record(tmp_path, "fed", first, first, at=NOW) == 4
    later = _hours(today, 3, lambda i: 3)
    assert mh.record(tmp_path, "fed", later, later, at=NOW + timedelta(hours=1)) == 2
    assert news_history.load(tmp_path, first_year=2026)["fed"] == {
        "vol": {"2026-11-16": 1.0, "2026-11-17": 9.0},
        "tone": {"2026-11-16": 1.0, "2026-11-17": 3.0},
    }


def test_historical_tone_revision_requires_full_matching_volume_weights(tmp_path):
    start = datetime(2026, 11, 16, tzinfo=UTC)
    day = start.date().isoformat()
    mh.record_daily(tmp_path, "fed", {day: 240.0}, {day: 4.0})  # Preexisting daily-only history.
    tones = _hours(start, 24, lambda i: -2 if i < 12 else 0)
    volume = _hours(start, 24, lambda i: 9 if i < 12 else 1)
    shifted_volume = _hours(start + timedelta(minutes=30), 24, lambda i: 5)

    assert mh.record(tmp_path, "fed", [], tones, at=NOW) == 0
    assert mh.record(tmp_path, "fed", volume[:12], tones, at=NOW) == 0
    assert mh.record(tmp_path, "fed", shifted_volume, tones, at=NOW) == 1
    assert news_history.load(tmp_path, first_year=2026)["fed"] == {"vol": {day: 120.0}, "tone": {day: 4.0}}

    assert mh.record(tmp_path, "fed", volume, tones, at=NOW) == 2
    assert news_history.load(tmp_path, first_year=2026)["fed"] == {"vol": {day: 120.0}, "tone": {day: -1.8}}
    zero_volume = _hours(start, 24, lambda i: 0)
    assert mh.record(tmp_path, "fed", zero_volume, tones, at=NOW) == 2
    assert news_history.load(tmp_path, first_year=2026)["fed"] == {"vol": {day: 0.0}, "tone": {day: -1.0}}


def test_single_date_only_buckets_can_fill_a_missing_past_day(tmp_path):
    day = "2026-11-16"
    volume = [{"date": "20261116", "value": 4}]
    tone = [{"date": "20261116", "value": 2}]
    assert mh.record(tmp_path, "fed", volume, tone, at=NOW) == 2
    volume[0]["value"] = 8
    tone[0]["value"] = -1
    assert mh.record(tmp_path, "fed", volume, tone, at=NOW) == 0
    assert news_history.load(tmp_path, first_year=2026)["fed"] == {"vol": {day: 4.0}, "tone": {day: 2.0}}


def test_uneven_hourly_buckets_cannot_revise_a_saved_past_day(tmp_path):
    start = datetime(2026, 11, 16, tzinfo=UTC)
    day = start.date().isoformat()
    saved = {"vol": {day: 240.0}, "tone": {day: -1.0}}
    mh.record_daily(tmp_path, "fed", saved["vol"], saved["tone"])
    buckets = _hours(start, 24, lambda i: 1)
    buckets[0]["date"] = "20261116T001500Z"
    buckets[1]["date"] = "20261116T014500Z"
    assert mh.record(tmp_path, "fed", buckets, buckets, at=NOW) == 0
    assert news_history.load(tmp_path, first_year=2026)["fed"] == saved


def test_export_copies_the_files(tmp_path):
    src = tmp_path / "src"
    mh.record(src, "fed", _hours(datetime(2026, 11, 14, tzinfo=UTC), 48, lambda i: 1), [], at=NOW)
    assert mh.export(src, tmp_path / "out") == 1 and (tmp_path / "out" / "fed.vol.2026.json").exists()


class Gdelt:
    """Answers the timelines; counts the requests by mode; refuses from ``refuse_at`` on."""

    def __init__(self, refuse_at: int | None = None, *, timelines: dict[str, list[dict]] | None = None):
        self.modes: list[str] = []
        self.sent = 0
        self.refuse_at = refuse_at
        self.timelines = timelines

    async def get(self, query, mode, timespan, **extra):
        self.sent += 1
        self.modes.append(mode)
        if self.refuse_at is not None and self.sent >= self.refuse_at:
            raise ValueError("Please limit requests to one every 5 seconds")
        if mode == "ArtList":
            return {"articles": []}
        hint = "Article Count" if mode == "TimelineVolRaw" else "Average Tone"
        start = NOW - timedelta(days=2)
        data = (_hours(start, 48, lambda i: 3 if mode == "TimelineVolRaw" else -1.0)
                if self.timelines is None else self.timelines.get(mode, []))
        return {"timeline": [{"series": hint, "data": data}]}


async def _rss(theme, now):
    return {"id": theme.id, "label": theme.label, "articles_24h": 1, "spike": None, "tone": None, "headlines": [],
            "why": theme.why, "source": "google-news", "fetched_at": now.isoformat()}


@pytest.mark.parametrize(("partial_mode", "repeats"), [
    ("TimelineVolRaw", 1), ("TimelineTone", 1), ("TimelineVolRaw", 2),
])
def test_a_partial_overlap_keeps_both_history_values_in_the_export(tmp_path, partial_mode, repeats):
    cache_file = tmp_path / "macro_news.json"
    cache = m.Cache(cache_file=cache_file)
    start = datetime(2026, 11, 16, tzinfo=UTC)  # Inside both UTC request windows on both passes.
    full = Gdelt(timelines={
        "TimelineVolRaw": _hours(start, 24, lambda i: 10),
        "TimelineTone": _hours(start, 24, lambda i: -2 if i < 12 else 2),
    })
    asyncio.run(cache.refresh(gdelt=full, now=NOW, rss=_rss))
    day = start.date().isoformat()
    expected = {"vol": {day: 240.0}, "tone": {day: 0.0}}
    assert news_history.load(cache.history_dir(), first_year=2026)["fed"] == expected

    later = m.Cache(cache_file=cache_file)
    partial = Gdelt(timelines={partial_mode: _hours(start, 12, lambda i: 1) * repeats})
    asyncio.run(later.refresh(gdelt=partial, now=NOW + timedelta(hours=1), rss=_rss))
    out = tmp_path / "export"
    mh.export(later.history_dir(), out)
    assert news_history.load(out, first_year=2026)["fed"] == expected


def test_a_pass_keeps_every_themes_days_and_skips_headlines_outside_market_hours(tmp_path):
    cache = m.Cache(cache_file=tmp_path / "macro_news.json")
    g = Gdelt()
    asyncio.run(cache.refresh(gdelt=g, now=NOW, rss=_rss))
    assert g.modes.count("ArtList") == len(m.THEMES)                     # market hours: headlines too
    files = sorted(p.name for p in cache.history_dir().glob("*.json"))
    assert len(files) == 2 * len(m.THEMES) and "fed.tone.2026.json" in files
    night = datetime(2026, 11, 17, 13, 0, tzinfo=UTC)                   # 22:00 KST, 08:00 New York
    assert not m.market_hours(night) and m.market_hours(NOW)
    assert m.market_hours(datetime(2026, 11, 17, 15, 0, tzinfo=UTC))    # 10:00 New York
    assert not m.market_hours(datetime(2026, 11, 21, 15, 0, tzinfo=UTC))  # Saturday
    cache.themes["fed"]["headlines"] = [
        {"title": "Fed holds rates steady", "seen": (night - timedelta(hours=10)).isoformat(), "age_h": 0.5},
        {"title": "Powell speaks on inflation", "seen": (night - timedelta(days=4)).isoformat(), "age_h": 1.0}]
    g2 = Gdelt()
    asyncio.run(cache.refresh(gdelt=g2, now=night, rss=_rss))
    assert "ArtList" not in g2.modes and g2.sent == 2 * len(m.THEMES)    # 16 requests, not 24
    # the kept headlines are re-windowed: the 4-day-old one goes, the age is recomputed
    assert [(h["title"], h["age_h"]) for h in cache.themes["fed"]["headlines"]] == [("Fed holds rates steady", 10.0)]


def test_a_429_keeps_the_last_gdelt_values_for_the_rest_of_the_pass(tmp_path):
    cache = m.Cache(cache_file=tmp_path / "macro_news.json")
    asyncio.run(cache.refresh(gdelt=Gdelt(), now=NOW, rss=_rss))
    before = {k: dict(v) for k, v in cache.themes.items()}
    g = Gdelt(refuse_at=4)                                               # the 2nd theme's first request
    asyncio.run(cache.refresh(gdelt=g, now=NOW + timedelta(hours=1), rss=_rss))
    assert g.sent == 4                                                   # no more GDELT this pass
    assert all(t["source"] == "gdelt" for t in cache.themes.values())    # no Google News mixed in
    second = m.THEMES[1].id
    assert cache.themes[second] == before[second] and cache.gdelt_resume_at is not None


def test_a_headline_429_still_records_the_two_successful_timelines(tmp_path):
    previous = {theme.id: {"source": "gdelt", "tone": 2.0} for theme in m.THEMES}
    cache = m.Cache(themes=previous, cache_file=tmp_path / "macro_news.json")
    provider = Gdelt(refuse_at=3)
    asyncio.run(cache.refresh(gdelt=provider, now=NOW, rss=_rss))

    assert provider.modes == ["TimelineVolRaw", "TimelineTone", "ArtList"]
    assert cache.themes == previous and cache.gdelt_resume_at is not None
    theme_id = m.THEMES[0].id
    assert {p.name for p in cache.history_dir().glob("*.json")} == {
        f"{theme_id}.vol.2026.json", f"{theme_id}.tone.2026.json",
    }
    days = news_history.load(cache.history_dir(), first_year=2026)[theme_id]
    assert days["vol"]["2026-11-16"] == 72.0 and days["tone"]["2026-11-16"] == -1.0


@pytest.mark.parametrize("headlines_too", [True, False])
def test_each_theme_keeps_its_timelines_once_before_optional_headlines(headlines_too):
    provider = Gdelt()
    theme = m.THEMES[0]
    timeline_modes = ["TimelineVolRaw", "TimelineTone"]
    kept = []

    def keep(theme_id, volume, tones):
        assert theme_id == theme.id and volume and tones
        kept.append(provider.modes.copy())

    asyncio.run(m.fetch_theme(provider, theme, NOW, headlines_too=headlines_too, keep=keep))
    assert kept == [timeline_modes]
    assert provider.modes == timeline_modes + (["ArtList"] if headlines_too else [])


def test_the_default_pass_interval_is_an_hour(monkeypatch):
    from desk.settings import Settings

    monkeypatch.delenv("DESK_MACRO_INTERVAL_SEC", raising=False)
    assert Settings().macro_interval_sec == 3600


def test_the_export_command_copies_from_the_live_history_dir(tmp_path, monkeypatch, capsys):
    from desk import cli

    monkeypatch.setattr(m, "CACHE_FILE", tmp_path / "cache" / "macro_news.json")
    mh.record(m.CACHE.history_dir(), "fed", _hours(datetime(2026, 11, 14, tzinfo=UTC), 48, lambda i: 1), [], at=NOW)
    assert cli.main(["news-history", "export", "--dir", str(tmp_path / "out")]) == 0
    assert (tmp_path / "out" / "fed.vol.2026.json").exists() and "1 file(s)" in capsys.readouterr().out
    assert cli.main(["news-history", "export", "--dir", str(tmp_path / "o2"), "--src", str(tmp_path / "none")]) == 1


# --- #485 (2): a refused pass keeps the Google News days under their own source ------------------


def test_rss_days_count_the_feed_and_drop_its_cut_oldest_day():
    dated = [("2026-11-14T23:00:00+00:00", "old cut"), ("2026-11-15T01:00:00+00:00", "Fed holds as markets rally"),
             ("2026-11-15T09:00:00+00:00", "unrelated"), ("2026-11-16T03:00:00+00:00", "Fed fears hit markets")]
    vol, tone = mh.rss_daily(dated, lambda titles: m.headline_tone([t for t in titles if "Fed" in t]))
    assert vol == {"2026-11-15": 2.0, "2026-11-16": 1.0}               # the 14th is the window's cut edge
    assert tone == {"2026-11-15": 10.0, "2026-11-16": -10.0}
    assert mh.rss_daily([], lambda t: None) == ({}, {})


def _feed(now: datetime) -> str:
    fmt = "%a, %d %b %Y %H:%M:%S GMT"
    items = "".join(
        f"<item><title>Fed {word} as markets {move} - Reuters</title><link>https://n/{i}</link><source>Reuters</source>"
        f"<pubDate>{(now - timedelta(hours=h)).strftime(fmt)}</pubDate></item>"
        for i, (h, word, move) in enumerate([(2, "holds", "rally"), (30, "warns", "fall"), (50, "speaks", "rally"),
                                             (100, "minutes", "drift")]))
    return f'<?xml version="1.0"?><rss><channel>{items}</channel></rss>'


def test_a_refused_pass_keeps_the_google_news_days_apart_from_gdelts(tmp_path):
    import httpx

    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=_feed(NOW)))

    async def rss(theme, now):
        async with httpx.AsyncClient(transport=transport) as client:
            return await m.fetch_theme_rss(theme, now, client)

    cache = m.Cache(cache_file=tmp_path / "macro_news.json")
    asyncio.run(cache.refresh(gdelt=Gdelt(refuse_at=1), now=NOW, rss=rss))   # refused at once: every theme on RSS
    assert all(t["source"] == "google-news" and "_daily" not in t for t in cache.themes.values())
    root = cache.history_dir()
    assert list(root.glob("*.json")) == []                                   # nothing passes for GDELT's
    kept = sorted(p.name for p in (root / "google-news").glob("*.json"))
    # every theme's article count; a tone only where the day's on-topic titles scored (here: the Fed ones)
    assert {f"{t.id}.vol.2026.json" for t in m.THEMES} <= set(kept) and "fed.tone.2026.json" in kept
    rss_hist = news_history.load(root, source="google-news")
    # 4 dated articles: 11-17 00:30, 11-15 20:30 and 00:30, 11-12 22:30 (UTC) - the oldest day is the cut edge
    assert rss_hist["fed"]["vol"] == {"2026-11-15": 2.0, "2026-11-17": 1.0}
    assert rss_hist["fed"]["tone"] == {"2026-11-15": 0.0, "2026-11-17": 10.0}     # (-10 + 10) / 2, then +10
    assert news_history.load(root)["fed"] == {"tone": {}, "vol": {}}         # the GDELT reader sees none of it
    out = tmp_path / "export"
    assert mh.export(root, out) == len(kept) and (out / "google-news" / "fed.tone.2026.json").exists()


def test_the_backtest_reads_one_source_a_run_and_says_which(tmp_path):
    from desk import backtest

    mh.record_daily(mh.source_dir(tmp_path, "google-news"), "fed", {"2026-11-10": 5.0}, {"2026-11-10": -2.0})
    notes = backtest.attach_news([], str(tmp_path), "google-news")
    assert notes[0].startswith("거시 항목 출처: google-news")
    assert backtest.attach_news([], str(tmp_path))[0].startswith("뉴스 테마 과거 파일 없음")   # GDELT's: none kept
    try:
        mh.source_dir(tmp_path, "yahoo")
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown source must be refused")
