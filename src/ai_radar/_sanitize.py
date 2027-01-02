"""外部由来の文字列・時刻・数値を安全な値へ変換する共有ヘルパー.

フィードや API の値は信頼できないため、DB 保存・Pages / RSS 生成・Discord 配信・MCP 応答の
各境界でこのモジュールを通す. 判定規則を 1 箇所にまとめ、出力先ごとの抜け漏れを防ぐ.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from urllib.parse import urlsplit

# XML 1.0 で許可されない文字. \t \n \r と通常の Unicode 文字は残す.
_XML_INVALID_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

UNTITLED = "(no title)"
MAX_TAG_FILENAME_LENGTH = 100
# 主要ファイルシステムの 1 要素の上限 255 バイトから拡張子の余裕を引いた値
_MAX_TAG_FILENAME_BYTES = 240


def strip_xml_invalid_chars(text: str) -> str:
    """XML 1.0 で使えない制御文字・サロゲート・非文字を取り除く."""
    return _XML_INVALID_CHARS.sub("", text)


def safe_title(text: str) -> str:
    """表示可能なタイトルを返す. 制御文字を除くと空になる場合は ``"(no title)"``."""
    return strip_xml_invalid_chars(text).strip() or UNTITLED


def safe_http_url(url: str | None) -> str | None:
    """リンクとして公開してよい絶対 http(s) URL なら前後の空白を除いて返す.

    ``javascript:`` / ``data:`` / 相対 URL / 制御文字入り / 壊れた IPv6 表記は ``None``.
    """
    if not url:
        return None
    cleaned = url.strip()
    if _CONTROL_CHARS.search(cleaned) or strip_xml_invalid_chars(cleaned) != cleaned:
        return None
    try:
        parts = urlsplit(cleaned)
        hostname = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in {"http", "https"} or not parts.netloc or not hostname:
        return None
    return cleaned


def safe_utc_datetime(unix_seconds: int | float | None) -> datetime | None:
    """unix 秒を UTC の datetime に変換する. 表現できない値は ``None``."""
    if unix_seconds is None or isinstance(unix_seconds, bool):
        return None
    try:
        return datetime.fromtimestamp(int(unix_seconds), tz=UTC)
    except (ValueError, OverflowError, OSError):
        return None


def safe_format_date(unix_seconds: int | None, fallback: str = "-") -> str:
    """unix 秒を ``YYYY-MM-DD`` にする. 不正値は ``fallback``."""
    value = safe_utc_datetime(unix_seconds)
    return fallback if value is None else value.strftime("%Y-%m-%d")


def safe_format_iso(unix_seconds: int | None) -> str | None:
    """unix 秒を ISO8601 (UTC) にする. 不正値は ``None``."""
    value = safe_utc_datetime(unix_seconds)
    return None if value is None else value.isoformat()


def safe_feed_datetime(unix_seconds: int | None) -> datetime:
    """日時が必須の RSS / Atom 用. 不正値は epoch に置き換える."""
    return safe_utc_datetime(unix_seconds) or datetime.fromtimestamp(0, tz=UTC)


def parse_finite_float(value: object) -> float | None:
    """有限の float に変換する. bool・NaN・無限大・桁あふれ・非数値は ``None``."""
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        out = float(value)
    except (ValueError, OverflowError):
        return None
    return out if math.isfinite(out) else None


def finite_number(value: object) -> float | None:
    """JSON の数値型だけを有限の float にする. 数字の文字列は受け付けない."""
    return None if isinstance(value, str) else parse_finite_float(value)


def is_safe_tag_filename(tag: str, *, max_len: int = MAX_TAG_FILENAME_LENGTH) -> bool:
    """タグをそのまま ``<tag>.xml`` というファイル名に使ってよいか."""
    if not tag or len(tag) > max_len or tag in {".", ".."}:
        return False
    if "/" in tag or "\\" in tag or _CONTROL_CHARS.search(tag):
        return False
    return len(tag.encode("utf-8", "surrogatepass")) <= _MAX_TAG_FILENAME_BYTES
