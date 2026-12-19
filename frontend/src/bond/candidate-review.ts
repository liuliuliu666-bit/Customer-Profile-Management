import type { CaseFieldCandidateGroup } from "./contract";

const statusLabels: Record<string, string> = {
  suggested: "建议候选",
  competing: "评分竞争",
  low_confidence: "低置信候选",
  review: "待复核",
  conflict: "冲突硬失败",
  adopted: "已人工采用",
  rejected: "未采用",
};

const reasonLabels: Record<string, string> = {
  document_subject_conflict: "单文件歧义",
  cross_document_subject_conflict: "跨文件主体冲突",
  registry_conflict: "登记号/州互斥",
  ein_conflict: "税号锚点互斥",
  subject_mismatch: "与主主体不一致",
  label_blur: "标签模糊",
  value_conflict: "字段值冲突",
};

const variantLabels: Record<string, string> = {
  exact: "原件一致",
  format_variant: "格式变体，已合并",
  ocr_variant: "OCR 变体，已合并",
};

export function candidateGroupLabel(group: Pick<CaseFieldCandidateGroup, "status" | "agent_recommended">) {
  if (group.agent_recommended) return "模型建议";
  return statusLabels[group.status || ""] || "候选";
}

export function candidateReasonLabel(code?: string | null) {
  return reasonLabels[code || ""] || "需人工复核";
}

export function variantKindLabel(kind?: string) {
  return variantLabels[kind || ""] || "候选变体";
}

export function mergedVariantLabel(group: Pick<CaseFieldCandidateGroup, "variants">) {
  const variants = group.variants || [];
  if (variants.length <= 1) return "采用并保存";
  if (variants.some(item => item.variant_kind === "ocr_variant")) return "采用并合并 OCR 变体";
  return "采用并合并格式变体";
}

export function candidateGroupSources(group: Pick<CaseFieldCandidateGroup, "sources" | "rejected_sources">) {
  return {
    accepted: group.sources || [],
    rejected: group.rejected_sources || [],
  };
}
