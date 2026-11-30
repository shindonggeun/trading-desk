"""#485 partial passes, shared cooldown and source-separated history, entirely offline."""

import asyncio
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from desk import macro_history, macro_news, news_history

DAY = "2026-11-21"
START = datetime.fromisoformat(f"{DAY}T00:10:00+00:00")


class Provider:
    """Per-pass request allowance, with exact timeline responses after every cooldown."""

    def __init__(self, allowance, retry_after=None, *, sparse=False):
        self.allowance = allowance
        self.retry_after = retry_after
        self.sparse = sparse
        self.calls = []

    def __call__(self, request):
        self.calls.append((request.url.params["query"], request.url.params["mode"]))
        if len(self.calls) > self.allowance:
            headers = {"Retry-After": self.retry_after} if self.retry_after is not None else {}
            return httpx.Response(429, headers=headers)
        mode = self.calls[-1][1]
        series, value = ("Article Count", 8) if mode == "TimelineVolRaw" else ("Average Tone", -2)
        dates = ["20261121T000000Z"] if self.sparse else ["20261120T230000Z", "20261121T000000Z"]
        data = [{"date": stamp, "value": value} for stamp in dates]
        return httpx.Response(200, json={"timeline": [{"series": series, "data": data}]})

    async def refresh(self, cache, now, rss):
        async with httpx.AsyncClient(transport=httpx.MockTransport(self)) as client:
            await cache.refresh(macro_news.Gdelt(client, gap=0), now=now, rss=rss)


async def _rss(theme, now):
    if theme == macro_news.THEMES[-1]:
        raise ValueError("fixture feed unavailable")
    return {"id": theme.id, "articles_24h": 4, "source": "google-news", "fetched_at": now.isoformat(),
            "_daily": ({DAY: 4}, {DAY: 1})}


def _coverage(root):
    counts = {
        source: news_history.load(root, first_year=2026, source=source)
        for source in macro_history.SOURCES
    }
    return {
        theme.id: next((source for source, history in counts.items()
                        if all(DAY in history[theme.id][mode] for mode in ("vol", "tone"))), "uncollected")
        for theme in macro_news.THEMES
    }


@pytest.mark.parametrize("sparse", [False, True])
def test_two_accepted_requests_per_pass_fill_eight_themes_without_overwriting(tmp_path, sparse):
    path = tmp_path / "cache.json"
    cache = macro_news.Cache(cache_file=path)
    keys = [theme.id for theme in macro_news.THEMES]
    macro_history.record_daily(cache.history_dir(), keys[0], {"2026-11-19": 40}, {"2026-11-19": 0.5})
    first = Provider(2, "7200", sparse=sparse)
    asyncio.run(first.refresh(cache, START, _rss))
    assert first.calls == [
        (macro_news.THEMES[0].query, "TimelineVolRaw"),
        (macro_news.THEMES[0].query, "TimelineTone"),
        (macro_news.THEMES[1].query, "TimelineVolRaw"),
    ]
    assert list(_coverage(cache.history_dir()).values()) == ["gdelt", *(["google-news"] * 6), "uncollected"]
    saved = cache.themes[keys[0]].copy()

    cache = macro_news.Cache(cache_file=path)
    assert cache.load()
    cooling = Provider(0)
    asyncio.run(cooling.refresh(cache, START + timedelta(hours=1), _rss))
    assert not cooling.calls and cache.themes[keys[0]] == saved

    for i, theme in enumerate(macro_news.THEMES[1:], start=1):
        provider = Provider(2, "7200", sparse=sparse)
        asyncio.run(provider.refresh(cache, START + timedelta(hours=i * 2), _rss))
        assert provider.calls[:2] == [(theme.query, "TimelineVolRaw"), (theme.query, "TimelineTone")]
        assert len(provider.calls) == (3 if i < len(keys) - 1 else 2)
        assert list(_coverage(cache.history_dir()).values()).count("gdelt") == i + 1

    exported = tmp_path / "export"
    macro_history.export(cache.history_dir(), exported)
    direct = news_history.load(exported, first_year=2026)
    alternate = news_history.load(exported, first_year=2026, source="google-news")
    assert all(direct[key]["vol"][DAY] == 8 and direct[key]["tone"][DAY] == -2 for key in keys)
    assert direct[keys[0]]["vol"]["2026-11-19"] == 40 and direct[keys[0]]["tone"]["2026-11-19"] == 0.5
    assert alternate[keys[1]]["vol"][DAY] == 4 and alternate[keys[1]]["tone"][DAY] == 1
    assert DAY not in alternate[keys[0]]["vol"]


def test_next_pass_does_not_retake_the_only_available_pair(tmp_path):
    cache = macro_news.Cache(cache_file=tmp_path / "cache.json")
    for now in (START, START + timedelta(hours=1)):
        asyncio.run(Provider(2).refresh(cache, now, _rss))
    assert list(_coverage(cache.history_dir()).values()).count("gdelt") == 2


def test_only_one_accepted_request_cannot_fill_a_timeline_pair(tmp_path):
    cache = macro_news.Cache(cache_file=tmp_path / "cache.json")
    for now in (START, START + timedelta(hours=1)):
        provider = Provider(1)
        asyncio.run(provider.refresh(cache, now, _rss))
        assert len(provider.calls) == 2  # a successful volume followed by refusal
    assert "gdelt" not in _coverage(cache.history_dir()).values()


def test_headline_refusal_resumes_after_the_already_saved_pair(tmp_path):
    opened = datetime(2026, 11, 23, 15, tzinfo=UTC)
    cache = macro_news.Cache(cache_file=tmp_path / "cache.json")
    first = Provider(2)
    asyncio.run(first.refresh(cache, opened, _rss))
    assert [mode for _, mode in first.calls] == ["TimelineVolRaw", "TimelineTone", "ArtList"]
    assert cache.gdelt_next_theme == macro_news.THEMES[1].id
    resumed = Provider(0)
    asyncio.run(resumed.refresh(cache, opened + timedelta(hours=1), _rss))
    assert resumed.calls == [(macro_news.THEMES[1].query, "TimelineVolRaw")]


def test_all_modes_share_the_existing_six_second_gap(tmp_path, monkeypatch):
    async def run():
        now = [100.0]
        times = []
        provider = Provider(2)

        def reply(request):
            times.append(now[0])
            return provider(request)

        async def sleep(seconds):
            now[0] += seconds

        with monkeypatch.context() as patch:
            patch.setattr(asyncio.get_running_loop(), "time", lambda: now[0])
            patch.setattr(macro_news.asyncio, "sleep", sleep)
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                cache = macro_news.Cache(cache_file=tmp_path / "cache.json")
                await cache.refresh(macro_news.Gdelt(client), now=START, rss=_rss)
        assert times == [100.0, 106.0, 112.0]

    asyncio.run(run())


@pytest.mark.parametrize(("retry_after", "seconds"), [
    (None, 900),
    ("60", 900),
    ("invalid", 900),
    (format_datetime(START + timedelta(hours=3), usegmt=True), 10800),
])
def test_refusal_without_first_snapshot_restores_the_full_cooldown(tmp_path, retry_after, seconds):
    async def unavailable(*args):
        raise ValueError("fixture feed unavailable")

    path = tmp_path / "cache.json"
    cache = macro_news.Cache(cache_file=path)
    provider = Provider(0, retry_after)
    asyncio.run(provider.refresh(cache, START, unavailable))
    assert len(provider.calls) == 1 and not cache.themes
    restarted = macro_news.Cache(cache_file=path)
    assert not restarted.load()  # no display snapshot, but the shared cooldown must survive
    resume = START + timedelta(seconds=seconds)
    assert restarted.gdelt_resume_at == resume
    skipped = Provider(0)
    asyncio.run(skipped.refresh(restarted, resume - timedelta(seconds=1), unavailable))
    assert not skipped.calls
    resumed = Provider(0)
    asyncio.run(resumed.refresh(restarted, resume, unavailable))
    assert len(resumed.calls) == 1
