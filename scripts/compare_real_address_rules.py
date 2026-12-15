"""用本机真实库最近 20 档地址回执双跑规则与状态映射。"""
from hashlib import sha256
import json
import sqlite3
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKSPACE))

from backend.app.services import smarty

DB = WORKSPACE / ".local" / "recognition" / "cases.sqlite3"
OUTPUT = WORKSPACE / ".local" / "address-real-rule-comparison.json"


def legacy_decide(candidate, address):
    """移植前的商业判定口径；ZIP9 已由实网回执验证为可接受精度。"""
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
            or precision not in {"ROOFTOP", "PARCEL", "PARCEL-CENTER", "ZIP9"}
            or rdi.casefold() not in {"commercial", "residential", "mixed"}):
        return "review"
    if dpv == "Y" and rdi.casefold() == "commercial":
        return "valid_commercial"
    return "valid_noncommercial"


def latest(db, table, case_no, columns="*"):
    return db.execute(
        f"select {columns} from {table} where case_no=? order by id desc limit 1",
        (case_no,)).fetchone()


def latest_kind(db, case_no, kind):
    return db.execute(
        "select status from address_evidence_versions where case_no=? and kind=? "
        "order by id desc limit 1", (case_no, kind)).fetchone()


def main():
    if not DB.is_file():
        raise SystemExit(f"找不到验收库：{DB}")
    with sqlite3.connect(DB) as db:
        db.row_factory = sqlite3.Row
        rows = list(db.execute("""
            select v.id,v.case_no,v.query,v.metadata_json,v.document_id
            from address_evidence_versions v
            join (
              select case_no,max(id) id from address_evidence_versions
              where kind='smarty_evidence' and metadata_json like '%raw_json%'
              group by case_no
            ) latest on latest.id=v.id
            order by v.captured_at desc limit 20
        """))
        if len(rows) != 20:
            raise SystemExit(f"真实样本不足 20 档：{len(rows)}")
        differences = []
        samples = []
        for row in rows:
            metadata = json.loads(row["metadata_json"] or "{}")
            candidate = json.loads(metadata.get("raw_json") or "{}")
            address = smarty.address_components(row["query"])
            old = legacy_decide(candidate, address)
            new = smarty.decide(candidate, address)["status"]
            street = latest_kind(db, row["case_no"], "street_view")
            challenge = latest(db, "address_evidence_challenges", row["case_no"])
            shot = "present" if row["document_id"] else "absent"
            old_fields = {
                "decision": old,
                "rdi": (candidate.get("metadata") or {}).get("rdi"),
                "dpv": (candidate.get("analysis") or {}).get("dpv_match_code"),
                "cmra": (candidate.get("analysis") or {}).get("dpv_cmra"),
                "r7": "R7" in str((candidate.get("analysis") or {}).get("dpv_footnotes") or "").upper(),
                "street": street["status"] if street else "not_run",
                "challenge": challenge["status"] if challenge else "none",
                "screenshot": shot,
            }
            new_fields = {**old_fields, "decision": new}
            if old_fields != new_fields:
                differences.append({"version": row["id"], "old": old_fields, "new": new_fields})
            samples.append({"version": row["id"], **new_fields})
    report = {
        "total": len(rows),
        "differences": differences,
        "samples": samples,
        "digest": sha256(json.dumps(samples, sort_keys=True).encode()).hexdigest(),
    }
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"total": report["total"], "differences": differences,
                      "digest": report["digest"]}, ensure_ascii=False))
    return 1 if differences else 0


if __name__ == "__main__":
    raise SystemExit(main())
