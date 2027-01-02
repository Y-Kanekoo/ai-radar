"""外部 URL を取得する際の安全策 (SSRF・解凍爆弾・低速応答の防止).

- 接続前: スキーム・ブロックリスト・ホスト名・(任意で) DNS 解決結果を検証する.
- 接続後・本文を読む前: 実際の接続先 IP を検証し、DNS リバインディングを防ぐ.
- 本文: 生バイトを少しずつ解凍し、上限を超えた時点で打ち切る.
- リダイレクト: 1 ホップごとに同じ検証を繰り返す.

httpx / httpcore の非公開属性には依存しない.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import zlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from ipaddress import IPv6Address, ip_address, ip_network
from typing import Any
from urllib.parse import urlsplit

import httpx

from ai_radar.sources import BlockedConfig

MAX_FEED_BYTES = 10 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
MAX_BENCHMARK_BYTES = 20 * 1024 * 1024
MAX_REDIRECTS = 5
DEFAULT_TOTAL_TIMEOUT = 60.0
_MIN_WIRE_BYTES = 64 * 1024

# 圧縮方式は標準ライブラリで上限付き解凍ができるものに限る
_ACCEPT_ENCODING = "gzip, deflate"
_GZIP_ENCODINGS = frozenset({"gzip", "x-gzip"})
_SUPPORTED_ENCODINGS = frozenset({"identity", "deflate"}) | _GZIP_ENCODINGS

_CROSS_ORIGIN_SENSITIVE_HEADERS = ("authorization", "cookie", "proxy-authorization")

# is_global だけでは Python のバージョンによって判定が揺れる、または通ってしまう範囲.
# IPv4 を埋め込む移行用アドレスは、埋め込み先に関係なくまとめて拒否する.
_EXTRA_BLOCKED_NETWORKS = (
    ip_network("168.63.129.16/32"),  # Azure のプラットフォーム用仮想 IP
    ip_network("192.88.99.0/24"),  # 6to4 リレー (廃止)
    ip_network("100.64.0.0/10"),  # CGNAT
    ip_network("fec0::/10"),  # サイトローカル (廃止)
    ip_network("2001::/32"),  # Teredo
    ip_network("2002::/16"),  # 6to4
    ip_network("::ffff:0:0:0/96"),  # IPv4-translated
    ip_network("64:ff9b::/96"),  # NAT64
    ip_network("64:ff9b:1::/48"),  # NAT64 (ローカル用)
)
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
# 末尾ラベルが数値のホストは inet_aton が IPv4 の短縮表記として解釈し得る
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]*")

# ホスト名を受け取り、解決した IP アドレス文字列の列を返す
AsyncResolver = Callable[[str], Awaitable[Sequence[str]]]


class UnsafeFetchError(httpx.RequestError):
    """安全上の理由で取得を拒否した. 呼び出し側は通常の取得失敗として扱える."""


class HostResolutionError(UnsafeFetchError):
    """名前解決に失敗した. 一時的な障害の可能性があるため再試行してよい."""


@dataclass(frozen=True)
class BoundedResponse:
    """上限内で読み終えた応答. 成功 (2xx) 以外の本文は読まず空にする."""

    status_code: int
    headers: httpx.Headers
    content: bytes
    url: httpx.URL
    encoding: str
    truncated: bool = False

    @property
    def text(self) -> str:
        """本文を文字列にする. 復号できないバイトは置換する."""
        try:
            return self.content.decode(self.encoding, errors="replace")
        except LookupError:
            return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        """本文を JSON として読む. 不正な JSON は ``ValueError``."""
        return json.loads(self.content)


# ---------------- 宛先の検証 ----------------


def _extract_normalized_host(url: str | httpx.URL) -> tuple[httpx.URL, str]:
    """httpx が実際に接続するホスト名を、末尾ドットを除いた小文字で返す.

    ``urlsplit`` は全角ドット等の IDNA 正規化をしないため、必ず ``httpx.URL`` を基準にする.
    """
    parsed = httpx.URL(url)
    return parsed, parsed.raw_host.decode("ascii").rstrip(".").lower()


def _canonical_domain(domain: str) -> str:
    """ブロックリストのドメインを接続先と同じ規則で正規化する."""
    try:
        return _extract_normalized_host(f"http://{domain}/")[1]
    except httpx.InvalidURL:
        return domain.rstrip(".").lower()


def is_blocked_url(url: str | httpx.URL, blocked: BlockedConfig | None) -> bool:
    """URL のホストがブロック対象ドメイン、またはそのサブドメインか."""
    if blocked is None or not blocked.blocked_domains:
        return False
    try:
        host = _extract_normalized_host(url)[1]
    except httpx.InvalidURL:
        return False  # 接続できない URL. 取得時に InvalidURL として失敗する
    if not host:
        return False
    domains = (_canonical_domain(d) for d in blocked.blocked_domains)
    return any(host == d or host.endswith("." + d) for d in domains if d)


def _is_public_ip(addr: str) -> bool:
    """インターネット上の公開ユニキャストアドレスか. 解釈できない値は ``False``."""
    try:
        ip = ip_address(addr.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if any(ip in network for network in _EXTRA_BLOCKED_NETWORKS):
        return False
    return ip.is_global and not (
        ip.is_multicast
        or ip.is_reserved
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_unspecified
    )


def _is_ip_literal(host: str) -> bool:
    try:
        ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return True


def _has_ascii_authority(url: str | httpx.URL) -> bool:
    """元の表記が ASCII か. 全角ドット等で IP を偽装した URL を見分ける."""
    return urlsplit(str(url)).netloc.isascii()


def _is_local_hostname(host: str) -> bool:
    """DNS を引くまでもなく内部向けと分かるホスト名か."""
    return (
        "." not in host
        or host.endswith(_LOCAL_SUFFIXES)
        or _NUMERIC_LABEL.fullmatch(host.rsplit(".", 1)[-1]) is not None
    )


async def _default_resolver(host: str) -> list[str]:
    if host.endswith(".invalid"):
        # RFC 6761: .invalid は必ず存在しないため、問い合わせずに失敗させる
        raise OSError("予約済みドメインは名前解決できません")
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def validate_target_url(
    url: str | httpx.URL,
    *,
    blocked: BlockedConfig | None = None,
    allow_ip_literal: bool = False,
    resolve_dns: bool = False,
    resolver: AsyncResolver | None = None,
) -> tuple[httpx.URL, bool]:
    """接続してよい URL かを検証し、``(正規化した URL, ホストが IP リテラルか)`` を返す.

    Args:
        url: 検証対象.
        blocked: ブロックリスト.
        allow_ip_literal: 運用者が設定した IP リテラル (ローカル検証用) を許可する.
        resolve_dns: 接続前に名前解決し、全アドレスが公開 IP であることを確かめる.
        resolver: 名前解決の差し替え.

    Raises:
        UnsafeFetchError: 接続を拒否する場合.
        httpx.InvalidURL: URL として解釈できない場合.
    """
    parsed, host = _extract_normalized_host(url)
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeFetchError("http / https 以外の URL は取得しません")
    if not host:
        raise UnsafeFetchError("URL にホスト名がありません")
    if is_blocked_url(parsed, blocked):
        raise UnsafeFetchError(f"ブロック対象のドメインです: {host}")

    if _is_ip_literal(host):
        allowed = _is_public_ip(host) or allow_ip_literal
        if not allowed or not _has_ascii_authority(url):
            raise UnsafeFetchError(f"許可されていない IP アドレスです: {host}")
        return parsed, True

    if _is_local_hostname(host):
        raise UnsafeFetchError(f"内部向けのホスト名は取得しません: {host}")

    if resolve_dns:
        try:
            addresses = await (resolver or _default_resolver)(host)
        except (OSError, UnicodeError) as exc:
            raise HostResolutionError(f"名前解決に失敗しました: {host}") from exc
        if not addresses:
            raise HostResolutionError(f"名前解決の結果が空です: {host}")
        if not all(_is_public_ip(address) for address in addresses):
            raise UnsafeFetchError(f"非公開の IP アドレスに解決されました: {host}")
    return parsed, False


def _verify_peer(resp: httpx.Response) -> None:
    """本文を読む前に、実際の接続先が公開 IP であることを確かめる.

    事前の名前解決と接続時で結果が変わる DNS リバインディングへの対策. ソケットを持たない
    テスト用トランスポートは対象外とし、ソケットがあるのに確認できない場合は拒否する.
    """
    stream = resp.extensions.get("network_stream")
    if stream is None:
        return
    try:
        address = stream.get_extra_info("server_addr")
    except OSError:
        address = None
    peer = str(address[0]) if isinstance(address, tuple) and address else ""
    if not _is_public_ip(peer):
        raise UnsafeFetchError("接続先が公開 IP アドレスではありません")


# ---------------- 本文の上限付き読み取り ----------------


def _content_encoding(headers: httpx.Headers) -> str:
    """単一の対応済み Content-Encoding を返す. 多重圧縮・未対応方式は拒否する."""
    tokens = [
        token.strip().lower()
        for token in headers.get_list("content-encoding", split_commas=True)
        if token.strip()
    ]
    if len(tokens) > 1:
        raise UnsafeFetchError("多重の Content-Encoding には対応していません")
    encoding = tokens[0] if tokens else "identity"
    if encoding not in _SUPPORTED_ENCODINGS:
        raise UnsafeFetchError("未対応の Content-Encoding です")
    return encoding


class _BoundedDecompressor:
    """解凍後のサイズが ``cap`` を超えた時点で止まる gzip / deflate 解凍器.

    ``zlib`` の ``max_length=0`` は無制限を意味し、終端処理用のメソッドは引数に関係なく残りを
    一括で展開する. そのため残量が必ず正の ``decompress`` だけを使い、終端は ``eof`` で判定する.
    """

    def __init__(self, encoding: str, cap: int) -> None:
        self._cap = cap
        self._raw_deflate_allowed = encoding == "deflate"
        wbits = 16 + zlib.MAX_WBITS if encoding in _GZIP_ENCODINGS else zlib.MAX_WBITS
        self._decomp = zlib.decompressobj(wbits)
        self._seen = bytearray()
        self.out = bytearray()

    @property
    def eof(self) -> bool:
        return self._decomp.eof

    @property
    def exceeded(self) -> bool:
        return len(self.out) > self._cap

    def feed(self, chunk: bytes) -> None:
        """圧縮データを追加する. 上限超過または終端に達したらそこで止まる."""
        if self._raw_deflate_allowed:
            self._seen += chunk
        try:
            self._drain(chunk)
        except zlib.error as exc:
            if not self._raw_deflate_allowed:
                raise UnsafeFetchError("圧縮データが壊れています") from exc
            # zlib ヘッダーの無い deflate を返すサーバーがあるため、一度だけ読み直す
            self._raw_deflate_allowed = False
            self._decomp = zlib.decompressobj(-zlib.MAX_WBITS)
            seen, self._seen = bytes(self._seen), bytearray()
            self.feed(seen)
            return
        if self.out:
            self._raw_deflate_allowed = False
            self._seen = bytearray()

    def _drain(self, data: bytes) -> None:
        # 入力を使い切っても内部に出力が残ることがあるため、出力が止まるまで繰り返す
        while not self._decomp.eof:
            remaining = self._cap + 1 - len(self.out)
            if remaining <= 0:
                raise UnsafeFetchError("応答本文がサイズ上限を超えました")
            piece = self._decomp.decompress(data, remaining)
            self.out += piece
            data = self._decomp.unconsumed_tail
            if self.exceeded or (not piece and not data):
                return


def _limit(data: bytes, max_bytes: int, truncate: bool) -> tuple[bytes, bool]:
    if len(data) <= max_bytes:
        return data, False
    if truncate:
        return data[:max_bytes], True
    raise UnsafeFetchError("応答本文がサイズ上限を超えました")


async def _read_bounded(resp: httpx.Response, max_bytes: int, truncate: bool) -> tuple[bytes, bool]:
    """本文を解凍しながら読む. ``(本文, 切り詰めたか)`` を返す."""
    encoding = _content_encoding(resp.headers)
    if resp.is_stream_consumed:
        # content= で作られた応答 (MockTransport) は既にメモリ上にあり、再度ストリームできない
        return _limit(resp.content, max_bytes, truncate)

    decomp = None if encoding == "identity" else _BoundedDecompressor(encoding, max_bytes)
    out = bytearray() if decomp is None else decomp.out
    max_wire_bytes = max(max_bytes, _MIN_WIRE_BYTES)
    wire_bytes = 0
    async for raw_chunk in resp.aiter_raw():
        wire_bytes += len(raw_chunk)
        if decomp is None:
            out += raw_chunk[: max_bytes + 1 - len(out)]
        else:
            decomp.feed(raw_chunk)
        if len(out) > max_bytes:
            return _limit(bytes(out), max_bytes, truncate)
        if decomp is not None and decomp.eof:
            return bytes(out), False
        if wire_bytes > max_wire_bytes:
            if truncate:
                return bytes(out), True
            raise UnsafeFetchError("圧縮された応答がサイズ上限を超えました")
    if decomp is not None and wire_bytes and not decomp.eof:
        if truncate:
            return bytes(out), True
        raise UnsafeFetchError("圧縮された応答が途中で切れています")
    return bytes(out), False


# ---------------- 取得 ----------------


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    port = url.port or {"http": 80, "https": 443}.get(url.scheme)
    return url.scheme, _extract_normalized_host(url)[1], port


async def bounded_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    max_bytes: int,
    max_redirects: int = MAX_REDIRECTS,
    timeout: float | None = None,
    total_timeout: float | None = None,
    blocked: BlockedConfig | None = None,
    follow_redirects: bool | None = None,
    allow_initial_ip_literal: bool = False,
    resolve_dns: bool = False,
    resolver: AsyncResolver | None = None,
    truncate_on_limit: bool = False,
) -> BoundedResponse:
    """宛先・サイズ・時間を制限して GET する.

    Args:
        client: 使用するクライアント.
        url: 取得先.
        headers: 追加ヘッダー. 別オリジンへのリダイレクトでは認証系を送らない.
        max_bytes: 解凍後の本文の上限.
        max_redirects: 追跡するリダイレクトの最大数.
        timeout: 接続・読み取りごとのタイムアウト. None ならクライアントの設定.
        total_timeout: 名前解決から本文の読み終わりまでの合計時間.
        blocked: ブロックリスト. リダイレクト先にも適用する.
        follow_redirects: None ならクライアントの設定を引き継ぐ.
        allow_initial_ip_literal: 最初の URL に限り IP リテラルを許可する.
        resolve_dns: 接続前に名前解決の結果を検証する.
        resolver: 名前解決の差し替え.
        truncate_on_limit: 上限超過時に例外ではなく先頭部分を返す.

    Raises:
        UnsafeFetchError: 安全上の理由で拒否した場合.
        httpx.HTTPError: 通信に失敗した場合.
        httpx.InvalidURL: ``url`` が解釈できない場合.
    """
    follow = bool(client.follow_redirects) if follow_redirects is None else follow_redirects
    current: str | httpx.URL = url
    origin: tuple[str, str, int | None] | None = None
    crossed_origin = False
    try:
        async with asyncio.timeout(
            DEFAULT_TOTAL_TIMEOUT if total_timeout is None else total_timeout
        ):
            for hop in range(max_redirects + 1):
                hop_allows_ip_literal = allow_initial_ip_literal and hop == 0
                target, is_literal_ip_host = await validate_target_url(
                    current,
                    blocked=blocked,
                    allow_ip_literal=hop_allows_ip_literal,
                    resolve_dns=resolve_dns,
                    resolver=resolver,
                )
                crossed_origin = crossed_origin or (
                    origin is not None and _origin(target) != origin
                )
                origin = _origin(target)

                request = client.build_request(
                    "GET",
                    target,
                    headers={"Accept-Encoding": _ACCEPT_ENCODING, **(headers or {})},
                    timeout=httpx.USE_CLIENT_DEFAULT if timeout is None else timeout,
                )
                if crossed_origin:
                    for name in _CROSS_ORIGIN_SENSITIVE_HEADERS:
                        request.headers.pop(name, None)
                resp = await client.send(
                    request,
                    stream=True,
                    follow_redirects=False,
                    auth=None if crossed_origin else httpx.USE_CLIENT_DEFAULT,
                )
                try:
                    # 設定済み IP リテラルへの最初の接続だけは検証済みとみなす.
                    # ドメイン名の場合は最初のホップでも必ず確認する.
                    if not (hop_allows_ip_literal and is_literal_ip_host):
                        _verify_peer(resp)
                    redirect = resp.next_request if follow else None
                    if redirect is None:
                        content, truncated = (
                            await _read_bounded(resp, max_bytes, truncate_on_limit)
                            if resp.is_success
                            else (b"", False)
                        )
                        return BoundedResponse(
                            status_code=resp.status_code,
                            headers=resp.headers,
                            content=content,
                            url=target,
                            encoding=resp.encoding or "utf-8",
                            truncated=truncated,
                        )
                    current = redirect.url
                finally:
                    await resp.aclose()
    except TimeoutError as exc:
        raise httpx.ReadTimeout("合計の制限時間を超えました") from exc
    raise httpx.TooManyRedirects("リダイレクト回数が上限を超えました")
