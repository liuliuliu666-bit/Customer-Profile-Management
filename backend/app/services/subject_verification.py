"""证件持证人、OpenCorporates 人员与公司 Officers 的主体一致性规则。

页面解析只提供结构事实；本模块输出独立于页面文案的主体核验版本。姓名是唯一
通过依据，证件号、出生日期、地址和公司状态只辅助复核或阻断。
"""
from __future__ import annotations

from datetime import date, datetime
import re
import unicodedata

from backend.app.services import role_policy

RULE_VERSION = "subject-verification-v3"
DISSOLVED_STATUSES = {"dissolved", "liquidated", "strike_off"}
KNOWN_STATUSES = {"active", "inactive", "dissolved", "liquidated", "strike_off"}
classify_role = role_policy.classify_role
normalize_state = role_policy.normalize_state


def map_company_status(value):
    text = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
    if not text:
        return "unknown"
    if re.search(r"\b(?:strike off|struck off|striking off|strike-off)\b", text):
        return "strike_off"
    if re.search(r"\bliquidat(?:ed|ion|ing)\b", text):
        return "liquidated"
    if re.search(r"\bdissolv(?:ed|ution|ing)\b", text):
        return "dissolved"
    if re.search(r"\binactive\b", text):
        return "inactive"
    if re.search(r"\bactive\b|\bgood standing\b", text):
        return "active"
    return "unknown"


def name_tokens(value):
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return tuple(sorted(token for token in re.findall(r"[a-z0-9]+", text) if token))


def same_name(left, right):
    a, b = name_tokens(left), name_tokens(right)
    # MRZ 常把复合名写成连续串，公开页面则可能按词分开。
    return bool(a) and (a == b or "".join(a) == "".join(b))


def _ended(value, today):
    text = str(value or "").strip()
    if not text:
        return False
    for parser in (
        lambda: datetime.fromisoformat(text.replace("Z", "+00:00")).date(),
        lambda: datetime.strptime(text, "%d %b %Y").date(),
        lambda: datetime.strptime(text, "%b %d, %Y").date(),
    ):
        try:
            return parser() < today
        except ValueError:
            continue
    return False


def _result(status, reasons, *, company_status="unknown", holder_companies=None,
            company_officers=None, legal_representative=None, subject_consistent=False,
            evidence_version=None, policy=None):
    policy = policy or role_policy.fallback_policy()
    return {
        "status": status,
        "company_status": company_status,
        "holder_companies": holder_companies or [],
        "company_officers": company_officers or [],
        "legal_representative": legal_representative,
        "subject_consistent": subject_consistent,
        "dissolved": company_status in DISSOLVED_STATUSES,
        "evidence_version": evidence_version or [],
        "rule_version": RULE_VERSION,
        "status_policy_version": role_policy.STATUS_POLICY_VERSION,
        "role_policy_version": policy.get("version"),
        "role_policy_version_id": policy.get("version_id"),
        "matched_state": policy.get("state_key"),
        "matched_company_type": policy.get("company_type_key"),
        "policy_snapshot": policy,
        "reasons": reasons,
    }


def decide(holder, company_meta, officer_meta, evidence_version=None, *, today=None, policy=None):
    today = today or date.today()
    company = (company_meta or {}).get("detail") or {}
    person = (officer_meta or {}).get("person") or {}
    officers = (officer_meta or {}).get("officers") or {}
    policy = policy or role_policy.fallback_policy(
        company.get("jurisdiction"), company.get("company_type"))
    status = map_company_status(company.get("status_raw"))
    holder_companies = person.get("companies") or []
    officer_rows = officers.get("rows") or []
    holder_missing = not str(holder or "").strip()
    reasons = []
    level = 0
    legal_role = None
    consistent = False

    def review(reason, severity=1):
        nonlocal level
        reasons.append(reason)
        level = max(level, severity)

    if status in DISSOLVED_STATUSES:
        review(f"公司状态已终止：{status}", 3)
    if holder_missing:
        review("证件持证人缺失，需补件")
    if (company_meta or {}).get("failure") or (officer_meta or {}).get("failure"):
        review((company_meta or {}).get("failure") or (officer_meta or {}).get("failure"),
               1 if holder_missing else 2)
    company_count = (company_meta or {}).get("result_count")
    if company_count == 0:
        review("公司地址搜索为 0 结果")
    if isinstance(company_count, int) and company_count > 1:
        review("公司地址命中多家公司")
    if company_count == 1 and (not company.get("legal_name") or not company.get("company_number")):
        review("公司详情缺失法定名或注册号", 2)
    if status == "unknown":
        review(f"公司状态未知：{company.get('status_raw') or '缺失'}")
    if status == "inactive":
        review("公司处于 Inactive，需补件" if policy.get("inactive_action") == "supplement"
               else "公司处于 Inactive，需人工待审")

    actual_name = person.get("name") or ""
    if not same_name(holder, actual_name):
        review(f"持证人与人员详情姓名不一致：{holder} / {actual_name or '缺失'}")
    else:
        consistent = True
    if len(holder_companies) == 1:
        role = holder_companies[0]
        if company.get("company_number") and role.get("company_number") and \
                company["company_number"] != role["company_number"]:
            review("人员任职公司与地址命中公司不一致")
            consistent = False
        if role.get("end_date") and _ended(role.get("end_date"), today):
            review(f"任职已结束：{role.get('end_date')}")
            consistent = False
    else:
        review("人员详情无任职公司" if not holder_companies else "人员详情命中多家公司")
        consistent = False

    matches = [row for row in officer_rows if same_name(row.get("name"), holder)]
    if not matches:
        review("持证人未出现在当前公司 Officers")
        consistent = False
    elif len(matches) > 1:
        review("当前公司 Officers 出现同名多条")
        consistent = False
    else:
        matched_role = matches[0].get("role")
        role_class = matches[0].get("role_class") or classify_role(matched_role)
        if role_class in policy.get("responsible_roles", ()):
            legal_role = True
        elif role_class in policy.get("ignored_roles", ()):
            legal_role = False
            review(f"Officers 角色不足以证明负责人：{matched_role or '缺失'}（{role_class}）")
            consistent = False
        else:
            legal_role = False
            review(f"Officers 角色需人工判断：{matched_role or '缺失'}（{role_class}）")
            consistent = False
        if matches[0].get("end_date") and _ended(matches[0].get("end_date"), today):
            review(f"Officers 任职已结束：{matches[0].get('end_date')}")
            legal_role = False
            consistent = False

    final = "blocked" if level >= 3 else "failed" if level >= 2 else \
        "needs_review" if level >= 1 else "passed"
    return _result(final, reasons, company_status=status, holder_companies=holder_companies,
                   company_officers=officer_rows, legal_representative=legal_role,
                   subject_consistent=consistent and final == "passed",
                   evidence_version=evidence_version, policy=policy)
