"""API-mode Smarty evidence tests; the existing browser path remains the default."""
import asyncio
import json
import os
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from backend.app.services import address_evidence, browser_evidence, smarty


class SmartyApiEvidenceTest(TestCase):
    def candidate(self, *, rdi="Commercial", dpv="Y"):
        return {
            "delivery_line_1": "100 SAMPLE ST",
            "last_line": "SAMPLE CITY, CA 90000",
            "components": {
                "city_name": "SAMPLE CITY",
                "state_abbreviation": "CA",
                "zipcode": "90000",
            },
            "analysis": {
                "dpv_match_code": dpv,
                "active": "Y",
                "dpv_vacant": "N",
                "dpv_cmra": "N",
                "dpv_footnotes": "A",
            },
            "metadata": {
                "rdi": rdi,
                "record_type": "S",
                "precision": "ROOFTOP",
            },
        }

    def execute(self, result):
        with patch.object(smarty, "check", return_value=result):
            return asyncio.run(browser_evidence.capture_smarty_api({
                "value": "100 SAMPLE ST, SAMPLE CITY, CA 90000",
            }))

    def test_api_capture_maps_commercial_result_and_keeps_redacted_metadata(self):
        result = smarty._result("valid_commercial", "商业地址通过",
                                checks=[{"key": "dpv", "label": "DPV", "value": "Y", "pass": True,
                                         "reason": "DPV=Y"}],
                                candidate=self.candidate())
        capture = self.execute(result)
        self.assertEqual(capture.status, "succeeded")
        self.assertEqual(capture.metadata["transport"], "smarty_api")
        self.assertEqual(capture.metadata["standard_address"], "100 SAMPLE ST\nSAMPLE CITY, CA 90000")
        self.assertEqual(capture.metadata["rdi"], "Commercial")
        self.assertTrue(capture.image.startswith(b"\x89PNG"))
        self.assertNotIn("response_json", json.dumps(capture.metadata))

    def test_address_evidence_dispatches_api_mode_without_opening_browser(self):
        expected = browser_evidence.Capture("succeeded", None, {}, "", "")
        with patch.dict(os.environ, {"BOND_SMARTY_EVIDENCE_MODE": "api"}, clear=False), \
             patch.object(browser_evidence, "capture_smarty_api", new=AsyncMock(return_value=expected)) as capture:
            actual = asyncio.run(address_evidence._browser_capture(
                "smarty_evidence", {"address_components": {"value": "100 SAMPLE ST"}}))
        self.assertIs(actual, expected)
        capture.assert_awaited_once_with({"value": "100 SAMPLE ST"})
    def test_api_capture_preserves_review_and_failure_states(self):
        review = smarty._result("review", "投递条件待复核", candidate=self.candidate(rdi="Residential"))
        self.assertEqual(self.execute(review).status, "needs_review")

        missing = smarty._result("not_configured", "未配置 SMARTY_AUTH_ID / SMARTY_AUTH_TOKEN")
        capture = self.execute(missing)
        self.assertEqual(capture.status, "failed")
        self.assertEqual(capture.metadata["decision"], "not_configured")
        self.assertEqual(capture.metadata["transport"], "smarty_api")


if __name__ == "__main__":
    import unittest
    unittest.main()
