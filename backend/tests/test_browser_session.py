"""浏览器会话登录、验证码、限流和街景图占比判定。"""
from io import BytesIO
from unittest import TestCase
from unittest.mock import patch
from contextlib import asynccontextmanager
import asyncio
import json
import os
from pathlib import Path

from PIL import Image, ImageDraw

from backend.app.services import browser_evidence, subject_verification
from backend.app.services.browser_session import BrowserSession, challenge_state, prepare_page


class FakeLocator:
    def __init__(self, text):
        self.text = text

    async def inner_text(self, **_):
        return self.text


class FakePage:
    def __init__(self, url="", title="", body=""):
        self.url, self._title, self.body = url, title, body

    def locator(self, selector):
        assert selector == "body"
        return FakeLocator(self.body)

    async def wait_for_timeout(self, _):
        return None


    async def title(self):
        return self._title

    async def goto(self, url, **_):
        self.url = url

    def get_by_role(self, *_args, **_kwargs):
        class Hidden:
            @property
            def first(self):
                return self

            async def is_visible(self, **_):
                return False

            async def count(self):
                return 0

            async def click(self, **_):
                return None

        return Hidden()


class ConsentPage(FakePage):
    def __init__(self):
        super().__init__(url="https://example.test/", body="Accept All Verify you are human")
        self.clicked = False

    async def wait_for_load_state(self, *_args, **_kwargs):
        pass

    async def wait_for_timeout(self, *_args, **_kwargs):
        pass

    def get_by_role(self, *_args, **_kwargs):
        return self

    @property
    def first(self):
        return self

    async def is_visible(self, **_):
        return not self.clicked

    async def click(self, **_):
        self.clicked = True
        self.body = "Results: 1"


class AsyncLocator:
    def __init__(self, page, kind):
        self.page, self.kind = page, kind
        self.first = self

    async def is_visible(self, **_):
        return getattr(self.page, "entry_visible", True) if self.kind == "entry" else True

    async def count(self):
        return 1

    def nth(self, _index):
        return self

    async def click(self, **_):
        if self.kind == "entry" and getattr(self.page, "entry_visible", True):
            self.page.url = ("https://www.google.com/maps/@34.1,-118.2,3a,75y,30h,90t/"
                             "data=!4m1!1e1!3m1!1sSAMPLE")

    async def input_value(self):
        return self.page.current_value

    async def fill(self, value):
        self.page.current_value = value

    async def press(self, key):
        assert key == "Enter"
        self.page.body = self.page.officer_body if "/officers" in self.page.url else self.page.company_body

    async def inner_text(self, **_):
        return self.page.body

    async def screenshot(self, **_):
        return await self.page.screenshot()


class SearchPage(FakePage):
    def __init__(self, company_body="1 Company", officer_body="2 Officers"):
        super().__init__(body="")
        self.current_value = ""
        self.keyboard = self
        self.shot_urls = []
        self.company_body, self.officer_body = company_body, officer_body
        self.company_status = "Active"

    async def goto(self, url, **_):
        self.url = url
        if "/officers?" in url:
            self.body = self.officer_body
        elif "/companies/" in url and url.rstrip("/").endswith("/officers"):
            self.body = "Officers\nAVERY SAMPLE Director"
        elif "/officers" in url and "/officers/" in url:
            self.body = "Officer\nAVERY SAMPLE\nCompanies\nSAMPLE LLC Director"
        elif "/companies/" in url:
            self.body = ("SAMPLE LLC\nCompany Number 123\nStatus Active\n"
                         "Jurisdiction California\nCompany Type LLC\nIncorporation Date 01 Jan 2020")

    async def type(self, _value, **_):
        pass

    async def screenshot(self, **_):
        self.shot_urls.append(self.url)
        output = BytesIO()
        Image.new("RGB", (300, 200), "white").save(output, "PNG")
        return output.getvalue()

    async def wait_for_function(self, _script, *, arg=None, **_):
        needles = arg or ()
        if not any(item in self.body for item in needles):
            raise RuntimeError("result timeout")

    async def evaluate(self, script, _arg=None):
        if "companies|officers" in script:
            return {"x": 10, "y": 50, "width": 900, "height": 500}
        if "anchor.href" in script:
            return [{"text": "SAMPLE LLC RESULT", "url":
                     "https://opencorporates.com/officers/us_ca_person" if "/officers" in self.url
                     else "https://opencorporates.com/companies/us_ca/123"}]
        if "legal_name: heading" in script:
            return {
                "legal_name": "SAMPLE LLC", "company_number": "123",
                "incorporation_date": "01 Jan 2020", "jurisdiction": "California",
                "company_type": "LLC", "status_raw": self.company_status, "last_change": "01 Nov 2026",
                "agent_name": "AVERY SAMPLE",
                "missing_labels": [], "required_labels": {
                    "legal_name": True, "company_number": True, "incorporation_date": True,
                    "jurisdiction": True, "company_type": True, "status": True,
                    "last_change": True, "officers_entry": True,
                },
                "detail_rect": {"x": 10, "y": 70, "width": 900, "height": 500},
                "status_rect": {"x": 10, "y": 70, "width": 300, "height": 120},
                "page_text": self.body,
            }
        if "a.pathname.split" in script:
            return [self.current_value or "AVERY SAMPLE"]
        if "officer-name" in script:
            return {"name": self.current_value or "AVERY SAMPLE", "page_text": self.body,
                    "rows": [{"text": "SAMPLE LLC Director 01 Jan 2020",
                              "url": "https://opencorporates.com/companies/us_ca/123"}],
                    "rect": {"x": 10, "y": 70, "width": 900, "height": 500}}
        if ".company-row" in script:
            return ["SAMPLE RESULT"]
        if "getBoundingClientRect" in script:
            return {"x": 10, "y": 70, "width": 900, "height": 300}
        if "officer-row" in script:
            return ["AVERY SAMPLE Director 01 Jan 2020"]
        return []

    def locator(self, selector):
        return AsyncLocator(self, "body" if selector == "body" else "input")


class MapPage(SearchPage):
    def __init__(self):
        super().__init__()
        self.url = "https://www.google.com/maps/@34.1,-118.2,17z"
        self.body = "100 SAMPLE ST SAMPLE CITY CA 90000"
        self.entry_visible = True
        self.screenshot_count = 0
        self.mouse = self

    async def goto(self, url, **_):
        self.url = "https://www.google.com/maps/@34.1,-118.2,17z" if "/search/" in url else url
        self.body = "100 SAMPLE ST SAMPLE CITY CA 90000"

    async def wait_for_function(self, _script, *, arg=None, **_):
        if arg and not any(item in self.body for item in arg):
            raise RuntimeError("wait timeout")

    async def screenshot(self, **_):
        self.screenshot_count += 1
        output = BytesIO()
        shade = 255 if self.screenshot_count % 2 else 220
        Image.new("RGB", (300, 200), (shade, shade, shade)).save(output, "PNG")
        return output.getvalue()

    async def move(self, *_args, **_kwargs):
        pass

    async def down(self):
        pass

    async def up(self):
        pass

    async def click(self, *_args, **_kwargs):
        pass

    async def evaluate(self, script, _arg=None):
        if "companies|officers" in script:
            return super().evaluate(script)
        return []

    def locator(self, selector):
        if "data-bond-panorama" in selector:
            return AsyncLocator(self, "panorama")
        if "streetviewpixels" in selector or "aria-label" in selector:
            return AsyncLocator(self, "entry")
        return super().locator(selector)

    async def wait_for_timeout(self, _timeout):
        pass


class PanoramaPage(MapPage):
    def __init__(self):
        super().__init__()
        self.static = False
        self.entry_visible = True

    async def goto(self, url, **_):
        self.url = url if "@" in url else "https://www.google.com/maps/@34.1,-118.2,17z"

    async def evaluate(self, script, _arg=None):
        if "canvas" in script and "aria-label" in script:
            return {"x": 0, "y": 0, "width": 1200, "height": 700}
        return await super().evaluate(script)

    async def screenshot(self, **_):
        if self.static:
            output = BytesIO()
            Image.new("RGB", (300, 200), "white").save(output, "PNG")
            return output.getvalue()
        return await super().screenshot(**{})


class NoImageryPage(PanoramaPage):
    def __init__(self):
        super().__init__()
        self.body += "\nここにはストリートビュー画像がありません。"


class AgentFallbackPage(SearchPage):
    def __init__(self):
        super().__init__(officer_body="0 Officers found")

    async def goto(self, url, **kwargs):
        if "/officers?" in url and "Imani+TYEANA+Bray" in url:
            self.url = url
            self.body = "1 Officer found"
            self.current_value = "Imani TYEANA Bray"
            return
        await super().goto(url, **kwargs)


class MissingOfficersPage(SearchPage):
    async def goto(self, url, **kwargs):
        await super().goto(url, **kwargs)
        if "/companies/" in url and url.rstrip("/").endswith("/officers"):
            self.body = "OpenCorporates"


class WrongOfficersPage(SearchPage):
    async def goto(self, url, **kwargs):
        await super().goto(url, **kwargs)
        if "/companies/" in url and url.rstrip("/").endswith("/officers"):
            self.url = "https://opencorporates.com/companies/us_ca/999/officers"


class MismatchMapPage(MapPage):
    async def goto(self, url, **_):
        await super().goto(url)
        self.body = "200 OTHER ST OTHER CITY CA 90001"


class DefaultMapPage(MapPage):
    async def goto(self, url, **_):
        self.url = "https://www.google.com/maps"
        self.body = "100 SAMPLE ST SAMPLE CITY CA 90000"


class SmartyInput(AsyncLocator):
    async def fill(self, value):
        self.page.input_value = value

    async def click(self, **_):
        if self.kind == "submit":
            self.page.submit_clicked = True
            self.page.body = "Results: 1 SMARTY PRODUCTS USED DPV=Y RDI=Commercial"


class SmartyPage(FakePage):
    def __init__(self):
        super().__init__(body="Type address here")
        self.keyboard = self
        self.input_value = ""
        self.submit_clicked = False
        self.raw = json.dumps([{
            "delivery_line_1": "100 SAMPLE ST", "last_line": "SAMPLE CITY, CA 90000",
            "components": {"city_name": "SAMPLE CITY", "state_abbreviation": "CA", "zipcode": "90000"},
            "analysis": {"dpv_match_code": "Y", "active": "Y", "dpv_vacant": "N",
                         "dpv_footnotes": "A", "dpv_cmra": "N"},
            "metadata": {"rdi": "Commercial", "record_type": "S", "precision": "ROOFTOP"},
        }])

    async def type(self, value, **_):
        self.input_value += value

    async def wait_for_function(self, _script, *, arg=None, **_):
        if arg and not any(item in self.body for item in arg):
            raise RuntimeError("result timeout")

    async def wait_for_timeout(self, _timeout):
        pass

    async def evaluate(self, script, _arg=None):
        if "startsWith('{')" in script:
            return self.raw
        if "startsWith('Results:')" in script:
            return {"x": 10, "y": 10, "width": 600, "height": 300}
        if "\"rdi\"" in script:
            return {"x": 620, "y": 10, "width": 250, "height": 100}
        return []

    async def screenshot(self, **kwargs):
        output = BytesIO()
        Image.new("RGB", (500, 300), "white").save(output, "PNG")
        return output.getvalue()

    def locator(self, selector):
        if selector == "body":
            return AsyncLocator(self, "body")
        if "aria-describedby" in selector:
            return SmartyInput(self, "input")
        if "View Results" in selector:
            return SmartyInput(self, "submit")
        return AsyncLocator(self, "other")


class BrowserProxyTest(TestCase):
    def test_proxy_is_direct_by_default(self):
        from backend.app.services import browser_session
        with patch.dict(os.environ, {"BOND_BROWSER_PROXY": "",
                                     "BOND_BROWSER_USE_SYSTEM_PROXY": "0"}):
            self.assertEqual(browser_session.proxy_server(), "")

    def test_configured_or_explicit_system_proxy_is_used(self):
        from backend.app.services import browser_session
        with patch.dict(os.environ, {"BOND_BROWSER_PROXY": "http://127.0.0.1:9000"}):
            self.assertEqual(browser_session.proxy_server(), "http://127.0.0.1:9000")
        with patch.dict(os.environ, {"BOND_BROWSER_PROXY": "",
                                     "BOND_BROWSER_USE_SYSTEM_PROXY": "1"}), \
                patch.object(browser_session, "getproxies", return_value={"https": "http://p:1"}):
            self.assertEqual(browser_session.proxy_server(), "http://p:1")


class VerifyPage:
    def __init__(self):
        self.verified = False
        self.url = "https://opencorporates.com/companies?q=x"

    async def title(self):
        return "Verify your browser" if not self.verified else "OpenCorporates"

    async def wait_for_timeout(self, _):
        return None

    class Body:
        def __init__(self, page):
            self.page = page

        async def inner_text(self, **_):
            return ("We couldn't confirm your browser. Verify and continue."
                    if not self.page.verified else "Found 0 companies")

    class Link:
        def __init__(self, page):
            self.page = page

        async def is_visible(self, **_):
            return not self.page.verified

        async def click(self, **_):
            self.page.verified = True

        @property
        def first(self):
            return self

    def locator(self, selector):
        return self.Body(self) if selector == "body" else self.Link(self)


class OpenCorporatesVerifyTest(TestCase):
    def test_verify_page_waits_for_operator_before_search_continues(self):
        page = VerifyPage()
        with self.assertRaises(browser_evidence.NeedsHuman):
            asyncio.run(browser_evidence._wait_opencorporates_result(page, timeout=1000))
        self.assertFalse(page.verified)
        page.verified = True
        body = asyncio.run(browser_evidence._wait_opencorporates_result(page, timeout=1000))
        self.assertTrue(page.verified)
        self.assertIn("0 companies", body)

    def test_human_pause_uses_bounded_random_wait(self):
        class PausePage:
            def __init__(self):
                self.waits = []

            async def wait_for_timeout(self, value):
                self.waits.append(value)

        page = PausePage()
        with patch("backend.app.services.browser_session.random.uniform", return_value=3.25):
            asyncio.run(browser_evidence.human_pause(page))
        self.assertEqual(page.waits, [3250])


class BrowserChallengeTest(TestCase):
    def test_cookie_overlay_is_dismissed_before_challenge_detection(self):
        page = ConsentPage()
        asyncio.run(prepare_page(page))
        self.assertTrue(page.clicked)
        self.assertEqual(asyncio.run(challenge_state(page))[0], "running")

    def test_browser_defaults_to_headless_and_can_be_forced_visible(self):
        with patch.dict(os.environ, {"BOND_BROWSER_HEADLESS": "1"}):
            self.assertTrue(BrowserSession().headless)
        with patch.dict(os.environ, {"BOND_BROWSER_HEADLESS": "0"}):
            self.assertFalse(BrowserSession().headless)

    def test_resume_returns_visible_challenge_session_to_headless(self):
        session = BrowserSession()
        session.headless = False

        class Context:
            async def close(self):
                pass

        session._context = Context()

        async def restart():
            session._context = Context()

        session._start_context = restart
        with patch.object(session, "run", side_effect=lambda coroutine: asyncio.run(coroutine)):
            session.resume()
        self.assertTrue(session.headless)

    def test_captcha_rate_limit_and_login_are_human_takeover(self):
        for page in (
            FakePage("https://example.test/", body="Verify you are human"),
            FakePage("https://example.test/", body="Too many requests"),
            FakePage("https://example.test/login"),
            FakePage("https://example.test/", body="Sign in to continue"),
        ):
            self.assertEqual(asyncio.run(challenge_state(page))[0], "needs_login")

    def test_queue_full_cannot_verify_or_trigger_login(self):
        page = FakePage("https://opencorporates.com/", "Checking your browser",
                        "This website is under heavy load (queue full)")
        page.is_closed = lambda: False
        async def focus():
            pass
        page.bring_to_front = focus
        with self.assertRaises(browser_evidence.SiteBusy):
            asyncio.run(browser_evidence._check_challenge(page))
        session = BrowserSession()
        session.challenge_target = ("1:2", "opencorporates", page)
        result = asyncio.run(session._verify_challenge("1:2"))
        self.assertEqual(result["status"], "blocked")
        self.assertIn("繁忙", result["reason"])

    def test_smarty_vpn_page_is_network_not_login(self):
        page = FakePage("https://www.smarty.com/products/single-address",
                        body="Your network looks like a VPN. Verify you are human")
        self.assertEqual(asyncio.run(challenge_state(page))[0], "needs_network")

    def test_normal_result_stays_running(self):
        self.assertEqual(asyncio.run(challenge_state(FakePage("https://example.test/", body="Results: 1"))),
                         ("running", None))

    def test_opencorporates_detail_links_require_entity_depth(self):
        search = "https://opencorporates.com/companies?q=SAMPLE"
        self.assertFalse(browser_evidence._is_detail_link(
            "https://opencorporates.com/companies/us_ca", search))
        self.assertTrue(browser_evidence._is_detail_link(
            "https://opencorporates.com/companies/us_ca/123", search))
        officer_search = "https://opencorporates.com/officers?q=AVERY"
        self.assertTrue(browser_evidence._is_detail_link(
            "https://opencorporates.com/officers/123", officer_search))
        self.assertFalse(browser_evidence._is_detail_link(
            "https://opencorporates.com/companies/us_ca/123", officer_search))
        source = Path(browser_evidence.__file__).read_text(encoding="utf-8")
        self.assertIn(r"/^\/officers(?:\/|$)/", source)
        self.assertTrue(browser_evidence.company_name_matches(
            "Sample LLC (California, 100 Sample St)", "SAMPLE LLC"))
        self.assertFalse(browser_evidence.company_name_matches(
            "Other LLC (California, 100 Sample St)", "SAMPLE LLC"))

    def test_opening_anonymous_site_does_not_default_to_needs_login(self):
        session = BrowserSession()
        session.headless = False
        session._context = object()
        session.takeover.set()
        page = FakePage(body="Type address here")

        @asynccontextmanager
        async def context(_domain):
            yield page

        session.page = context
        result = asyncio.run(session._open_login("smarty"))
        self.assertEqual(result["status"], "succeeded")
        self.assertFalse(session.takeover.is_set())

    def test_opening_challenge_site_requests_human(self):
        session = BrowserSession()
        session.headless = False
        session._context = object()
        page = FakePage(body="Verify and continue")

        @asynccontextmanager
        async def context(_domain):
            yield page

        session.page = context
        result = asyncio.run(session._open_login("opencorporates"))
        self.assertEqual(result["status"], "needs_login")
        self.assertTrue(session.takeover.is_set())

    def test_building_occupancy_prefers_edges(self):
        plain, buildings = BytesIO(), BytesIO()
        Image.new("RGB", (500, 350), "#ccd6df").save(plain, "PNG")
        image = Image.new("RGB", (500, 350), "#ccd6df")
        draw = ImageDraw.Draw(image)
        for left in range(80, 440, 45):
            draw.rectangle((left, 80, left + 28, 280), outline="#111111", width=4)
            for top in range(100, 270, 35):
                draw.rectangle((left + 7, top, left + 21, top + 18), outline="#111111", width=2)
        image.save(buildings, "PNG")
        self.assertGreater(browser_evidence.building_occupancy(buildings.getvalue()),
                           browser_evidence.building_occupancy(plain.getvalue()))

    def test_officers_redirect_to_companies_never_saves_company_image(self):
        class RedirectPage(SearchPage):
            async def goto(self, url, **kwargs):
                self.url = "https://opencorporates.com/companies?q=AVERY+SAMPLE"
                self.body = "Found 1 company"

        page = RedirectPage()
        result = asyncio.run(browser_evidence.capture_opencorporates_officer(page, "AVERY SAMPLE"))
        self.assertEqual(result.status, "failed")
        self.assertIn("Officers", result.reason)
        self.assertIsNone(result.image)
        self.assertEqual(page.shot_urls, [])

    def test_duplicate_officer_names_need_review_but_single_company_is_valid(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        result = asyncio.run(browser_evidence.capture_opencorporates(SearchPage(), address, "AVERY SAMPLE"))
        self.assertEqual(result["opencorporates_company"].status, "succeeded",
                         result["opencorporates_company"].reason)
        self.assertEqual(result["opencorporates_company"].metadata["result_count"], 1)
        self.assertEqual(result["opencorporates_officer"].status, "needs_review")
        self.assertEqual(result["opencorporates_officer"].metadata["result_count"], 2)
        self.assertIn("SAMPLE RESULT", result["opencorporates_officer"].metadata["candidates"])

    def test_first_last_match_still_requires_company_details(self):
        class Partial(SearchPage):
            async def goto(self, url, **kwargs):
                self.officer_body = "0 Officers" if "MIDDLE" in url else "1 Officer"
                await super().goto(url, **kwargs)
        result = asyncio.run(browser_evidence.capture_opencorporates_officer(Partial(), "AVERY MIDDLE SAMPLE"))
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.metadata["query_fallback"], "AVERY SAMPLE")
        self.assertTrue(result.image)
        self.assertNotIn("person", result.metadata)

    def test_maps_directions_retry_building_then_use_pin_not_map_center(self):
        class Route(PanoramaPage):
            async def goto(self, url, **kwargs):
                if "map_action=pano" in url:
                    self.pin_url = url
                    self.url = "https://www.google.com/maps/@34.1001,-118.2,3a,75y,30h,90t"
                elif "STE" in url:
                    self.url = "https://www.google.com/maps/dir/@34.0,-118.0,17z"
                else:
                    self.building_url = url
                    self.url = "https://www.google.com/maps/place/Test/@34.0,-118.0,17z/data=!3d34.1!4d-118.2"
        page = Route()
        page.entry_visible = False
        address = {"street": "100 SAMPLE ST STE 2 FL 3", "city": "SAMPLE CITY", "state": "CA",
                   "zipcode": "90000", "value": "100 SAMPLE ST STE 2 FL 3, SAMPLE CITY, CA 90000"}
        with patch.object(browser_evidence, "building_occupancy", return_value=.2):
            result = asyncio.run(browser_evidence.capture_street_view(page, address))
        self.assertNotIn("STE", page.building_url)
        self.assertIn("34.1%2C-118.2", page.pin_url)
        # 旧模拟全景无室外 pano ID，不能仅凭纹理判定成功。
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.query, address["value"])

    def test_matching_verified_zero_page_is_saved_without_resubmitting(self):
        page = SearchPage()
        page.url = "https://opencorporates.com/companies?q=SAMPLE+LLC"
        page.body = "Found 0 companies\nYour search did not match any companies\nprotected by reCAPTCHA"
        page.bond_verified_search = page.url
        self.assertEqual(asyncio.run(challenge_state(page))[0], "running")
        self.assertFalse(asyncio.run(browser_evidence.oc_result_ready(page, page.url + "X")))
        with patch.object(page, "goto", side_effect=AssertionError("重新提交了验证后的搜索")):
            result = asyncio.run(browser_evidence.capture_opencorporates_company(page, {"value": "100 MAIN"}, "SAMPLE LLC"))
        self.assertEqual(result.status, "succeeded", result.reason)
        self.assertTrue(result.image)
        self.assertEqual(result.metadata["screenshots"]["company_search"], "captured")
        self.assertEqual(result.query, "SAMPLE LLC")
        self.assertIsNone(page.bond_verified_search)
        page.body += "\nVerify and continue"
        self.assertEqual(asyncio.run(challenge_state(page))[0], "needs_login")

    def test_zero_officers_require_review(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        result = asyncio.run(browser_evidence.capture_opencorporates(
            SearchPage("0 Companies found", "0 Officers found"), address, "AVERY SAMPLE"))
        self.assertEqual(result["opencorporates_company"].status, "succeeded")
        self.assertEqual(result["opencorporates_company"].metadata["result_count"], 0)
        self.assertEqual(result["opencorporates_officer"].status, "needs_review")
        self.assertTrue(result["opencorporates_officer"].metadata["zero_result"])

    def test_missing_opencorporates_result_boundary_is_failed(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = SearchPage()

        async def no_boundary(script, arg=None):
            if ".company-row" in script:
                return ["SAMPLE RESULT"]
            return None

        page.evaluate = no_boundary
        result = asyncio.run(browser_evidence.capture_opencorporates_company(page, address))
        self.assertEqual(result.status, "failed")
        self.assertIn("结果区边界缺失", result.reason)

    def test_unique_company_and_person_details_save_structured_subject_evidence(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = SearchPage(officer_body="1 Officer")
        company = asyncio.run(browser_evidence.capture_opencorporates_company(page, address))
        self.assertEqual(company.status, "succeeded")
        self.assertEqual(company.metadata["detail"]["company_number"], "123")
        self.assertEqual(company.metadata["detail"]["status"], "active")
        self.assertIsNone(company.image)
        officer = asyncio.run(browser_evidence.capture_opencorporates_officer(
            page, "AVERY SAMPLE", company.metadata))
        self.assertEqual(page.shot_urls, ["https://opencorporates.com/officers?q=AVERY+SAMPLE"])
        self.assertEqual(officer.url, page.shot_urls[0])
        self.assertTrue(officer.image)
        self.assertEqual(officer.metadata["screenshots"], {"officer_search": "captured"})
        self.assertEqual(officer.metadata["person"]["name"], "AVERY SAMPLE")
        self.assertEqual(officer.metadata["officers"]["rows"][0]["role"], "Director")
        decision = subject_verification.decide(
            "AVERY SAMPLE", company.metadata, officer.metadata, [1, 2])
        self.assertEqual(decision["status"], "passed")

    def test_zero_holder_search_falls_back_to_equivalent_company_agent_name(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = AgentFallbackPage()
        company = asyncio.run(browser_evidence.capture_opencorporates_company(page, address))
        company.metadata["detail"]["agent_name"] = "Imani TYEANA Bray"
        officer = asyncio.run(browser_evidence.capture_opencorporates_officer(
            page, "IMANITYEANA BRAY", company.metadata))
        self.assertEqual(officer.status, "succeeded", officer.reason)
        self.assertEqual(officer.metadata["query"], "Imani TYEANA Bray")
        self.assertEqual(officer.metadata["holder_query"], "IMANITYEANA BRAY")

    def test_missing_current_company_officers_page_fails(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = MissingOfficersPage(officer_body="1 Officer")
        company = asyncio.run(browser_evidence.capture_opencorporates_company(page, address))
        officer = asyncio.run(browser_evidence.capture_opencorporates_officer(
            page, "AVERY SAMPLE", company.metadata))
        self.assertEqual(officer.status, "failed")
        self.assertIn("Officers", officer.reason)

    def test_officers_page_must_stay_on_current_company(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = WrongOfficersPage(officer_body="1 Officer")
        company = asyncio.run(browser_evidence.capture_opencorporates_company(page, address))
        officer = asyncio.run(browser_evidence.capture_opencorporates_officer(
            page, "AVERY SAMPLE", company.metadata))
        self.assertEqual(officer.status, "failed")
        self.assertIn("当前公司", officer.reason)

    def test_company_detail_status_regions_and_result_links_are_required(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        inactive = SearchPage()
        inactive.company_status = "Inactive"
        result = asyncio.run(browser_evidence.capture_opencorporates_company(inactive, address))
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(result.metadata["detail"]["status"], "inactive")

        labels = {
            "legal_name": "法定名", "company_number": "注册号", "incorporation_date": "成立日期",
            "jurisdiction": "注册州", "company_type": "公司类型", "status": "状态",
            "last_change": "最近变更", "officers_entry": "Officers入口",
        }
        for field, label in labels.items():
            missing_label = SearchPage()

            async def missing_one(script, arg=None, page=missing_label, missing=field):
                data = await SearchPage.evaluate(page, script, arg)
                if isinstance(data, dict) and "required_labels" in data:
                    data["required_labels"][missing] = False
                    data["missing_labels"] = [missing]
                return data

            missing_label.evaluate = missing_one
            result = asyncio.run(browser_evidence.capture_opencorporates_company(
                missing_label, address))
            self.assertEqual(result.status, "failed")
            self.assertIn(label, result.reason)

        missing = SearchPage()

        async def missing_rect(script, arg=None):
            data = await SearchPage.evaluate(missing, script, arg)
            if isinstance(data, dict) and "status_rect" in data:
                data["status_rect"] = None
            return data

        missing.evaluate = missing_rect
        failed = asyncio.run(browser_evidence.capture_opencorporates_company(missing, address))
        self.assertEqual(failed.status, "failed")
        self.assertIn("详情或状态区缺失", failed.reason)

        no_link = SearchPage()

        async def no_links(script, arg=None):
            if "anchor.href" in script:
                return []
            return await SearchPage.evaluate(no_link, script, arg)

        no_link.evaluate = no_links
        changed = asyncio.run(browser_evidence.capture_opencorporates_company(no_link, address))
        self.assertEqual(changed.status, "failed")
        self.assertIn("详情失败", changed.reason)

        wrong_subject = SearchPage()

        async def wrong_name(script, arg=None):
            data = await SearchPage.evaluate(wrong_subject, script, arg)
            if isinstance(data, dict) and "legal_name" in data:
                data["legal_name"] = "OTHER COMPANY LLC"
            return data

        wrong_subject.evaluate = wrong_name
        mismatch = asyncio.run(browser_evidence.capture_opencorporates_company(
            wrong_subject, address))
        self.assertEqual(mismatch.status, "failed")
        self.assertIn("主体名不匹配", mismatch.reason)

    def test_map_abbreviations_preserve_address_and_locality(self):
        matches = browser_evidence.map_body_matches
        address = dict(street="123 DOCTOR SAMPLE BOULEVARD STE 4", city="TEST CITY",
                       state="CA", zipcode="90000-1234")
        line = "123 Dr. Sample Blvd, Test City, CA 90000, USA"
        self.assertTrue(matches("Saved\nBuilding\n" + line, address))
        self.assertTrue(matches(line.replace("Blvd, ", "Blvd\n"), address))
        self.assertTrue(matches(line.replace("Dr.", "Doctor"), dict(address, street="123 DR SAMPLE BLVD")))
        for old, new in (("123", "9123"), ("123", "123A"), ("Sample", "Other"), ("Dr.", "Drive"),
                         ("Blvd", "Rd"), ("Test City", "Other City"), ("CA", "NV"),
                         ("90000", "90001"), ("90000", "900001"), (", Test City", "\nSaved\nTest City")):
            self.assertFalse(matches(line.replace(old, new), address), (old, new))
        self.assertFalse(matches("123 Dr Sample Blvd\n456 Main St, Test City, CA 90000", address))
        self.assertTrue(matches("123 N Sample Dr, Test City, CA 90000",
                                dict(address, street="123 NORTH SAMPLE DRIVE")))
        self.assertFalse(matches("123 N Sample Dr, Test City, CA 90000",
                                 dict(address, street="123 NORTH SAMPLE DOCTOR")))
        self.assertTrue(matches("123 Sample Ave, Test City, CA 90000",
                                dict(address, street="123 SAMPLE AVENUE #7")))

    def test_california_highway_requires_one_complete_place(self):
        address = {"street": "123 HIGHWAY 987 STE 9 FL 2", "city": "SAMPLE CITY",
                   "state": "CA", "zipcode": "90000"}
        line = "123 CA-987, Sample City, CA 90000美國"
        matches = browser_evidence.map_body_matches
        self.assertTrue(matches("Map\n" + line, address))
        self.assertTrue(matches(line, dict(address, street="123 HWY 987")))
        for old, new in (("123", "9123"), ("987", "9871"), ("Sample", "Other"),
                         ("CA 90000", "NV 90000"), ("90000", "900001"), (", Sample", "\nSample")):
            self.assertFalse(matches(line.replace(old, new), address))
        self.assertFalse(matches(line, dict(address, state="NV")))
        self.assertFalse(matches(line, dict(address, street="123 US HIGHWAY 987")))

    def test_missing_street_view_coordinates_never_saves_map(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        result = asyncio.run(browser_evidence.capture_street_view(DefaultMapPage(), address))
        self.assertEqual(result.status, "failed")
        self.assertFalse(result.metadata["fallback"])
        self.assertIsNone(result.image)
        self.assertIn("地点未命中", result.reason)

    def test_map_address_mismatch_and_default_map_fail(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000",
                   "street": "100 SAMPLE ST", "zipcode": "90000"}
        mismatch = asyncio.run(browser_evidence.capture_street_view(MismatchMapPage(), address))
        default = asyncio.run(browser_evidence.capture_street_view(DefaultMapPage(), address))
        self.assertEqual(mismatch.status, "failed")
        self.assertIn("地点未命中", mismatch.reason)
        self.assertEqual(default.status, "failed")

    def test_no_street_thumbnail_and_static_canvas_fail(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000",
                   "street": "100 SAMPLE ST", "zipcode": "90000"}
        no_entry = MapPage()
        no_entry.entry_visible = False
        missing = asyncio.run(browser_evidence.capture_street_view(no_entry, address))
        self.assertEqual(missing.status, "failed")
        self.assertEqual(missing.reason, "未能打开街景入口")
        self.assertIsNone(missing.image)
        static = PanoramaPage()
        static.static = True
        still = asyncio.run(browser_evidence.capture_street_view(static, address))
        self.assertEqual(still.status, "failed")
        self.assertIn("中心像素无变化", still.reason)

    def test_entered_street_view_without_imagery_is_failed(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000",
                   "street": "100 SAMPLE ST", "zipcode": "90000"}
        result = asyncio.run(browser_evidence.capture_street_view(NoImageryPage(), address))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "该点无街景")

    def test_low_building_panorama_keeps_real_panorama_for_review(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        result = asyncio.run(browser_evidence.capture_street_view(PanoramaPage(), address))
        self.assertEqual(result.status, "needs_review")
        self.assertFalse(result.metadata["fallback"])
        self.assertTrue(result.metadata["panorama"])
        self.assertTrue(result.image)
        self.assertIn("机位", result.reason)

    def test_vision_can_choose_low_scoring_building_direction(self):
        address = {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}

        from backend.app.services import street_quality
        page = PanoramaPage()
        page.url = "https://www.google.com/maps/@34.1001,-118.2,3a,75y,30h,90t/data=!1soutdoor!2e0"
        async def snap(page, view, target, pitch):
            return str(view.heading).encode(), view, page.url

        reviews = [{0: {"eligible": False, "score": 91, "reason": "道路为主"}},
                   {0: {"eligible": True, "score": 78, "reason": ""},
                    1: {"eligible": True, "score": 96, "reason": ""}}]
        with patch.object(browser_evidence, "_target_shot", new=snap), \
                patch.object(browser_evidence, "_navigate_camera", return_value=None), \
                patch.object(street_quality, "review", side_effect=reviews):
            result = asyncio.run(browser_evidence._facade_capture(
                page, address, "/maps/place/Test/data=!3d34.1!4d-118.2", {}, object(), {}))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.metadata["heading"], 198)
        self.assertEqual(result.metadata["selected_index"], 2)
        self.assertEqual(result.image, b"198")

    def test_sweep_requires_house_number(self):
        page = PanoramaPage()
        page.url = "https://www.google.com/maps/@34.1001,-118.2,3a,75y,30h,90t/data=!1soutdoor!2e0"
        async def snap(page, view, target, pitch):
            return str(view.heading).encode(), view, page.url
        for heading, match, expected, count in ((90, "unknown", "needs_review", 10),
                                                 (90, "match", "succeeded", 5),
                                                 (135, "unknown", "succeeded", 8)):
            async def review(images, *_):
                return {i: dict(eligible=raw == str(heading).encode(), number_check=match,
                                score=92 if raw == str(heading).encode() else 10,
                                reason="") for i, raw in enumerate(images)}
            with patch.object(browser_evidence, "_target_shot", new=snap), \
                    patch.object(browser_evidence, "_navigate_camera", return_value=None), \
                    patch.object(browser_evidence.street_quality, "review", new=review):
                result = asyncio.run(browser_evidence._facade_capture(
                    page, {"value": "100 SAMPLE ST"}, "/maps/place/Test/data=!3d34.1!4d-118.2", {}, object(), {}))
            self.assertEqual(result.metadata["heading"], heading)
            self.assertEqual(result.status, expected)
            self.assertEqual(len(result.street_images), count)

    def test_officer_wrong_name_does_not_save_a_search_image(self):
        class WrongName(SearchPage):
            async def evaluate(self, script, _arg=None):
                if "a.pathname.split" in script:
                    return ["OTHER PERSON"]
                return await super().evaluate(script, _arg)

        page = WrongName()
        result = asyncio.run(browser_evidence.capture_opencorporates_officer(page, "AVERY SAMPLE"))
        self.assertEqual(page.current_value, "AVERY SAMPLE")
        self.assertEqual(result.status, "needs_review")
        self.assertIsNone(result.image)
        self.assertFalse(page.shot_urls)

    def test_street_capture_excludes_overlays_and_restores_controls(self):
        """离线用真实浏览器验证 PNG 像素，包含多画布、小地图和延迟出现的反馈框。"""
        from backend.app.services.browser_session import BrowserUnavailable, chrome_binary
        try:
            chrome = chrome_binary()
        except BrowserUnavailable:
            self.skipTest("需要本机 Chrome 做离线截图验收")
        from playwright.async_api import async_playwright

        async def check():
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=chrome, headless=True)
                try:
                    page = await browser.new_page(viewport={"width": 960, "height": 640})
                    await page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="""
                      <style>
                        body {margin:0} canvas,aside,div,button,footer {position:absolute;background:red}
                        main::after {content:'UI';position:absolute;left:50%;top:0;background:red}
                        aside {width:300px;height:100%} footer {bottom:0;width:100%;height:25px}
                        button {right:0;bottom:40px;width:50px;height:90px}
                      </style>
                      <main><canvas width="960" height="640"></canvas>
                        <canvas width="960" height="640" style="background:transparent"></canvas></main>
                      <aside><input value="SAMPLE ADDRESS"></aside>
                      <canvas width="150" height="90" style="bottom:32px;left:320px"></canvas>
                      <footer>Map toolbar</footer><button aria-label="Street View">Zoom</button>
                      <script>
                        const [base,layer] = document.querySelectorAll('main canvas')
                        for (const [c,color,w] of [[base,'#225588',960],[layer,'#117744',80]]) {
                          const ctx = c.getContext('2d')
                          ctx.fillStyle = color
                          ctx.fillRect(0,0,w,640)
                        }
                      </script>"""))
                    await page.goto("https://maps.test/maps/@0,0,3a,75y,90h,90t")
                    rect = await browser_evidence._street_canvas(page)
                    await page.evaluate("""() => setTimeout(() => {
                      const dialog = document.createElement('div')
                      dialog.style.cssText='bottom:12px;right:0;width:280px;height:190px'
                      dialog.textContent='Feedback'
                      document.body.append(dialog)
                    }, 80)""")
                    shot = await browser_evidence._panorama_screenshot(page, rect)
                    with Image.open(BytesIO(shot)) as image:
                        self.assertEqual(image.size, (960, 640))
                        self.assertEqual(set(image.convert("RGB").getcolors(3) or []),
                                         {(80 * 640, (17, 119, 68)), (880 * 640, (34, 85, 136))})
                    for selector in ("aside", "button", "footer", "div", "body > canvas"):
                        self.assertTrue(await page.locator(selector).is_visible())
                finally:
                    await browser.close()

        asyncio.run(check())

    def test_variable_altitude_panorama_after_place_navigation(self):
        class PlacePanorama(PanoramaPage):
            async def wait_for_timeout(self, timeout):
                if timeout == 1200:
                    self.url = ("https://www.google.com/maps/place/Test/@34.1,-118.2,"
                                "293a,75y,341.46h,90t/data=!3m7!1e1!3m5!1stest")

        page = PlacePanorama()
        with patch.object(browser_evidence, "building_occupancy", return_value=.25):
            result = asyncio.run(browser_evidence.capture_street_view(
                page, {"value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}))
        self.assertEqual(result.status, "needs_review", result.reason)
        self.assertTrue(result.image)
        self.assertIn("293a,", result.url)
        self.assertTrue(browser_evidence._panorama_url(result.url.replace("293a,", "59a,")))
        self.assertFalse(browser_evidence._panorama_url(result.url.split("/data=")[0]))
        self.assertFalse(browser_evidence._panorama_url(result.url.replace("293a,", "17z,")))

    def test_flat_map_with_street_view_button_is_not_a_panorama(self):
        self.assertFalse(browser_evidence._panorama_url("https://www.google.com/maps/@34.1,-118.2,17z/data=!1e1!3m"))
        self.assertTrue(browser_evidence._panorama_url("https://www.google.com/maps/@34.1,-118.2,3a,75y,90h,80t"))

    def test_smarty_waits_for_delayed_results_boundary(self):
        class SlowPage(SmartyPage):
            attempts = 0

            async def evaluate(self, script, _arg=None):
                if "startsWith('Results:')" in script:
                    self.attempts += 1
                    if self.attempts < 3:
                        return None
                return await super().evaluate(script, _arg)

        page = SlowPage()
        result = asyncio.run(browser_evidence.capture_smarty(page, {
            "street": "100 SAMPLE ST", "city": "SAMPLE CITY", "state": "CA",
            "zipcode": "90000", "value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(page.attempts, 3)

    def test_smarty_public_aria_input_and_raw_rdi_are_used(self):
        address = {"street": "100 SAMPLE ST", "city": "SAMPLE CITY", "state": "CA",
                   "zipcode": "90000", "value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = SmartyPage()
        result = asyncio.run(browser_evidence.capture_smarty(page, address))
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(page.input_value, address["value"])
        self.assertTrue(page.submit_clicked)
        self.assertEqual(result.metadata["rdi"], "Commercial")
        self.assertTrue(result.image)

    def test_missing_smarty_structure_is_explicit_failure(self):
        address = {"street": "100 SAMPLE ST", "city": "SAMPLE CITY", "state": "CA",
                   "zipcode": "90000", "value": "100 SAMPLE ST, SAMPLE CITY, CA 90000"}
        page = SmartyPage()
        page.raw = ""
        result = asyncio.run(browser_evidence.capture_smarty(page, address))
        self.assertEqual(result.status, "failed")
        self.assertIn("缺少结构字段", result.reason)
        self.assertTrue(result.image)
