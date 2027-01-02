"""HTTP フェッチ層. httpx + ETag/If-Modified-Since + robots.txt 遵守."""

from __future__ import annotations

from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from radar_core.fetch import FetchResult as FetchResult

from ai_radar import __version__
from ai_radar.crawler._http_safety import (
    DEFAULT_TOTAL_TIMEOUT,
    MAX_FEED_BYTES,
    MAX_ROBOTS_BYTES,
    AsyncResolver,
    bounded_get,
)
from ai_radar.sources import BlockedConfig

USER_AGENT = f"ai-radar/{__version__} (+https://github.com/Y-Kanekoo/ai-radar)"
DEFAULT_TIMEOUT = 30.0
ROBOTS_TIMEOUT = 10.0
ROBOTS_TOTAL_TIMEOUT = 15.0
ACCEPT_HEADER = "application/atom+xml, application/rss+xml, application/xml, text/xml, */*"


async def fetch_feed(
    url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    client: httpx.AsyncClient | None = None,
    max_bytes: int = MAX_FEED_BYTES,
    blocked: BlockedConfig | None = None,
    allow_initial_ip_literal: bool = False,
    resolve_dns: bool | None = None,
    resolver: AsyncResolver | None = None,
) -> FetchResult:
    """RSS/Atom フィードを取得する.

    ETag / Last-Modified が与えられた場合は条件付きGETで送信し、サーバが
    304 Not Modified を返したら本文の再取得をスキップできる.

    Args:
        url: フィード URL.
        etag: 前回取得時の ETag (あれば).
        last_modified: 前回取得時の Last-Modified (あれば).
        timeout: HTTP タイムアウト秒.
        client: 共有 httpx.AsyncClient. None なら関数内で生成する.
        max_bytes: 解凍後の本文の上限. 超えたら取得失敗にする.
        blocked: ブロックリスト. リダイレクト先にも適用する.
        allow_initial_ip_literal: `url` に限り IP リテラルを許可する (リダイレクト先は常に不可).
        resolve_dns: 接続前に名前解決の結果を検証するか. None なら自前の client の場合だけ行う.
        resolver: 名前解決の差し替え.

    Returns:
        FetchResult. ネットワーク例外は `error` フィールドに格納する.
    """
    headers = {"User-Agent": USER_AGENT, "Accept": ACCEPT_HEADER}
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    own_client = client is None
    used_client = (
        client if client is not None else httpx.AsyncClient(timeout=timeout, follow_redirects=True)
    )
    try:
        try:
            resp = await bounded_get(
                used_client,
                url,
                headers=headers,
                max_bytes=max_bytes,
                total_timeout=max(DEFAULT_TOTAL_TIMEOUT, timeout * 2),
                blocked=blocked,
                allow_initial_ip_literal=allow_initial_ip_literal,
                resolve_dns=own_client if resolve_dns is None else resolve_dns,
                resolver=resolver,
            )
        except httpx.HTTPError as e:
            return FetchResult(
                url=url,
                status_code=0,
                content=None,
                etag=None,
                last_modified=None,
                error=str(e),
            )

        if resp.status_code == 304:
            return FetchResult(
                url=url,
                status_code=304,
                content=None,
                etag=etag,
                last_modified=last_modified,
            )

        if resp.status_code != 200:
            return FetchResult(
                url=url,
                status_code=resp.status_code,
                content=None,
                etag=None,
                last_modified=None,
                error=f"unexpected status: {resp.status_code}",
            )

        return FetchResult(
            url=url,
            status_code=200,
            content=resp.content,
            etag=resp.headers.get("etag"),
            last_modified=resp.headers.get("last-modified"),
        )
    finally:
        if own_client:
            await used_client.aclose()


class RobotsCache:
    """robots.txt をホスト単位でキャッシュする.

    クロール1セッションを通して使い回す. 同じホストへの複数リクエストでも
    robots.txt の取得は1回だけになる. キャッシュは在メモリで永続化しない.
    """

    def __init__(self) -> None:
        # None は「robots.txt 取得失敗 (= 制限なしと解釈)」を表す
        self._cache: dict[tuple[str, str], RobotFileParser | None] = {}

    async def is_allowed(
        self,
        url: str,
        client: httpx.AsyncClient,
        *,
        blocked: BlockedConfig | None = None,
        allow_initial_ip_literal: bool = False,
        resolve_dns: bool = False,
        resolver: AsyncResolver | None = None,
    ) -> bool:
        """`url` のクロールが robots.txt 上許可されているか.

        robots.txt が存在しない/取得失敗の場合は許可とする (47条の5政令要件は
        robots.txt の Disallow を遵守することを求めるので、不在は許可解釈で安全).
        http(s) 以外の URL は通信せずに不許可とする. その他の引数は `fetch_feed` と同じ.
        """
        netloc = urlsplit(url).netloc
        if not netloc:
            return True
        parsed = httpx.URL(url)
        if parsed.scheme not in {"http", "https"}:
            return False
        key = (parsed.scheme, parsed.netloc.decode("ascii").lower())
        if key not in self._cache:
            self._cache[key] = await self._fetch_robots(
                str(parsed.copy_with(raw_path=b"/robots.txt", fragment=None)),
                client,
                blocked=blocked,
                # 全角ドット等で偽装した IP は正規化で ASCII になるため、元の表記で判定する
                allow_initial_ip_literal=allow_initial_ip_literal and netloc.isascii(),
                resolve_dns=resolve_dns,
                resolver=resolver,
            )
        rp = self._cache[key]
        if rp is None:
            return True
        return rp.can_fetch(USER_AGENT, url)

    async def _fetch_robots(
        self,
        robots_url: str,
        client: httpx.AsyncClient,
        *,
        blocked: BlockedConfig | None,
        allow_initial_ip_literal: bool,
        resolve_dns: bool,
        resolver: AsyncResolver | None,
    ) -> RobotFileParser | None:
        """robots.txt を取得しパースする. 失敗時は None を返す."""
        try:
            resp = await bounded_get(
                client,
                robots_url,
                headers={"User-Agent": USER_AGENT},
                max_bytes=MAX_ROBOTS_BYTES,
                timeout=ROBOTS_TIMEOUT,
                total_timeout=ROBOTS_TOTAL_TIMEOUT,
                blocked=blocked,
                allow_initial_ip_literal=allow_initial_ip_literal,
                resolve_dns=resolve_dns,
                resolver=resolver,
                truncate_on_limit=True,
            )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        text = resp.text
        if resp.truncated:
            # 途中で切れた行は "Disallow: /" のような別の規則に化けるため捨てる
            text = text[: max(text.rfind("\n"), text.rfind("\r")) + 1]
        rp = RobotFileParser()
        rp.parse(text.splitlines())
        return rp
