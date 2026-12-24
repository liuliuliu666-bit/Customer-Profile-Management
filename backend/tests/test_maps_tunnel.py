"""验证 BOND 街景隧道的站点隔离和目标限制，不连接外部网站。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
import os

from backend.app.services.browser_session import BrowserSession
from deploy.maps_tunnel import destination


class MapsTunnelTests(IsolatedAsyncioTestCase):
    def test_destination(self):
        for host in (b"www.google.com", b"maps.googleapis.com", b"streetviewpixels-pa.googleapis.com"):
            self.assertEqual(destination(b"CONNECT " + host + b":443 HTTP/1.1"), host)
        for host in (b"www.google.com.invalid", b"fakegoogle.com", b"127.0.0.1",
                     b"smarty.com", b"opencorporates.com", b"google.com@localhost"):
            self.assertIsNone(destination(b"CONNECT " + host + b":443 HTTP/1.1"))
        self.assertIsNone(destination(b"CONNECT www.google.com:22 HTTP/1.1"))

    async def test_only_maps_uses_authenticated_context(self):
        session = BrowserSession()
        session._context = AsyncMock()
        session._browser = AsyncMock()
        with TemporaryDirectory() as folder:
            path = Path(folder) / "token"
            with patch.dict(os.environ, BOND_MAPS_TUNNEL_TOKEN_FILE=str(path)):
                with self.assertRaises(FileNotFoundError):
                    await session._new_page("google_maps")
                session._context.new_page.assert_not_called()
                path.write_text("x" * 64)
                for domain in ("smarty", "opencorporates"):
                    self.assertIs(await session._new_page(domain), session._context.new_page.return_value)
                session._browser.new_context.assert_not_called()
                for _ in range(2):
                    await session._new_page("google_maps")
                session._browser.new_context.assert_awaited_once()
                proxy = session._browser.new_context.call_args.kwargs["proxy"]
                self.assertEqual(proxy["server"], "http://127.0.0.1:18973")
                self.assertEqual(proxy["password"], "x" * 64)
                session._context_closed(session._context)
                self.assertIsNone(session._maps_context)

    async def test_default_uses_original_context(self):
        session = BrowserSession()
        session._context = AsyncMock()
        with patch.dict(os.environ, BOND_MAPS_TUNNEL_TOKEN_FILE=""):
            await session._new_page("google_maps")
        session._context.new_page.assert_awaited_once()
