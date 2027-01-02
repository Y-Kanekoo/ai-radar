"""不正な入力・DB・API 応答に対する取り込み / 公開 / 通知 / 保存の耐性を検証する.

外部通信は MockTransport に置き換え、DB とファイルは tmp_path 内だけに作る.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import logging
import sqlite3
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import feedparser
import httpx
import pytest

import scripts.build_pages as build_pages
import scripts.collect_reactions as cr
import scripts.notify_discord as nd
import scripts.publish_release as pr
import scripts.track_benchmarks as tb
from ai_radar import _sanitize as sz
from ai_radar.crawler import orchestrator
from ai_radar.crawler._http_safety import UnsafeFetchError
from ai_radar.crawler.benchmarks import BenchmarkEntry, BenchmarkSnapshot
from ai_radar.crawler.benchmarks import _util as bench_util
from ai_radar.crawler.benchmarks.diff import SnapshotDiff
from ai_radar.crawler.benchmarks.fetchers import alpaca_eval, bigcodebench, lmarena, mteb
from ai_radar.crawler.benchmarks.fetchers.github_trending import fetch_github_trending
from ai_radar.crawler.orchestrator import CrawlResult, run_crawl
from ai_radar.crawler.store import ArticleRow, insert_article, upsert_source
from ai_radar.db import SCHEMA_VERSION, init_db, open_readonly_memory_copy, safe_load_tags
from ai_radar.publisher import benchmark_discord, discord, discord_bot
from ai_radar.publisher.notification_state import (
    discord_channel_for_category,
    mark_notified_with_message_id,
)
from ai_radar.publisher.pages import (
    SourceSummary,
    TagSummary,
    render_index,
    render_sources_page,
    render_tags_page,
)
from ai_radar.publisher.queries import fetch_recent_articles, fetch_tag_summaries
from ai_radar.publisher.rss import FeedItem, tag_feed_url, write_feed
from ai_radar.sources import BlockedConfig, FetchPolicy, SourceConfig
from ai_radar.tools import (
    _iso_to_unix,
    _unix_to_iso,
    list_recent_impl,
    list_sources_impl,
    list_tags_impl,
    search_articles_impl,
)

DAY = 86400
BASE_TIME = 1_700_000_000
WEBHOOK = "https://discord.com/api/webhooks/123/SECRET"
CONTROL_ONLY_TITLES = ("&#xFFFF;", "&#0;", "&#1;&#2;", "\x01")
NO_DIFF = SnapshotDiff((), (), (), ())
Handler = Callable[[httpx.Request], httpx.Response]
Sender = Callable[[httpx.AsyncClient, discord.RetryBudget], Awaitable[bool]]


def _config(category: str = "release", **overrides: Any) -> SourceConfig:
    values: dict[str, Any] = {
        "slug": "src",
        "name": "Source",
        "feed_url": "https://example.com/feed",
        "site_url": None,
        "language": "en",
        "category": category,
        "enabled": True,
        "fetch_policy": FetchPolicy(min_interval_seconds=0, max_items_per_fetch=100),
        "license_note": "",
        "tier": 1,
    }
    return SourceConfig(**{**values, **overrides})


def _insert(conn: sqlite3.Connection, guid: str, **overrides: Any) -> int:
    values: dict[str, Any] = {
        "guid": guid,
        "url": f"https://e.com/{guid}",
        "title": f"title-{guid}",
        "snippet": "snip",
        "body_hash": guid,
        "body": "b",
        "author": None,
        "published_at": BASE_TIME,
        "tags": [],
        **overrides,
    }
    values.setdefault("source_id", upsert_source(conn, _config()))
    assert insert_article(conn, ArticleRow(**values))
    return int(conn.execute("SELECT MAX(id) FROM articles").fetchone()[0])


def _item(**overrides: Any) -> FeedItem:
    values: dict[str, Any] = {
        "id": "https://e.com/1",
        "url": "https://e.com/1",
        "title": "T",
        "snippet": "S",
        "source_name": "Src",
        "author": None,
        "published_at": BASE_TIME,
        "tags": (),
    }
    return FeedItem(**{**values, **overrides})


def _snapshot(**overrides: Any) -> BenchmarkSnapshot:
    values: dict[str, Any] = {
        "source_slug": "bench",
        "category": "benchmark",
        "captured_at": BASE_TIME,
        "entries": (BenchmarkEntry(rank=1, identifier="ModelA", score=1.0, payload={}),),
        "display_name": "Bench",
    }
    return BenchmarkSnapshot(**{**values, **overrides})


@pytest.fixture
def db(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    conn = init_db(tmp_path / "articles.db")
    yield conn
    conn.close()


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """待機を記録だけして即座に返す."""
    recorded: list[float] = []

    async def fake(delay: float) -> None:
        recorded.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake)
    return recorded


def _client(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _patch_async_client(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> None:
    """コード内部で作られる AsyncClient も MockTransport に向ける."""
    original = httpx.AsyncClient

    def create(**kwargs: Any) -> httpx.AsyncClient:
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", create)


def _no_http(_request: httpx.Request) -> httpx.Response:
    raise AssertionError("通信してはいけない")


def _files(directory: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}


# ---------------- 共有サニタイザ ----------------


def test_strip_xml_invalid_chars_keeps_valid_text() -> None:
    assert sz.strip_xml_invalid_chars("\x00a\x0b\x1f\ud800\ufffe\uffff") == "a"
    assert sz.strip_xml_invalid_chars("\t行\n\r😀\x7f") == "\t行\n\r😀\x7f"
    assert sz.safe_title(" \x01 ") == "(no title)"
    assert sz.safe_title(" 題\x01 ") == "題"


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "/relative",
        "//example.com/x",
        "javascript:alert(1)",
        "data:text/html,x",
        "file:///etc/hosts",
        "https://[x",
        "https://",
        "https://:80/",
        "https://e.com/\x01",
        "https://e.com/\uffff",
        "java\nscript:alert(1)",
    ],
)
def test_safe_http_url_rejects(url: str | None) -> None:
    assert sz.safe_http_url(url) is None


def test_safe_http_url_trims_whitespace() -> None:
    assert sz.safe_http_url(" HTTPS://e.com/a \n") == "HTTPS://e.com/a"


@pytest.mark.parametrize("value", [None, True, 10**15, -(10**15), 10**30, float("nan")])
def test_invalid_timestamps_have_fallbacks(value: int | None) -> None:
    assert sz.safe_utc_datetime(value) is None
    assert sz.safe_format_date(value) == "-"
    assert sz.safe_format_iso(value) is None
    assert sz.safe_feed_datetime(value).timestamp() == 0


def test_valid_timestamps() -> None:
    assert sz.safe_format_date(0) == "1970-01-01"
    assert sz.safe_format_iso(0) == "1970-01-01T00:00:00+00:00"
    assert sz.safe_feed_datetime(BASE_TIME).timestamp() == BASE_TIME


@pytest.mark.parametrize("value", [None, True, "nan", "inf", float("-inf"), 10**400, "x", [], {}])
def test_parse_finite_float_rejects(value: object) -> None:
    assert sz.parse_finite_float(value) is None


def test_finite_number_rejects_numeric_strings() -> None:
    assert sz.parse_finite_float("1.5") == 1.5
    assert sz.finite_number("1.5") is None
    assert sz.finite_number(2) == 2.0


@pytest.mark.parametrize(
    "tag", ["", ".", "..", "../pwned", "a/b", "a\\b", "a\x00", "a\n", "a" * 101, "あ" * 81]
)
def test_unsafe_tag_filenames(tag: str) -> None:
    assert not sz.is_safe_tag_filename(tag)


@pytest.mark.parametrize("tag", ["llm", "C++", "50%", "日本語", "a b", "a" * 100])
def test_safe_tag_filenames(tag: str) -> None:
    assert sz.is_safe_tag_filename(tag)


# ---------------- 取り込み ----------------


def _rss(items: str) -> bytes:
    return (
        f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{items}</channel></rss>'
    ).encode()


def _rss_item(n: int, *, title: str = "", link: str = "") -> str:
    """タイトルが同じ記事が 24 時間窓の重複判定で落ちないよう、2 日ずつ離す."""
    published = time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime(BASE_TIME + n * 2 * DAY))
    return (
        f"<item><guid>g{n}</guid><title>{title or f'記事 {n}'}</title>"
        f"<link>{link or f'https://e.com/{n}'}</link>"
        f"<description>本文 {n}</description><pubDate>{published}</pubDate></item>"
    )


async def _crawl(
    conn: sqlite3.Connection, body: bytes, *configs: SourceConfig, concurrency: int = 1
) -> CrawlResult:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404 if request.url.path == "/robots.txt" else 200, content=body)

    async with _client(handler) as client:
        return await run_crawl(
            conn,
            list(configs) or [_config()],
            BlockedConfig(frozenset()),
            client=client,
            concurrency=concurrency,
        )


async def test_control_char_only_titles_are_stored_with_fallback(db: sqlite3.Connection) -> None:
    items = [_rss_item(i, title=title) for i, title in enumerate(CONTROL_ONLY_TITLES)]
    items.append(_rss_item(9, title="通常の記事&#xFFFF;"))
    result = await _crawl(db, _rss("".join(items)))
    assert (result.articles_added, result.errors) == (5, [])
    titles = [r["title"] for r in db.execute("SELECT title FROM articles ORDER BY published_at")]
    assert titles == ["(no title)"] * 4 + ["通常の記事"]


async def test_unsafe_or_empty_item_fields_do_not_drop_siblings(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    original = orchestrator.normalize_published

    def published(value: time.struct_time | None) -> int | None:
        result = original(value)
        if result == BASE_TIME + 5 * 2 * DAY:
            raise OverflowError("範囲外")
        return result

    monkeypatch.setattr(orchestrator, "normalize_published", published)
    items = [
        _rss_item(1, link="javascript:alert(1)"),
        _rss_item(2, link="/relative"),
        _rss_item(3, link="https://[x"),
        _rss_item(4, link="&#1;"),
        _rss_item(5),
        _rss_item(6),
    ]
    caplog.set_level(logging.WARNING)
    result = await _crawl(db, _rss("".join(items)))
    assert (result.articles_added, result.errors) == (1, [])
    assert [r["url"] for r in db.execute("SELECT url FROM articles")] == ["https://e.com/6"]
    assert "スキップ" in caplog.text


async def test_control_char_only_guid_is_skipped_after_stripping(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = orchestrator.parse_feed(_rss(_rss_item(1) + _rss_item(2)))
    parsed.items[0].guid = "\x01\x02"
    parsed.items[1].author = "\x01"
    monkeypatch.setattr(orchestrator, "parse_feed", lambda _content: parsed)
    assert (await _crawl(db, b"x")).articles_added == 1
    row = db.execute("SELECT guid, author FROM articles").fetchone()
    assert row["guid"] == "g2"
    assert not row["author"]


async def test_feed_body_is_never_opened_as_a_file(
    db: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """パスに見える本文を返されても builtins.open へ渡さない (実ファイルも開かない)."""
    local = tmp_path / "local.xml"
    local.write_bytes(_rss(_rss_item(1, title="漏えい")))
    opened: list[object] = []

    def spy(file: object, *_args: object, **_kwargs: object) -> object:
        opened.append(file)
        raise OSError("テスト中はファイルを開かない")

    for body in (str(local).encode(), b"/dev/zero"):
        with monkeypatch.context() as patch:
            patch.setattr(builtins, "open", spy)
            result = await _crawl(db, body)
        assert opened == []
        assert result.articles_added == 0
        assert [e["reason"] for e in result.errors] == ["parse_error"]


async def test_parser_exception_is_isolated_per_source(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = orchestrator.parse_feed
    calls: list[object] = []

    def flaky(content: Any) -> object:
        calls.append(content)
        if len(calls) == 1:
            raise UnicodeEncodeError("utf-8", "\ud800", 0, 1, "surrogates not allowed")
        return original(content)

    monkeypatch.setattr(orchestrator, "parse_feed", flaky)
    configs = (_config(), _config(slug="other", feed_url="https://example.org/feed"))
    result = await _crawl(db, _rss(_rss_item(1)), *configs)
    assert result.articles_added == 1
    assert [(e["slug"], e["reason"], e["detail"]) for e in result.errors] == [
        ("src", "parse_error", "UnicodeEncodeError")
    ]


async def test_surrogate_character_reference_does_not_abort_crawl(db: sqlite3.Connection) -> None:
    result = await _crawl(db, _rss(_rss_item(1, title="a&#xD800;b") + _rss_item(2)))
    assert all(e["reason"] == "parse_error" for e in result.errors)
    for row in db.execute("SELECT title FROM articles"):
        assert sz.strip_xml_invalid_chars(row["title"]) == row["title"]


async def test_cancellation_is_not_recorded_as_an_error(
    db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def cancelled(*_args: object, **_kwargs: object) -> object:
        raise asyncio.CancelledError

    monkeypatch.setattr(orchestrator, "_process_source", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await _crawl(db, b"")


# ---------------- Pages / RSS ----------------


def _build(db_path: Path, out: Path) -> None:
    assert build_pages.main(["--db-path", str(db_path), "--output", str(out)]) == 0


def test_build_pages_survives_poisoned_rows(tmp_path: Path) -> None:
    """過去に保存された不正な行があっても生成が完走し、正常な記事が残る."""
    path = tmp_path / "articles.db"
    conn = init_db(path)
    for i, title in enumerate(("\uffff", "\x00", "\x01\x02", "\x01")):
        _insert(conn, f"empty{i}", title=title, published_at=BASE_TIME + i * 2 * DAY)
    _insert(
        conn,
        "control",
        title="制御\x0b文字",
        snippet="抜\x00粋",
        author="著\uffff者",
        tags=["llm", "\x01"],
    )
    _insert(conn, "js", url="javascript:alert(1)", title="危険なリンク")
    _insert(conn, "nourl", url="\x01\x02", title="URL なし")
    _insert(conn, "future", published_at=10**15, title="遠い未来")
    _insert(conn, "badtags", title="壊れたタグ")
    conn.execute("UPDATE articles SET tags_json = '' WHERE guid = 'badtags'")
    _insert(conn, "ok", title="正常な記事", tags=["llm"])
    conn.commit()
    conn.close()

    out = tmp_path / "out"
    _build(path, out)
    for name in ("feed.atom", "feed.xml"):
        content = (out / name).read_bytes()
        parsed = feedparser.parse(content)
        assert not parsed.bozo
        titles = [e.title for e in parsed.entries]
        assert titles.count("(no title)") == 4
        assert {"制御文字", "危険なリンク", "URL なし", "遠い未来", "壊れたタグ"} < set(titles)
        assert "正常な記事" in titles
        assert not [e for e in parsed.entries if "javascript:" in e.get("link", "")]
        ids = [e.id for e in parsed.entries]
        assert len(set(ids)) == len(ids) == 10
    assert not feedparser.parse((out / "tags" / "llm.xml").read_bytes()).bozo
    html = (out / "index.html").read_text(encoding="utf-8")
    assert "javascript:" not in html
    assert "危険なリンク" in html
    assert html.count("(no title)") >= 4


async def test_ingested_poison_feed_can_be_published(tmp_path: Path) -> None:
    path = tmp_path / "articles.db"
    conn = init_db(path)
    items = [_rss_item(i, title=title) for i, title in enumerate(CONTROL_ONLY_TITLES)]
    await _crawl(conn, _rss("".join(items) + _rss_item(9, title="正常な記事")))
    conn.close()
    _build(path, tmp_path / "out")
    parsed = feedparser.parse((tmp_path / "out" / "feed.atom").read_bytes())
    assert sorted(e.title for e in parsed.entries) == ["(no title)"] * 4 + ["正常な記事"]


def test_feed_entry_with_blank_id_gets_opaque_id(tmp_path: Path) -> None:
    out = write_feed(
        [_item(id="\x01")], tmp_path / "f.atom", feed_url="https://e.com/f", title="題"
    )
    parsed = feedparser.parse(out.read_bytes())
    assert parsed.entries[0].id.startswith("urn:ai-radar:entry:")
    assert parsed.entries[0].link == "https://e.com/1"


def test_build_pages_isolates_unsafe_and_colliding_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "articles.db"
    conn = init_db(path)
    for i, tags in enumerate((["llm", "../pwned"], ["llm"], ["LLM", "a" * 300], ["broken", "50%"])):
        _insert(conn, f"g{i}", tags=tags, published_at=BASE_TIME + i)
    conn.close()
    original = build_pages.write_feed

    def flaky(items: list[FeedItem], output: Path, **kwargs: Any) -> Path:
        if output.name == "broken.xml":
            raise OSError("書き込めない")
        return original(items, output, **kwargs)

    monkeypatch.setattr(build_pages, "write_feed", flaky)
    out = tmp_path / "out"
    _build(path, out)
    assert sorted(p.name for p in (out / "tags").iterdir()) == ["50%.xml", "llm.xml"]
    assert not (out / "pwned.xml").exists()
    # 大文字違いのタグは 1 つのフィードに統合される
    assert len(feedparser.parse((out / "tags" / "llm.xml").read_bytes()).entries) == 3
    tags_html = (out / "tags.html").read_text(encoding="utf-8")
    assert "tags/50%25.xml" in tags_html
    assert "tags/llm.xml" in tags_html
    assert "tags/LLM.xml" not in tags_html
    assert "pwned" not in tags_html
    assert "broken" not in tags_html
    assert tag_feed_url("a/b?c").endswith("/tags/a%2Fb%3Fc.xml")


def test_pages_render_invalid_links_and_dates_as_text() -> None:
    summary = SourceSummary("s", "名<称", "javascript:alert(1)", "ja", "blog", 1, 10**15)
    html = render_sources_page([summary])
    assert "javascript:" not in html
    assert "名&lt;称" in html
    html = render_index([_item(published_at=10**15, tags=("../x", "ok"))])
    assert "../x.xml" not in html
    assert "tags/ok.xml" in html
    assert "../x.xml" not in render_tags_page([TagSummary("../x", 1)])


# ---------------- タグ検索・日時 ----------------


def test_tag_queries_ignore_case_wildcards_and_bad_json(db: sqlite3.Connection) -> None:
    now = int(time.time())
    _insert(db, "ok", title="word ok", tags=["llm", "日本語"], published_at=now)
    for i, raw in enumerate(("", "{bad", "123", '{"llm": 1}', "null", '[1, null, ["llm"]]')):
        _insert(db, f"bad{i}", title=f"word bad{i}", published_at=now)
        db.execute("UPDATE articles SET tags_json = ? WHERE guid = ?", (raw, f"bad{i}"))
    db.commit()
    for tag, expected in (("LLM", 1), ("日本語", 1), ("%", 0), ("l_m", 0), ("l%", 0), ('"', 0)):
        assert len(fetch_recent_articles(db, tag=tag)) == expected
        assert len(list_recent_impl(db, tag=tag)) == expected
        assert len(search_articles_impl(db, "word", tags=[tag])["items"]) == expected
    assert search_articles_impl(db, "word", tags=["llm", "none"])["items"] == []
    assert len(fetch_recent_articles(db)) == 7
    assert len(list_recent_impl(db)) == 7
    assert {t.tag for t in fetch_tag_summaries(db)} == {"llm", "日本語"}
    assert {t["tag"] for t in list_tags_impl(db, min_count=1)} == {"llm", "日本語"}


def test_safe_load_tags() -> None:
    assert safe_load_tags(None) == []
    assert safe_load_tags("{bad") == []
    assert safe_load_tags('["a", 1]') == ["a"]


@pytest.mark.parametrize("tz", ["UTC", "Asia/Tokyo"])
def test_naive_dates_are_utc_regardless_of_host(tz: str, monkeypatch: pytest.MonkeyPatch) -> None:
    midnight = 1705276800
    with monkeypatch.context() as patch:
        patch.setenv("TZ", tz)
        time.tzset()
        try:
            for value in ("2024-01-15", "2024-01-15T00:00:00", "2024-01-15T00:00:00Z"):
                assert _iso_to_unix(value) == midnight
            assert _iso_to_unix("2024-01-15T09:00:00+09:00") == midnight
            assert _iso_to_unix("2024-01-15", end_of_day=True) == midnight + DAY - 1
            assert _iso_to_unix("2024-01-15T00:00:00", end_of_day=True) == midnight
            with pytest.raises(ValueError):
                _iso_to_unix("昨日")
        finally:
            patch.undo()
            time.tzset()


def test_search_includes_the_whole_end_date(db: sqlite3.Connection) -> None:
    _insert(db, "a", title="word", published_at=1705276800 + DAY - 1)
    _insert(db, "b", title="word", published_at=1705276800 + DAY)
    found = search_articles_impl(db, "word", date_from="2024-01-15", date_to="2024-01-15")
    assert [i["url"] for i in found["items"]] == ["https://e.com/a"]


def test_tools_handle_epoch_and_extreme_timestamps(db: sqlite3.Connection) -> None:
    assert _unix_to_iso(10**15) is None
    _insert(db, "zero", published_at=0)
    assert list_sources_impl(db)[0]["latest_at"] == "1970-01-01T00:00:00+00:00"
    _insert(db, "future", published_at=10**15)
    assert list_recent_impl(db)[0]["published_at"] is None


# ---------------- DB ----------------


@pytest.mark.parametrize("versions", [[99], [SCHEMA_VERSION, 99]])
def test_newer_schema_is_rejected_without_mutation(tmp_path: Path, versions: list[int]) -> None:
    path = tmp_path / "future.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
    conn.executemany("INSERT INTO schema_version VALUES (?)", [(v,) for v in versions])
    conn.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY, title TEXT)")
    conn.commit()
    conn.close()
    before = _files(tmp_path)
    for opener in (init_db, open_readonly_memory_copy):
        with pytest.raises(RuntimeError, match="スキーマバージョン"):
            opener(path)
        assert _files(tmp_path) == before


def test_memory_copy_of_non_sqlite_file_fails_cleanly(tmp_path: Path) -> None:
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    before = _files(tmp_path)
    with pytest.raises(sqlite3.DatabaseError):
        open_readonly_memory_copy(broken)
    assert _files(tmp_path) == before


# ---------------- dry-run に副作用がないこと ----------------


@pytest.fixture(params=["missing", "legacy-v5", "active-wal"])
def dry_run_db(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Path]:
    """存在しない DB / 旧スキーマ / 別接続が WAL に書き込み中の DB."""
    path = tmp_path / "db" / "articles.db"
    path.parent.mkdir()
    if request.param == "missing":
        yield path
        return
    conn = init_db(path)
    article_id = _insert(conn, "wal", title="対象記事", published_at=int(time.time()))
    if request.param == "legacy-v5":
        conn.execute("DROP INDEX IF EXISTS idx_notifications_discord_msg")
        conn.execute("ALTER TABLE article_notifications DROP COLUMN discord_message_id")
        conn.execute("ALTER TABLE article_notifications DROP COLUMN discord_channel_id")
        conn.execute("UPDATE schema_version SET version = 5")
        conn.commit()
        conn.close()
        yield path
        return
    mark_notified_with_message_id(
        conn,
        article_id,
        channel=discord_channel_for_category("paper"),
        discord_message_id="1" * 18,
        discord_channel_id="2" * 18,
    )
    assert Path(f"{path}-wal").stat().st_size > 0
    yield path
    conn.close()


def test_notify_dry_run_has_no_side_effects(
    dry_run_db: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before = _files(dry_run_db.parent)
    monkeypatch.setattr(nd, "should_deliver", lambda **_kwargs: True)
    _patch_async_client(monkeypatch, _no_http)
    caplog.set_level(logging.INFO)
    nd.main(["--db-path", str(dry_run_db), "--dry-run"])
    assert ("対象記事" in caplog.text) == bool(before)  # 未チェックポイントの WAL も読めている
    assert _files(dry_run_db.parent) == before


def test_collect_dry_run_has_no_side_effects(
    dry_run_db: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before = _files(dry_run_db.parent)
    monkeypatch.setenv(cr.BOT_TOKEN_ENV, "token")
    reactions = {"reactions": [{"emoji": {"name": "👍"}, "count": 2}]}
    _patch_async_client(monkeypatch, lambda _r: httpx.Response(200, json=reactions))
    caplog.set_level(logging.INFO)
    cr.main(["--db-path", str(dry_run_db), "--dry-run"])
    assert ("👍" in caplog.text) == any(name.endswith("-wal") for name in before)
    assert _files(dry_run_db.parent) == before


def _use_snapshot(monkeypatch: pytest.MonkeyPatch, *snapshots: BenchmarkSnapshot) -> None:
    async def fetchers(*_args: object, **_kwargs: object) -> list[BenchmarkSnapshot]:
        return list(snapshots)

    for name in ("DISCORD_WEBHOOK_URL", "AI_RADAR_DISCORD_WEBHOOK_BENCHMARK"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tb, "_run_fetchers", fetchers)


def test_track_dry_run_has_no_side_effects(
    dry_run_db: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before = _files(dry_run_db.parent)
    _use_snapshot(monkeypatch, _snapshot())
    _patch_async_client(monkeypatch, _no_http)
    caplog.set_level(logging.INFO)
    assert tb.main(["--db-path", str(dry_run_db), "--dry-run"]) == 0
    assert "[DRY" in caplog.text  # webhook 未設定でもプレビューする
    assert _files(dry_run_db.parent) == before


# ---------------- Release への公開・復元 ----------------


def _db_with(path: Path, *guids: str) -> sqlite3.Connection:
    conn = init_db(path)
    for guid in guids:
        _insert(conn, guid)
    return conn


def _guids(path: Path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return [r[0] for r in conn.execute("SELECT guid FROM articles ORDER BY guid")]
    finally:
        conn.close()


def _fake_gh(
    monkeypatch: pytest.MonkeyPatch, on_asset: Callable[[Path], None]
) -> list[tuple[str, ...]]:
    """gh CLI の代わりに、添付 / 出力先のパスを ``on_asset`` に渡す."""
    calls: list[tuple[str, ...]] = []

    def gh(*args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[1] == "create":
            on_asset(Path(args[3]))
        elif args[1] == "download":
            on_asset(Path(args[args.index("--output") + 1]))
        releases = [{"tagName": "data-2026-01-01T0000", "publishedAt": "2099-01-01T00:00:00Z"}]
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(releases), stderr="")

    monkeypatch.setattr(pr, "_gh", gh)
    return calls


def test_upload_contains_uncheckpointed_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "articles.db"
    uploaded: list[tuple[str, list[str], Path]] = []
    _fake_gh(monkeypatch, lambda p: uploaded.append((p.name, _guids(p), p)))
    conn = _db_with(path, "only-in-wal")
    try:
        assert pr.main(["--mode", "full", "--db-path", str(path)]) == 0
    finally:
        conn.close()
    name, guids, asset = uploaded[0]
    assert (name, guids) == ("articles.db", ["only-in-wal"])
    assert asset != path
    assert not asset.parent.exists()


def test_invalid_database_is_not_uploaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _fake_gh(monkeypatch, lambda _path: None)
    path = tmp_path / "articles.db"
    for content in (b"not sqlite", pr.SQLITE_HEADER + b"\xff" * 5000):
        path.write_bytes(content)
        assert pr.main(["--mode", "create", "--db-path", str(path)]) == 1
    path.unlink()
    _db_with(path, "a").close()
    monkeypatch.setattr(pr, "_verify_sqlite_integrity", lambda _path: False)
    assert pr.main(["--mode", "create", "--db-path", str(path)]) == 1
    assert calls == []


def _download(path: Path) -> int:
    return pr.main(["--mode", "download", "--download-to", str(path)])


def test_restore_over_active_wal_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """残った WAL が古い行を復活させず、開いたままの接続からも復元後の内容が見える."""
    path = tmp_path / "articles.db"
    _fake_gh(monkeypatch, lambda p: _db_with(p, "new").close())
    conn = _db_with(path, "old1", "old2")
    try:
        assert Path(f"{path}-wal").exists()
        assert _download(path) == 0
        assert [r[0] for r in conn.execute("SELECT guid FROM articles")] == ["new"]
    finally:
        conn.close()
    assert _guids(path) == ["new"]


@pytest.mark.parametrize("failure", ["corrupt", "not-sqlite", "interrupted", "backup"])
def test_failed_restore_keeps_old_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    path = tmp_path / "articles.db"
    conn = _db_with(path, "old")

    def deliver(target: Path) -> None:
        if failure == "not-sqlite":
            target.write_bytes(b"<html>503</html>")
            return
        _db_with(target, "new").close()
        if failure == "corrupt":
            data = target.read_bytes()
            target.write_bytes(data[:4096] + b"\xff" * (len(data) - 4096))
        if failure == "interrupted":
            raise subprocess.CalledProcessError(1, "gh")

    def broken_backup(*_args: object) -> None:
        raise sqlite3.OperationalError("途中で失敗")

    _fake_gh(monkeypatch, deliver)
    if failure == "backup":
        monkeypatch.setattr(pr, "_backup_sqlite", broken_backup)
    if failure == "interrupted":
        with pytest.raises(subprocess.CalledProcessError):
            _download(path)
    else:
        assert _download(path) == 1
    conn.close()
    assert _guids(path) == ["old"]
    assert [p.name for p in tmp_path.iterdir()] == ["articles.db"]


@pytest.mark.parametrize("existing", [None, b"", b"broken file"])
def test_restore_without_usable_database_ignores_orphan_wal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bytes | None
) -> None:
    donor = tmp_path / "donor" / "articles.db"
    donor.parent.mkdir()
    conn = _db_with(donor, "stale")
    path = tmp_path / "data" / "articles.db"
    path.parent.mkdir()
    Path(f"{path}-wal").write_bytes(Path(f"{donor}-wal").read_bytes())
    conn.close()
    if existing is not None:
        path.write_bytes(existing)
    _fake_gh(monkeypatch, lambda p: _db_with(p, "new").close())
    assert _download(path) == 0
    assert _guids(path) == ["new"]


# ---------------- Discord: 429 と打ち切り ----------------


@pytest.mark.parametrize(
    ("headers", "body", "expected"),
    [
        ({"retry-after": "0.1"}, "", 0.5),
        ({"retry-after": "60"}, "", 60.0),
        ({"retry-after": "60.1"}, "", None),
        ({"retry-after": "86400"}, "", None),
        ({"retry-after": "inf"}, "", 1.0),
        ({"retry-after": "nan"}, '{"retry_after": 2}', 2.0),
        ({"retry-after": "Wed, 21 Oct 2026 07:28:00 GMT"}, "", 1.0),
        ({}, "[]", 1.0),
        ({}, "null", 1.0),
        ({}, "not json", 1.0),
        ({}, '{"retry_after": true}', 1.0),
        ({}, '{"retry_after": NaN}', 1.0),
        ({}, '{"retry_after": Infinity}', 1.0),
        ({}, '{"retry_after": [1]}', 1.0),
        ({}, '{"retry_after": 1' + "0" * 400 + "}", 1.0),
        ({}, '{"retry_after": 3600}', None),
    ],
)
def test_parse_retry_after(headers: dict[str, str], body: str, expected: float | None) -> None:
    resp = httpx.Response(429, headers=headers, content=body.encode())
    assert discord._parse_retry_after(resp) == expected


async def _send_article(client: httpx.AsyncClient, budget: discord.RetryBudget) -> bool:
    return await discord.send_notification(_item(), WEBHOOK, client=client, budget=budget)


async def _send_article_id(client: httpx.AsyncClient, budget: discord.RetryBudget) -> bool:
    result = await discord.send_notification_with_message_id(
        _item(), WEBHOOK, client=client, budget=budget
    )
    return result[0]


async def _send_benchmark(client: httpx.AsyncClient, budget: discord.RetryBudget) -> bool:
    return await benchmark_discord.send_benchmark_notification(
        _snapshot(), NO_DIFF, WEBHOOK, client=client, budget=budget
    )


async def _fetch_reactions(client: httpx.AsyncClient, budget: discord.RetryBudget) -> bool:
    rows = await discord_bot.fetch_message_reactions("1", "2", "T", client=client, budget=budget)
    return rows is not None


SENDERS = [_send_article, _send_article_id, _send_benchmark, _fetch_reactions]


@pytest.mark.parametrize("send", SENDERS)
async def test_long_retry_after_trips_circuit_breaker(send: Sender, sleeps: list[float]) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(429, json={"retry_after": 61})

    budget = discord.RetryBudget()
    async with _client(handler) as client:
        assert not await send(client, budget)
        assert not await send(client, budget)
    assert len(calls) == 1
    assert sleeps == []


@pytest.mark.parametrize("send", SENDERS)
async def test_cumulative_wait_is_bounded(send: Sender, sleeps: list[float]) -> None:
    budget = discord.RetryBudget()
    async with _client(lambda _r: httpx.Response(429, headers={"retry-after": "50"})) as client:
        for _ in range(5):
            assert not await send(client, budget)
    assert sleeps == [50.0, 50.0]


@pytest.mark.parametrize("send", SENDERS)
async def test_retry_succeeds_after_429(send: Sender, sleeps: list[float]) -> None:
    responses = [httpx.Response(429, json=[]), httpx.Response(200, json={"id": "1"})]
    async with _client(lambda _r: responses.pop(0)) as client:
        assert await send(client, discord.RetryBudget())
    assert sleeps == [1.0]


async def test_circuit_breaker_is_per_webhook(sleeps: list[float]) -> None:
    other = WEBHOOK.replace("123", "456")
    limited = httpx.URL(WEBHOOK).path
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(429 if request.url.path == limited else 204, json={"retry_after": 99})

    items = [(_snapshot(), NO_DIFF, url) for url in (WEBHOOK, WEBHOOK, other)]
    async with _client(handler) as client:
        results = await benchmark_discord.send_benchmark_batch(items, client=client)
        assert results == [False, False, True]
        assert calls.count(limited) == 1
        assert await discord.send_batch([_item(), _item()], WEBHOOK, client=client) == (0, 2)
        assert calls.count(limited) == 2


def test_notify_shares_one_budget_across_categories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    """宛先が別でも 429 の待機は全カテゴリ合計で 120 秒以内に収まる."""
    path = tmp_path / "articles.db"
    conn = init_db(path)
    for category in nd.KNOWN_CATEGORIES:
        source_id = upsert_source(conn, _config(category, slug=category))
        for i in range(2):
            _insert(conn, f"{category}{i}", source_id=source_id)
        monkeypatch.setenv(
            f"{discord.CATEGORY_ENV_PREFIX}{category.upper()}",
            f"https://example.invalid/{category}",
        )
    conn.close()
    budgets: set[int] = set()
    original = nd.send_notification_with_message_id

    async def send(*args: Any, **kwargs: Any) -> object:
        budgets.add(id(kwargs["budget"]))
        return await original(*args, **kwargs)

    monkeypatch.setattr(nd, "send_notification_with_message_id", send)
    monkeypatch.setattr(nd, "should_deliver", lambda **_kwargs: True)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    _patch_async_client(monkeypatch, lambda _r: httpx.Response(429, headers={"retry-after": "50"}))
    assert nd.main(["--db-path", str(path), "--rate-delay", "0"]) != 0
    assert [s for s in sleeps if s] == [50.0, 50.0]
    assert len(budgets) == 1


# ---------------- Discord: 機密情報とペイロード ----------------


@pytest.mark.parametrize("module", ["discord", "benchmark_discord"])
def test_importing_publishers_masks_webhook_urls_in_http_logs(module: str) -> None:
    code = (
        "import logging, sys\n"
        "logging.basicConfig(level=logging.INFO, stream=sys.stdout)\n"
        f"import ai_radar.publisher.{module}\n"
        f"logging.getLogger('httpx').info('POST %s', '{WEBHOOK}')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    assert "POST" in out
    assert "SECRET" not in out


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError("SECRET"), httpx.InvalidURL("SECRET"), 401, 429, 500]
)
def test_track_benchmarks_never_logs_webhook_or_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    sleeps: list[float],
    failure: Exception | int,
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure, text="SECRET")

    _use_snapshot(monkeypatch, _snapshot())
    monkeypatch.setenv("AI_RADAR_DISCORD_WEBHOOK_BENCHMARK", WEBHOOK)
    _patch_async_client(monkeypatch, handler)
    caplog.set_level(logging.DEBUG)
    assert tb.main(["--db-path", str(tmp_path / "t.db"), "--verbose"]) != 0
    assert "失敗" in caplog.text
    assert "SECRET" not in caplog.text


def test_embeds_omit_invalid_url_and_timestamp() -> None:
    embed = discord.build_embed(_item(url="javascript:alert(1)", published_at=10**15))
    assert "url" not in embed
    assert "timestamp" not in embed
    embed = benchmark_discord.build_benchmark_embed(_snapshot(captured_at=10**15), NO_DIFF)
    assert "timestamp" not in embed


@pytest.mark.parametrize(
    ("value", "expected"), [(True, None), (False, None), ("", None), (1.5, None), ("12", "12")]
)
async def test_message_id_types(value: object, expected: str | None) -> None:
    body = {"id": value, "channel_id": value}
    async with _client(lambda _r: httpx.Response(200, json=body)) as client:
        result = await discord.send_notification_with_message_id(_item(), WEBHOOK, client=client)
    assert result == (True, expected, expected)


# ---------------- Bot API ----------------


@pytest.mark.parametrize(
    "bad", ["", "123\n", "1/2", "..", "123/../../users/@me#", "1?x", "1#", "1 2", "a" * 65]
)
async def test_bot_rejects_ids_that_change_the_endpoint(bad: str) -> None:
    async with _client(_no_http) as client:
        for ids in ((bad, "1"), ("1", bad)):
            assert await discord_bot.fetch_message_reactions(*ids, "T", client=client) is None


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError("SECRET"), httpx.InvalidURL("SECRET"), 400, 403, "not-json"]
)
async def test_bot_failures_do_not_leak_details(
    failure: Exception | int | str, caplog: pytest.LogCaptureFixture, sleeps: list[float]
) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure if isinstance(failure, int) else 200, text="SECRET")

    caplog.set_level(logging.DEBUG, logger="ai_radar")
    async with _client(handler) as client:
        assert await discord_bot.fetch_message_reactions("1", "2", "T", client=client) is None
    assert caplog.text
    assert "SECRET" not in caplog.text


async def test_bot_rejects_bool_count() -> None:
    rows = [{"emoji": {"name": "a"}, "count": True}, {"emoji": {"name": "b"}, "count": 2}]
    async with _client(lambda _r: httpx.Response(200, json={"reactions": rows})) as client:
        result = await discord_bot.fetch_message_reactions("1", "2", "T", client=client)
    assert result == [discord_bot.ReactionRow("b", 2)]


def test_collect_skips_non_snowflakes_and_stops_when_rate_limited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sleeps: list[float]
) -> None:
    path = tmp_path / "articles.db"
    conn = init_db(path)
    good = ["1" * 17, "2" * 18, "3" * 20]
    for i, message_id in enumerate([*good, "pins", "4" * 16, "5" * 18 + "\n"]):
        mark_notified_with_message_id(
            conn,
            _insert(conn, f"g{i}", published_at=int(time.time())),
            channel="discord",
            discord_message_id=message_id,
            discord_channel_id="9" * 18,
        )
    conn.close()
    monkeypatch.setenv(cr.BOT_TOKEN_ENV, "token")
    requested: list[str] = []
    limited = False

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path.rsplit("/", 1)[-1])
        if limited:
            return httpx.Response(429, headers={"retry-after": "3600"})
        return httpx.Response(200, json={"reactions": [{"emoji": {"name": "a"}, "count": 1}]})

    _patch_async_client(monkeypatch, handler)
    cr.main(["--db-path", str(path)])
    assert sorted(requested) == good
    limited = True
    requested.clear()
    cr.main(["--db-path", str(path)])
    assert len(requested) == 1


# ---------------- ベンチマーク取得 ----------------


def test_benchmark_rows_with_bad_values_are_skipped() -> None:
    junk: list[Any] = [None, "x", {"row": "x"}, {"row": None}, {}]
    bad = (float("nan"), float("inf"), True, 10**400, None)
    rows = [{"row": {"model": f"bad{i}", "complete": value}} for i, value in enumerate(bad)]
    good = {"row": {"model": "ok", "complete": 50, "size": float("nan"), "instruct": 10**400}}
    entries = bigcodebench._parse_rows([*junk, *rows, good])
    assert [(e.identifier, e.score) for e in entries] == [("ok", 50.0)]
    json.dumps(entries[0].payload, allow_nan=False)

    rows = [
        {"row": {"model_name": f"m{i}", "category": "overall", "rating": value, "rank": value}}
        for i, value in enumerate((float("nan"), True))
    ]
    good = {"row": {"model_name": "ok", "category": "overall", "rating": 9, "rank": 1}}
    entries = lmarena._parse_rows([*junk, *rows, good])
    assert {e.identifier: e.score for e in entries} == {"ok": 9.0, "m0": None, "m1": None}
    assert not [e for e in entries if isinstance(e.rank, bool)]

    csv_text = ",length_controlled_winrate,win_rate\na,nan,1\nb,inf,1\nok,5,1\n"
    assert [e.identifier for e in alpaca_eval._parse_csv(csv_text)] == ["ok"]


async def test_benchmark_fetchers_build_snapshots_and_tolerate_failures() -> None:
    bodies = {
        "bigcodebench": '{"rows": [{"row": {"model": "m", "complete": 1}}]}',
        "leaderboard-dataset": '{"rows": [{"row": {"model_name": "m", "category": "overall"}}]}',
        "paths.json": '{"m": ["a", "b"]}',
        "alpaca_eval": ",win_rate\nm,1\n",
        "trending": '<article class="Box-row"><h2><a href="/o/llm">x</a></h2></article>',
    }
    fetchers = (
        bigcodebench.fetch_bigcodebench,
        lmarena.fetch_lmarena,
        mteb.fetch_mteb,
        alpaca_eval.fetch_alpaca_eval,
        fetch_github_trending,
    )

    def found(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        return httpx.Response(200, text=next(v for k, v in bodies.items() if k in url))

    async with _client(found) as client:
        assert [len((await fetch(client)).entries) for fetch in fetchers] == [1] * 5
    async with _client(lambda _r: httpx.Response(404)) as client:
        assert [len((await fetch(client)).entries) for fetch in fetchers] == [0] * 5


@pytest.mark.parametrize(
    ("fetch", "expected"),
    [
        (bench_util.fetch_json_with_retry, {"a": 1}),
        (bench_util.fetch_text_with_retry, '{"a": 1}'),
    ],
)
async def test_benchmark_fetch_retry_policy(
    fetch: Callable[..., Awaitable[object]],
    expected: object,
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """一時的な失敗は再試行し、安全上の拒否は再試行しない. 応答本文はログに出さない."""
    calls: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            raise httpx.ConnectError("切断")
        return httpx.Response(503 if len(calls) == 2 else 200, text='{"a": 1}')

    async with _client(flaky) as client:
        assert await fetch("https://example.com/", client=client) == expected
    assert len(sleeps) == 2
    async with _client(_no_http) as client:
        assert await fetch("http://127.0.0.1/", client=client) is None
        assert await fetch("http://[::g]/", client=client) is None
    async with _client(lambda _r: httpx.Response(400, text="SECRET")) as client:
        assert await fetch("https://example.com/", client=client) is None
    assert len(sleeps) == 2
    assert "SECRET" not in caplog.text
    # 自前の client では事前に名前解決する. 失敗は一時的とみなして再試行する
    _patch_async_client(monkeypatch, _no_http)
    assert await fetch("https://example.invalid/", max_attempts=2) is None
    assert len(sleeps) == 3
    assert bench_util._is_permanent_error(UnsafeFetchError("x"))
