import asyncio

from app.config import AppConfig
from app.sip import SIPUserAgent, SIPTCPTransport


def test_tcp_config_and_register():
    cfg = AppConfig()
    cfg.sip.transport = "TCP"
    cfg.validate()
    ua = SIPUserAgent(cfg.sip, None)
    wire = ua.build_register()
    assert b"SIP/2.0/TCP " in wire
    assert b";transport=tcp>" in wire


def test_tcp_stream_framing():
    async def run():
        cfg = AppConfig()
        cfg.sip.transport = "tcp"
        ua = SIPUserAgent(cfg.sip, None)
        messages = []
        ua.datagram_received = lambda data, addr: messages.append(data)
        first = b"SIP/2.0 200 OK\r\nContent-Length: 3\r\n\r\nabc"
        second = b"SIP/2.0 200 OK\r\nContent-Length: 0\r\n\r\n"
        async def server(reader, writer):
            writer.write(first[:15])
            await writer.drain()
            await asyncio.sleep(0.01)
            writer.write(first[15:] + second)
            await writer.drain()
            writer.close()
        listener = await asyncio.start_server(server, "127.0.0.1", 0)
        async with listener:
            ua.server = listener.sockets[0].getsockname()
            ua.transport = SIPTCPTransport(ua)
            await ua.transport.connect()
            await asyncio.wait_for(ua.transport.task, 2)
            assert messages == [first, second]
            ua.transport.close()
    asyncio.run(run())
