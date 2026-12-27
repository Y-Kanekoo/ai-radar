"""ソース設定・タグ設定・通知状態判定の契約ユニットテスト（完全オフライン）。"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pytest

import scripts.notify_discord as nd
from ai_radar.crawler.benchmarks import (
    get_fetcher as get_benchmark_fetcher,
)
from ai_radar.crawler.benchmarks import (
    registered_slugs as registered_benchmark_slugs,
)
from ai_radar.crawler.scoring import SCORE_THRESHOLD, compute_score, should_deliver
from ai_radar.crawler.scraper import (
    get_scraper,
)
from ai_radar.crawler.scraper import (
    registered_slugs as registered_scraper_slugs,
)
from ai_radar.crawler.store import ArticleRow, insert_article, upsert_source
from ai_radar.db import init_db
from ai_radar.publisher.discord import CATEGORY_ENV_PREFIX, FALLBACK_ENV, resolve_webhook
from ai_radar.publisher.notification_state import (
    DISCORD_CHANNEL,
    discord_channel_for_category,
    fetch_notifications_with_message_id,
    fetch_unnotified,
    mark_notified,
    mark_notified_with_message_id,
)
from ai_radar.sources import FetchPolicy, SourceConfig, load_blocked, load_sources
from ai_radar.tagger.rules import load_tagger_config


def test_scraper_sources_match_registered_scrapers() -> None:
    """config/sources.yaml の scraper ソースと実装レジストリが完全一致する."""
    yaml_scrapers = {s.slug for s in load_sources() if s.fetch_kind == "scraper"}
    production_scrapers = {
        slug
        for slug in registered_scraper_slugs()
        if (fn := get_scraper(slug)) is not None
        and fn.__module__.startswith("ai_radar.crawler.scrapers.")
    }
    assert yaml_scrapers == production_scrapers
    assert len(yaml_scrapers) == 8


def test_benchmark_registry_contains_expected_slugs() -> None:
    """登録済みベンチマーク/トレンド fetcher が想定の 5 件と一致する."""
    production_benchmarks = {
        slug
        for slug in registered_benchmark_slugs()
        if (fn := get_benchmark_fetcher(slug)) is not None
        and fn.__module__.startswith("ai_radar.crawler.benchmarks.fetchers.")
    }
    assert production_benchmarks == {
        "lmarena_text",
        "mteb_models",
        "bigcodebench",
        "alpaca_eval",
        "github_trending_daily",
    }


def test_tag_rules_reference_valid_sources_and_tags() -> None:
    """config/tag_rules.yaml の source_tags / co_occurrence が有効なソースとタグのみ参照する."""
    tagger = load_tagger_config()
    defined_tags = {rule.tag for rule in tagger.rules}
    assert len(defined_tags) == 12

    source_slugs = {source.slug for source in load_sources()}
    for slug, tags in tagger.source_tags:
        assert slug in source_slugs, f"未登録ソース slug が source_tags に存在: {slug}"
        assert set(tags) <= defined_tags, f"未定義タグが source_tags[{slug}] に存在: {tags}"

    for rule in tagger.co_occurrence:
        assert set(rule.add) <= defined_tags, f"未定義タグが co_occurrence に存在: {rule.add}"


def test_enabled_sources_do_not_overlap_blocked_domains() -> None:
    """有効ソースに blocked.yaml の禁止ドメインが含まれない."""
    blocked = load_blocked().blocked_domains
    for source in load_sources():
        if not source.enabled:
            continue
        host = urlparse(source.feed_url).netloc.lower()
        assert not any(host == d or host.endswith("." + d) for d in blocked), (
            f"{source.slug}: blocked domain に該当 ({host})"
        )


@pytest.mark.parametrize(
    ("yaml_body", "expected_exc"),
    [
        (
            """
version: 1
sources:
  - name: MissingSlug
    feed_url: https://example.invalid/feed.xml
    language: en
    category: release
""",
            KeyError,
        ),
        (
            """
version: 1
sources:
  - slug: missing-url
    name: MissingUrl
    language: en
    category: release
""",
            KeyError,
        ),
        (
            """
version: 1
sources:
  - slug: bad-tier-zero
    name: BadTier
    feed_url: https://example.invalid/feed.xml
    language: en
    category: release
    tier: 0
""",
            ValueError,
        ),
        (
            """
version: 1
sources:
  - slug: bad-provenance
    name: BadProv
    feed_url: https://example.invalid/feed.xml
    language: en
    category: paper
    provenance:
      review_status: peer_reviewed
""",
            ValueError,
        ),
    ],
)
def test_source_schema_rejects_invalid_entries(
    tmp_path: Path, yaml_body: str, expected_exc: type[Exception]
) -> None:
    """必須キー欠落・範囲外 tier・根拠なし peer_reviewed を拒否する."""
    path = tmp_path / "invalid_sources.yaml"
    path.write_text(yaml_body, encoding="utf-8")
    with pytest.raises(expected_exc):
        load_sources(path)


def test_resolve_webhook_precedence_and_blank_handling() -> None:
    """カテゴリ別 > 共通 fallback > None の優先順位と空白無視を確認する."""
    env = {
        f"{CATEGORY_ENV_PREFIX}RELEASE": " https://example.invalid/release ",
        f"{CATEGORY_ENV_PREFIX}TOOL": "   ",
        FALLBACK_ENV: "https://example.invalid/fallback",
    }
    assert resolve_webhook("release", env=env) == "https://example.invalid/release"
    assert resolve_webhook("tool", env=env) == "https://example.invalid/fallback"
    assert resolve_webhook("paper", env=env) == "https://example.invalid/fallback"
    assert resolve_webhook(None, env=env) == "https://example.invalid/fallback"
    assert resolve_webhook("release", env={}) is None


def test_notification_channel_isolation_and_message_id_transitions(tmp_path: Path) -> None:
    """カテゴリ別チャネル分離と message_id 保存・再取得を検証する."""
    assert discord_channel_for_category(None) == DISCORD_CHANNEL
    channels = [discord_channel_for_category(c) for c in nd.KNOWN_CATEGORIES]
    assert len(channels) == len(set(channels)) == len(nd.KNOWN_CATEGORIES)

    conn = init_db(tmp_path / "state.db")
    try:
        now = int(time.time())
        release_sid = upsert_source(
            conn,
            SourceConfig(
                slug="rel-src",
                name="Release Src",
                feed_url="https://example.invalid/rel.xml",
                site_url="https://example.invalid/",
                language="en",
                category="release",
                enabled=True,
                fetch_policy=FetchPolicy(0, 10),
                license_note="",
                tier=1,
            ),
        )
        tool_sid = upsert_source(
            conn,
            SourceConfig(
                slug="tool-src",
                name="Tool Src",
                feed_url="https://example.invalid/tool.xml",
                site_url="https://example.invalid/",
                language="en",
                category="tool",
                enabled=True,
                fetch_policy=FetchPolicy(0, 10),
                license_note="",
                tier=1,
            ),
        )
        insert_article(
            conn,
            ArticleRow(
                source_id=release_sid,
                guid="r1",
                url="https://example.invalid/r1",
                title="Release 1",
                snippet="rel",
                body_hash="h-r1",
                body="body",
                author=None,
                published_at=now,
                tags=["release"],
            ),
        )
        insert_article(
            conn,
            ArticleRow(
                source_id=tool_sid,
                guid="t1",
                url="https://example.invalid/t1",
                title="Tool 1",
                snippet="tool",
                body_hash="h-t1",
                body="body",
                author=None,
                published_at=now,
                tags=["tool"],
            ),
        )

        rel_unnotified = fetch_unnotified(conn, channel="discord_release", category="release")
        tool_unnotified = fetch_unnotified(conn, channel="discord_tool", category="tool")
        assert len(rel_unnotified) == 1
        assert len(tool_unnotified) == 1

        mark_notified_with_message_id(
            conn,
            rel_unnotified[0].article_id,
            channel="discord_release",
            discord_message_id="msg-100",
            discord_channel_id="ch-200",
        )
        assert fetch_unnotified(conn, channel="discord_release", category="release") == []
        # tool チャネルには影響しない
        assert len(fetch_unnotified(conn, channel="discord_tool", category="tool")) == 1

        # message_id 付き通知だけリアクション収集対象になる
        mark_notified(conn, tool_unnotified[0].article_id, channel="discord_tool")
        with_msg = fetch_notifications_with_message_id(conn, since_unix=now - 60)
        assert len(with_msg) == 1
        assert with_msg[0].discord_message_id == "msg-100"
        assert with_msg[0].discord_channel_id == "ch-200"
    finally:
        conn.close()


def test_scoring_delivery_boundaries() -> None:
    """Tier・時間減衰・ハイプペナルティの配信判定境界を検証する."""
    now = 1_800_000_000
    # Tier 1 新着 release: 1.0 >= 0.5 -> True
    assert should_deliver(tier=1, category="release", published_at=now, now=now) is True
    # Tier 5 新着 jp: 0.3 < 0.5 -> False
    assert should_deliver(tier=5, category="jp", published_at=now, now=now) is False
    # Tier 4 新着 jp (非ハイプ): 0.5 >= 0.5 -> True
    assert should_deliver(tier=4, category="jp", published_at=now, is_hype=False, now=now) is True
    # Tier 4 新着 jp (ハイプ): 0.25 < 0.5 -> False
    assert should_deliver(tier=4, category="jp", published_at=now, is_hype=True, now=now) is False
    # Tier 2 paper 5日前: 0.8 * exp(-0.05 * 5) ≈ 0.623 >= 0.5 -> True
    assert should_deliver(tier=2, category="paper", published_at=now - 5 * 86400, now=now) is True
    # Tier 1 release 2日前: 1.0 * exp(-0.5 * 2) ≈ 0.368 < 0.5 -> False
    aged_score = compute_score(tier=1, category="release", age_seconds=2 * 86400)
    assert aged_score < SCORE_THRESHOLD
    assert (
        should_deliver(tier=1, category="release", published_at=now - 2 * 86400, now=now) is False
    )


def test_notify_cli_score_filtered_and_sent_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """score_filtered と sent が正しく分類され、未配信スコア未満が送信されない."""
    for name in (*[CATEGORY_ENV_PREFIX + c.upper() for c in nd.KNOWN_CATEGORIES], FALLBACK_ENV):
        monkeypatch.delenv(name, raising=False)
    summary_file = tmp_path / "step_summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_file))

    db_path = tmp_path / "notify_states.db"
    conn = init_db(db_path)
    now = int(time.time())
    try:
        rel_sid = upsert_source(
            conn,
            SourceConfig(
                slug="rel-ok",
                name="Release OK",
                feed_url="https://example.invalid/rel",
                site_url="https://example.invalid/",
                language="en",
                category="release",
                enabled=True,
                fetch_policy=FetchPolicy(0, 10),
                license_note="",
                tier=1,
            ),
        )
        jp_sid = upsert_source(
            conn,
            SourceConfig(
                slug="jp-low",
                name="JP Tier5",
                feed_url="https://example.invalid/jp",
                site_url="https://example.invalid/",
                language="ja",
                category="jp",
                enabled=True,
                fetch_policy=FetchPolicy(0, 10),
                license_note="",
                tier=5,
            ),
        )
        insert_article(
            conn,
            ArticleRow(
                source_id=rel_sid,
                guid="g-rel",
                url="https://example.invalid/rel/1",
                title="Fresh Official Release",
                snippet="Official release summary.",
                body_hash="hash-rel",
                body="body",
                author="Team",
                published_at=now,
                tags=["release"],
            ),
        )
        insert_article(
            conn,
            ArticleRow(
                source_id=jp_sid,
                guid="g-jp",
                url="https://example.invalid/jp/1",
                title="Low Tier Post",
                snippet="Low tier summary.",
                body_hash="hash-jp",
                body="body",
                author=None,
                published_at=now,
                tags=["llm"],
            ),
        )
    finally:
        conn.close()

    sent_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent_urls.append(str(request.url))
        return httpx.Response(200, json={"id": "msg-ok", "channel_id": "ch-ok"})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        nd.httpx,
        "AsyncClient",
        lambda **kw: original_client(transport=httpx.MockTransport(handler), **kw),
    )
    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}RELEASE", "https://example.invalid/wh/release")
    monkeypatch.setenv(f"{CATEGORY_ENV_PREFIX}JP", "https://example.invalid/wh/jp")

    caplog.set_level(logging.INFO)
    rc = nd.main(["--db-path", str(db_path), "--rate-delay", "0"])
    assert rc == 0
    assert sent_urls == ["https://example.invalid/wh/release?wait=true"]
    assert "release: status=sent success=1 failure=0 score閾値未満=0" in caplog.text
    assert "jp: status=score_filtered success=0 failure=0 score閾値未満=1" in caplog.text
    assert "status=partial_configuration" in caplog.text
