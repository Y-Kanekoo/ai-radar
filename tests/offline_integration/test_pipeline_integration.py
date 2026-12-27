"""オフライン結合テスト: fixture 収集 → 5層重複排除 → RSS/Pages & スタブ Discord 出力。

実ネットワーク接続をソケット層で完全遮断し、httpx.MockTransport と一時 DB のみで
収集・重複排除・フィルタ・各 publisher 出力を一気通貫で検証する。
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import feedparser
import httpx
import pytest

import scripts.build_pages as build_pages
import scripts.notify_discord as notify_discord
from ai_radar.crawler.orchestrator import CrawlResult, run_crawl
from ai_radar.db import init_db
from ai_radar.publisher.discord import CATEGORY_ENV_PREFIX, FALLBACK_ENV
from ai_radar.sources import BlockedConfig, FetchPolicy, SourceConfig


@pytest.fixture(autouse=True)
def forbid_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def _blocked(*args: object, **kwargs: object) -> None:
        raise AssertionError("オフライン結合テストでは実ネットワーク接続を禁止しています")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)


def _rfc2822(dt: datetime) -> str:
    return format_datetime(dt, usegmt=True)


def _iso8601(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_fixture_sources() -> list[SourceConfig]:
    return [
        SourceConfig(
            slug="huggingface-blog",
            name="Hugging Face Blog",
            feed_url="https://example.invalid/feeds/release.xml",
            site_url="https://example.invalid/release",
            language="en",
            category="release",
            enabled=True,
            fetch_policy=FetchPolicy(min_interval_seconds=0, max_items_per_fetch=20),
            license_note="fixture",
            fetch_kind="rss",
            tier=1,
        ),
        SourceConfig(
            slug="muse-gadget-sdk-releases",
            name="Muse Gadget SDK Releases",
            feed_url="https://example.invalid/feeds/tool.atom",
            site_url="https://example.invalid/tool",
            language="en",
            category="tool",
            enabled=True,
            fetch_policy=FetchPolicy(min_interval_seconds=0, max_items_per_fetch=20),
            license_note="fixture",
            fetch_kind="rss",
            tier=1,
        ),
        SourceConfig(
            slug="hf-papers",
            name="Hugging Face Papers (Daily)",
            feed_url="https://example.invalid/pages/hf-papers",
            site_url="https://example.invalid/papers",
            language="en",
            category="paper",
            enabled=True,
            fetch_policy=FetchPolicy(min_interval_seconds=0, max_items_per_fetch=20),
            license_note="fixture",
            fetch_kind="scraper",
            tier=1,
        ),
        SourceConfig(
            slug="zenn-llm",
            name="Zenn LLM",
            feed_url="https://example.invalid/feeds/jp.xml",
            site_url="https://example.invalid/jp",
            language="ja",
            category="jp",
            enabled=True,
            fetch_policy=FetchPolicy(min_interval_seconds=0, max_items_per_fetch=20),
            license_note="fixture",
            fetch_kind="rss",
            tier=4,
        ),
    ]


def test_fixture_crawl_dedup_and_publishers_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """fixture 収集 → 層1〜3重複排除・アンチタグ・ハイプ検出 → RSS/HTML & スタブ Discord."""
    now = datetime.now(tz=UTC).replace(microsecond=0)
    pub_main = _rfc2822(now - timedelta(minutes=10))
    pub_dup = _rfc2822(now - timedelta(minutes=5))
    pub_atom = _iso8601(now - timedelta(minutes=8))

    # 著作権法47条の5境界確認用の長文本文（RSS/Pages/Discord に全文を出さない）
    long_secret_tail = "EXCLUSIVE_FULL_BODY_MARKER_SHOULD_NOT_APPEAR_IN_PUBLIC_OUTPUT"
    release_body = (
        "New open-weights LLM release with benchmark improvements and safety evaluation. "
        + ("Detail sentence for body length. " * 6)
        + long_secret_tail
    )
    cross_source_body = "Shared press release text duplicated verbatim across two distinct feeds."

    release_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Fixture Release</title>
    <link>https://example.invalid/release</link>
    <item>
      <guid>rel-1</guid>
      <title>New Frontier LLM Model Released</title>
      <link>https://example.invalid/articles/frontier-llm</link>
      <description>{release_body}</description>
      <author>Research Team</author>
      <pubDate>{pub_main}</pubDate>
    </item>
    <item>
      <guid>rel-dup-url</guid>
      <title>Completely Different Title But Same Canonical URL</title>
      <link>https://example.invalid/articles/frontier-llm/?utm_source=rss&amp;fbclid=123</link>
      <description>Layer 1 normalized URL duplicate.</description>
      <pubDate>{pub_dup}</pubDate>
    </item>
    <item>
      <guid>rel-dup-title</guid>
      <title>New Frontier LLM Model Released!</title>
      <link>https://example.invalid/articles/frontier-llm-repost</link>
      <description>Layer 2 similar title duplicate within 24h.</description>
      <pubDate>{pub_dup}</pubDate>
    </item>
    <item>
      <guid>rel-cross-src-orig</guid>
      <title>Multimodal Inference Runtime Update</title>
      <link>https://example.invalid/articles/runtime-update</link>
      <description>{cross_source_body}</description>
      <pubDate>{pub_main}</pubDate>
    </item>
    <item>
      <guid>rel-hiring</guid>
      <title>We're hiring AI platform engineers</title>
      <link>https://example.invalid/articles/careers</link>
      <description>Job opening for careers page.</description>
      <pubDate>{pub_main}</pubDate>
    </item>
  </channel>
</rss>
""".encode()

    tool_atom = f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Fixture Tool Releases</title>
  <id>https://example.invalid/tool</id>
  <updated>{pub_atom}</updated>
  <entry>
    <id>tool-1</id>
    <title>Muse Gadget SDK v0.2.0 Released</title>
    <link href="https://example.invalid/tool/v0-2-0"/>
    <author><name>SDK Maintainer</name></author>
    <updated>{pub_atom}</updated>
    <summary>CLI and SDK release for AI agent developers.</summary>
  </entry>
  <entry>
    <id>tool-cross-src-dup</id>
    <title>Completely Unrelated Syndicated Headline</title>
    <link href="https://example.invalid/tool/syndicated"/>
    <updated>{pub_atom}</updated>
    <summary>{cross_source_body}</summary>
  </entry>
</feed>
""".encode()

    hf_papers_html = (
        b'<article><h3><a href="/papers/2612.00042">Offline Evaluation of LLM Agents</a></h3>'
        b'<div class="leading-none">42</div></article>'
    )

    jp_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Fixture JP</title>
    <link>https://example.invalid/jp</link>
    <item>
      <guid>jp-hype-1</guid>
      <title>革命的なAGI達成レベルのLLMエージェント徹底解説</title>
      <link>https://example.invalid/jp/hype-llm</link>
      <description>revolutionary breakthrough で世界を変える最新LLMツール紹介。</description>
      <pubDate>{pub_main}</pubDate>
    </item>
  </channel>
</rss>
""".encode()

    routes: dict[str, tuple[int, bytes]] = {
        "/robots.txt": (200, b"User-agent: *\nAllow: /\n"),
        "/feeds/release.xml": (200, release_rss),
        "/feeds/tool.atom": (200, tool_atom),
        "/pages/hf-papers": (200, hf_papers_html),
        "/feeds/jp.xml": (200, jp_rss),
    }

    def crawl_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "example.invalid"
        status, payload = routes[request.url.path]
        return httpx.Response(status, content=payload)

    db_path = tmp_path / "pipeline.db"
    sources = _build_fixture_sources()

    async def _run_fixture_crawls() -> tuple[CrawlResult, CrawlResult]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(crawl_handler)) as client:
            # 決定的に順序通り処理させるため concurrency=1 で実行
            first = await run_crawl(
                conn,
                sources,
                BlockedConfig(frozenset()),
                concurrency=1,
                client=client,
            )
            # 再実行で重複 0 件追加になること（冪等性）
            second = await run_crawl(
                conn,
                sources,
                BlockedConfig(frozenset()),
                concurrency=1,
                client=client,
            )
            return first, second

    conn = init_db(db_path)
    try:
        result, rerun = asyncio.run(_run_fixture_crawls())

        assert result.sources_processed == 4
        assert result.errors == []
        # 採用: release 2件 (rel-1, rel-cross-src-orig) + tool 1件 (tool-1) + paper 1件 + jp 1件 = 5件
        # 除外: rel-dup-url (層1), rel-dup-title (層2), rel-hiring (anti-tag), tool-cross-src-dup (層3)
        assert result.articles_added == 5
        assert rerun.articles_added == 0
        assert rerun.errors == []

        rows = conn.execute(
            """
            SELECT a.guid, a.title, a.snippet, a.is_hype, a.thread_id, a.cluster_id, a.tags_json,
                   s.category
            FROM articles a JOIN sources s ON a.source_id = s.id
            ORDER BY a.id
            """
        ).fetchall()
        by_guid = {r["guid"]: dict(r) for r in rows}
        assert set(by_guid) == {
            "rel-1",
            "rel-cross-src-orig",
            "tool-1",
            "https://huggingface.co/papers/2612.00042",
            "jp-hype-1",
        }
        assert by_guid["jp-hype-1"]["is_hype"] == 1
        assert by_guid["rel-1"]["is_hype"] == 0
        assert all(r["thread_id"] is not None and r["cluster_id"] is not None for r in rows)
        assert "release" in json.loads(by_guid["rel-1"]["tags_json"])
        assert "tool" in json.loads(by_guid["tool-1"]["tags_json"])
        assert "paper" in json.loads(
            by_guid["https://huggingface.co/papers/2612.00042"]["tags_json"]
        )
    finally:
        conn.close()

    # ---------------- Publisher 1: RSS / Atom / HTML Pages ----------------
    pages_dir = tmp_path / "pages_out"
    assert build_pages.main(["--db-path", str(db_path), "--output", str(pages_dir)]) == 0

    atom_path = pages_dir / "feed.atom"
    rss_path = pages_dir / "feed.xml"
    assert atom_path.is_file()
    assert rss_path.is_file()
    assert (pages_dir / "index.html").is_file()
    assert (pages_dir / "sources.html").is_file()
    assert (pages_dir / "tags.html").is_file()
    assert (pages_dir / "tags" / "release.xml").is_file()

    atom_feed = feedparser.parse(atom_path.read_bytes())
    rss_feed = feedparser.parse(rss_path.read_bytes())
    assert not atom_feed.bozo
    assert not rss_feed.bozo
    assert len(atom_feed.entries) == 5
    assert len(rss_feed.entries) == 5
    # 著作権法47条の5境界: 全文マーカーが公開 RSS/HTML に漏れていない
    assert long_secret_tail not in atom_path.read_text(encoding="utf-8")
    assert long_secret_tail not in rss_path.read_text(encoding="utf-8")
    assert long_secret_tail not in (pages_dir / "index.html").read_text(encoding="utf-8")
    assert "New Frontier LLM Model Released" in (pages_dir / "index.html").read_text(
        encoding="utf-8"
    )
    assert "Hugging Face Blog" in (pages_dir / "sources.html").read_text(encoding="utf-8")

    # ---------------- Publisher 2: Stub Discord Notification ----------------
    for name in (
        *[CATEGORY_ENV_PREFIX + c.upper() for c in notify_discord.KNOWN_CATEGORIES],
        FALLBACK_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "step_summary.md"))

    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}RELEASE", "https://example.invalid/wh/release")
    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}TOOL", "https://example.invalid/wh/tool")
    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}JP", "https://example.invalid/wh/jp")
    # paper は意図的に未設定のままにして partial_configuration を確認

    posted: list[tuple[str, dict[str, object]]] = []

    def discord_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "example.invalid"
        assert request.url.params.get("wait") == "true"
        payload = json.loads(request.content.decode("utf-8"))
        posted.append((request.url.path, payload))
        idx = len(posted)
        return httpx.Response(200, json={"id": f"stub-msg-{idx}", "channel_id": "stub-ch-1"})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        notify_discord.httpx,
        "AsyncClient",
        lambda **kw: original_client(transport=httpx.MockTransport(discord_handler), **kw),
    )

    caplog.set_level(logging.INFO)
    rc = notify_discord.main(["--db-path", str(db_path), "--rate-delay", "0"])
    assert rc == 0
    # release 2件 + tool 1件 = 3件送信。jp は Tier 4 + hype (0.25 < 0.5) で score_filtered、paper は unconfigured
    assert len(posted) == 3
    paths = [path for path, _ in posted]
    assert paths.count("/wh/release") == 2
    assert paths.count("/wh/tool") == 1
    assert "/wh/jp" not in paths
    for _, payload in posted:
        embed = payload["embeds"][0]  # type: ignore[index]
        assert long_secret_tail not in str(embed)

    assert "release: status=sent success=2 failure=0 score閾値未満=0" in caplog.text
    assert "tool: status=sent success=1 failure=0 score閾値未満=0" in caplog.text
    assert "jp: status=score_filtered success=0 failure=0 score閾値未満=1" in caplog.text
    assert "paper: status=unconfigured" in caplog.text
    assert "status=partial_configuration" in caplog.text

    # DB の通知履歴（送信済み3件に message_id あり、抑制1件は message_id なし）を確認
    conn = init_db(db_path)
    try:
        rows = conn.execute(
            "SELECT channel, discord_message_id, discord_channel_id FROM article_notifications"
        ).fetchall()
        assert len(rows) == 4
        with_msg_id = [r for r in rows if r["discord_message_id"] is not None]
        suppressed = [r for r in rows if r["discord_message_id"] is None]
        assert len(with_msg_id) == 3
        assert len(suppressed) == 1
        assert suppressed[0]["channel"] == "discord_jp"
    finally:
        conn.close()

    # 2 回目の通知実行は冪等で HTTP 送信 0 件
    posted.clear()
    assert notify_discord.main(["--db-path", str(db_path), "--rate-delay", "0"]) == 0
    assert posted == []
