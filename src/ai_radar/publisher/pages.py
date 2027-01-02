"""GitHub Pages 用 HTML 生成.

`feedgen` を使わず、文字列テンプレートで出力する. 依存追加を避けるため、
HTML エスケープは `html.escape` で対応する.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

from ai_radar._sanitize import is_safe_tag_filename, safe_format_date, safe_http_url, safe_title
from ai_radar.publisher.rss import FeedItem, main_feed_url, tag_feed_url


@dataclass(frozen=True)
class SourceSummary:
    """sources.html 表示用のソース統計."""

    slug: str
    name: str
    site_url: str | None
    language: str
    category: str
    article_count: int
    latest_published_at: int | None


@dataclass(frozen=True)
class TagSummary:
    """tags.html 表示用のタグ統計."""

    tag: str
    article_count: int


# ---------------- 共通テンプレート ----------------

_HTML_HEADER = """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="{css_path}">
<link rel="alternate" type="application/atom+xml" title="ai-radar" href="{atom_path}">
<link rel="alternate" type="application/rss+xml" title="ai-radar" href="{rss_path}">
<meta name="description" content="QA/テスト自動化のニュースアグリゲーター. 30ソースから日英記事を集約.">
</head>
<body>
<header>
<h1><a href="{root_path}">ai-radar</a></h1>
<p class="subtitle">QA/テスト自動化のニュースアグリゲーター</p>
<nav>
<a href="{root_path}">最新記事</a>
<a href="sources.html">ソース一覧</a>
<a href="tags.html">タグ一覧</a>
<a href="feed.atom">Atom</a>
<a href="feed.xml">RSS</a>
<a href="https://github.com/Y-Kanekoo/ai-radar">GitHub</a>
</nav>
</header>
<main>
"""

_HTML_FOOTER = """</main>
<footer>
<p>
<a href="https://github.com/Y-Kanekoo/ai-radar">ai-radar</a>
&copy; 2026 Y-Kanekoo &middot; MIT License &middot;
<a href="https://github.com/Y-Kanekoo/ai-radar/blob/main/NOTICE">データ取扱方針</a>
</p>
<p class="legal">
本サイトは公開RSSフィードを集約しています. 各記事の著作権は配信元・著者に帰属します.
本サイトは情報所在検索 (著作権法47条の5) として、タイトル・100字以内の抜粋・元記事リンクのみを表示します.
削除依頼は <a href="https://github.com/Y-Kanekoo/ai-radar/issues">GitHub Issues</a> へ.
</p>
<p class="generated">最終生成: {generated_at}</p>
</footer>
</body>
</html>
"""


def _render_header(title: str, *, in_subdir: bool = False) -> str:
    root = "../" if in_subdir else "./"
    return _HTML_HEADER.format(
        title=escape(title),
        css_path=f"{root}style.css",
        atom_path=f"{root}feed.atom",
        rss_path=f"{root}feed.xml",
        root_path=root,
    )


def _render_footer() -> str:
    return _HTML_FOOTER.format(generated_at=datetime.now(tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC"))


def _external_link(url: str | None, label: str) -> str:
    """外部リンクを返す. 公開できない URL (javascript: 等) はリンクにせず文字だけ出す."""
    safe_url = safe_http_url(url)
    if safe_url is None:
        return f"<span>{escape(label)}</span>"
    return f'<a href="{escape(safe_url)}" rel="external nofollow">{escape(label)}</a>'


def _tag_href(tag: str) -> str:
    """タグ別フィードへの相対リンク."""
    return escape(f"tags/{quote(tag, safe='')}.xml")


# ---------------- 個別ページ ----------------


def _render_article_card(item: FeedItem) -> str:
    tags_html = " ".join(
        f'<a class="tag" href="{_tag_href(t)}">#{escape(t)}</a>'
        for t in item.tags
        if is_safe_tag_filename(t)
    )
    return (
        '<article class="card">'
        f"<h2>{_external_link(item.url, safe_title(item.title))}</h2>"
        f'<p class="meta">'
        f"<time>{safe_format_date(item.published_at)}</time>"
        f' &middot; <span class="source">{escape(item.source_name)}</span>'
        f"{' &middot; ' + escape(item.author) if item.author else ''}"
        f"</p>"
        f'<p class="snippet">{escape(item.snippet)}</p>'
        f'<p class="tags">{tags_html}</p>'
        "</article>"
    )


def render_index(items: list[FeedItem]) -> str:
    """トップページ HTML を返す."""
    body = (
        f'<section class="hero">'
        f"<p>30 ソースから集約した QA/テスト自動化の記事 {len(items)} 件 (最新順).</p>"
        f"</section>"
    )
    body += '<section class="articles">'
    body += "\n".join(_render_article_card(it) for it in items)
    body += "</section>"
    return _render_header(f"{len(items)} 件の最新記事 — ai-radar") + body + _render_footer()


def render_sources_page(sources: list[SourceSummary]) -> str:
    body = "<h2>集約ソース一覧</h2>"
    body += '<table class="sources">'
    body += (
        "<thead><tr>"
        "<th>名称</th><th>カテゴリ</th><th>言語</th><th>件数</th><th>最新</th>"
        "</tr></thead>"
    )
    body += "<tbody>"
    for s in sources:
        latest = safe_format_date(s.latest_published_at)
        site_link = _external_link(s.site_url, s.name) if s.site_url else escape(s.name)
        body += (
            f"<tr>"
            f"<td>{site_link}</td>"
            f"<td>{escape(s.category)}</td>"
            f"<td>{escape(s.language)}</td>"
            f"<td>{s.article_count}</td>"
            f"<td>{latest}</td>"
            f"</tr>"
        )
    body += "</tbody></table>"
    return _render_header("ソース一覧 — ai-radar") + body + _render_footer()


def render_tags_page(tags: list[TagSummary]) -> str:
    body = "<h2>タグ一覧</h2>"
    body += "<p>各タグをクリックすると、そのタグの Atom フィードが取得できます.</p>"
    body += '<ul class="tag-cloud">'
    for t in tags:
        if not is_safe_tag_filename(t.tag):
            continue
        body += (
            f'<li><a href="{_tag_href(t.tag)}">#{escape(t.tag)}</a> '
            f'<span class="count">({t.article_count})</span></li>'
        )
    body += "</ul>"
    return _render_header("タグ一覧 — ai-radar") + body + _render_footer()


# ---------------- 書き出し ----------------


def write_html(content: str, output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return output_path


# 公開 URL ヘルパ (将来 about.html などで利用)
__all__ = [
    "FeedItem",
    "SourceSummary",
    "TagSummary",
    "main_feed_url",
    "render_index",
    "render_sources_page",
    "render_tags_page",
    "tag_feed_url",
    "write_html",
]
