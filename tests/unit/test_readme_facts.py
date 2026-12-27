"""英日 README と docs/sources.md に記載した現行値を外部通信なしで設定と実装に照合する。"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from pathlib import Path

import pytest

from ai_radar import server
from ai_radar.crawler.benchmarks import (
    get_fetcher as get_benchmark_fetcher,
)
from ai_radar.crawler.benchmarks import (
    registered_slugs as registered_benchmark_slugs,
)
from ai_radar.crawler.scoring import _LAMBDA_BY_CATEGORY, SCORE_THRESHOLD, source_tier_score
from ai_radar.db import SCHEMA_VERSION
from ai_radar.publisher.discord import CATEGORY_ENV_PREFIX, FALLBACK_ENV
from ai_radar.sources import SourceConfig, load_sources
from ai_radar.tagger.rules import load_tagger_config
from scripts.notify_discord import KNOWN_CATEGORIES

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_QA_SLUGS = {"playwright-releases", "google-testing-blog", "arxiv-cs-se"}
OPT_IN_MCP_TOOLS = {"summarize_article"}


@pytest.fixture(params=["README.md", "README.ja.md"])
def readme(request: pytest.FixtureRequest) -> str:
    return (REPO_ROOT / request.param).read_text(encoding="utf-8")


@pytest.fixture
def enabled_sources() -> list[SourceConfig]:
    return [source for source in load_sources() if source.enabled]


def test_enabled_source_counts(readme: str, enabled_sources: list[SourceConfig]) -> None:
    summary = re.search(
        r"^(?:(\d+) enabled sources: (\d+) RSS/Atom direct \+ (\d+) HTML scrapers"
        r"|全(\d+)ソースが有効（RSS/Atom (\d+) \+ HTML scraper (\d+)）)",
        readme,
        re.MULTILINE,
    )
    assert summary is not None, "有効ソースの総数と取得方式の内訳が見つかりません"
    total, rss_count, scraper_count = (int(value) for value in summary.groups() if value)
    by_fetch_kind = Counter(source.fetch_kind for source in enabled_sources)
    assert total == len(enabled_sources)
    assert rss_count == by_fetch_kind["rss"]
    assert scraper_count == by_fetch_kind["scraper"]


def test_current_db_schema_version(readme: str) -> None:
    assert re.findall(r"DB (?:schema|スキーマ) v(\d+)", readme) == [str(SCHEMA_VERSION)]


def test_article_notification_categories(readme: str, enabled_sources: list[SourceConfig]) -> None:
    summary = re.search(
        r"^(?:The |記事通知の )(\d+)(?: article notification categories are | カテゴリは )(.+)$",
        readme,
        re.MULTILINE,
    )
    assert summary is not None, "記事通知のカテゴリ数と一覧が見つかりません"
    count, category_list = summary.groups()
    categories = re.findall(r"`([a-z]+)`", category_list)
    article_categories = {source.category for source in enabled_sources}
    assert article_categories <= set(KNOWN_CATEGORIES)
    assert set(categories) == article_categories
    assert int(count) == len(categories) == len(article_categories)


def test_arxiv_tier_and_review_status(readme: str, enabled_sources: list[SourceConfig]) -> None:
    arxiv = next(source for source in enabled_sources if source.slug == "arxiv-cs-lg")
    assert re.findall(
        r"^\| (\d+) \| [^|]*\barXiv cs\.LG\b[^|]* \| ([\d.]+) \|$", readme, re.MULTILINE
    ) == [(str(arxiv.tier), str(source_tier_score(arxiv.tier)))]
    assert re.findall(r"`review_status: (\w+)`", readme) == [arxiv.provenance.review_status]


def test_tag_taxonomy(readme: str) -> None:
    taxonomy = re.search(r"^(?:`[a-z-]+` /\s*)+`[a-z-]+`$", readme, re.MULTILINE)
    assert taxonomy is not None, "タグ一覧が見つかりません"
    expected_tags = [rule.tag for rule in load_tagger_config().rules]
    assert Counter(re.findall(r"`([a-z-]+)`", taxonomy[0])) == Counter(expected_tags)


def test_discord_webhook_table() -> None:
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    documented_vars = re.findall(r"^\| `([A-Z_]+)` \|", readme, re.MULTILINE)
    category_vars = [f"{CATEGORY_ENV_PREFIX}{category.upper()}" for category in KNOWN_CATEGORIES]
    assert Counter(documented_vars) == Counter([*category_vars, FALLBACK_ENV])


def test_discord_webhook_table_synced_in_both_readmes(readme: str) -> None:
    """英日 README の双方が全カテゴリ + fallback の環境変数テーブルを持つ."""
    documented_vars = re.findall(r"^\| `([A-Z_]+)` \|", readme, re.MULTILINE)
    category_vars = [f"{CATEGORY_ENV_PREFIX}{category.upper()}" for category in KNOWN_CATEGORIES]
    assert Counter(documented_vars) == Counter([*category_vars, FALLBACK_ENV])


def test_phase_tables_synced_between_en_and_ja() -> None:
    """英日 README の Phase 番号と状態アイコンが完全一致する."""
    phase_pattern = re.compile(
        r"^\| ([0-9a-z.]+)\.\s+[^|]+ \| [^|]+ \| (✅|⏳|🚧) \|$", re.MULTILINE
    )
    en_phases = phase_pattern.findall((REPO_ROOT / "README.md").read_text(encoding="utf-8"))
    ja_phases = phase_pattern.findall((REPO_ROOT / "README.ja.md").read_text(encoding="utf-8"))
    assert en_phases, "英語 README の Phase テーブルが見つかりません"
    assert en_phases == ja_phases
    assert en_phases == [
        ("0", "✅"),
        ("0.5", "✅"),
        ("1", "✅"),
        ("2", "✅"),
        ("3", "✅"),
        ("3.5", "✅"),
        ("4a", "✅"),
        ("4.5", "⏳"),
        ("5", "✅"),
        ("6", "🚧"),
    ]


def test_source_headings_and_table_counts_match_config(
    readme: str, enabled_sources: list[SourceConfig]
) -> None:
    """英日 README の導入文・見出し・カテゴリ別ソース表の合計件数が設定と一致する."""
    expected_total = len(enabled_sources)
    intro_match = re.search(r"(\d+)(?: enabled AI/LLM| の有効なソース)", readme)
    heading_match = re.search(
        r"^## (?:Sources \((\d+) total|集約ソース（(\d+) ソース)", readme, re.MULTILINE
    )
    assert intro_match is not None
    assert heading_match is not None
    assert int(intro_match.group(1)) == expected_total
    heading_total = int(next(g for g in heading_match.groups() if g is not None))
    assert heading_total == expected_total

    label_map: dict[str, tuple[str, str]] = {
        "Release (RSS)": ("release", "rss"),
        "Release (scraper)": ("release", "scraper"),
        "Paper (RSS)": ("paper", "rss"),
        "Paper (scraper)": ("paper", "scraper"),
        "Newsletter (RSS)": ("newsletter", "rss"),
        "Podcast (RSS, category: newsletter)": ("newsletter", "rss"),
        "Tool / Code Editor (RSS)": ("tool", "rss"),
        "Tool / Code Editor (scraper)": ("tool", "scraper"),
        "JP (RSS/Atom)": ("jp", "rss"),
        "JP (scraper)": ("jp", "scraper"),
        "公式リリース（RSS）": ("release", "rss"),
        "公式リリース（scraper）": ("release", "scraper"),
        "論文（RSS）": ("paper", "rss"),
        "論文（scraper）": ("paper", "scraper"),
        "ニュースレター（RSS）": ("newsletter", "rss"),
        "ポッドキャスト（RSS、category: newsletter）": ("newsletter", "rss"),
        "ツール / Code Editor（RSS）": ("tool", "rss"),
        "ツール / Code Editor（scraper）": ("tool", "scraper"),
        "日本語（RSS/Atom）": ("jp", "rss"),
        "日本語（scraper）": ("jp", "scraper"),
    }
    row_pattern = re.compile(r"^\| \*\*([^*]+)\*\* \| ([^|]+) \|$", re.MULTILINE)
    documented_counts: Counter[tuple[str, str]] = Counter()
    for label, sources_cell in row_pattern.findall(readme):
        if label not in label_map:
            continue
        items = [name.strip() for name in sources_cell.split(",") if name.strip()]
        documented_counts[label_map[label]] += len(items)

    expected_counts = Counter((source.category, source.fetch_kind) for source in enabled_sources)
    assert documented_counts == expected_counts
    assert sum(documented_counts.values()) == expected_total


def test_docs_sources_md_matches_config(enabled_sources: list[SourceConfig]) -> None:
    """docs/sources.md のソース一覧が config/sources.yaml と 1 対 1 で一致する."""
    doc = (REPO_ROOT / "docs" / "sources.md").read_text(encoding="utf-8")
    summary = re.search(
        r"^全(\d+)ソースが有効（RSS/Atom (\d+) \+ HTML scraper (\d+)）",
        doc,
        re.MULTILINE,
    )
    assert summary is not None, "docs/sources.md に有効ソース数サマリが見つかりません"
    total, rss_count, scraper_count = (int(v) for v in summary.groups())
    by_fetch_kind = Counter(source.fetch_kind for source in enabled_sources)
    assert total == len(enabled_sources)
    assert rss_count == by_fetch_kind["rss"]
    assert scraper_count == by_fetch_kind["scraper"]

    row_pattern = re.compile(
        r"^\| `([a-z0-9-]+)` \| ([^|]+) \| `([a-z]+)` \| `(rss|scraper)` \| (\d+) \| `(en|ja)` \| `(true|false)` \|$",
        re.MULTILINE,
    )
    parsed_rows = [
        (slug, name.strip(), category, fetch_kind, int(tier), language, enabled == "true")
        for slug, name, category, fetch_kind, tier, language, enabled in row_pattern.findall(doc)
    ]
    expected_rows = [
        (
            source.slug,
            source.name,
            source.category,
            source.fetch_kind,
            source.tier,
            source.language,
            source.enabled,
        )
        for source in load_sources()
    ]
    assert parsed_rows == expected_rows
    assert not ({row[0] for row in parsed_rows} & LEGACY_QA_SLUGS)


def test_benchmark_fetchers_documented(readme: str) -> None:
    """登録済みベンチマーク/トレンド fetcher が英日 README に漏れなく記載されている."""
    documented_slugs = re.findall(
        r"^\| [^|]+ \| `([a-z0-9_]+)` \| [^|]+ \| `(?:benchmark|trend)` \|$",
        readme,
        re.MULTILINE,
    )
    production_slugs = [
        slug
        for slug in registered_benchmark_slugs()
        if (fn := get_benchmark_fetcher(slug)) is not None
        and fn.__module__.startswith("ai_radar.crawler.benchmarks.fetchers.")
    ]
    assert Counter(documented_slugs) == Counter(production_slugs)


def test_mcp_default_tools_documented(readme: str) -> None:
    """server.mcp に登録された既定ツール集合と件数が英日 README の記載と完全一致する."""
    registered_tools = {
        tool.name for tool in asyncio.run(server.mcp.list_tools())
    } - OPT_IN_MCP_TOOLS
    assert registered_tools, "server.mcp に既定ツールが登録されていません"

    section_match = re.search(
        r"^## (?:MCP server usage|MCP サーバーの利用)\n(?P<body>.*?)(?=^## |\Z)",
        readme,
        re.MULTILINE | re.DOTALL,
    )
    assert section_match is not None, "MCP サーバー節が見つかりません"
    section = section_match.group("body")

    count_match = re.search(
        r"(?:exposes (\d+) tools by default|既定で (\d+) つのツールを公開)", section
    )
    assert count_match is not None, "MCP 既定ツール数の記載が見つかりません"
    documented_count = int(next(g for g in count_match.groups() if g is not None))
    assert documented_count == len(registered_tools)

    documented_tools = re.findall(r"^- `([a-z0-9_]+)\(", section, re.MULTILINE)
    assert Counter(documented_tools) == Counter(registered_tools)


def test_scoring_time_decay_and_threshold_documented(readme: str) -> None:
    """配信スコアの時間減衰 λ と閾値が scoring.py の実装値と一致する."""
    assert "tutorial=0.01" not in readme, "実装に存在しない tutorial=0.01 が残っています"
    for category, lam in _LAMBDA_BY_CATEGORY.items():
        assert f"`{category}={lam}`" in readme, (
            f"時間減衰 `{category}={lam}` が README に見つかりません"
        )
    assert re.search(
        rf"(?:Delivery threshold = `{SCORE_THRESHOLD}`|配信閾値は `{SCORE_THRESHOLD}`)", readme
    )


def test_verification_scope_distinguishes_stub_and_live_discord(readme: str) -> None:
    """英日 README がオフライン検証済み範囲と実 Discord 未検証範囲を明示区別している."""
    assert re.search(
        r"^## (?:Verification scope|機能別の検証範囲と未検証項目)",
        readme,
        re.MULTILINE,
    )
    assert re.search(r"(?:Stub-verified only|スタブ検証のみ)", readme)
    assert re.search(r"(?:Live Discord delivery|承認済み宛先への実 Discord 配信)", readme)
