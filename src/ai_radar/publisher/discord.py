"""Discord webhook 通知層. embed 形式で記事を送信する.

47条の5境界遵守:
- 出力は title + snippet + 元URL + 出所明示のみ
- 本文 (body) は absolutely 含めない (FeedItem に存在しない)

レート制限:
- Discord webhook はバースト時 1秒/req 程度で安全
- 429 Too Many Requests を受けたら Retry-After に従って再送. 1 回 60 秒・実行全体で 120 秒を
  超える待機はせず、その webhook への残りの送信を打ち切る (``RetryBudget``)

Phase 1 拡張:
- ``resolve_webhook``: category 別の Discord channel webhook URL を解決する.
  優先順位は ``AI_RADAR_DISCORD_WEBHOOK_<CATEGORY>`` > ``DISCORD_WEBHOOK_URL``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Mapping

import httpx

# import 時に httpx / httpcore のログへ webhook URL のマスクを取り付ける
import radar_core.discord

from ai_radar._sanitize import parse_finite_float, safe_format_iso, safe_http_url
from ai_radar.publisher.rss import FeedItem

logger = logging.getLogger("ai_radar.discord")

DEFAULT_RATE_LIMIT_DELAY = 1.0  # 連続送信時の最小間隔 (秒)
DEFAULT_TIMEOUT = 10.0
DISCORD_TITLE_LIMIT = radar_core.discord.DISCORD_TITLE_LIMIT
DISCORD_DESCRIPTION_LIMIT = 2048
DISCORD_FOOTER_LIMIT = radar_core.discord.DISCORD_FOOTER_LIMIT
EMBED_COLOR = 0x0969DA  # GitHub blue

# 429 の待機秒数. 1 回の上限を超える指示には従わず、その宛先への送信を打ち切る
MIN_RETRY_AFTER = 0.5
MAX_RETRY_AFTER = 60.0
DEFAULT_RETRY_AFTER = 1.0
DEFAULT_MAX_TOTAL_WAIT = 120.0

# Phase 1: category 別 webhook の環境変数
CATEGORY_ENV_PREFIX = "AI_RADAR_DISCORD_WEBHOOK_"
FALLBACK_ENV = "DISCORD_WEBHOOK_URL"


class RetryBudget:
    """429 による待機時間の合計上限と、宛先ごとの打ち切り状態を管理する.

    1 回の CLI 実行で 1 つだけ作り、全カテゴリ・全メッセージで共有する.
    """

    def __init__(self, max_total_wait: float = DEFAULT_MAX_TOTAL_WAIT) -> None:
        self.max_total_wait = max_total_wait
        self.waited = 0.0
        self.tripped_webhooks: set[str] = set()

    def can_wait(self, delay: float) -> bool:
        """あと ``delay`` 秒待っても合計上限に収まるか."""
        return self.waited + delay <= self.max_total_wait

    def consume(self, delay: float) -> None:
        """待機時間を加算する."""
        self.waited += delay

    def trip(self, key: str) -> None:
        """宛先 ``key`` への以降の送信を打ち切る."""
        self.tripped_webhooks.add(key)

    def is_tripped(self, key: str) -> bool:
        """宛先 ``key`` が打ち切り済みか."""
        return key in self.tripped_webhooks


def next_retry_delay(
    resp: httpx.Response, budget: RetryBudget, key: str, *, can_retry: bool
) -> float | None:
    """429 応答の後に待つ秒数を返す. 再送しない場合は ``None``.

    長すぎる待機を指示された場合と合計上限に達した場合は、宛先 ``key`` を打ち切る.
    """
    delay = _parse_retry_after(resp)
    if delay is None:
        budget.trip(key)
        return None
    if not can_retry:
        return None
    if not budget.can_wait(delay):
        budget.trip(key)
        return None
    budget.consume(delay)
    return delay


def resolve_webhook(
    category: str | None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """category に応じた Discord webhook URL を解決する (Phase 1).

    優先順位:
        1. ``AI_RADAR_DISCORD_WEBHOOK_<CATEGORY>`` (大文字化、例: ``..._RELEASE``)
        2. ``DISCORD_WEBHOOK_URL`` (全カテゴリ fallback, 後方互換)

    どちらも未設定なら ``None``.

    Args:
        category: 解決したいカテゴリ. None なら category 別 webhook を試さない.
        env: 環境変数 mapping. None なら ``os.environ``.

    Returns:
        webhook URL or None.
    """
    e = env if env is not None else os.environ
    if category:
        key = f"{CATEGORY_ENV_PREFIX}{category.upper()}"
        per = e.get(key, "").strip()
        if per:
            return per
    fallback = e.get(FALLBACK_ENV, "").strip()
    return fallback or None


HYPE_TITLE_PREFIX = "⚠️ "  # Phase 2: Tier 4-5 + hype 検出時に title 先頭に付与


def build_embed(item: FeedItem, *, is_hype: bool = False) -> dict[str, object]:
    """FeedItem から Discord embed dict を生成する.

    Discord の各フィールド長制限を遵守する. ``is_hype=True`` のとき title 先頭に
    ``⚠️`` を付ける (Phase 2).
    """
    tag_text = " ".join(f"#{t}" for t in item.tags) if item.tags else ""
    description = item.snippet
    if tag_text:
        description = f"{description}\n\n{tag_text}"
    if len(description) > DISCORD_DESCRIPTION_LIMIT:
        description = description[: DISCORD_DESCRIPTION_LIMIT - 1] + "…"

    raw_title = (HYPE_TITLE_PREFIX + item.title) if is_hype else item.title
    title = raw_title[:DISCORD_TITLE_LIMIT]
    footer_text = item.source_name[:DISCORD_FOOTER_LIMIT]
    if item.author:
        footer_text = f"{footer_text} / {item.author}"[:DISCORD_FOOTER_LIMIT]

    embed: dict[str, object] = {
        "title": title,
        "description": description,
        "color": EMBED_COLOR,
        "footer": {"text": footer_text},
    }
    # 不正な値を送ると Discord が embed 全体を拒否するため、キーごと省く
    url = safe_http_url(item.url)
    if url is not None:
        embed["url"] = url
    timestamp = safe_format_iso(item.published_at)
    if timestamp is not None:
        embed["timestamp"] = timestamp
    return embed


def build_payload(item: FeedItem, *, is_hype: bool = False) -> dict[str, object]:
    """webhook に送信する完全なペイロードを生成する."""
    return {"embeds": [build_embed(item, is_hype=is_hype)]}


async def send_notification(
    item: FeedItem,
    webhook_url: str,
    *,
    is_hype: bool = False,
    client: httpx.AsyncClient | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_retries: int = 1,
    budget: RetryBudget | None = None,
) -> bool:
    """1記事を Discord webhook に送信する.

    429 Rate Limit を受けた場合は Retry-After に従って max_retries 回再送する.

    Args:
        item: 通知対象 FeedItem.
        webhook_url: Discord webhook URL.
        is_hype: Phase 2 のハイプフラグ. title 先頭に ⚠️ を付ける.
        client: 共有 httpx.AsyncClient.
        timeout: HTTP タイムアウト.
        max_retries: 429 再送回数.
        budget: 実行全体で共有する 429 待機の上限. None ならこの送信だけの上限を使う.

    Returns:
        成功で True, 永続失敗で False.
    """
    budget = RetryBudget() if budget is None else budget
    if budget.is_tripped(webhook_url):
        logger.warning("Discord 送信をスキップ (レート制限により打ち切り済み)")
        return False
    payload = build_payload(item, is_hype=is_hype)

    own_client = client is None
    used = client if client is not None else httpx.AsyncClient(timeout=timeout)
    try:
        for attempt in range(max_retries + 1):
            try:
                resp = await used.post(webhook_url, json=payload)
            except (httpx.HTTPError, httpx.InvalidURL):
                logger.warning("Discord 送信失敗 (network attempt=%d)", attempt)
                return False

            if 200 <= resp.status_code < 300:
                return True

            if resp.status_code == 429:
                # Discord は秒またはJSON形式で retry_after を返す
                retry_after = next_retry_delay(
                    resp, budget, webhook_url, can_retry=attempt < max_retries
                )
                if retry_after is not None:
                    logger.info("Discord rate limited, %ss 待機して再試行", retry_after)
                    await asyncio.sleep(retry_after)
                    continue

            logger.warning(
                "Discord 送信失敗 status=%d",
                resp.status_code,
            )
            return False
        return False
    finally:
        if own_client:
            await used.aclose()


async def send_notification_with_message_id(
    item: FeedItem,
    webhook_url: str,
    *,
    is_hype: bool = False,
    client: httpx.AsyncClient | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_retries: int = 1,
    budget: RetryBudget | None = None,
) -> tuple[bool, str | None, str | None]:
    """Phase 4a: webhook を ``?wait=true`` で送り、Discord 側 message_id を返す.

    リアクション読み取り (Bot API) のキーとして必要なので message_id と channel_id を
    response から取り出して保存する. 失敗時は ``(False, None, None)``. 成功して
    message_id が返らない (古い Discord 仕様等) 場合は ``(True, None, None)``.
    """
    budget = RetryBudget() if budget is None else budget
    if budget.is_tripped(webhook_url):
        logger.warning("Discord 送信をスキップ (レート制限により打ち切り済み)")
        return (False, None, None)
    payload = build_payload(item, is_hype=is_hype)
    # wait=true で投稿後のメッセージ JSON を返してもらう.
    url = webhook_url + "&wait=true" if "?" in webhook_url else webhook_url + "?wait=true"

    own_client = client is None
    used = client if client is not None else httpx.AsyncClient(timeout=timeout)
    try:
        for attempt in range(max_retries + 1):
            try:
                resp = await used.post(url, json=payload)
            except (httpx.HTTPError, httpx.InvalidURL):
                logger.warning("Discord 送信失敗 (network attempt=%d)", attempt)
                return (False, None, None)

            if 200 <= resp.status_code < 300:
                try:
                    body = resp.json()
                except ValueError:
                    return (True, None, None)
                if not isinstance(body, dict):
                    return (True, None, None)
                return (True, _response_id(body.get("id")), _response_id(body.get("channel_id")))

            if resp.status_code == 429:
                retry_after = next_retry_delay(
                    resp, budget, webhook_url, can_retry=attempt < max_retries
                )
                if retry_after is not None:
                    logger.info("Discord rate limited, %ss 待機して再試行", retry_after)
                    await asyncio.sleep(retry_after)
                    continue

            logger.warning(
                "Discord 送信失敗 status=%d",
                resp.status_code,
            )
            return (False, None, None)
        return (False, None, None)
    finally:
        if own_client:
            await used.aclose()


def _response_id(value: object) -> str | None:
    """応答の ID を文字列にする. bool・空白だけの文字列・その他の型は無効."""
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    text = str(value)
    return text if text.strip() else None


def _parse_retry_after(resp: httpx.Response) -> float | None:
    """Retry-After ヘッダ or JSON ボディから待機秒を取得する.

    数値として読めない値は既定値にする. 上限 (60 秒) を超える場合は ``None`` を返し、
    待たずに打ち切るべきことを示す.
    """
    delay = parse_finite_float(resp.headers.get("retry-after"))
    if delay is None:
        try:
            body = resp.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            delay = parse_finite_float(body.get("retry_after"))
    if delay is None:
        return DEFAULT_RETRY_AFTER
    if delay > MAX_RETRY_AFTER:
        return None
    return max(MIN_RETRY_AFTER, delay)


async def send_batch(
    items: list[FeedItem],
    webhook_url: str,
    *,
    rate_limit_delay: float = DEFAULT_RATE_LIMIT_DELAY,
    client: httpx.AsyncClient | None = None,
    hype_flags: list[bool] | None = None,
    budget: RetryBudget | None = None,
) -> tuple[int, int]:
    """記事リストを順次 Discord に通知する.

    各送信間に `rate_limit_delay` 秒の sleep を挟む. ``hype_flags`` を指定すると
    各 item に対応する is_hype を build_embed に渡す (Phase 2).

    Args:
        items: 送信対象.
        webhook_url: Discord webhook.
        rate_limit_delay: 連続送信間隔.
        client: 共有 httpx.AsyncClient.
        hype_flags: items と並列の bool リスト. None なら全 False.
        budget: 429 待機の上限. None ならこのリスト全体で 1 つを共有する.

    Returns:
        (成功件数, 失敗件数).
    """
    if hype_flags is not None and len(hype_flags) != len(items):
        raise ValueError("hype_flags の長さは items と一致する必要があります")
    flags = hype_flags or [False] * len(items)

    budget = RetryBudget() if budget is None else budget
    success = 0
    failure = 0
    own_client = client is None
    used = client if client is not None else httpx.AsyncClient(timeout=DEFAULT_TIMEOUT)
    try:
        for i, item in enumerate(items):
            if i > 0 and rate_limit_delay > 0 and not budget.is_tripped(webhook_url):
                await asyncio.sleep(rate_limit_delay)
            ok = await send_notification(
                item, webhook_url, is_hype=flags[i], client=used, budget=budget
            )
            if ok:
                success += 1
            else:
                failure += 1
    finally:
        if own_client:
            await used.aclose()
    return (success, failure)
