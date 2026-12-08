"""英日 README に記載した現行値を外部通信なしで設定と実装に照合する。"""

import re
from collections import Counter
from pathlib import Path

import pytest

from ai_radar.crawler.scoring import source_tier_score
from ai_radar.db import SCHEMA_VERSION
from ai_radar.publisher.discord import CATEGORY_ENV_PREFIX, FALLBACK_ENV
from ai_radar.sources import SourceConfig, load_sources
from ai_radar.tagger.rules import load_tagger_config
from scripts.notify_discord import KNOWN_CATEGORIES

REPO_ROOT = Path(__file__).resolve().parents[2]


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
