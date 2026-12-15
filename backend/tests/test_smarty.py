"""Smarty 严格判定、全局限速、错误映射、脱敏请求、缓存和预算。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
import json
import os
import threading
import time

from backend.app.services import smarty
from backend.app.storage import address_reviews
from backend.app.storage.local_case_store import ApiError, Store
from backend.tests.tempdir import temporary_directory

CONFIG = smarty.SmartyConfig("https://us-street.api.smarty.com/street-address", "id", "token", 1, 0, 2)
ADDRESS = "100 SAMPLE STREET, SAMPLE CITY, CA 90000"


def candidate(dpv="Y", rdi="Commercial", city="SAMPLE CITY", state="CA", zipcode="90000",
              full=True, *, active="Y", vacant="N", footnotes="A", record_type="S",
              cmra="N", precision="ROOFTOP", delivery="100 SAMPLE ST"):
    return [{
        "delivery_line_1": delivery if full else "",
        "last_line": "SAMPLE CITY, CA 90000" if full else "",
        "components": {"city_name": city, "state_abbreviation": state, "zipcode": zipcode},
        "analysis": {"dpv_match_code": dpv, "active": active, "dpv_vacant": vacant,
                     "dpv_footnotes": footnotes, "dpv_cmra": cmra},
        "metadata": {"rdi": rdi, "record_type": record_type, "precision": precision},
    }]


def transport(payload, status=200):
    return lambda *_: (status, json.dumps(payload).encode())


class SmartyDecisionTest(TestCase):
    def check(self, payload):
        return smarty.check(ADDRESS, config=CONFIG, transport=transport(payload))

    def test_strict_delivery_matrix(self):
        self.assertEqual(self.check(candidate())["status"], "valid_commercial")
        self.assertEqual(self.check(candidate(rdi="Residential"))["status"], "valid_noncommercial")
        self.assertEqual(self.check(candidate(rdi="Mixed"))["status"], "valid_noncommercial")
        self.assertEqual(self.check(candidate(dpv="N"))["status"], "invalid")
        self.assertEqual(self.check(candidate(dpv="S"))["status"], "review")
        self.assertEqual(self.check(candidate(dpv="D"))["status"], "review")
        self.assertEqual(self.check(candidate(active="N"))["status"], "invalid")
        self.assertEqual(self.check(candidate(active=""))["status"], "review")
        self.assertEqual(self.check(candidate(vacant="Y"))["status"], "invalid")
        self.assertEqual(self.check(candidate(record_type="P"))["status"], "invalid")
        self.assertEqual(self.check(candidate(footnotes="R7"))["status"], "invalid")
        self.assertEqual(self.check(candidate(cmra="Y"))["status"], "review")
        self.assertEqual(self.check(candidate(city="OTHER"))["status"], "invalid")
        self.assertEqual(self.check(candidate(rdi=""))["status"], "review")
        self.assertEqual(self.check(candidate(rdi="Office"))["status"], "review")
        self.assertEqual(self.check(candidate(full=False))["status"], "review")
        self.assertEqual(self.check(candidate(precision=""))["status"], "review")
        self.assertEqual(self.check(candidate(precision="ZIP9"))["status"], "valid_commercial")
        self.assertEqual(self.check([])["status"], "invalid")

    def test_http_timeout_json_and_config_errors(self):
        def raises(code):
            def call(*_):
                raise HTTPError("url", code, "x", {}, None)
            return call
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG, transport=raises(401))["status"], "auth_failed")
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG, transport=raises(402))["status"], "quota")
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG, transport=raises(429))["status"], "rate_limited")
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG,
                                      transport=lambda *_: (_ for _ in ()).throw(OSError()))["status"], "timeout")
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG, transport=lambda *_: (200, b"not json"))["status"],
                         "invalid_json")
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG, transport=lambda *_: (500, b"{}"))["status"],
                         "http_error")
        with self.assertRaises(ValueError):
            smarty.SmartyConfig.from_env({"SMARTY_AUTH_ID": "a", "SMARTY_AUTH_TOKEN": "b",
                                          "BOND_SMARTY_ENDPOINT": "http://bad"})

    def test_429_and_5xx_retry_but_401_does_not(self):
        calls = []
        responses = [HTTPError("url", 429, "x", {"Retry-After": "2"}, None),
                     HTTPError("url", 500, "x", {}, None),
                     (200, json.dumps(candidate()).encode())]
        def retrying(*_):
            value = responses[len(calls)]
            calls.append(1)
            if isinstance(value, Exception):
                raise value
            return value
        result = smarty.check(ADDRESS, config=CONFIG, transport=retrying)
        self.assertEqual(result["status"], "valid_commercial")
        self.assertEqual(len(calls), 3)
        calls.clear()
        def unauthorized(*_):
            calls.append(1)
            raise HTTPError("url", 401, "x", {}, None)
        self.assertEqual(smarty.check(ADDRESS, config=CONFIG, transport=unauthorized)["status"],
                         "auth_failed")
        self.assertEqual(len(calls), 1)

    def test_curl_fallback_runs_after_urllib_connection_failure(self):
        class BrokenOpener:
            def open(self, *_args, **_kwargs):
                raise OSError("tls")
        seen = []
        with patch.object(smarty, "build_opener", return_value=BrokenOpener()), \
                patch.object(smarty.ProviderClient, "_curl_request",
                             side_effect=lambda url, timeout: (seen.append((url, timeout)) or
                                                               (200, json.dumps(candidate()).encode()))):
            result = smarty.check(ADDRESS, config=CONFIG)
        self.assertEqual(result["status"], "valid_commercial")
        self.assertEqual(len(seen), 1)

    def test_suite_removed_from_standard_address_goes_to_review(self):
        with_suite = "100 SAMPLE STREET SUITE 200, SAMPLE CITY, CA 90000"
        self.assertEqual(smarty.check(with_suite, config=CONFIG,
                                      transport=transport(candidate()))["status"], "review")
        kept = candidate(delivery="100 SAMPLE ST STE 200")
        self.assertEqual(smarty.check(with_suite, config=CONFIG,
                                      transport=transport(kept))["status"], "valid_commercial")

    def test_request_contains_only_address_and_protocol_fields(self):
        seen = {}
        def call(url, timeout):
            seen.update({key: values[-1] for key, values in parse_qs(urlsplit(url).query).items()})
            return 200, json.dumps(candidate()).encode()
        smarty.check(ADDRESS, config=CONFIG, transport=call)
        self.assertEqual(set(seen), {"street", "city", "state", "zipcode", "candidates", "match",
                                     "auth-id", "auth-token"})
        self.assertFalse(any("EIN" in key or "name" in key for key in seen))

    def test_provider_limit_and_interval_are_process_global(self):
        active = 0
        peak = 0
        lock = threading.Lock()
        starts = []
        def call(*_):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                starts.append(time.monotonic())
            time.sleep(0.04)
            with lock:
                active -= 1
            return 200, json.dumps(candidate()).encode()
        config = smarty.SmartyConfig(CONFIG.endpoint, "id", "token", 1, 0.02, 1)
        clients = [smarty.ProviderClient(config, call), smarty.ProviderClient(config, call)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda client: client(smarty.address_components(ADDRESS)), clients * 2))
        self.assertEqual(peak, 1)
        self.assertGreaterEqual(min(starts[index] - starts[index - 1] for index in range(1, len(starts))), 0.015)

    def test_explicit_mock_mode_is_deterministic_and_marked(self):
        config = smarty.SmartyConfig(CONFIG.endpoint, "id", "token", 1, 0, 2, 200, True)
        commercial = smarty.check("101 SAMPLE ST, SAMPLE CITY, CA 90000", config=config)
        residential = smarty.check("102 SAMPLE ST, SAMPLE CITY, CA 90000", config=config)
        invalid = smarty.check("104 SAMPLE ST, SAMPLE CITY, CA 90000", config=config)
        self.assertEqual((commercial["status"], commercial["mode"]), ("valid_commercial", "mock"))
        self.assertEqual(residential["status"], "valid_noncommercial")
        self.assertEqual(invalid["status"], "invalid")
        self.assertNotIn("response_json", smarty.redacted_receipt(commercial))


class SmartyStoreTest(TestCase):
    def store(self, directory, count=1):
        store = Store(Path(directory))
        store.add_account("owner", "smarty-owner")
        owner, _ = store.login("owner", "smarty-owner")
        numbers = []
        for index in range(count):
            company = (f"CALIFORNIA SECRETARY OF STATE\nARTICLES OF ORGANIZATION\n"
                       f"ENTITY NAME: SMARTY LLC\nPRINCIPAL ADDRESS: 100 SAMPLE ST\nSAMPLE CITY, CA 90000").encode()
            ein = (f"INTERNAL REVENUE SERVICE\nEIN: 99-001234{index}\nTAXPAYER NAME: SMARTY LLC\n"
                   "100 SAMPLE ST\nSAMPLE CITY, CA 90000").encode()
            created = store.store_upload(owner, [("a.txt", company), ("e.txt", ein)], kind="client")
            store.recognize(store.claim())
            numbers.append(created["case"]["case_no"])
        return store, owner, numbers

    def test_cache_budget_raw_receipt_and_manual_preserved(self):
        with temporary_directory() as directory:
            store, owner, numbers = self.store(directory)
            number = numbers[0]
            address_reviews.save(store, number, owner, {"status": "same", "reason": "人工确认同址"})
            transport_calls = []
            def call(url, timeout):
                transport_calls.append(url)
                return 200, json.dumps(candidate()).encode()
            first = address_reviews.verify_external(store, number, owner, {}, config=CONFIG, transport=call)
            cached = address_reviews.verify_external(store, number, owner, {}, config=CONFIG, transport=call)
            self.assertEqual(first["external"]["status"], "valid_commercial")
            self.assertEqual(cached["external"]["status"], "valid_commercial")
            self.assertEqual(cached["item"]["manual_status"], "same")
            self.assertEqual(len(transport_calls), 1)
            with store.db() as db:
                row = db.execute("SELECT response_json,cache_hit FROM smarty_receipts ORDER BY id DESC LIMIT 1").fetchone()
            self.assertIn("delivery_line_1", row["response_json"])
            self.assertEqual(row["cache_hit"], 1)
            address_reviews.verify_external(store, number, owner, {"force": True}, config=CONFIG, transport=call)
            with self.assertRaises(ApiError) as limited:
                address_reviews.verify_external(store, number, owner, {"force": True}, config=CONFIG, transport=call)
            self.assertEqual(limited.exception.status, 429)

    def test_cache_is_reused_across_cases_without_consuming_budget(self):
        with temporary_directory() as directory:
            store, owner, numbers = self.store(directory, 2)
            calls = []
            def call(*_):
                calls.append(1)
                return 200, json.dumps(candidate()).encode()
            address_reviews.verify_external(store, numbers[0], owner, {}, config=CONFIG, transport=call)
            reused = address_reviews.verify_external(store, numbers[1], owner, {}, config=CONFIG, transport=call)
            self.assertEqual(reused["external"]["status"], "valid_commercial")
            self.assertTrue(reused["external"]["cache_hit"])
            self.assertEqual(len(calls), 1)

    def test_daily_budget(self):
        with temporary_directory() as directory:
            store, owner, numbers = self.store(directory)
            limited = smarty.SmartyConfig(CONFIG.endpoint, "id", "token", 1, 0, 1, 1)
            address_reviews.verify_external(store, numbers[0], owner, {}, config=limited,
                                            transport=transport(candidate()))
            with store.db(write=True) as db:
                db.execute("DELETE FROM smarty_receipts")
            with self.assertRaises(ApiError) as daily:
                address_reviews.verify_external(store, numbers[0], owner, {}, config=limited,
                                                transport=transport(candidate(rdi="Residential")))
            self.assertEqual(daily.exception.status, 429)

    def test_settings_mask_environment_precedence_and_connection_budget(self):
        with temporary_directory() as directory:
            store, _, _ = self.store(directory)
            store.add_account("admin", "smarty-admin", "admin")
            admin, _ = store.login("admin", "smarty-admin")
            address_reviews.save_settings(store, admin, {
                "auth_id": "abcd1234", "auth_token": "secret-token", "endpoint": CONFIG.endpoint,
                "daily_budget": 10, "concurrency": 2, "interval": 0,
            })
            shown = address_reviews.settings(store, admin)
            self.assertTrue(shown["configured"])
            self.assertEqual(shown["auth_id"]["masked"], "••••1234")
            self.assertNotIn("secret-token", json.dumps(shown))
            with self.assertRaises(ApiError) as denied:
                address_reviews.settings(store, store.login("owner", "smarty-owner")[0])
            self.assertEqual(denied.exception.status, 403)
            with patch.dict(os.environ, {"SMARTY_AUTH_ID": "env-id", "SMARTY_AUTH_TOKEN": "env-token"}):
                env_shown = address_reviews.settings(store, admin)
                self.assertEqual(env_shown["auth_id"]["source"], "environment")
            with patch.object(smarty, "check", return_value=smarty._result("valid_commercial", "ok")) as called:
                address_reviews.test_connection(store, admin, transport=transport(candidate()))
                self.assertTrue(called.called)
            with store.db() as db:
                self.assertIsNone(db.execute("SELECT 1 FROM smarty_budget LIMIT 1").fetchone())
