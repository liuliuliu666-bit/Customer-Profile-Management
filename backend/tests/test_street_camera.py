"""合成街景机位及质量规则回归，不依赖地图网络和真实档案。"""
import asyncio
from base64 import b64decode
from io import BytesIO
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

from backend.app.services import street_camera as camera, street_quality as quality


class StreetTests(TestCase):
    def test_address_thumbnail_locks_outdoor_pano_before_click(self):
        from unittest.mock import AsyncMock, Mock
        from backend.app.services import browser_evidence
        page = Mock()
        pano = "a" * 22
        page.locator.return_value.first.get_attribute = AsyncMock(
            return_value="https://streetviewpixels.test/thumbnail?panoid=" + pano)
        view = camera.camera(f"/@34.0998,-118.2,51a,90y,90t/data=!3m7!1e1!3m5!1s{pano}!2e0")
        with patch.object(browser_evidence, "_navigate_camera", return_value=view) as navigate:
            self.assertTrue(asyncio.run(browser_evidence._enter_place_panorama(
                page, "/maps/place/A/data=!3d34.1!4d-118.2")))
            self.assertIn("&pano=" + pano, navigate.call_args.args[1])
        self.assertIsNone(camera.camera("/@34.0998,-118.2,3a,90y,90t/data=!1suser!2e10"))

    def test_camera_not_map_center_and_target_range(self):
        target = camera.pin("/maps/place/A/@35.2,-118.2,17z/data=!3d34.1!4d-118.2")
        self.assertEqual(target, (34.1, -118.2))
        self.assertIsNone(camera.pin("/maps/dir/@0,1,17z/data=!3d34.1!4d-118.2"))
        actual = camera.camera("/maps/@34.0998,-118.2,3a,90y,359h,90t/data=!1sabc!2e0")
        front = camera.aim(actual, target)
        self.assertEqual(front.heading, 0)
        self.assertTrue(camera.aligned(actual, front))
        # Google reloads can round the same pano by a few metres/degrees.
        self.assertTrue(camera.aligned(actual._replace(lat=actual.lat + 0.00004,
                                                       heading=(actual.heading + 8) % 360), front))
        self.assertFalse(camera.aligned(actual._replace(pano="bad"), front))
        self.assertIsNone(camera.aim(actual, actual[:2]))
        self.assertIsNone(camera.aim(actual, (35, -118.2)))
        self.assertIn("pitch=6", camera.url(front, target))
        self.assertIn("fov=48", camera.url(front, (34.09985, -118.2)))
        point = camera.offset(front, target, -1)
        self.assertTrue(camera.side_camera(front, target, -1, camera.Camera(*point, 0, "new")))
        self.assertIsNone(camera.side_camera(front, target, -1, front))

    def test_clear_building_can_share_frame_with_road_and_jpeg_is_valid(self):
        raw = BytesIO()
        Image.new("RGB", (180, 100), "white").save(raw, "PNG")
        row = dict(quality.WEIGHTS, index=0, building=True, road=True, blocked=False,
                   indoor=False, blurred=False, ambiguous=False, number="100")
        def run(item):
            response = {"choices": [{"message": {"content": json.dumps([item])}}]}
            with patch.object(quality.qwen_sorting, "request_vendor", return_value=response) as call:
                config = SimpleNamespace(model="glm-5.3-flash", max_tokens=3000)
                results = asyncio.run(quality.review([raw.getvalue()], config, "100 ST"))
                self.assertEqual(call.call_args.args[1]["thinking"], {"type": "disabled"})
                self.assertEqual(call.call_args.args[1]["max_tokens"], 2500)
                image = call.call_args.args[1]["messages"][0]["content"][1]["image_url"]["url"]
                self.assertEqual(Image.open(BytesIO(b64decode(image.split(",")[1]))).format, "JPEG")
                return results
        self.assertTrue(run(row)[0]["eligible"])
        self.assertFalse(run(dict(row, building=False))[0]["eligible"])
        self.assertFalse(run(dict(row, road=False, number="101"))[0]["eligible"])
        self.assertTrue(run(dict(row, road=False))[0]["eligible"])
        self.assertEqual(run(dict(row, index=False)), {})

    def test_partial_building_and_unknown_number(self):
        row = dict(quality.WEIGHTS, building=True, road=True, blocked=False, indoor=False,
                   blurred=False, ambiguous=False, number="", center=0, facade=0)
        result = quality.evaluate(row, "100")
        self.assertEqual(result["score"], 50)
        self.assertTrue(result["eligible"])
        for change in (dict(size=19), dict(blocked=True), dict(indoor=True), dict(blurred=True),
                       dict(ambiguous=True), dict(number="101")):
            self.assertFalse(quality.evaluate({**row, **change}, "100")["eligible"])
        self.assertEqual(quality.default_index([result, dict(result, road=False)]), 1)

    def test_default_uses_score_before_review_status(self):
        shots = [dict(score=66, eligible=True), dict(score=75, eligible=False, road=True),
                 dict(score=99, number_check="conflict"), {}, dict(score=True)]
        self.assertEqual(quality.default_index(shots), 1)
        self.assertIsNone(quality.default_index(shots[2:]))
