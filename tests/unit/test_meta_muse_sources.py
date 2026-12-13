"""Meta AI / Muse 公式一次情報ソース (2件) を通信なしで検証する。"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from ai_radar.crawler.normalize import strip_html
from ai_radar.crawler.orchestrator import run_crawl
from ai_radar.crawler.parse import parse_feed
from ai_radar.db import init_db
from ai_radar.sources import BlockedConfig, SourceProvenance, load_sources
from ai_radar.tagger.rules import load_tagger_config

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "phase5"

META_MUSE_CASES = [
    (
        "meta-ai-news",
        "meta_ai_news.xml",
        "en",
        "release",
        1,
        "https://about.fb.com/news/tag/ai/feed/",
        "https://about.fb.com/news/tag/ai/",
        ("release",),
        "User-agent: *\nDisallow: /*/search/\n",
    ),
    (
        "muse-gadget-sdk-releases",
        "muse_gadget_sdk.xml",
        "en",
        "tool",
        1,
        "https://github.com/facebookincubator/muse-gadget-sdk/releases.atom",
        "https://github.com/facebookincubator/muse-gadget-sdk/releases",
        ("release", "tool"),
        "User-agent: *\nDisallow: /*.atom$\n",
    ),
]


@pytest.mark.parametrize(
    "slug,fixture,language,category,tier,feed_url,site_url,expected_tags,robots_txt",
    META_MUSE_CASES,
)
def test_meta_muse_source_config(
    slug: str,
    fixture: str,
    language: str,
    category: str,
    tier: int,
    feed_url: str,
    site_url: str,
    expected_tags: tuple[str, ...],
    robots_txt: str,
) -> None:
    """実設定を読み、Meta AI / Muse 公式ソースが期待スキーマで有効化される。"""
    source = next(s for s in load_sources() if s.slug == slug)
    assert source.language == language
    assert source.category == category
    assert source.tier == tier
    assert source.enabled is True
    assert source.fetch_kind == "rss"
    assert source.feed_url == feed_url
    assert source.site_url == site_url
    assert source.fetch_policy.min_interval_seconds >= 21600
    assert source.fetch_policy.max_items_per_fetch > 0
    assert source.provenance == SourceProvenance()
    assert "2026-12-13" in source.license_note
    assert "robots.txt" in source.license_note
    assert (FIXTURES / fixture).is_file()
    assert load_tagger_config().get_source_tags(slug) == expected_tags
    assert robots_txt


def test_excluded_meta_muse_sites_are_not_registered() -> None:
    """robots.txt 禁止・RSS 不在・HTML リダイレクト対象はソースに登録されない。"""
    excluded_prefixes = (
        "https://muse.ai/blog",
        "https://ai.meta.com/blog",
        "https://research.meta.ai/",
        "https://dev.meta.ai/",
        "https://about.fb.com/ja/",
    )
    for source in load_sources():
        for prefix in excluded_prefixes:
            assert not source.feed_url.startswith(prefix), (
                f"{source.slug}: 除外対象 URL が feed_url に含まれている ({source.feed_url})"
            )
            if source.site_url:
                assert not source.site_url.startswith(prefix), (
                    f"{source.slug}: 除外対象 URL が site_url に含まれている ({source.site_url})"
                )


@pytest.mark.parametrize(
    "fixture,guid,title,url,body,author",
    [
        (
            "meta_ai_news.xml",
            "https://about.fb.com/?p=99001",
            "Synthetic Meta AI Update on Personal AI Agents",
            "https://about.fb.com/news/2026/12/synthetic-meta-ai-agent-update/",
            "Synthetic announcement describing a new AI agent release for testing.",
            "Meta Newsroom",
        ),
        (
            "muse_gadget_sdk.xml",
            "tag:github.com,2008:Repository/999999/v0.1.0-test",
            "Synthetic Muse Gadget SDK Preview Release",
            "https://github.com/facebookincubator/muse-gadget-sdk/releases/tag/v0.1.0-test",
            "Synthetic SDK release notes for offline parser and crawl verification.",
            "test-maintainer",
        ),
    ],
)
def test_meta_muse_feed_fields(
    fixture: str,
    guid: str,
    title: str,
    url: str,
    body: str,
    author: str,
) -> None:
    """WordPress VIP RSS 2.0 および GitHub Releases Atom 1.0 を正確にパースできる。"""
    parsed = parse_feed((FIXTURES / fixture).read_bytes())
    assert not parsed.bozo
    assert len(parsed.items) == 1
    item = parsed.items[0]
    assert item.guid == guid
    assert item.title == title
    assert item.url == url
    assert strip_html(item.body) == body
    assert item.author == author
    assert item.published_struct == (2026, 12, 13, 9, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slug,fixture,language,category,tier,feed_url,site_url,expected_tags,robots_txt",
    META_MUSE_CASES,
)
async def test_meta_muse_crawl_stores_tags_and_deduplicates(
    tmp_path: Path,
    slug: str,
    fixture: str,
    language: str,
    category: str,
    tier: int,
    feed_url: str,
    site_url: str,
    expected_tags: tuple[str, ...],
    robots_txt: str,
) -> None:
    """実設定から DB 保存・固定タグ付与・再取り込みの重複排除までをオフラインで検証する。"""
    source = next(s for s in load_sources() if s.slug == slug)
    source = replace(source, fetch_policy=replace(source.fetch_policy, min_interval_seconds=0))
    content = (FIXTURES / fixture).read_bytes()
    expected_items = parse_feed(content).items
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots_txt)
        assert str(request.url) == feed_url
        return httpx.Response(200, content=content)

    conn = init_db(tmp_path / "articles.db")
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = await run_crawl(conn, [source], BlockedConfig(frozenset()), client=client)
            second = await run_crawl(conn, [source], BlockedConfig(frozenset()), client=client)
        assert first.sources_processed == 1
        assert first.errors == second.errors == []
        assert first.articles_added == len(expected_items)
        assert second.articles_added == 0

        rows = conn.execute("SELECT * FROM articles ORDER BY id").fetchall()
        assert len(rows) == len(expected_items)
        for row, item in zip(rows, expected_items, strict=True):
            assert row["guid"] == item.guid
            assert row["title"] == item.title
            assert row["body"] == strip_html(item.body)
            assert row["author"] == item.author
            assert row["published_at"] is not None
            assert row["url"] == item.url.rstrip("/")
            stored_tags = json.loads(row["tags_json"])
            for tag in expected_tags:
                assert tag in stored_tags

        stored = conn.execute(
            "SELECT language, category, tier, site_url FROM sources WHERE slug = ?",
            (slug,),
        ).fetchone()
        assert tuple(stored) == (language, category, tier, site_url)
        assert len(requests) == 4  # 各クロールで robots.txt とフィードを 1 回ずつ取得
    finally:
        conn.close()
