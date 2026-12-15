"""用 20 个合成候选双跑旧判定和适配判定，差异非零时返回 1。

输入地址本身含套间号而标准地址丢号的单独规则由 test_smarty.py 覆盖；
这里固定输入/标准地址的套间状态一致，用于确认移植没有改变既有矩阵。
"""
from hashlib import sha256
import json
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from backend.app.services import smarty


def legacy_decide(candidate, address):
    analysis = candidate.get("analysis") or {}
    metadata = candidate.get("metadata") or {}
    components = candidate.get("components") or {}
    dpv = str(analysis.get("dpv_match_code") or "").upper()
    rdi = str(metadata.get("rdi") or "").strip()
    city_ok = (components.get("city_name") or "").casefold() == address["city"].casefold()
    state_ok = str(components.get("state_abbreviation") or "").upper() == address["state"].upper()
    zip_ok = str(components.get("zipcode") or "")[:5] == address["zipcode"][:5]
    active = str(analysis.get("active") or "").upper()
    vacant = str(analysis.get("dpv_vacant") or "").upper()
    record_type = str(metadata.get("record_type") or "").upper()
    cmra = str(analysis.get("dpv_cmra") or "").upper()
    footnotes = str(analysis.get("dpv_footnotes") or "").upper()
    precision = str(metadata.get("precision") or "").upper()
    full = bool(candidate.get("delivery_line_1") and candidate.get("last_line"))
    hard = (dpv == "N" or active == "N" or vacant == "Y" or record_type == "P"
            or "R7" in footnotes or not full or not (city_ok and state_ok and zip_ok))
    if hard:
        return "invalid"
    if (active != "Y" or not rdi or dpv in {"", "S", "D"} or cmra == "Y"
            or precision not in {"ROOFTOP", "PARCEL", "PARCEL-CENTER"}
            or rdi.casefold() not in {"commercial", "residential", "mixed"}):
        return "review"
    if dpv == "Y" and rdi.casefold() == "commercial":
        return "valid_commercial"
    return "valid_noncommercial"


def candidate(index):
    modes = (
        ("Y", "Commercial", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("Y", "Residential", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("Y", "Mixed", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("S", "Commercial", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("D", "Commercial", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("N", "Commercial", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("Y", "Commercial", "N", "N", "A", "S", "N", "ROOFTOP"),
        ("Y", "Commercial", "Y", "Y", "A", "S", "N", "ROOFTOP"),
        ("Y", "Commercial", "Y", "N", "R7", "S", "N", "ROOFTOP"),
        ("Y", "Commercial", "Y", "N", "A", "P", "N", "ROOFTOP"),
        ("Y", "Commercial", "Y", "N", "A", "S", "Y", "ROOFTOP"),
        ("Y", "", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("Y", "Office", "Y", "N", "A", "S", "N", "ROOFTOP"),
        ("Y", "Commercial", "Y", "N", "A", "S", "N", ""),
        ("Y", "Commercial", "Y", "N", "A", "S", "N", "PARCEL"),
    )
    mode = modes[index % len(modes)]
    dpv, rdi, active, vacant, footnotes, record_type, cmra, precision = mode
    street = f"{100 + index} SAMPLE ST"
    if index % 2 == 0:
        street += f" STE {100 + index}"
    return {
        "delivery_line_1": street,
        "last_line": "SAMPLE CITY, CA 90000",
        "components": {"city_name": "SAMPLE CITY", "state_abbreviation": "CA", "zipcode": "90000"},
        "analysis": {"dpv_match_code": dpv, "active": active, "dpv_vacant": vacant,
                     "dpv_footnotes": footnotes, "dpv_cmra": cmra},
        "metadata": {"rdi": rdi, "record_type": record_type, "precision": precision},
    }


def main():
    differences = []
    for index in range(20):
        value = candidate(index)
        street = value["delivery_line_1"]
        address = smarty.address_components(f"{street}, SAMPLE CITY, CA 90000")
        legacy = legacy_decide(value, address)
        adapted = smarty.decide(value, address)["status"]
        if legacy != adapted:
            differences.append({"index": index, "legacy": legacy, "adapted": adapted})
    report = {"total": 20, "differences": differences,
              "digest": sha256(json.dumps(differences, sort_keys=True).encode()).hexdigest()}
    output = WORKSPACE / ".local" / "address-rule-comparison.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
