"""生成业务授权外发的 Smarty 链接，按严格规则判断本机导入的核验回执。"""
from __future__ import annotations

import re
from urllib.parse import urlencode

ADDRESS = re.compile(r"(?P<street>\d+\s+[^,\r\n]+),\s*(?P<city>[A-Z .'-]+?),?\s+"
                     r"(?P<state>[A-Z]{2})\s+(?P<zip>[0-9]{5})(?:-[0-9]{4})?", re.I)


def address_parts(value):
    hit = ADDRESS.fullmatch(value.strip())
    return {key: value.upper() for key, value in hit.groupdict().items()} if hit else None


def prefilled_url(address):
    params = urlencode({"street": ", ".join(address[key] for key in ("street", "city", "state", "zip")),
                        "address-type": "us-street-freeform"})
    return "https://www.smarty.com/products/single-address?" + params


def rules(dpv, zip_city_state, usps, rdi):
    checks = {"DPV": dpv == "Y", "ZIP／城市州": zip_city_state, "USPS 标准化": usps}
    normalized = rdi.strip().casefold()
    if not all(checks.values()) or normalized in {"residential", "mixed"}:
        decision = "fail"
    elif normalized == "commercial":
        decision = "pass"
    else:
        decision = "review"
    return checks, decision


def evaluate(address, response):
    if isinstance(response, list):
        if not response:
            response = {}
        elif len(response) == 1:
            response = response[0]
    if not isinstance(response, dict):
        raise ValueError("expected_one_smarty_result")
    analysis, components, metadata = (response.get(key, {}) for key in ("analysis", "components", "metadata"))
    if not all(isinstance(item, dict) for item in (analysis, components, metadata)):
        raise ValueError("invalid_smarty_result")

    def text(container, key):
        value = container.get(key)
        return value.strip()[:300] if isinstance(value, str) else ""

    dpv = text(analysis, "dpv_match_code").upper()
    city = text(components, "city_name").upper()
    default_city = text(components, "default_city_name").upper()
    state = text(components, "state_abbreviation").upper()
    zipcode = text(components, "zipcode")
    delivery = text(response, "delivery_line_1")
    last_line = text(response, "last_line")
    rdi = text(metadata, "rdi")
    locality_ok = address["city"] in {city, default_city} and state == address["state"] and zipcode == address["zip"]
    # USPS standardization requires a complete returned line and locality components.
    usps = bool(delivery and last_line and city and state and re.fullmatch(r"[0-9]{5}", zipcode))
    checks, decision = rules(dpv, locality_ok, usps, rdi)
    return {"simulated": False, "checks": checks, "decision": decision, "rdi": rdi,
            "provider_evidence": {"dpv_match_code": dpv, "city_name": city,
                                  "default_city_name": default_city, "state_abbreviation": state,
                                  "zipcode": zipcode, "delivery_line_1": delivery, "last_line": last_line,
                                  "rdi": rdi}}
