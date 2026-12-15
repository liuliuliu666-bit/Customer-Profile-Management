// 档案详情的旧版字段目录，保留 backend/app/fields.py 中的分组、顺序与必填定义。
// 目录只补全展示，写入资格和值、来源由当前档案接口提供。
import type { CaseField } from "./contract";

type FieldSpec = readonly [key: string, label: string, required?: boolean, sensitive?: boolean];
const catalog: Record<string, readonly FieldSpec[]> = {
  company: [
    ["company.name", "公司名称", true, false],
    ["company.entity_type", "公司类型"],
    ["company.state", "注册州", true, false],
    ["company.registration_no", "州注册号", true, false],
    ["company.filing_date", "注册日期", true, false],
    ["company.ein", "联邦税号 EIN", true, false],
    ["company.ein_name_control", "EIN 名称控制码"],
    ["company.ein_notice_date", "EIN 通知日期"],
    ["company.registered_agent_name", "注册代理人"],
    ["company.registered_agent_address", "注册代理人地址"],
    ["company.principal_address", "主要办公地址"],
    ["company.mailing_address", "通讯地址"],
    ["company.organizer", "组织人"],
    ["company.responsible_party", "税务责任人"],
    ["company.management", "管理方式"],
    ["company.management_structure", "管理结构（注册文件）"],
    ["company.dissolution", "存续期限"],
    ["company.email", "注册邮箱（注册文件）"]
  ],
  person: [
    ["person.full_name", "姓名", true, false],
    ["person.last_name", "姓"],
    ["person.first_name", "名"],
    ["person.middle_name", "中间名"],
    ["person.dob", "出生日期", true, false],
    ["person.sex", "性别"],
    ["person.id_number", "证件号码", true, true],
    ["person.id_state", "证件签发州"],
    ["person.id_class", "证件类别"],
    ["person.id_issue_date", "证件签发日期"],
    ["person.id_expiry_date", "证件有效期至", true, false],
    ["person.address", "住址", true, false],
    ["person.height", "身高"],
    ["person.weight", "体重"],
    ["person.eyes", "眼睛颜色"],
    ["person.document_discriminator", "证件识别码 DD", false, true],
    ["person.id_barcode", "证件条码", false, true]
  ],
  contact: [
    ["contact.email", "联系邮箱", true, false],
    ["contact.phone", "联系电话", true, false],
    ["contact.company_email", "公司邮箱"]
  ],
  witness: [
    ["witness.full_name", "姓名"],
    ["witness.last_name", "姓"],
    ["witness.first_name", "名"],
    ["witness.middle_name", "中间名"],
    ["witness.dob", "出生日期"],
    ["witness.sex", "性别"],
    ["witness.id_number", "证件号码", false, true],
    ["witness.id_state", "证件签发州"],
    ["witness.id_class", "证件类别"],
    ["witness.id_issue_date", "证件签发日期"],
    ["witness.id_expiry_date", "证件有效期至"],
    ["witness.address", "住址"],
    ["witness.height", "身高"],
    ["witness.weight", "体重"],
    ["witness.eyes", "眼睛颜色"],
    ["witness.document_discriminator", "证件识别码 DD", false, true],
    ["witness.id_barcode", "证件条码", false, true]
  ]
};

const groupNames: Record<string, string> = {
  company: "公司信息", person: "个人信息", contact: "联系方式", witness: "见证人信息", officer: "其他证件信息"
};

// 仅合并含义一致的旧键。证件类型和证件类别、待核验地址和主要办公地址均保留独立。
const aliases = new Map([
  ["person.full_name", "officer.name"],
  ["person.id_issue_date", "officer.id_issue"],
  ["person.id_expiry_date", "officer.id_expire"]
]);

export function archiveFieldGroups(incoming: readonly CaseField[] = []) {
  const remaining = new Map(incoming.map(field => [field.key, field]));
  const groups = new Map<string, CaseField[]>();
  for (const [group, specs] of Object.entries(catalog)) {
    groups.set(group, specs.map(([key, label, required = false, sensitive = false]) => {
      const alias = aliases.get(key);
      const primary = remaining.get(key);
      const previous = alias ? remaining.get(alias) : undefined;
      remaining.delete(key);
      // 并存且值不一致时保留两项及各自证据，避免旧档值被覆盖。
      const field = primary?.value ? primary : previous?.value ? previous : primary ?? previous;
      if (alias && (field === previous || !previous?.value || previous.value === primary?.value)) {
        remaining.delete(alias);
      }
      return { ...field, key: field?.key ?? key, label, group, required, sensitive: sensitive || field?.sensitive };
    }));
  }

  for (const field of remaining.values()) {
    const group = field.group === "company" ? "company-extra" : field.group;
    const fields = groups.get(group) ?? [];
    fields.push(field);
    groups.set(group, fields);
  }
  return [...groups].map(([key, fields]) => ({
    key,
    name: key === "company-extra" ? "其他公司信息" : groupNames[key] ?? "其他字段",
    fields,
    populated: fields.filter(field => field.value?.trim()).length
  }));
}

export function fieldConfidence(field: CaseField): { label: string; score?: number; sources?: number; modelScore?: number } {
  if (field.status === "verified" || field.method === "manual") return { label: "人工确认" };
  if (field.status === "not_present") return { label: "材料明确无此值" };
  if (["conflict", "ownership_review", "low_confidence", "multiple_candidates", "subject_mismatch"].includes(field.status || "")) {
    return { label: field.status === "multiple_candidates" ? "多候选竞争" : field.status === "subject_mismatch" ? "主体不一致" : "待复核" };
  }
  if (field.status === "unextracted") return { label: "规则未覆盖" };
  if (!field.value) return { label: "—" };
  const modelScore = field.confidence != null && Number.isFinite(field.confidence) && field.confidence >= 0 && field.confidence <= 1
    ? Math.round(field.confidence * 100) : undefined;
  const strengths = { strong: 88, standard: 72, weak: 55 } as const;
  const originals = new Map<string, number>();
  let hasLocation = false;
  for (const source of field.sources ?? []) {
    if (source.confidence != null && source.confidence > 0) {
      originals.set(source.evidence_id || String(source.document_id), source.confidence);
    }
    if (source.document_id == null || !(source.line || (source.page && source.bbox))) continue;
    hasLocation = true;
    if (!source.evidence_id || !source.quality || !(source.quality in strengths)) continue;
    const rank = strengths[source.quality];
    originals.set(source.evidence_id, Math.max(rank, originals.get(source.evidence_id) ?? 0));
  }
  const [best, ...others] = [...originals.values()].sort((a, b) => b - a);
  if (best == null) {
    if (field.method === "local_ocr" && hasLocation) return { label: "证据评分（历史）", score: 65, modelScore };
    return { label: "未评分", modelScore };
  }
  // 以当前值最强的原件为基础。较弱来源贡献最多 1 分，所有增量递减并封顶。
  const bonus = others.reduce((sum, rank, index) => sum + Math.min(rank === best ? 4 : 1, [4, 2, 1][index] ?? 0), 0);
  return { label: "证据评分", score: Math.min(best + bonus, 95), sources: originals.size, modelScore };
}
