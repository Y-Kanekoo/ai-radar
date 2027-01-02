"""_http_safety の宛先検証・上限付き解凍・リダイレクト・時間制限を検証する.

外部通信は行わない. ソケットが必要な検証は 127.0.0.1 の一時サーバーだけを使う.
"""

from __future__ import annotations

import ast
import asyncio
import gzip
import inspect
import random
import socket
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from ai_radar.crawler import _http_safety as hs
from ai_radar.crawler.fetch import USER_AGENT, RobotsCache, fetch_feed
from ai_radar.crawler.scraper import fetch_html
from ai_radar.sources import BlockedConfig

JIJI = BlockedConfig(blocked_domains=frozenset({"jiji.com"}))
MIB = 1024 * 1024
Writer = Callable[[asyncio.StreamWriter], Awaitable[None]]


@asynccontextmanager
async def _loopback(respond: Writer) -> AsyncIterator[tuple[str, list[bytes]]]:
    """生のバイト列を返す 127.0.0.1 の TCP サーバー. 受けたリクエストも記録する."""
    requests: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            await respond(writer)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", requests
    finally:
        server.close()


def _reply(body: bytes, *headers: str, status: str = "200 OK") -> Writer:
    async def respond(writer: asyncio.StreamWriter) -> None:
        lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", "Connection: close"]
        writer.write("\r\n".join([*lines, *headers, "", ""]).encode() + body)

    return respond


def _streaming_client(
    chunks: list[bytes], headers: dict[str, str] | None = None
) -> httpx.AsyncClient:
    """content= と違い、本文が未読のまま届く MockTransport."""

    async def body() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    return httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, content=body(), headers=headers)
        )
    )


async def _get(client: httpx.AsyncClient, url: str = "https://example.com/x", **kw: Any):
    kw.setdefault("max_bytes", 1000)
    async with client:
        return await hs.bounded_get(client, url, **kw)


# ---------------- 宛先の検証 ----------------


@pytest.mark.parametrize(
    "host",
    [
        "jiji。com",
        "jiji.com",
        "jiji.com:443",
        "jiji.com.",
        "JIJI.COM",
        "www.jiji.com:443",
    ],
)
async def test_blocked_domain_variants_are_rejected(host: str) -> None:
    assert hs.is_blocked_url(f"https://{host}/feed", JIJI)
    with pytest.raises(hs.UnsafeFetchError, match="ブロック対象"):
        await hs.validate_target_url(f"https://{host}/feed", blocked=JIJI)


def test_blocklist_edge_cases() -> None:
    assert not hs.is_blocked_url("https://notjiji.com/", JIJI)
    assert not hs.is_blocked_url("https://jiji.com.evil.org/", JIJI)
    assert not hs.is_blocked_url("", JIJI)
    assert not hs.is_blocked_url("https://[::g]/", JIJI)
    assert not hs.is_blocked_url("https://jiji.com/", None)
    # ブロックリスト側の全角表記・末尾ドット・解釈できない値も正規化する
    odd = BlockedConfig(blocked_domains=frozenset({"例え.jp", "trail.example.", "[::g]"}))
    assert hs.is_blocked_url("https://xn--r8jz45g.jp/", odd)
    assert hs.is_blocked_url("https://a.trail.example/", odd)
    assert not hs.is_blocked_url("https://example.com/", odd)
    # ユーザー情報を付けてもホスト部分で判定する
    example = BlockedConfig(blocked_domains=frozenset({"example.com"}))
    assert hs.is_blocked_url("https://user@example.com/feed", example)


@pytest.mark.parametrize(
    "host",
    [
        "127。0。0。1",
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "0.0.0.0",
        "2130706433",
        "0x7f.1",
        "127.1",
        "0177.0.0.1",
        "localhost",
        "localhost.",
        "a.localhost",
        "printer.local",
        "metadata.google.internal",
        "nas.home.arpa",
        "intranet",
        "168.63.129.16",
        "192.88.99.1",
        "100.64.0.1",
        "224.0.0.1",
        "240.0.0.1",
        "[::1]",
        "[::]",
        "[fe80::1]",
        "[fc00::1]",
        "[fec0::1]",
        "[ff02::1]",
        "[::ffff:127.0.0.1]",
        "[::ffff:0:127.0.0.1]",
        "[2001::1]",
        "[2002:7f00:1::1]",
        "[64:ff9b::127.0.0.1]",
        "[64:ff9b:1::1]",
    ],
)
async def test_non_public_hosts_are_rejected(host: str) -> None:
    with pytest.raises((hs.UnsafeFetchError, httpx.InvalidURL)):
        await hs.validate_target_url(f"http://{host}/")


@pytest.mark.parametrize(
    "host",
    [
        "notjiji.com",
        "jiji.com.evil.org",
        "93.184.216.34",
        "[2606:2800:220:1:248:1893:25c8:1946]",
        "[::ffff:93.184.216.34]",
    ],
)
async def test_public_hosts_are_allowed(host: str) -> None:
    await hs.validate_target_url(f"http://{host}/", blocked=JIJI)


@pytest.mark.parametrize("url", ["ftp://example.com/", "file:///etc/hosts", "http:///x", "/x"])
async def test_non_http_or_hostless_urls_are_rejected(url: str) -> None:
    with pytest.raises(hs.UnsafeFetchError):
        await hs.validate_target_url(url)


async def test_ip_literal_exemption_requires_ascii_notation() -> None:
    parsed, literal = await hs.validate_target_url("http://127.0.0.1:8080/x", allow_ip_literal=True)
    assert literal and parsed.port == 8080
    with pytest.raises(hs.UnsafeFetchError):
        await hs.validate_target_url("http://127。0。0。1/", allow_ip_literal=True)
    # IP リテラルの許可はホスト名には及ばない
    with pytest.raises(hs.UnsafeFetchError):
        await hs.validate_target_url("http://localhost/", allow_ip_literal=True)


def test_public_ip_parses_zone_and_rejects_garbage() -> None:
    assert not hs._is_public_ip("fe80::1%eth0")
    assert not hs._is_public_ip("not-an-ip")
    assert not hs._is_public_ip("")


# ---------------- 名前解決 ----------------


@pytest.mark.parametrize(
    ("addresses", "error"),
    [
        (["93.184.216.34"], None),
        (["10.0.0.1"], hs.UnsafeFetchError),
        (["93.184.216.34", "127.0.0.1"], hs.UnsafeFetchError),
        ([], hs.HostResolutionError),
        (OSError("失敗"), hs.HostResolutionError),
    ],
)
async def test_injected_resolver(addresses: Any, error: type[Exception] | None) -> None:
    asked: list[str] = []

    async def resolver(host: str) -> list[str]:
        asked.append(host)
        if isinstance(addresses, Exception):
            raise addresses
        return addresses

    call = hs.validate_target_url("https://Example.com./", resolve_dns=True, resolver=resolver)
    if error is None:
        await call
    else:
        with pytest.raises(error):
            await call
    assert asked == ["example.com"]


async def test_default_resolver_checks_every_address(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def fake(host: str, *_a: object, **_k: object) -> list[tuple[object, ...]]:
        asked.append(host)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))
            for ip in ("93.184.216.34", "192.168.0.1")
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(hs.UnsafeFetchError, match="非公開"):
        await hs.validate_target_url("https://example.com/", resolve_dns=True)
    # .invalid は DNS に問い合わせない
    with pytest.raises(hs.HostResolutionError):
        await hs.validate_target_url("https://example.invalid/", resolve_dns=True)
    assert asked == ["example.com"]


async def test_dns_check_runs_before_the_request_by_default_for_owned_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[httpx.Request] = []
    original = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, content=b"ok")

    async def resolver(_host: str) -> list[str]:
        return ["10.0.0.1"]

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw)
    )
    for fetch in (fetch_feed, fetch_html):
        result = await fetch("https://example.com/", resolver=resolver)
        assert result.error is not None and "非公開" in result.error
        assert sent == []
        async with httpx.AsyncClient() as client:
            # 呼び出し側の client では明示しない限り事前の名前解決をしない
            assert (await fetch("https://example.com/", client=client, resolver=resolver)).content
        sent.clear()


# ---------------- 接続先 IP の検証 (実ソケット) ----------------


async def test_rebinding_is_rejected_on_first_hop_for_domain_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """事前検証では公開 IP、接続時は loopback になるホスト名. 最初のホップでも例外扱いしない."""
    original = socket.getaddrinfo

    def rebind(host: Any, *args: Any, **kw: Any) -> object:
        name = host.decode() if isinstance(host, bytes) else host
        return original("127.0.0.1" if name == "rebind.example.com" else host, *args, **kw)

    async def resolver(_host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(socket, "getaddrinfo", rebind)
    async with _loopback(_reply(b"internal secret")) as (base, requests), httpx.AsyncClient() as c:
        url = base.replace("127.0.0.1", "rebind.example.com")
        with pytest.raises(hs.UnsafeFetchError, match="公開 IP"):
            await hs.bounded_get(
                c,
                url,
                max_bytes=1000,
                allow_initial_ip_literal=True,
                resolve_dns=True,
                resolver=resolver,
            )
        assert len(requests) == 1  # 実際に接続した上で、本文を読む前に拒否している
        ok = await hs.bounded_get(c, base, max_bytes=1000, allow_initial_ip_literal=True)
        assert ok.content == b"internal secret"


class _Stream:
    def __init__(self, address: object) -> None:
        self.address = address

    def get_extra_info(self, name: str) -> object:
        assert name == "server_addr"
        if isinstance(self.address, Exception):
            raise self.address
        return self.address


@pytest.mark.parametrize("address", [None, "/tmp/sock", (), ("10.0.0.1", 80), OSError("切断済み")])
def test_unverifiable_peer_is_rejected(address: object) -> None:
    resp = httpx.Response(200, extensions={"network_stream": _Stream(address)})
    with pytest.raises(hs.UnsafeFetchError):
        hs._verify_peer(resp)


def test_public_peer_is_accepted() -> None:
    stream = _Stream(("93.184.216.34", 443))
    hs._verify_peer(httpx.Response(200, extensions={"network_stream": stream}))


# ---------------- リダイレクト ----------------


def _redirecting_client(
    routes: dict[str, str], seen: list[httpx.Request], **kw: Any
) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        location = routes.get(str(request.url))
        if location is not None:
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, content=b"done")

    kw.setdefault("follow_redirects", True)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw)


@pytest.mark.parametrize(
    "location",
    [
        "http://127.0.0.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://localhost/",
        "https://www.jiji.com/rss",
        "file:///etc/hosts",
        "http://[bad/",
        "http://[::g]/",
    ],
)
async def test_unsafe_redirect_targets_are_never_requested(location: str) -> None:
    """最初の URL で許可した IP リテラルの例外は、リダイレクト先には適用しない."""
    seen: list[httpx.Request] = []
    client = _redirecting_client({"http://127.0.0.1:8000/": location}, seen)
    with pytest.raises((hs.UnsafeFetchError, httpx.RemoteProtocolError)):
        await _get(client, "http://127.0.0.1:8000/", allow_initial_ip_literal=True, blocked=JIJI)
    assert len(seen) == 1


async def test_redirect_to_loopback_is_rejected_on_real_socket() -> None:
    async with _loopback(_reply(b"secret")) as (internal, hits):
        redirect = _reply(b"", f"Location: {internal}/admin", status="302 Found")
        async with _loopback(redirect) as (base, _), httpx.AsyncClient(follow_redirects=True) as c:
            result = await fetch_feed(base, client=c, allow_initial_ip_literal=True)
        assert result.error is not None and result.content is None
        assert hits == []


async def test_redirects_follow_client_setting_and_resolve_relative_urls() -> None:
    routes = {"https://example.com/a": "b", "https://example.com/b": "//example.org/c"}
    seen: list[httpx.Request] = []
    resp = await _get(_redirecting_client(routes, seen), "https://example.com/a")
    assert resp.content == b"done"
    assert str(resp.url) == "https://example.org/c"

    seen.clear()
    client = _redirecting_client(routes, seen, follow_redirects=False)
    assert (await _get(client, "https://example.com/a")).status_code == 302
    assert len(seen) == 1
    client = _redirecting_client(routes, seen, follow_redirects=False)
    resp = await _get(client, "https://example.com/a", follow_redirects=True)
    assert resp.content == b"done"


async def test_redirect_limit() -> None:
    seen: list[httpx.Request] = []
    loop = {"https://example.com/": "https://example.com/"}
    with pytest.raises(httpx.TooManyRedirects):
        await _get(_redirecting_client(loop, seen), "https://example.com/", max_redirects=2)
    assert len(seen) == 3


async def test_credentials_are_dropped_after_leaving_the_origin() -> None:
    seen: list[httpx.Request] = []
    client = _redirecting_client(
        {
            "https://example.com/1": "https://example.com/2",
            "https://example.com/2": "https://example.org/3",
            "https://example.org/3": "https://example.com/4",
        },
        seen,
        headers={"Proxy-Authorization": "p"},
        auth=("user", "pass"),
    )
    await _get(client, "https://example.com/1", headers={"Cookie": "a=b", "X-Keep": "1"})
    assert [
        [n in r.headers for n in ("authorization", "cookie", "proxy-authorization", "x-keep")]
        for r in seen
    ] == [[True] * 4, [True] * 4, [False, False, False, True], [False, False, False, True]]


# ---------------- 上限付き解凍 ----------------


def _raw_deflate(data: bytes) -> bytes:
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    tail = compressor.compress(data)
    return tail + compressor.flush()


ENCODERS: dict[str, tuple[str | None, Callable[[bytes], bytes]]] = {
    "identity": (None, bytes),
    "gzip": ("gzip", gzip.compress),
    "x-gzip": ("X-GZip", gzip.compress),
    "deflate": ("deflate", zlib.compress),
    "raw-deflate": ("deflate", _raw_deflate),
}


@pytest.mark.parametrize("split", [1, 7, 100_000])
@pytest.mark.parametrize("kind", ENCODERS)
@pytest.mark.parametrize("compressible", [True, False])
async def test_size_boundaries(kind: str, split: int, compressible: bool) -> None:
    """0・1・上限-1・上限は全量を返し、上限+1 は拒否または切り詰める."""
    cap = 1000
    header, encode = ENCODERS[kind]
    headers = {"content-encoding": header} if header else {}
    source = b"a" * (cap + 1) if compressible else random.Random(0).randbytes(cap + 1)
    for size in (0, 1, cap - 1, cap, cap + 1):
        wire = encode(source[:size])
        chunks = [wire[i : i + split] for i in range(0, len(wire), split)]
        if size <= cap:
            resp = await _get(_streaming_client(chunks, headers), max_bytes=cap)
            assert (resp.content, resp.truncated) == (source[:size], False)
        else:
            with pytest.raises(hs.UnsafeFetchError, match="上限"):
                await _get(_streaming_client(chunks, headers), max_bytes=cap)
        resp = await _get(_streaming_client(chunks, headers), max_bytes=cap, truncate_on_limit=True)
        assert (resp.content, resp.truncated) == (source[:size][:cap], size > cap)


async def test_consumed_mock_response_respects_limit() -> None:
    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=b"x" * 11))
        )

    assert (await _get(client(), max_bytes=11)).content == b"x" * 11
    with pytest.raises(hs.UnsafeFetchError):
        await _get(client(), max_bytes=10)
    resp = await _get(client(), max_bytes=10, truncate_on_limit=True)
    assert resp.truncated and len(resp.content) == 10


@pytest.mark.parametrize(
    "encoding", ["gzip, gzip", "deflate, gzip", "identity, gzip", "br", "zstd"]
)
async def test_unsupported_encodings_are_rejected_without_reading(encoding: str) -> None:
    read: list[bool] = []

    async def body() -> AsyncIterator[bytes]:
        read.append(True)
        yield b"x"

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body(), headers={"content-encoding": encoding})

    with pytest.raises(hs.UnsafeFetchError, match="Content-Encoding"):
        await _get(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert read == []


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
async def test_truncated_and_corrupt_streams(encoding: str) -> None:
    headers = {"content-encoding": encoding}
    data = random.Random(1).randbytes(500)
    wire = gzip.compress(data) if encoding == "gzip" else zlib.compress(data)
    with pytest.raises(hs.UnsafeFetchError, match="途中"):
        await _get(_streaming_client([wire[:-6]], headers))
    resp = await _get(_streaming_client([wire[:-6]], headers), truncate_on_limit=True)
    assert resp.truncated and data.startswith(resp.content)
    with pytest.raises(hs.UnsafeFetchError, match="壊れて"):
        await _get(_streaming_client([b"\xff" * 50], headers))
    # 本文が 1 バイトも無い応答は空として扱い、終端後の余分なデータは無視する
    assert (await _get(_streaming_client([], headers))).content == b""
    assert (await _get(_streaming_client([wire, b"junk" * 9], headers))).content == data


async def test_compressed_wire_size_is_limited() -> None:
    """解凍しても何も出てこない圧縮データを送り続ける応答を打ち切る."""
    compressor = zlib.compressobj(wbits=31)
    empty_blocks = [compressor.compress(b"")]
    empty_blocks += [b"\x00\x00\x00\xff\xff" * 4000] * 5
    headers = {"content-encoding": "gzip"}
    with pytest.raises(hs.UnsafeFetchError, match="圧縮された応答"):
        await _get(_streaming_client(empty_blocks, headers))
    resp = await _get(_streaming_client(empty_blocks, headers), truncate_on_limit=True)
    assert (resp.content, resp.truncated) == (b"", True)


def test_decompressor_never_requests_unlimited_output() -> None:
    decomp = hs._BoundedDecompressor("gzip", 10)
    decomp.feed(gzip.compress(b"a" * 100))
    assert decomp.exceeded and len(decomp.out) == 11
    with pytest.raises(hs.UnsafeFetchError):
        decomp.feed(b"more")

    source = inspect.getsource(hs)
    assert ".flush(" not in source
    # assert 文は python -O で消えるため、安全性の判定に使わない
    assert not any(isinstance(node, ast.Assert) for node in ast.walk(ast.parse(source)))


def _bomb(mib: int) -> bytes:
    compressor = zlib.compressobj(9, wbits=31)
    block = bytes(MIB)
    parts = [compressor.compress(block) for _ in range(mib)]
    return b"".join([*parts, compressor.flush()])


async def _peak_memory(wire: bytes, *headers: str) -> tuple[int, str | None]:
    """実ソケットで 1 回取得したときの最大メモリ使用量 (バイト) とエラー内容を返す."""
    async with httpx.AsyncClient() as client:
        # 初回だけ発生する import やキャッシュの確保を計測から除く
        async with _loopback(_reply(b"ok")) as (base, _):
            assert (await fetch_feed(base, client=client, allow_initial_ip_literal=True)).content
        async with _loopback(_reply(wire, *headers)) as (base, requests):
            tracemalloc.start()
            try:
                result = await fetch_feed(base, client=client, allow_initial_ip_literal=True)
                peak = tracemalloc.get_traced_memory()[1]
            finally:
                tracemalloc.stop()
            assert len(requests) == 1
    return peak, result.error


async def test_single_layer_bomb_uses_bounded_memory() -> None:
    """実ソケット経由の単層 200 MiB は、上限の 3 倍未満のメモリで打ち切る."""
    peak, error = await _peak_memory(_bomb(200), "Content-Encoding: gzip")
    assert error is not None and "上限" in error
    assert peak < hs.MAX_FEED_BYTES * 3


async def test_double_layer_bomb_is_rejected_before_body() -> None:
    """実ソケット経由の二重圧縮 (約 500 B → 200 MiB) は、本文を読む前に拒否する."""
    wire = gzip.compress(_bomb(200))
    assert len(wire) < 2000
    # asyncio の受信バッファ (256 KiB) は応答の内容に関係なく確保されるため、同じ長さの
    # 無害な応答との差で「解凍に使ったメモリ」を測る
    baseline, error = await _peak_memory(b"x" * len(wire))
    assert error is None
    peak, error = await _peak_memory(wire, "Content-Encoding: gzip, gzip")
    assert error is not None and "多重" in error
    assert peak - baseline < 0.1 * MIB


# ---------------- 時間制限・応答 ----------------


async def test_slow_drip_hits_total_timeout_on_real_socket() -> None:
    async def drip(writer: asyncio.StreamWriter) -> None:
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
        for _ in range(500):
            writer.write(b"x")
            await writer.drain()
            await asyncio.sleep(0.02)

    async with _loopback(drip) as (base, _), httpx.AsyncClient(timeout=5) as client:
        with pytest.raises(httpx.ReadTimeout, match="合計"):
            await hs.bounded_get(
                client, base, max_bytes=MIB, total_timeout=0.3, allow_initial_ip_literal=True
            )


async def test_error_body_is_not_read_and_text_falls_back() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["accept-encoding"] == "gzip, deflate"
        return httpx.Response(404, content=b"x" * 5000, headers={"content-encoding": "br"})

    resp = await _get(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (resp.status_code, resp.content) == (404, b"")

    def build(content: bytes, encoding: str) -> hs.BoundedResponse:
        return hs.BoundedResponse(200, httpx.Headers(), content, httpx.URL(""), encoding)

    assert build("あ".encode("shift_jis"), "shift_jis").text == "あ"
    assert build(b"\xff", "utf-8").text == "\ufffd"
    assert build("あ".encode(), "hex").text == "あ"  # 文字コードではない codec 名
    assert build(b'{"a": 1}', "utf-8").json() == {"a": 1}
    with pytest.raises(ValueError):
        build(b"<html>", "utf-8").json()


# ---------------- robots.txt ----------------


async def test_oversized_robots_keeps_complete_rules_only() -> None:
    """512 KiB で切れても先頭の Disallow は守り、切れた行を別の規則として解釈しない."""
    head = b"User-agent: *\nDisallow: /private\n"
    cut = b"Disallow: /"  # この直後で上限に達する
    filler = b"#" * (hs.MAX_ROBOTS_BYTES - len(head) - len(cut) - 1) + b"\n"
    body = head + filler + cut + b"zzz\nDisallow: /late\n" + b"#" * 1000
    for headers, wire in (((), body), (("Content-Encoding: gzip",), gzip.compress(body))):
        async with _loopback(_reply(wire, *headers)) as (base, requests), httpx.AsyncClient() as c:
            robots = RobotsCache()
            assert not await robots.is_allowed(f"{base}/private", c, allow_initial_ip_literal=True)
            assert await robots.is_allowed(f"{base}/public", c, allow_initial_ip_literal=True)
            assert len(requests) == 1
            assert USER_AGENT.encode() in requests[0]


async def test_robots_cache_is_separated_by_scheme_and_rejects_other_schemes() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        rule = "/" if request.url.scheme == "http" else "/none"
        return httpx.Response(200, text=f"User-agent: *\nDisallow: {rule}\n")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        robots = RobotsCache()
        assert not await robots.is_allowed("http://example.com/a?x=1#y", client)
        assert await robots.is_allowed("https://EXAMPLE.com:443/a", client)
        assert await robots.is_allowed("https://example.com/b", client)
        assert not await robots.is_allowed("ftp://example.com/a", client)
        # 正規化すると 127.0.0.1 になる偽装表記では、robots.txt も取得しない
        await robots.is_allowed("http://127。0。0。1/x", client, allow_initial_ip_literal=True)
    assert seen == ["http://example.com/robots.txt", "https://example.com/robots.txt"]
