"""合成页面验证人工接管边界，不启动真实站点或保存画面。"""
import asyncio
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from backend.app.services import verification_view as view


class ViewTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.page = SimpleNamespace(url="https://opencorporates.com/companies", is_closed=lambda: False,
                                    mouse=AsyncMock(), keyboard=AsyncMock(), viewport_size=dict(width=900, height=600),
                                    screenshot=AsyncMock(return_value=b"image"))
        self.session = SimpleNamespace(challenge_target=("3:4", "opencorporates", self.page), view_command=7,
                                       _domain_locks={"opencorporates": asyncio.Lock()})

    async def test_only_selected_tab_accepts_clicks_and_frames(self):
        result = await view.interact(self.session, 7, "3:4", {"type": "frame"})
        self.assertEqual(result["image"], "aW1hZ2U=")
        click = dict(type="click", x=.25, y=.5)
        await view.interact(self.session, 7, "3:4", click)
        self.page.mouse.click.assert_awaited_once_with(225, 300)
        for cmd, target in [(6, "3:4"), (7, "4:5")]:
            self.assertIn("error", await view.interact(self.session, cmd, target, click))
        self.page.url = "https://opencorporates.com.invalid/"
        self.assertIn("error", await view.interact(self.session, 7, "3:4", click))
        self.assertEqual(self.page.mouse.click.await_count, 1)

    async def test_matching_result_frame_reports_ready_only_after_login(self):
        self.page.url = self.session.challenge_url = "https://opencorporates.com/companies?q=sample"
        body = SimpleNamespace(inner_text=AsyncMock(return_value="Found 0 companies"))
        self.page.locator = lambda _: body
        self.assertTrue((await view.interact(self.session, 7, "3:4", {"type": "frame"}))["result_ready"])
        body.inner_text.return_value = "Found 0 companies\nVerify and continue"
        self.assertFalse((await view.interact(self.session, 7, "3:4", {"type": "frame"}))["result_ready"])

    async def test_only_recaptcha_challenge_can_be_shown_off_site(self):
        self.page.url = "https://www.google.com/recaptcha/challengepage?example=1"
        result = await view.interact(self.session, 7, "3:4", {"type": "frame"})
        self.assertEqual(result["host"], "www.google.com")
        for site in ("https://www.google.com/", "https://www.google.com/recaptcha/challengepage2",
                     "http://www.google.com/recaptcha/challengepage"):
            self.page.url = site
            self.assertIn("error", await view.interact(self.session, 7, "3:4", {"type": "frame"}))

    async def test_drop_frame_after_navigation(self):
        async def redirect(**kwargs):
            self.page.url = "https://example.org"
            return b"hidden"
        self.page.screenshot.side_effect = redirect
        self.assertIn("error", await view.interact(self.session, 7, "3:4", {"type": "frame"}))

    def test_no_arbitrary_commands(self):
        for event in [None, {}, {"type": "goto"}, {"type": "key", "key": "Control+l"},
                      {"type": "text", "text": "x\n"}, {"type": "click", "x": -1, "y": .5},
                      {"type": "click", "x": True, "y": 0}, {"type": "scroll", "dy": 900}]:
            self.assertFalse(view.valid_event(event))
