"""articles.db を GitHub Releases に push し、古い data-* release を削除する.

cron ワークフロー (Phase 7) で `gh` CLI と一緒に使う想定. ローカルでも
`GH_TOKEN` を渡せば実行可能.

タグ命名規則:
    data-YYYY-MM-DDTHHMM (UTC、prerelease=True で latest にしない)

retention:
    既定 7 日以上経過した data-* タグは自動削除する.
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

DATA_TAG_PREFIX = "data-"
DEFAULT_RETENTION_DAYS = 7
REPO_ROOT = Path(__file__).resolve().parent.parent
SQLITE_HEADER = b"SQLite format 3\x00"

logger = logging.getLogger("ai_radar.publish_release")


def _gh(*args: str, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """gh CLI を呼ぶラッパ. 失敗で例外."""
    return subprocess.run(
        ["gh", *args],
        check=True,
        text=True,
        capture_output=capture,
    )


def _is_sqlite_file(path: Path) -> bool:
    """先頭 16 バイトが SQLite のヘッダーか."""
    with path.open("rb") as f:
        return f.read(len(SQLITE_HEADER)) == SQLITE_HEADER


def _verify_sqlite_integrity(path: Path) -> bool:
    """SQLite として開け、`PRAGMA quick_check` が問題なしか."""
    try:
        with closing(sqlite3.connect(path)) as conn:
            return conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
    except sqlite3.Error:
        return False


def _backup_sqlite(source_path: Path, target_path: Path) -> None:
    """SQLite の backup API で複製する. 未チェックポイントの WAL も含まれ、途中失敗時は巻き戻る."""
    with (
        closing(sqlite3.connect(source_path)) as source,
        closing(sqlite3.connect(target_path)) as target,
    ):
        source.backup(target)


def create_data_release(db_path: Path, repo: str | None = None) -> str:
    """data-<timestamp> タグで新規 release を作成し、tag 名を返す.

    WAL に残った書き込みを取りこぼさないよう、DB 本体ではなく検証済みの複製を添付する.

    Raises:
        ValueError: ``db_path`` が SQLite の DB でない場合.
        RuntimeError: 複製した DB が壊れている場合.
    """
    if not db_path.exists():
        return _create_release_with_asset(db_path, repo)
    if not _is_sqlite_file(db_path):
        raise ValueError(f"SQLite の DB ではありません: {db_path}")
    with tempfile.TemporaryDirectory(prefix="ai-radar-release-") as tmp:
        snapshot = Path(tmp) / db_path.name  # 復元側がファイル名で検索するため名前を保つ
        _backup_sqlite(db_path, snapshot)
        if not _verify_sqlite_integrity(snapshot):
            raise RuntimeError(f"DB が壊れているため公開を中止しました: {db_path}")
        return _create_release_with_asset(snapshot, repo)


def _create_release_with_asset(asset: Path, repo: str | None) -> str:
    """`asset` を添付した data-<timestamp> release を作る."""
    ts = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H%M")
    tag = f"{DATA_TAG_PREFIX}{ts}"
    title = f"Data snapshot {ts} UTC"

    args = [
        "release",
        "create",
        tag,
        str(asset),
        "--title",
        title,
        "--notes",
        "ai-radar データスナップショット (cron 自動生成). 7日後に自動削除されます.",
        "--prerelease",  # latest 扱いにしない (コードリリース v*.*.* との分離)
    ]
    if repo:
        args.extend(["--repo", repo])
    _gh(*args)
    return tag


def list_data_releases(repo: str | None = None) -> list[dict[str, str]]:
    """data-* タグの release を tag/publishedAt のリストで返す."""
    args = ["release", "list", "--limit", "200", "--json", "tagName,publishedAt"]
    if repo:
        args.extend(["--repo", repo])
    proc = _gh(*args, capture=True)
    releases: list[dict[str, str]] = json.loads(proc.stdout)
    return [r for r in releases if r["tagName"].startswith(DATA_TAG_PREFIX)]


def delete_release(tag: str, repo: str | None = None) -> bool:
    """release を削除する. tag も同時に削除. 失敗は False を返す."""
    args = ["release", "delete", tag, "--yes", "--cleanup-tag"]
    if repo:
        args.extend(["--repo", repo])
    try:
        _gh(*args)
        return True
    except subprocess.CalledProcessError:
        return False


def cleanup_old_releases(
    repo: str | None = None, retention_days: int = DEFAULT_RETENTION_DAYS
) -> int:
    """指定日数より古い data-* release を削除. 削除件数を返す."""
    cutoff = datetime.now(tz=UTC) - timedelta(days=retention_days)
    releases = list_data_releases(repo=repo)
    deleted = 0
    for r in releases:
        published_at = r.get("publishedAt")
        if not published_at:
            continue
        published = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        if published < cutoff and delete_release(r["tagName"], repo=repo):
            deleted += 1
    return deleted


def download_latest_db(output_path: Path, repo: str | None = None) -> str | None:
    """最新の data-* release から articles.db をダウンロード. tag 名を返す.

    過去 release が存在しない場合は None を返す. ダウンロードした DB は一時ディレクトリで
    検証してから反映し、失敗した場合は既存の DB に触れない.

    Raises:
        RuntimeError: ダウンロードした DB が壊れている場合.
    """
    releases = list_data_releases(repo=repo)
    if not releases:
        return None
    # tag 名は data-YYYY-MM-DDTHHMM なので辞書順 = 新しい順
    latest = max(releases, key=lambda r: r["tagName"])["tagName"]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # 最後に rename で置き換えられるよう、出力先と同じファイルシステムに展開する
    with tempfile.TemporaryDirectory(prefix=".ai-radar-restore-", dir=output_path.parent) as tmp:
        downloaded = Path(tmp) / "articles.db"
        args = [
            "release",
            "download",
            latest,
            "--pattern",
            "articles.db",
            "--output",
            str(downloaded),
            "--clobber",
        ]
        if repo:
            args.extend(["--repo", repo])
        _gh(*args)
        if not downloaded.exists():
            logger.warning("ダウンロードした DB が見つかりません: %s", latest)
            return latest
        if not (_is_sqlite_file(downloaded) and _verify_sqlite_integrity(downloaded)):
            raise RuntimeError(f"ダウンロードした DB が壊れています: {latest}")
        _restore_db(downloaded, output_path)
    return latest


def _restore_db(downloaded: Path, output_path: Path) -> None:
    """検証済みの DB を `output_path` に反映する.

    既存の DB には SQLite のトランザクションとして上書きする. ファイルだけを置き換えると、残った
    WAL が新しい DB に適用されて古い行が復活するため.
    """
    if output_path.exists() and (output_path.stat().st_size == 0 or _is_sqlite_file(output_path)):
        _backup_sqlite(downloaded, output_path)
        return
    # 対応する DB の無い WAL / SHM は、置き換えた DB に誤って適用される前に取り除く
    for suffix in ("-wal", "-shm"):
        Path(f"{output_path}{suffix}").unlink(missing_ok=True)
    downloaded.replace(output_path)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="ai-radar DB を GH Releases に publish")
    parser.add_argument("--db-path", type=Path, default=REPO_ROOT / "data" / "articles.db")
    parser.add_argument("--repo", default=None, help="owner/repo. 省略時は cwd の repo")
    parser.add_argument(
        "--retention-days",
        type=int,
        default=DEFAULT_RETENTION_DAYS,
        help=f"古い data-* release の削除対象日数 (既定 {DEFAULT_RETENTION_DAYS})",
    )
    parser.add_argument(
        "--mode",
        choices=["create", "cleanup", "download", "full"],
        default="full",
        help="full=create+cleanup",
    )
    parser.add_argument(
        "--download-to",
        type=Path,
        default=None,
        help="--mode=download 時の出力先 (既定 --db-path)",
    )
    parser.add_argument("--verbose", "-v", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    if args.mode in ("create", "full"):
        if not args.db_path.exists():
            logger.error("DB が存在しません: %s", args.db_path)
            return 1
        try:
            tag = create_data_release(args.db_path, repo=args.repo)
        except (ValueError, RuntimeError, sqlite3.Error) as exc:
            logger.error("DB の公開に失敗: %s", exc)
            return 1
        logger.info("作成: %s", tag)

    if args.mode in ("cleanup", "full"):
        deleted = cleanup_old_releases(repo=args.repo, retention_days=args.retention_days)
        logger.info("削除: %d 件 (>%d日)", deleted, args.retention_days)

    if args.mode == "download":
        target = args.download_to or args.db_path
        try:
            tag = download_latest_db(target, repo=args.repo)
        except (RuntimeError, sqlite3.Error) as exc:
            logger.error("DB の復元に失敗: %s", exc)
            return 1
        if tag:
            logger.info("復元: %s → %s", tag, target)
        else:
            logger.warning("過去 release なし")
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
