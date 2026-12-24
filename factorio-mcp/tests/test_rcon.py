"""RconClient drops its connection whenever a reply may have been read only in part."""

import asyncio
import struct

import pytest

from factorio_mcp.rcon import RconClient, RconError, encode_packet


async def _read_cmd(r: asyncio.StreamReader) -> int:
    (n,) = struct.unpack("<i", await r.readexactly(4))
    data = await r.readexactly(n)
    return struct.unpack("<i", data[:4])[0]


async def test_caller_cancel_mid_reply_drops_connection():
    async def handler(r, w):
        w.write(encode_packet(await _read_cmd(r), 2, ""))  # auth ok
        pkt = encode_packet(await _read_cmd(r), 0, "hello")
        w.write(pkt[:4])  # header only; the body comes after the caller gave up
        await w.drain()
        await asyncio.sleep(0.5)
        w.write(pkt[4:])
        await w.drain()
        await asyncio.sleep(2)

    async def handler2(r, w):
        w.write(encode_packet(await _read_cmd(r), 2, ""))
        w.write(encode_packet(await _read_cmd(r), 0, "world"))
        await w.drain()
        await asyncio.sleep(2)

    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    c = RconClient("127.0.0.1", port, "pw", 3.0)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(c.exec("a"), 0.2)
    assert not c.connected  # half-read stream must not be reused
    srv.close()
    srv2 = await asyncio.start_server(handler2, "127.0.0.1", 0)
    c.port = srv2.sockets[0].getsockname()[1]
    assert await c.exec("b") == "world"
    c.close()
    srv2.close()


async def test_malformed_packet_drops_connection_and_counts_as_sent():
    async def handler(r, w):
        w.write(encode_packet(await _read_cmd(r), 2, ""))
        await _read_cmd(r)
        w.write(struct.pack("<i", 2) + b"\x00\x00")  # size below the RCON minimum
        await w.drain()
        await asyncio.sleep(2)

    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    c = RconClient("127.0.0.1", srv.sockets[0].getsockname()[1], "pw", 3.0)
    with pytest.raises(RconError) as ei:
        await c.exec("a")
    assert ei.value.sent  # the command reached the server: callers must not blindly resend it
    assert not c.connected
    srv.close()
