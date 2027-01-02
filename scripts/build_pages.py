"""GitHub Pages 用のフィード・HTML 一括生成.

DB から記事を読み、`docs/_build/` 配下に `feed.atom`, `feed.xml`, `index.html`,
`sources.html`, `tags.html`, `tags/<tag>.xml` を生成する.

使用例:
    uv run python scripts/build_pages.py
    uv run python scripts/build_pages.py --output docs/_build --limit 100
"""

from __future__ import annotations

import argparse
import logging
import sys
import unicodedata
from pathlib import Path

from ai_radar._sanitize import is_safe_tag_filename
from ai_radar.db import init_db
from ai_radar.publisher.pages import (
    TagSummary,
    render_index,
    render_sources_page,
    render_tags_page,
    write_html,
)
from ai_radar.publisher.queries import (
    fetch_recent_articles,
    fetch_source_summaries,
    fetch_tag_summaries,
)
from ai_radar.publisher.rss import main_feed_url, tag_feed_url, write_feed

REPO_ROOT = Path(__file__).resolve().parent.parent


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ai-radar Pages ビルド")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=REPO_ROOT / "data" / "articles.db",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "docs" / "_build",
        help="生成先ディレクトリ (既定: docs/_build)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="メインフィード/トップに含める最大件数",
    )
    parser.add_argument(
        "--tag-limit",
        type=int,
        default=50,
        help="タグ別フィードに含める最大件数",
    )
    parser.add_argument(
        "--min-tag-count",
        type=int,
        default=1,
        help="タグ別フィードを生成する最小記事数",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    return parser.parse_args(argv)


def _publishable_tags(
    tags: list[TagSummary], tags_dir: Path, log: logging.Logger
) -> list[TagSummary]:
    """`tags_dir` 直下のファイルとして安全に書き出せるタグだけを返す.

    大文字小文字を区別しないファイルシステムで同じファイルになるタグは、件数の多い先頭だけを
    残す. タグ検索は大文字小文字を区別しないので、残した側のフィードに両方の記事が含まれる.
    """
    result: list[TagSummary] = []
    seen: dict[str, str] = {}
    for ts in tags:
        path = tags_dir / f"{ts.tag}.xml"
        if not is_safe_tag_filename(ts.tag) or path.resolve().parent != tags_dir.resolve():
            log.warning("ファイル名に使えないタグをスキップ: %r", ts.tag[:50])
            continue
        key = unicodedata.normalize("NFC", ts.tag).casefold()
        if key in seen:
            log.warning("ファイル名が衝突するタグをスキップ: %r (既存: %r)", ts.tag, seen[key])
            continue
        seen[key] = ts.tag
        result.append(ts)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    log = logging.getLogger("ai_radar.build_pages")

    if not args.db_path.exists():
        log.error("DB が存在しません: %s", args.db_path)
        return 1

    output: Path = args.output
    output.mkdir(parents=True, exist_ok=True)

    conn = init_db(args.db_path)
    try:
        articles = fetch_recent_articles(conn, limit=args.limit)
        sources = fetch_source_summaries(conn)
        tags = fetch_tag_summaries(conn, min_count=args.min_tag_count)

        log.info("articles=%d, sources=%d, tags=%d", len(articles), len(sources), len(tags))

        # メインフィード (Atom + RSS)
        write_feed(articles, output / "feed.atom", feed_url=main_feed_url("atom"), fmt="atom")
        write_feed(articles, output / "feed.xml", feed_url=main_feed_url("rss"), fmt="rss")

        # タグ別フィード
        tags_dir = output / "tags"
        written_tags: list[TagSummary] = []
        for ts in _publishable_tags(tags, tags_dir, log):
            tag_articles = fetch_recent_articles(conn, tag=ts.tag, limit=args.tag_limit)
            try:
                write_feed(
                    tag_articles,
                    tags_dir / f"{ts.tag}.xml",
                    feed_url=tag_feed_url(ts.tag),
                    title=f"ai-radar #{ts.tag}",
                    subtitle=f"{ts.tag} タグの記事 ({ts.article_count} 件)",
                    fmt="atom",
                )
            except OSError as exc:
                # 1 タグの書き込み失敗で index / sources / tags の生成まで止めない
                log.warning("タグ別フィードの書き込み失敗: %r (%s)", ts.tag, type(exc).__name__)
                continue
            written_tags.append(ts)

        # HTML
        write_html(render_index(articles), output / "index.html")
        write_html(render_sources_page(sources), output / "sources.html")
        write_html(render_tags_page(written_tags), output / "tags.html")

        # docs/style.css をコピー (ビルド時の依存性を _build に閉じ込める)
        css_src = REPO_ROOT / "docs" / "style.css"
        if css_src.exists():
            (output / "style.css").write_text(css_src.read_text(encoding="utf-8"), encoding="utf-8")
    finally:
        conn.close()

    log.info("ビルド完了: %s", output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
