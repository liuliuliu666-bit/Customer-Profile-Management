// 隔离分拣及 5182 模拟共用的清单契约，证据坐标沿用 OCR 的单位。
export type SortingStatus = "waiting" | "stored" | "suggested" | "confirmed" | "pending" | "excluded" | "failed";
export interface SortingRegion { page: number; location: number | [number, number, number, number] }
export interface SortingDocument {
  id: string;
  path: string;
  size: number;
  status: SortingStatus;
  group?: string | null;
  kind?: string;
  reason?: string | null;
  pages?: number;
  last_line?: number;
  fields: Record<string, { value: string; regions: SortingRegion[] }>;
  blocks?: string[];
  date_blocks?: string[];
  hard?: string[];
  sha256?: string;
  vision_fields?: string[];
  person?: { value: string; regions: SortingRegion[] } | null;
  observations?: (SortingRegion & { document_id: string })[];
  address_vision_evidence?: (SortingRegion & { document_id: string })[];
  barcode_status?: string | null;
  review_stage?: "read" | "type" | "ownership" | "export_hold" | null;
  candidates?: { group: string; name?: string | null; basis?: string | null; evidence: (SortingRegion & { document_id: string })[] }[];
  association?: { group: string; basis: string; proofs: string[]; references?: (SortingRegion & { document_id: string })[] } | null;
  review?: { decision: "assign" | "exclude"; reason: string; by: string; at: string };
}
export interface SortingGroup {
  id: string;
  name: string;
  basis: string;
  conflict?: boolean;
  proofs: string[];
  anchors?: string[];
  state?: string | null;
  ein?: string[];
  registration?: string[];
  ein_name?: string | null;
  ein_name_status?: "ok" | "missing" | "conflict";
  ein_evidence?: (SortingRegion & { document_id: string })[];
  export?: { folder: string; path: string; count: number; exported_on?: string };
}
export interface SortingSummary {
  id: string;
  status: "uploading" | "scanning" | "ready" | "failed";
  created: string;
  version: number;
  scanned: number;
  elapsed_ms?: number | null;
  counts: Record<SortingStatus | "total", number>;
  error?: string;
  mode?: "local" | "approved" | null;
  vision?: { external_calls: number; elapsed_ms?: number; documents_with_candidates?: number; timeout?: number; unavailable?: number } | null;
}
export interface SortingBatch extends SortingSummary {
  capabilities?: { barcode: string; portrait: string } | null;
  assigned_blocked?: number;
  mock?: boolean;
  vision_available?: boolean;
  documents: SortingDocument[];
  groups: SortingGroup[];
}
export interface SortingOriginal { page: number; pages: number; image?: string; lines?: [number, string][] }
export interface SortingExportInput { version: number; group: string }
export interface SortingPlan {
  revision: string;
  company: string;
  folder: string;
  exported_on: string;
  directory: string;
  included: { id: string; path: string; file: string }[];
  excluded: { id: string; path: string; reason: string }[];
  pending: { id: string; path: string; reason: string }[];
}
export interface SortingDelivery {
  token: string;
  folder: string;
  manifest: {
    folder: string;
    exported_on: string;
    company: string;
    documents: { id: string; file: string; sha256: string }[];
  };
}

export const sortingStatusLabels: Record<SortingStatus, string> = {
  waiting: "待上传", stored: "已接收", suggested: "已建议归属", confirmed: "人工确认",
  pending: "待确认", excluded: "已排除", failed: "识别失败"
};
export const sortingReviewStageLabels = { read: "原件读取", type: "类型待核",
  ownership: "归属证据不足", export_hold: "已归组 · 导出受限" };
export const sortingReasonLabels: Record<string, string> = {
  invalid_path: "无效的相对路径", hidden_file: "隐藏或系统文件", unsupported_format: "格式不支持",
  empty_file: "文件为空", file_too_large: "文件超过单份限制", duplicate_material: "原件摘要重复",
  no_text: "未找到可读正文", unreadable: "原件损坏、加密、超限或无法识别",
  multiple_companies: "同一文件出现多家公司", multiple_ein: "同一文件含多个 EIN",
  multiple_registration: "同一文件含多个州登记号", company_identifier_conflict: "同名异号或编号关联不同公司",
  ein_and_filing: "EIN 通知与州登记正文交叉核对", independent_filings: "两类独立公司登记正文相符",
  located_registration: "加州登记正文有可定位的公司名与州登记号",
  located_ein: "税号信有可定位的纳税主体与 EIN",
  authority_subject: "公司主体正文与编号锚点一致",
  same_identifier: "附件编号与公司锚点一致",
  located_person_relationship: "持证人与公司文件中的明确人员角色一致",
  located_person_record_relationship: "人员资料正文与公司文件中的明确人员角色一致",
  located_photo_relationship: "本机唯一证件照匹配，且证件已有明确公司关系",
  located_address: "门牌、街道与邮编命中已核验公司地址",
  located_address_approved_crop: "获准脱敏裁图补读的街址命中已核验公司地址",
  partial_address: "仅命中部分街址，缺少邮编或独立公司证据",
  shared_address: "多个公司命中，需独立编号或其他归属证据",
  multiple_complete_addresses: "正文含多个完整街址，需核对材料指向的是哪一个",
  address_crop_conflict: "本地读出的街址与补读证据矛盾，请对照原件",
  address_not_verified: "已读完整街址，未命中本批已验证公司",
  address_not_read: "未读出完整门牌、街道和邮编",
  image_no_readable_address: "图片可查看，未识别到可核对的正文或地址",
  linked_identity_back: "证件背面完整编号与已归属正面一致",
  identity_back_no_number: "证件背面未读出可核对的完整编号",
  identity_barcode_dependency: "扫描环境缺少或无法载入 PDF417 解码组件",
  identity_back_needs_front: "已有完整编号，仍需唯一匹配的正面与公司证据",
  identity_back_unpaired: "证件正反面尚未核对，暂缓导出",
  ssn_needs_person_proof: "缺少独立人员对应与公司关系证据",
  person_name_only: "人员姓名命中，仍缺独立证据",
  located_ssn_identity_relationship: "完整姓名、出生日期和公司人员关系一致",
  photo_not_approved: "该照片与证件尚无同批本机比对授权",
  photo_no_linked_identity: "没有证据已确认公司关系的匹配证件",
  photo_match_unavailable: "本机模型未配置，或证件照质量不足以排除其他匹配",
  photo_no_unique_match: "未得到唯一可靠的证件照匹配",
  person_multiple_companies: "持证人关联多家公司，缺少唯一公司依据",
  state_conflict: "登记州证据冲突",
  insufficient_company_evidence: "公司归属证据不足", no_corroboration: "缺少可交叉核对的归属正文",
  identity_requires_link: "需核对持证人与公司的关联证据", unclassified: "正文材料类型待核",
  suggested: "已找到公司正文依据", different_group: "归属本批其他公司",
  manual_exclusion: "人工排除", expired: "证件已过期", term_exceeded: "证件有效期超限",
  date_order: "证件日期顺序异常", issue_future: "签发日期在未来",
  issue_missing: "签发日期缺失", issue_unreadable: "签发日期标签已定位，值无法辨认",
  expiry_soon: "证件将在 6 个月内到期（提醒，不阻塞导出）",
  expiry_unreadable: "到期日期不明", holder_review: "持证人姓名待核",
  identity_type_review: "证件类型待核", layout_unverified: "证件版式未验证"
};
const capabilityLabels: Record<string, string> = { available: "可用", unavailable: "组件不可用", missing_dependency: "缺少依赖",
  not_read: "未读出有效条码", decoded: "已读出条码" };
export const sortingCapability = (state?: string | null) => capabilityLabels[state ?? ""] || "未记录";
export const sortingReason = (value?: string | null) => value ? sortingReasonLabels[value] || "需要人工复核" : "—";
