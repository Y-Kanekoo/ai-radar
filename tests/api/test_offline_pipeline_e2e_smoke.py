"""オフライン E2E smoke テスト: RSS / Pages・ローカル MCP (stdio)・スタブ Discord 通知。

tests/api/conftest.py の `block_external_network` によりループバック以外の通信は
すべて遮断された状態で、実 CLI エントリポイントと実 MCP stdio サーバーを通しで検証する。
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import feedparser
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import scripts.build_pages as build_pages
import scripts.notify_discord as notify_discord
import scripts.run_crawl as run_crawl
from ai_radar.publisher.discord import CATEGORY_ENV_PREFIX, FALLBACK_ENV

from .api_support import FakeServer


def _start_fixture_feed_server(routes: dict[str, bytes]) -> Iterator[str]:
    """ループバック 127.0.0.1 のみで XML フィードと robots.txt を返す一時サーバー."""

    class FeedHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = routes.get(self.path)
            if payload is None:
                self.send_response(404)
                self.end_headers()
                return
            content_type = (
                "text/plain; charset=utf-8"
                if self.path == "/robots.txt"
                else "application/xml; charset=utf-8"
            )
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            """アクセスログを出さない."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), FeedHandler)
    url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield url
    finally:
        server.shutdown()
        server.server_close()


def _parse_mcp_tool_json(result: Any) -> Any:
    """FastMCP の CallToolResult から構造化データまたは JSON テキストを取り出す."""
    assert not result.isError, f"MCP tool call failed: {result}"
    if result.structuredContent is not None:
        if "result" in result.structuredContent and len(result.structuredContent) == 1:
            return result.structuredContent["result"]
        return result.structuredContent
    texts = [block.text for block in result.content if hasattr(block, "text")]
    if not texts:
        return []
    if len(texts) == 1:
        return json.loads(texts[0])
    return [json.loads(t) for t in texts]


def test_offline_e2e_smoke_rss_mcp_and_stub_discord(
    tmp_path: Path,
    fake_server: FakeServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """crawl CLI → RSS/Pages CLI → 実 MCP stdio → ローカル fake_server へのスタブ Discord 通知."""
    now = datetime.now(tz=UTC).replace(microsecond=0)
    pub_recent = format_datetime(now - timedelta(minutes=15), usegmt=True)
    full_body_marker = "PRIVATE_BODY_MARKER_FOR_MCP_ONLY"

    release_feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Smoke Release Feed</title>
    <link>http://127.0.0.1/release</link>
    <item>
      <guid>smoke-rel-1</guid>
      <title>Smoke Test LLM Release v2</title>
      <link>https://example.invalid/smoke/llm-release-v2</link>
      <description>Announcing a new LLM release for offline smoke testing. {"Extra detail. " * 10}{full_body_marker}</description>
      <author>Smoke Author</author>
      <pubDate>{pub_recent}</pubDate>
    </item>
  </channel>
</rss>
""".encode()

    untagged_feed = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Smoke Untagged Feed</title>
    <link>http://127.0.0.1/tool</link>
    <item>
      <guid>smoke-untagged-1</guid>
      <title>Quarterly Community Notes</title>
      <link>https://example.invalid/smoke/community-notes</link>
      <description>Short note without specific keywords for untagged MCP check.</description>
      <pubDate>{pub_recent}</pubDate>
    </item>
  </channel>
</rss>
""".encode()

    routes = {
        "/robots.txt": b"User-agent: *\nAllow: /\n",
        "/release.xml": release_feed,
        "/tool.xml": untagged_feed,
    }

    db_path = tmp_path / "smoke.db"
    sources_yaml = tmp_path / "sources.yaml"
    blocked_yaml = tmp_path / "blocked.yaml"
    blocked_yaml.write_text("version: 1\nblocked_domains: []\n", encoding="utf-8")

    # 1. Crawl CLI smoke (ローカル loopback フィードサーバーから取得)
    gen = _start_fixture_feed_server(routes)
    feed_base_url = next(gen)
    try:
        sources_yaml.write_text(
            f"""version: 1
sources:
  - slug: smoke-release
    name: Smoke Release Blog
    feed_url: {feed_base_url}/release.xml
    site_url: https://example.invalid/release
    language: en
    category: release
    tier: 1
    enabled: true
    fetch_kind: rss
    fetch_policy:
      min_interval_seconds: 0
      max_items_per_fetch: 10
    license_note: offline smoke
  - slug: smoke-tool
    name: Smoke Tool Blog
    feed_url: {feed_base_url}/tool.xml
    site_url: https://example.invalid/tool
    language: en
    category: tool
    tier: 1
    enabled: true
    fetch_kind: rss
    fetch_policy:
      min_interval_seconds: 0
      max_items_per_fetch: 10
    license_note: offline smoke
""",
            encoding="utf-8",
        )
        assert (
            run_crawl.main(
                [
                    "--db-path",
                    str(db_path),
                    "--sources-yaml",
                    str(sources_yaml),
                    "--blocked-yaml",
                    str(blocked_yaml),
                    "--concurrency",
                    "1",
                ]
            )
            == 0
        )
    finally:
        gen.close()

    # 2. RSS / Atom / Pages CLI smoke
    pages_dir = tmp_path / "pages"
    assert build_pages.main(["--db-path", str(db_path), "--output", str(pages_dir)]) == 0
    parsed_atom = feedparser.parse((pages_dir / "feed.atom").read_bytes())
    parsed_rss = feedparser.parse((pages_dir / "feed.xml").read_bytes())
    assert not parsed_atom.bozo
    assert not parsed_rss.bozo
    assert len(parsed_atom.entries) == 2
    assert len(parsed_rss.entries) == 2
    assert full_body_marker not in (pages_dir / "feed.atom").read_text(encoding="utf-8")
    assert (pages_dir / "index.html").is_file()
    assert (pages_dir / "sources.html").is_file()
    assert (pages_dir / "tags.html").is_file()

    # 3. Local MCP server stdio E2E smoke (既定 6 ツール、summarize_article は未登録)
    mcp_env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    mcp_env["AI_RADAR_DB_PATH"] = str(db_path)
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ai_radar"],
        env=mcp_env,
    )

    async def _verify_mcp_stdio() -> None:
        async with (
            stdio_client(server_params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await session.initialize()
            tools_response = await session.list_tools()
            tool_names = {tool.name for tool in tools_response.tools}
            assert tool_names == {
                "search_articles",
                "list_recent",
                "get_article",
                "list_sources",
                "list_tags",
                "get_untagged_articles",
            }
            assert "summarize_article" not in tool_names

            search_res = _parse_mcp_tool_json(
                await session.call_tool("search_articles", {"query": "LLM"})
            )
            assert len(search_res["items"]) == 1
            article_id = search_res["items"][0]["id"]
            assert "body" not in search_res["items"][0]

            recent_res = _parse_mcp_tool_json(await session.call_tool("list_recent", {"days": 7}))
            assert len(recent_res) == 2

            article_no_body = _parse_mcp_tool_json(
                await session.call_tool("get_article", {"article_id": article_id})
            )
            assert "body" not in article_no_body

            article_with_body = _parse_mcp_tool_json(
                await session.call_tool(
                    "get_article", {"article_id": article_id, "include_body": True}
                )
            )
            assert full_body_marker in article_with_body["body"]

            sources_res = _parse_mcp_tool_json(await session.call_tool("list_sources", {}))
            assert {s["slug"] for s in sources_res} == {"smoke-release", "smoke-tool"}

            tags_res = _parse_mcp_tool_json(await session.call_tool("list_tags", {"min_count": 1}))
            assert any(t["tag"] == "llm" for t in tags_res)

            untagged_res = _parse_mcp_tool_json(
                await session.call_tool("get_untagged_articles", {"days": 7})
            )
            assert len(untagged_res) == 1
            assert untagged_res[0]["title"] == "Quarterly Community Notes"

    asyncio.run(_verify_mcp_stdio())

    # 4. Stub Discord notification E2E smoke (ローカル fake_server に対して実 HTTP POST)
    for name in (
        *[CATEGORY_ENV_PREFIX + c.upper() for c in notify_discord.KNOWN_CATEGORIES],
        FALLBACK_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "step_summary.md"))

    # 4a. --dry-run は未設定でも成功し、DB と HTTP に副作用なし
    db_before_dry_run = db_path.read_bytes()
    assert notify_discord.main(["--db-path", str(db_path), "--dry-run"]) == 0
    assert db_path.read_bytes() == db_before_dry_run
    assert fake_server.requests == []

    # 4b. カテゴリ別スタブ webhook に実 POST (?wait=true) → message_id 保存 → 再実行冪等
    fake_server.route(
        "POST", "/webhooks/release", 200, {"id": "smoke-msg-rel", "channel_id": "ch-r"}
    )
    fake_server.route("POST", "/webhooks/tool", 200, {"id": "smoke-msg-tool", "channel_id": "ch-t"})
    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}RELEASE", f"{fake_server.url}/webhooks/release")
    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}TOOL", f"{fake_server.url}/webhooks/tool")

    assert notify_discord.main(["--db-path", str(db_path), "--rate-delay", "0"]) == 0
    assert len(fake_server.requests) == 2
    request_paths = [path for _, path, _ in fake_server.requests]
    assert request_paths == ["/webhooks/release?wait=true", "/webhooks/tool?wait=true"]
    for method, _, body_bytes in fake_server.requests:
        assert method == "POST"
        payload = json.loads(body_bytes.decode("utf-8"))
        assert "embeds" in payload and len(payload["embeds"]) == 1
        assert full_body_marker not in json.dumps(payload)

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT channel, discord_message_id, discord_channel_id "
            "FROM article_notifications ORDER BY channel"
        ).fetchall()
    assert rows == [
        ("discord_release", "smoke-msg-rel", "ch-r"),
        ("discord_tool", "smoke-msg-tool", "ch-t"),
    ]

    # 再実行は冪等で追加 POST なし
    fake_server.requests.clear()
    assert notify_discord.main(["--db-path", str(db_path), "--rate-delay", "0"]) == 0
    assert fake_server.requests == []
