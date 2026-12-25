import type { BatchCaseResult, BatchContainer, BatchDetail, BatchFile, BatchManifest, BatchMixed, BatchMixedEntry, BatchSheet, BatchSummary } from "./batch-types";
import type { SortingBatch, SortingDelivery, SortingExportInput, SortingOriginal, SortingPlan, SortingSummary } from "./sorting-types";

export interface BondUser {
  id: number;
  username: string;
  display_name?: string;
  role: "user" | "admin" | "superadmin" | string;
  status?: "pending" | "active" | "disabled";
  permissions?: string[];
}

export interface ManagedAccount extends BondUser {
  created_at: string;
  approved_by?: number | null;
  approved_at?: string | null;
  last_login_at?: string | null;
  failed_logins: number;
  locked_until?: number | null;
}

export interface InviteCode {
  id: number;
  code?: string;
  creator: string;
  role: string;
  created_at: number;
  expires_at: number;
  used_by?: string | null;
  used_at?: number | null;
  status: "active" | "expired" | "revoked" | "used";
  revokable: boolean;
}

export interface PermissionItem {
  key: string;
  label: string;
  default: Record<string, boolean>;
  assignable: boolean;
}

export interface PermissionMatrix {
  roles: { key: string; label: string; level: number }[];
  groups: { group: string; items: PermissionItem[] }[];
}

export interface RolePolicyEntry {
  id: number;
  state: string;
  company_type: string;
  responsible_roles: string[];
  review_roles: string[];
  ignored_roles: string[];
  inactive_action: "review" | "supplement";
  terminal_action: "block";
  active: boolean;
}

export interface RolePolicyVersionSummary {
  id: number;
  version: number;
  effective_at: string;
  published_at?: string | null;
  entry_count: number;
}

export interface RolePolicySnapshot {
  id: number;
  version: number;
  status: string;
  effective_at: string;
  published_at?: string | null;
  entries: RolePolicyEntry[];
  versions?: RolePolicyVersionSummary[];
  role_classes?: string[];
  company_types?: string[];
}

export interface AuditEntry {
  id: number;
  actor_account_id?: number | null;
  actor: string;
  target_account_id?: number | null;
  target?: string | null;
  case_no?: string | null;
  resource: string;
  action: string;
  before?: unknown;
  after?: unknown;
  outcome: string;
  created_at: number;
  ip: string;
}

export interface DashboardSnapshot {
  generated_at: number;
  today: { new_cases: number; uploaded_files: number; recognized: number; pending_reviews: number };
  address: { tasks: number; success: number; commercial: number; noncommercial: number;
    no_street: number; challenge: number; failed: number };
  quality: { field_coverage: number; pending_fields: number; subject_conflicts: number;
    package_exceptions: number; avg_processing_ms: number };
  accounts: { pending_review: number; active_admins: number; active_users: number;
    failed_logins_today: number; locked: number };
  worker: { healthy: boolean; status: string; queue: number; queue_counts?: AddressEvidenceQueueCounts;
    last_challenge?: { case_no: string; kind: string; status: string; reason: string; url?: string | null } | null;
    disk_free_bytes: number };
  trends: Record<"7" | "30", { day: string; cases: number; address_success: number;
    address_failed: number; commercial: number }[]>;
  admin_ranking: { admin: string; accounts: number; processed: number; pending: number }[];
  stuck_tasks: { kind: string; case_no: string; status: string; since?: number | null }[];
  permission_changes: { id: number; action: string; actor: string; target?: string | null; created_at: number }[];
}

export interface CaseFilters {
  caseNo: string;
  company: string;
  person: string;
  owner: string;
  type: "" | "own" | "client";
  hasErrors: boolean;
  state?: string;
  status?: string;
  quality?: string;
  completeness?: "" | "complete" | "incomplete" | "missing_company";
  deleted?: boolean;
  batchId?: string;
}

export const emptyFilters = (): CaseFilters => ({
  caseNo: "", company: "", person: "", owner: "", type: "", hasErrors: false,
  state: "", status: "", quality: "", completeness: "", deleted: false, batchId: ""
});

export interface CaseSummary {
  case_no: string;
  batch_id?: number | null;
  batch_name?: string;
  archive_date?: string;
  batch_seq?: string;
  company_name?: string;
  owner_username?: string;
  owner_display_name?: string;
  company_state?: string;
  case_type?: string;
  status: string;
  quality?: string;
  addr?: string;
  address_check?: { conclusion: string; conclusion_label: string; checked_at?: string };
  mail_status?: string;
  sender_mailbox?: string;
  required_present?: number;
  required_total?: number;
  error_count?: number;
  warn_count?: number;
  doc_count?: number;
  updated_at?: string;
  deleted_at?: number;
  display_no?: string;
  materials?: {
    state: "processing" | "review" | "complete";
    missing: string[];
    review: string[];
    unclassified: number;
    auto_archive?: { state: "processing" | "blocked" | "review" | "ready"; ready: boolean; reasons: string[] };
  };
}

export interface CaseDocument {
  id: number;
  filename: string;
  display_name?: string | null;
  doc_type?: string;
  reviewed_type?: string | null;
  person_link?: boolean;
  person_link_basis?: string;
  person_link_confidence?: number;
  classification_basis?: string[];
  classification_confidence?: number;
  other_subject?: boolean;
  role?: string;
  engine?: string;
  ocr_status?: "processing_limit" | "unreadable" | "ocr_failed" | "original_changed" | "no_text" | "no_fields" | "review_required" | "fields_found";
  field_candidates?: string[];
  mime?: string;
  size?: number;
  page_count?: number;
  created_at?: string;
}

export interface CaseFieldSource {
  filename?: string;
  document_id?: number | null;
  page?: number;
  bbox?: [number, number, number, number] | null;
  line?: number | null;
  evidence_id?: string;
  quality?: "strong" | "standard" | "weak";
  confidence?: number;
  confidence_reasons?: string[];
}

export interface CaseFieldCandidateVariant {
  value: string;
  normalized_value?: string;
  variant_kind?: "exact" | "format_variant" | "ocr_variant";
  rejected?: boolean;
  hard_reason?: string | null;
  score?: number;
  sources: CaseFieldSource[];
  rejected_sources?: CaseFieldSource[];
}

export interface CaseFieldCandidateGroup {
  value: string;
  normalized_value?: string;
  group_key?: string;
  rejected?: boolean;
  status?: "suggested" | "competing" | "low_confidence" | "review" | "conflict" | "adopted" | "rejected" | string;
  score?: number;
  reasons?: string[];
  hard_reason?: string | null;
  hard_reasons?: string[];
  agent_recommended?: boolean;
  sources: CaseFieldSource[];
  rejected_sources?: CaseFieldSource[];
  variants?: CaseFieldCandidateVariant[];
}

export interface CaseFieldConflictReason {
  code: string;
  scope: "document" | "archive" | string;
  message: string;
  document_id?: number | null;
}

export interface CaseFieldCandidate {
  value: string;
  rejected?: boolean;
  normalized_value?: string;
  group_key?: string;
  variant_kind?: string;
  hard_reason?: string | null;
  score?: number;
  reasons?: string[];
  sources: CaseFieldSource[];
}

export interface CaseField {
  key: string;
  label: string;
  group: string;
  kind?: string;
  value?: string;
  required?: boolean;
  sensitive?: boolean;
  confidence?: number | null;
  method?: string;
  reason?: string;
  status?: string;
  sources?: CaseFieldSource[];
  candidates?: CaseFieldCandidate[];
  candidate_groups?: CaseFieldCandidateGroup[];
  conflict_scope?: "document" | "archive" | string;
  conflict_reasons?: CaseFieldConflictReason[];
  agent_recommendation?: {
    value: string;
    sources: CaseFieldSource[];
    score?: number;
    reason?: string;
  } | null;
}

export interface CaseDetail {
  case: CaseSummary & { owner_name?: string; created_at?: string; archived_at?: string; note?: string };
  documents?: CaseDocument[];
  fields?: CaseField[];
  address_check?: { conclusion_label?: string; checked_at?: string; simulated?: boolean } | null;
  validations?: { code: string; message: string; status: string; field_key?: string | null }[];
  summary?: { errors?: number; warnings?: number; infos?: number; passed?: number; field_count?: number;
    required_present?: number; required_total?: number };
  meta?: { doc_types?: Record<string, string> };
  sheet_images?: { position: number; kind: string; filename: string; display_name?: string | null; sha256: string }[];
  agent_review?: {
    calls: number;
    success: number;
    timeout: number;
    unavailable: number;
    cache_hits: number;
    improved: string[];
    elapsed_ms: number;
  };
}

export interface AddressReviewItem {
  case_no: string;
  company_name?: string;
  company_state?: string;
  owner_username?: string;
  auto_status: "same" | "different" | "review" | "unprocessed";
  manual_status?: "same" | "different" | "pending" | null;
  status: string;
  file_relation?: string;
  external_status?: string | null;
  conclusion_conflict?: boolean;
  reason: string;
  auto_changed: boolean;
  updated_at?: string;
  manual_external_receipt_id?: number | null;
  smarty_stale?: boolean;
}

export interface AddressReviewEvidence {
  value: string;
  field_key: string;
  confidence?: number;
  page: number;
  bbox?: [number, number, number, number] | null;
  document_id: number;
}

export interface AddressReviewDetail {
  item: AddressReviewItem;
  ein?: AddressReviewEvidence | null;
  filing?: AddressReviewEvidence | null;
  missing: string[];
  address_options: { field_key: string; value: string }[];
  configured: boolean;
  external?: {
    status: string; address_field: string; delivery_line_1?: string; last_line?: string;
    dpv?: string; rdi?: string; checks: { key: string; label: string; value: unknown; pass: boolean; reason: string }[];
    http_status?: number; provider?: string; checked_at?: string; elapsed_ms?: number;
    cache_hit?: boolean; mode?: "api" | "mock";
  } | null;
  config_state?: "valid" | "not_configured" | "invalid_config";
  mode?: "api" | "mock";
}

export interface SmartyBatchPreview {
  cases: number;
  cached: number;
  calls: number;
  remaining: number;
  unsupported: number;
  configured: boolean;
  config_state: string;
}

export interface SmartyBatchItem {
  id: number;
  case_no: string;
  address_field: string;
  status: "queued" | "running" | "succeeded" | "review" | "failed";
  attempts: number;
  reason?: string | null;
}

export interface SmartyBatch {
  id: number;
  status: "queued" | "running" | "paused" | "succeeded" | "cancelled";
  total: number;
  completed: number;
  succeeded: number;
  cached: number;
  failed: number;
  calls: number;
  pause_reason?: string | null;
  items: SmartyBatchItem[];
}

export type AddressEvidenceKind = "smarty_evidence" | "opencorporates_company" |
  "opencorporates_officer" | "street_view" | "subject_verification";

export interface AddressEvidenceVersion {
  id: number;
  kind: AddressEvidenceKind;
  status: "queued" | "running" | "needs_login" | "needs_network" | "needs_review" | "succeeded" | "failed";
  url?: string | null;
  query?: string | null;
  document_id?: number | null;
  captured_at?: number | string | null;
  captured_by?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  attempts: number;
  error?: string | null;
  invalid: boolean;
  note?: string | null;
  superseded: boolean;
  manual: boolean;
  metadata: Record<string, unknown>;
}

/** 采集接口使用 Unix 秒，兼容已有的 ISO 时间字符串，避免按毫秒显示为 1970 年。 */
export function evidenceTime(value: AddressEvidenceVersion["captured_at"]) {
  if (!value) return "";
  const time = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  return Number.isFinite(time.getTime()) ? time.toISOString() : "";
}

/** 旧版把 Officers 零命中记为成功。仅修正展示，不改写历史证据。 */
export function evidenceDisplayStatus(version: AddressEvidenceVersion) {
  return version.kind === "opencorporates_officer" && !version.manual &&
    version.status === "succeeded" && version.metadata.result_count === 0 ? "needs_review" : version.status;
}

export interface AddressEvidenceGroup {
  kind: AddressEvidenceKind;
  label: string;
  latest?: AddressEvidenceVersion | null;
  history: AddressEvidenceVersion[];
}

export interface AddressEvidenceDetail {
  case_no: string;
  status: string;
  auto_start: boolean;
  auto_enabled?: boolean;
  active_status?: AddressEvidenceVersion["status"] | null;
  active_reason?: string | null;
  active_batch_id?: number | null;
  groups: AddressEvidenceGroup[];
  subject_linkage: {
    same_address_companies?: number | null;
    company_status: string;
    address_commercial: string;
    address_rdi?: string | null;
  };
  session: { status: string; reason?: string | null; updated_at: string; profile: string; chrome?: string | null;
    last_domain?: "smarty" | "opencorporates" | "google_maps" | null };
}

export interface AddressEvidenceBatchPreview {
  cases: number;
  unsupported: number;
  artifacts: number;
  concurrency: number;
}

export interface AddressEvidenceBatch {
  id: number;
  status: "queued" | "running" | "paused" | "needs_login" | "needs_network" | "succeeded" | "cancelled";
  origin?: "manual" | "auto" | "backfill" | "control" | "retry" | string;
  scope?: AddressEvidenceControlScope | null;
  launch_group?: string | null;
  created_at?: number;
  updated_at?: number;
  total: number;
  completed: number;
  succeeded: number;
  needs_review: number;
  failed: number;
  pause_reason?: string | null;
  items: {
    id: number;
    case_no: string;
    status: string;
    attempts: number;
    reason?: string | null;
    kinds: AddressEvidenceKind[];
    completed_kinds?: AddressEvidenceKind[];
  }[];
}

export type AddressEvidenceControlScope = "selected" | "current_page" |
  "first_five_pages" | "all_filtered";
export interface AddressControlPreview extends AddressEvidenceBatchPreview {
  token: string;
  total: number;
  entries: AddressEvidencePreflight[];
  batch_sizes: number[];
}

export interface AddressControlReceipt {
  launch_group: string;
  batch_ids: number[];
  results: { case_no: string; status: "started" | "skipped" | "failed";
    code: string; reason: string; batch_id?: number | null }[];
}

export type AddressEvidencePreflightCode = "ready" | "recognition_incomplete" | "no_address" |
  "address_incomplete" | "address_unconfirmed" | "valid_evidence" | "active_task" | "permission_denied";

export interface AddressEvidenceAddressSource {
  document_id?: number;
  filename?: string;
  page?: number;
  line?: number | null;
  bbox?: [number, number, number, number] | null;
  confidence?: number;
  confidence_reasons?: string[];
}

export interface AddressEvidenceAddressCandidate {
  field: string;
  value: string;
  score: number;
  source_kind: string;
  rejection_reason?: string | null;
  complete: boolean;
  components: Record<string, string>;
  sources: AddressEvidenceAddressSource[];
}

export interface AddressEvidencePreflight {
  case_no: string;
  eligible: boolean;
  code: AddressEvidencePreflightCode;
  message: string;
  active_batch_id?: number | null;
  active_item_id?: number | null;
  active_status?: string | null;
  reason?: string | null;
  valid_kinds: AddressEvidenceKind[];
  selected_address?: AddressEvidenceAddressCandidate;
  address_candidates?: AddressEvidenceAddressCandidate[];
}

export interface AddressEvidenceStationState {
  kind: AddressEvidenceKind;
  site: string;
  label: string;
  status: string;
  reason?: string | null;
  captured_at?: number | null;
  challenge_id?: number | null;
}

export interface AddressEvidenceActivityItem {
  id: number;
  case_no: string;
  status: string;
  reason?: string | null;
  attempts: number;
  kinds: AddressEvidenceKind[];
  completed_kinds: AddressEvidenceKind[];
  stations: Record<string, AddressEvidenceStationState>;
  started_at?: number | null;
  heartbeat_at?: number | null;
}

export interface AddressEvidenceActivityBatch {
  id: number;
  owner_id: number;
  status: AddressEvidenceBatch["status"];
  origin: string;
  scope?: AddressEvidenceControlScope | null;
  launch_group?: string | null;
  pause_reason?: string | null;
  total: number;
  completed: number;
  succeeded: number;
  needs_review: number;
  failed: number;
  created_at: number;
  updated_at: number;
  current_case_no?: string | null;
  remaining: number;
  counts: {
    completed: number;
    succeeded: number;
    needs_review: number;
    failed: number;
    waiting_login: number;
    waiting_takeover: number;
    running: number;
    queued: number;
  };
  items: AddressEvidenceActivityItem[];
}

export interface AddressEvidenceActivity {
  auto_enabled: boolean;
  worker: AddressEvidenceDetail["session"] & {
    healthy?: boolean;
    maintenance?: boolean;
    browser_state?: "running" | "idle" | "unavailable";
    heartbeat_age_seconds?: number | null;
  };
  queue_counts: AddressEvidenceQueueCounts;
  batches: AddressEvidenceActivityBatch[];
  summary: {
    active_batches: number;
    next_case_no?: string | null;
    waiting_network?: number;
    current_case_no?: string | null;
    completed: number;
    succeeded: number;
    needs_review: number;
    failed: number;
    waiting_login: number;
    waiting_takeover: number;
    remaining: number;
  };
}

export interface AddressSiteRuntime {
  configured_limit: number;
  current_limit: number;
  active: number;
  interval: number;
  success_streak: number;
  failures: number;
  cooldown_remaining: number;
  reason: string;
}

export type AddressEvidenceQueueCounts = {
  executable: number;
  paused: number;
  waiting_takeover: number;
};

export interface AddressEvidenceSettings {
  auto_enabled: boolean;
  max_workers: number;
  smarty_limit: number;
  opencorporates_limit: number;
  maps_limit: number;
  auto_daily_limit: number;
  pause_on_storage: boolean;
  active_items: number;
  auto_queued: number;
  queue_counts?: AddressEvidenceQueueCounts;
  auto_pause_reason?: string | null;
  auto_day_count: number;
  sites: Record<"smarty" | "opencorporates" | "maps", AddressSiteRuntime>;
}

export interface BackfillPreview {
  eligible: { case_no: string; company: string }[];
  total: number;
  excluded: Record<string, number>;
  truncated: boolean;
  artifacts: number;
  concurrency: number;
}

export interface BackfillBatch extends AddressEvidenceBatch {
  origin: "backfill";
  estimated_remaining: number;
  cursor_item_id?: number | null;
  worker_limit: number;
}

export interface SmartySettings {
  configured: boolean;
  config_state: "valid" | "not_configured" | "invalid_config";
  mode: "api" | "mock";
  auth_id: { set: boolean; masked: string; source: string };
  auth_token: { set: boolean; source: string };
  endpoint: string;
  daily_budget: number;
  concurrency: number;
  interval: number;
  sources: Record<string, string>;
}

export interface RecognitionJob {
  id: number;
  case_no?: string;
  kind?: string;
  force?: number | boolean;
  status: string;
  progress?: number | null;
  message?: string | null;
  error_message?: string | null;
  stage?: string;
  timings?: Partial<Record<"queue_ms" | "ocr_ms" | "read_ms" | "extract_ms" | "total_ms", number>>;
}

export interface CaseJobs {
  items: RecognitionJob[];
  active?: RecognitionJob | null;
}

export type CaseReprocessResult = CaseDetail & { job: RecognitionJob | null };

export type CaseType = "own" | "client";
export type MaterialRole = "primary" | "witness";
export interface CaseUploadResult extends CaseDetail {
  upload?: { added: number; skipped: string[]; accepted?: number; deduped?: number; rejected?: number };
  job?: RecognitionJob | null;
}

export interface CasePackage {
  folder: string;
  version: string;
  ready: boolean;
  historical: boolean;
  manifest_count: number;
  name_basis: "company" | "manual" | "case_number";
  name_source: "case_number" | "legacy_number" | "case_number_fallback";
  items: { document_id: number; original_name: string; export_name: string; kind: string; review: "automatic" | "manual" | "pending"; sha256: string }[];
  sheet_images?: { position: number; kind: string; export_name: string; sha256: string }[];
  exceptions: { document_id: number; original_name: string; relative_path: string; status: string; reason: string; message: string }[];
  rejected: { original_name: string; reason: string }[];
}

export interface BatchPackageCase {
  case_no: string;
  status: "exported" | "skipped" | "failed";
  folder: string;
  reason_code: string;
  reason: string;
}

export interface BatchPackageReport {
  counts: { total: number; exported: number; skipped: number; failed: number };
  cases: BatchPackageCase[];
}

export interface BatchDeleteResult {
  deleted: string[];
  skipped: { case_no: string; reason: string }[];
  denied: string[];
}

/** 批量导出响应头 X-Package-Summary（base64 UTF-8 JSON）；条目明细只在 ZIP 内 manifest.json。 */
export function parsePackageSummary(header: string | null): BatchPackageReport | null {
  if (!header) return null;
  try {
    return JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(header), char => char.charCodeAt(0))));
  } catch {
    return null;
  }
}

export interface CaseManifest {
  folder: string;
  version: string;
  counts: { originals: number; rejected: number; exceptions: number; manifest: number };
  entries: { original_name: string; export_name: string; kind: string; review: string; status: string; sha256: string }[];
  rejected: { original_name: string; reason: string; status: string }[];
  exceptions: { original_name: string; reason_code: string; reason: string; status: string }[];
}

export interface CaseStats {
  total: number;
  archived: number;
  review: number;
  field_count: number;
}

export interface CaseBatchSummary {
  id: number;
  day: string;
  name: string;
  case_type?: string;
  note?: string;
  created_at?: string;
  owner_username?: string;
  total_cases: number;
  needs_review: number;
  recognized: number;
  draft: number;
  archived: number;
  issue_cases: number;
  last_updated?: string | null;
}

export interface CaseBatchDaySummary {
  day: string;
  name: string;
  custom_name: string;
  batch_count: number;
  total_cases: number;
  needs_review: number;
  recognized: number;
  draft: number;
  archived: number;
  issue_cases: number;
  last_updated?: string | null;
}

export interface CaseBatchList {
  items: CaseBatchSummary[];
  days: CaseBatchDaySummary[];
  day?: string | null;
  ungrouped: Omit<CaseBatchSummary, "id" | "name" | "note" | "created_at" | "owner_username" | "case_type">;
}

export interface CaseBatchDeleteResult {
  deleted: boolean;
  batch_id: number;
  deleted_cases: string[];
  skipped: { case_no: string; reason?: string }[];
  denied: string[];
}

interface CasePage {
  items: CaseSummary[];
  total: number;
  limit: number;
  offset: number;
  stats: CaseStats;
}

export type RegistryCounts = Record<string, { address?: number; officer?: number; other?: number }>;

export const isAdmin = (user: BondUser | null) => user?.role === "admin" || user?.role === "superadmin";
export const isSuperadmin = (user: BondUser | null) => user?.role === "superadmin";
export const roleLabel = (role?: string) => role === "superadmin" ? "超级管理员" : role === "admin" ? "管理员" : "普通用户";

const defaultPermissions: Record<string, string[]> = {
  user: ["address.view", "address.collect", "address.retry", "address.manual", "address.invalidate",
    "address.takeover", "address.review", "case.create", "case.edit", "case.package", "case.job"],
  admin: ["address.view", "address.collect", "address.retry", "address.manual", "address.invalidate",
    "address.takeover", "address.review", "case.create", "case.view_all", "case.edit", "case.package",
    "case.job", "case.delete", "config.smarty", "config.threshold", "user.manage", "audit.view"],
  superadmin: ["*"]
};

export const can = (user: BondUser | null, permission: string) => {
  if (!user) return false;
  const values = user.permissions ?? defaultPermissions[user.role] ?? [];
  return values.includes("*") || values.includes(permission);
};

export const menuFor = (user: BondUser | null, sorting = false) => !user ? [] : [
  ...(isSuperadmin(user) ? [{ path: "/dashboard", label: "仪表盘" }] : []),
  ...(can(user, "address.view") ? [{ path: "/batches", label: "大档案" }] : []),
  ...(can(user, "address.view") ? [{ path: "/", label: "档案列表" }] : []),
  ...(can(user, "case.create") ? [{ path: "/new", label: "新建入档" }] : []),
  ...(can(user, "address.view") ? [{ path: "/address-reviews", label: "地址核验" }] : []),
  ...(sorting && can(user, "address.view") ? [{ path: "/sorting", label: "材料分拣" }] : []),
  ...(can(user, "case.view_all") ? [{ path: "/admin/owners", label: "按创建用户查看" }] : []),
  ...(can(user, "user.manage") ? [{ path: "/accounts", label: "账号管理" }] : []),
  ...(can(user, "user.manage") ? [{ path: "/roles", label: "角色权限" }] : []),
  ...(can(user, "audit.view") ? [{ path: "/audit", label: "审计记录" }] : [])
];

export function routeAfterLogin(next: unknown, user: BondUser | null) {
  if (next === "/dashboard" && isSuperadmin(user)) return next;
  if (next === "/accounts" && can(user, "user.manage")) return next;
  if (next === "/roles" && can(user, "user.manage")) return next;
  if (next === "/audit" && can(user, "audit.view")) return next;
  if (next === "/new" || next === "/batch-upload") return next;
  if (typeof next === "string" && /^\/sorting(?:\?batch=[a-f0-9]{32})?$/.test(next)) return next;
  if (next === "/admin/owners" && can(user, "case.view_all")) return next;
  if (typeof next === "string" && /^\/address-reviews\?case=[A-Za-z0-9_-]{1,40}$/.test(next)) return next;
  if (typeof next === "string" && /^\/cases\/[^/?#]+(?:\?(?:from=(?:owners|batch)(?:&batch_id=(?:\d+|ungrouped))?(?:&append=1)?|append=1))?$/.test(next)) {
    return next.includes("from=owners") && !isAdmin(user) ? next.split("?")[0] : next;
  }
  if (typeof next === "string" && /^\/batches(?:\/(?:\d+|ungrouped|day\/\d{4}-\d{2}-\d{2}))?$/.test(next)) return next;
  return "/";
}

export function caseDetailPath(caseNo: string, fromOwners = false, batchId = "") {
  const query = new URLSearchParams();
  if (fromOwners) query.set("from", "owners");
  else if (batchId) query.set("from", "batch");
  if (batchId) query.set("batch_id", batchId);
  const suffix = query.toString();
  return "/cases/" + encodeURIComponent(caseNo) + (suffix ? "?" + suffix : "");
}

export function caseListReturnPath(from: unknown, user: BondUser | null, batchId: unknown = "") {
  if (from === "batch" && typeof batchId === "string" && /^(?:\d+|ungrouped)$/.test(batchId)
    && can(user, "address.view")) return "/batches/" + encodeURIComponent(batchId);
  return from === "owners" && can(user, "case.view_all") ? "/admin/owners" : "/";
}

interface ArchiveListSnapshot {
  form: CaseFilters;
  applied: CaseFilters;
  page: number;
  pageSize: number;
}

type TabStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;
const snapshotKey = "bond:archive-list:v1";
const archiveAccount = (user: BondUser) => user.id + ":" + user.role;

function tabStorage(): TabStorage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

function isFilters(value: unknown): value is CaseFilters {
  if (!value || typeof value !== "object") return false;
  const filters = value as Partial<CaseFilters>;
  return [filters.caseNo, filters.company, filters.person, filters.owner].every(item => typeof item === "string")
    && [filters.state, filters.status].every(item => item === undefined || typeof item === "string")
    && ["", "complete", "incomplete", "missing_company"].includes(filters.completeness ?? "")
    && ["", "own", "client"].includes(filters.type ?? "invalid") && typeof filters.hasErrors === "boolean"
    && (filters.deleted === undefined || typeof filters.deleted === "boolean")
    && (filters.batchId === undefined || typeof filters.batchId === "string");
}

export function readArchiveList(user: BondUser | null, storage = tabStorage()): ArchiveListSnapshot | null {
  if (!user) return null;
  try {
    const saved = JSON.parse(storage?.getItem(snapshotKey) || "null");
    if (saved?.account === archiveAccount(user) && isFilters(saved.form) && isFilters(saved.applied)
      && Number.isInteger(saved.page) && saved.page > 0 && [10, 20, 50, 100, 200, 500, 1000].includes(saved.pageSize)) {
      return { form: saved.form, applied: saved.applied, page: saved.page, pageSize: saved.pageSize };
    }
  } catch {
    // Storage may be disabled by the browser.
  }
  return null;
}

export function saveArchiveList(user: BondUser, snapshot: ArchiveListSnapshot, storage = tabStorage()) {
  try {
    storage?.setItem(snapshotKey, JSON.stringify({ account: archiveAccount(user), ...snapshot }));
  } catch {
    // The archive list remains usable if storage is disabled or full.
  }
}

export function clearArchiveList(storage = tabStorage()) {
  try {
    storage?.removeItem(snapshotKey);
  } catch {
    // Storage may be disabled by the browser.
  }
}

export function routeAccess(path: string, meta: { public?: unknown; admin?: unknown; permission?: unknown;
  superadmin?: unknown },
  next: unknown, user: BondUser | null) {
  if (meta.public) return user ? routeAfterLogin(next, user) : true;
  if (!user) return { name: "login", query: { next: path } };
  if (typeof meta.permission === "string" && !can(user, meta.permission)) return { name: "forbidden" };
  if (meta.superadmin && !isSuperadmin(user)) return { name: "forbidden" };
  if (meta.admin && !isAdmin(user)) return { name: "forbidden" };
  return true;
}

export function documentFilePath(id: number) {
  return "/api/documents/" + encodeURIComponent(id) + "/file";
}

export function archivePath(filters: CaseFilters, page: number, pageSize: number, admin: boolean) {
  const params = new URLSearchParams({
    q: "", limit: String(pageSize), offset: String((page - 1) * pageSize),
    has_errors: filters.hasErrors ? "1" : "0", person: filters.person.trim(),
    owner: admin ? filters.owner.trim() : "", case_type: filters.type,
    case_no: filters.caseNo.trim(), company: filters.company.trim()
  });
  if (filters.state?.trim()) params.set("company_state", filters.state.trim().toUpperCase());
  if (filters.status) params.set("status", filters.status);
  if (filters.quality) params.set("quality", filters.quality);
  if (filters.completeness) params.set("completeness", filters.completeness);
  if (filters.deleted) params.set("deleted", "1");
  if (filters.batchId) params.set("batch_id", filters.batchId);
  return "/api/cases?" + params;
}

const statuses: Record<string, { label: string; type: "success" | "warning" | "primary" | "info" }> = {
  draft: { label: "草稿", type: "info" },
  recognized: { label: "已识别", type: "primary" },
  needs_review: { label: "待复核", type: "warning" },
  archived: { label: "已入档", type: "success" }
};
export const caseStatus = (value: string) => statuses[value] || { label: value || "—", type: "info" as const };
const qualities: Record<string, { label: string; type: "success" | "warning" | "primary" | "info" | "danger" }> = {
  complete: { label: "完整", type: "success" },
  incomplete: { label: "识别完成 · 信息不完整", type: "warning" },
  review: { label: "待复核", type: "warning" },
  technical_failure: { label: "技术失败", type: "danger" },
  processing: { label: "识别中", type: "primary" }
};
export const caseQuality = (value?: string) => value ? qualities[value] || { label: value, type: "info" as const } : null;
export const caseTypeLabel = (value?: string) =>
  value === "own" ? "自有公司" : value === "client" ? "客户公司" : "—";
export const caseBatchTypeLabel = (value?: string) =>
  value === "own" ? "自有公司" : value === "client" ? "客户公司" : "历史未分类";

export function formatDateTime(value?: string) {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString("zh-CN", { hour12: false });
}

export class BondHttpError extends Error {
  status: number;
  readonly detail?: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

function explainError(detail: unknown, status: number) {
  const message = typeof detail === "string" ? detail :
    detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string"
      ? detail.message : "";
  if (message && status === 403 && /CSRF/i.test(message)) return "CSRF 校验失败：" + message;
  if (message && status === 403 && /Origin|来源|正式入口/i.test(message)) {
    return "请求来源（Origin）不在允许列表：" + message;
  }
  if (message) return message;
  if (Array.isArray(detail)) {
    const messages = detail.slice(0, 4).map(item => item?.msg).filter(Boolean);
    if (messages.length) return messages.join(" · ");
  }
  return status >= 500 ? "无法连接 BOND 后端，请检查本机服务" : "请求失败（HTTP " + status + "）";
}

export function createBondApi(fetcher: typeof fetch = fetch, onUnauthorized = () => {}, getEpoch = () => 0,
  createXhr = () => new XMLHttpRequest(), retainUploadOnExpiry = false) {
  const sessionExpired = "登录已失效。请在新标签页重新登录原账号，再回到此页继续。";
  const unknownWrite = "连接中断，提交结果未确认。请先查看档案列表或批次记录，再决定是否重试。";
  let csrfToken = "";
  let csrfPending: Promise<string> | null = null;

  function cookieToken() {
    try {
      for (const part of globalThis.document?.cookie.split(";") ?? []) {
        const [name, ...value] = part.trim().split("=");
        if (name.startsWith("bond_csrf_")) return decodeURIComponent(value.join("="));
      }
    } catch {
      // Sandboxed tests and disabled storage still receive the token from the endpoint body.
    }
    return "";
  }

  async function ensureCsrf(signal?: AbortSignal | null, force = false) {
    if (force) csrfToken = "";
    else csrfToken ||= cookieToken();
    if (csrfToken) return csrfToken;
    // Node unit tests have no CookieJar; their fake fetch usually only understands API calls.
    if (typeof document === "undefined") {
      csrfToken = "node-test-csrf";
      return csrfToken;
    }
    if (!csrfPending) {
      csrfPending = fetcher("/api/auth/csrf", { credentials: "same-origin", cache: "no-store",
        signal: signal ?? undefined })
        .then(async response => {
          const data = await response.json().catch(() => null);
          if (!response.ok) {
            throw new BondHttpError(response.status || 0, "无法取得 CSRF 校验令牌");
          }
          csrfToken = typeof data?.csrf_token === "string" ? data.csrf_token :
            globalThis.crypto?.randomUUID?.() || "browser-csrf";
          return csrfToken;
        })
        .finally(() => { csrfPending = null; });
    }
    return csrfPending;
  }

  function checkStatus(path: string, status: number, detail: unknown, epoch: number, writing = false) {
    if (status === 401 && retainUploadOnExpiry && (path.startsWith("/api/upload-batches") ||
      writing && /^\/api\/cases(?:\/[^/]+\/documents)?$/.test(path))) {
      return new BondHttpError(401, sessionExpired, detail);
    }
    if (status === 401 && !path.startsWith("/api/auth/") && epoch === getEpoch()) onUnauthorized();
    return new BondHttpError(status, explainError(detail, status), detail);
  }

  async function receive(path: string, options: RequestInit = {}, accept = "application/json"): Promise<Response> {
    const epoch = getEpoch();
    const writing = Boolean(options.method && options.method !== "GET");
    let response: Response | null = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const headers = new Headers(options.headers);
      headers.set("Accept", accept);
      if (writing) headers.set("X-CSRF-Token", await ensureCsrf(options.signal, attempt > 0));
      try {
        response = await fetcher(path, { ...options, credentials: "same-origin", cache: "no-store", headers });
      } catch (error) {
        if (options.signal?.aborted) throw error;
        throw new BondHttpError(0, options.method === "POST" && path.startsWith("/api/upload-batches")
          ? unknownWrite : "暂时无法连接 BOND 后端，请检查本机服务");
      }
      if (response.status !== 403 || !writing || attempt > 0) break;
      const detail = await response.clone().json().catch(() => null);
      if (!String(detail?.detail || "").includes("CSRF")) break;
    }
    if (!response) throw new BondHttpError(0, "暂时无法连接 BOND 后端，请检查本机服务");
    if (!response.ok) {
      const data = await response.json().catch(() => null);
      throw checkStatus(path, response.status, data?.detail, epoch, options.method === "POST");
    }
    return response;
  }

  async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
    const response = await receive(path, options);
    const data = await response.json().catch(() => null);
    if (data === null && response.status !== 204) {
      throw new BondHttpError(502, "BOND 后端未返回预期的 JSON 响应");
    }
    return data as T;
  }

  async function postUpload(path: string, form: FormData, onProgress?: (percent: number) => void, signal?: AbortSignal) {
    const epoch = getEpoch();
    const csrf = await ensureCsrf(signal);
    return new Promise<CaseUploadResult>((resolve, reject) => {
      const aborted = () => new DOMException("上传已取消", "AbortError");
      if (signal?.aborted) return reject(aborted());
      const xhr = createXhr();
      const cancel = () => xhr.abort();
      const clean = () => signal?.removeEventListener("abort", cancel);
      xhr.open("POST", path, true);
      xhr.withCredentials = true;
      xhr.setRequestHeader("Accept", "application/json");
      xhr.setRequestHeader("X-CSRF-Token", csrf);
      xhr.upload.onprogress = event => {
        if (event.lengthComputable && event.total > 0) onProgress?.(Math.min(99, Math.round(event.loaded / event.total * 100)));
      };
      xhr.upload.onload = () => onProgress?.(100);
      xhr.onerror = xhr.ontimeout = () => { clean(); reject(new BondHttpError(0, unknownWrite)); };
      xhr.onabort = () => { clean(); reject(aborted()); };
      xhr.onload = () => {
        clean();
        let payload = null;
        try { payload = JSON.parse(xhr.responseText); } catch { /* an HTTP error can have a non-JSON body */ }
        if (xhr.status < 200 || xhr.status >= 300) return reject(checkStatus(path, xhr.status, payload?.detail, epoch, true));
        if (!payload || typeof payload !== "object") return reject(new BondHttpError(502, "BOND 后端未返回预期的 JSON 响应"));
        resolve(payload);
      };
      signal?.addEventListener("abort", cancel, { once: true });
      try { xhr.send(form); } catch (error) { clean(); reject(error); }
    });
  }

  function materialForm(files: (File | { file: File; relativePath: string })[]) {
    const form = new FormData();
    for (const item of files) {
      if ("file" in item) form.append("files", item.file, item.relativePath);
      else form.append("files", item);
    }
    return form;
  }

  const batches = "/api/upload-batches";
  const sorting = "/api/sorting";
  const sortBatch = (id: string) => sorting + "/" + encodeURIComponent(id);
  const batchPath = (batch: string) => batches + "/" + encodeURIComponent(batch);
  const filePath = (batch: string, file: string) => batchPath(batch) + "/files/" + encodeURIComponent(file);
  const post = (signal?: AbortSignal, body?: object): RequestInit => ({
    method: "POST", signal,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {})
  });

  return {
    sortList: (signal?: AbortSignal) => request<{ items: SortingSummary[] }>(sorting, { signal }),
    sortCreate: (files: { path: string; size: number }[], signal?: AbortSignal) =>
      request<{ batch: SortingBatch }>(sorting, post(signal, { files })),
    sortDemo: (signal?: AbortSignal) => request<{ batch: SortingBatch }>(sorting + "/demo", post(signal)),
    sortGet: (id: string, signal?: AbortSignal) => request<{ batch: SortingBatch }>(sortBatch(id), { signal }),
    sortFile: (id: string, doc: string, file: File, signal?: AbortSignal) =>
      request<{ ok: boolean }>(sortBatch(id) + "/files/" + encodeURIComponent(doc), { method: "PUT", body: file, signal }),
    sortStart: (id: string, signal?: AbortSignal) =>
      request<{ batch: SortingBatch }>(sortBatch(id) + "/start", post(signal)),
    sortRescan: (id: string, mode: "local" | "approved", signal?: AbortSignal) =>
      request<{ batch: SortingBatch }>(sortBatch(id) + "/rescan", post(signal, { mode })),
    sortReview: (id: string, body: object, signal?: AbortSignal) =>
      request<{ batch: SortingBatch }>(sortBatch(id) + "/review", post(signal, body)),
    sortPreview: (id: string, body: SortingExportInput, signal?: AbortSignal) =>
      request<{ plan: SortingPlan }>(sortBatch(id) + "/preview", post(signal, body)),
    sortExport: (id: string, body: SortingExportInput & { revision: string; confirmed: boolean }, signal?: AbortSignal) =>
      request<{ batch: SortingBatch }>(sortBatch(id) + "/export", post(signal, body)),
    sortDelivery: (id: string, body: { group: string; version: number }, signal?: AbortSignal) =>
      request<SortingDelivery>(sortBatch(id) + "/delivery", post(signal, body)),
    sortDeliveryContent: (id: string, token: string, part: string, signal?: AbortSignal) =>
      receive(sortBatch(id) + "/delivery/" + encodeURIComponent(part) + "?token=" + encodeURIComponent(token), { signal }, "*/*"),
    sortCompleteDelivery: (id: string, token: string, signal?: AbortSignal) =>
      request<{ batch: SortingBatch }>(sortBatch(id) + "/delivery/complete", post(signal, { token, saved: true })),
    sortCancelDelivery: (id: string, token: string, signal?: AbortSignal) =>
      request<{ ok: boolean }>(sortBatch(id) + "/delivery/cancel", post(signal, { token })),
    sortEvidence: (id: string, doc: string, page: number, line: number, signal?: AbortSignal) =>
      request<SortingOriginal>(sortBatch(id) + "/evidence/" + encodeURIComponent(doc) + "?page=" + page + "&line=" + line, { signal }),
    sortManifest: (id: string, group: string, signal?: AbortSignal) =>
      receive(sortBatch(id) + "/manifests/" + encodeURIComponent(group), { signal }),
    sortReconciliation: (id: string, signal?: AbortSignal) =>
      receive(sortBatch(id) + "/reconciliation", { signal }),
    me: (signal?: AbortSignal) => request<{ user: BondUser }>("/api/auth/me", { signal }),
    csrf: () => ensureCsrf().then(csrf_token => ({ csrf_token })),
    login: (username: string, password: string) => request<{ user: BondUser }>("/api/auth/login", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password })
    }),
    register: (input: { invite_code: string; username: string; display_name: string; password: string }) =>
      request<{ user: BondUser }>("/api/auth/register", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input)
      }),
    logout: () => request<{ ok: boolean }>("/api/auth/logout", { method: "POST" }),
    accounts: (filters: { status?: string; role?: string; q?: string }, signal?: AbortSignal) => {
      const params = new URLSearchParams();
      for (const key of ["status", "role", "q"] as const) if (filters[key]) params.set(key, filters[key]!);
      return request<{ items: ManagedAccount[]; total: number }>("/api/accounts?" + params, { signal });
    },
    account: (id: number, signal?: AbortSignal) => request<ManagedAccount>("/api/accounts/" + id, { signal }),
    approveAccount: (id: number) => request<ManagedAccount>("/api/accounts/" + id + "/approve", post()),
    enableAccount: (id: number) => request<ManagedAccount>("/api/accounts/" + id + "/enable", post()),
    disableAccount: (id: number) => request<ManagedAccount>("/api/accounts/" + id + "/disable", post()),
    unlockAccount: (id: number) => request<ManagedAccount>("/api/accounts/" + id + "/unlock", post()),
    resetAccountPassword: (id: number, password: string) =>
      request<ManagedAccount>("/api/accounts/" + id + "/reset-password", post(undefined, { password })),
    changeAccountRole: (id: number, role: string) =>
      request<ManagedAccount>("/api/accounts/" + id + "/role", post(undefined, { role })),
    setAccountPermissions: (id: number, overrides: Record<string, boolean>) =>
      request<ManagedAccount>("/api/accounts/" + id + "/permissions", post(undefined, { overrides })),
    roles: (signal?: AbortSignal) => request<PermissionMatrix>("/api/roles", { signal }),
    rolePolicies: (signal?: AbortSignal) => request<RolePolicySnapshot>("/api/role-policies", { signal }),
    rolePolicyVersion: (id: number, signal?: AbortSignal) =>
      request<RolePolicySnapshot>("/api/role-policies/versions/" + id, { signal }),
    publishRolePolicies: (entries: Omit<RolePolicyEntry, "id">[]) =>
      request<RolePolicySnapshot>("/api/role-policies/publish", post(undefined, { entries })),
    invites: (signal?: AbortSignal) => request<{ items: InviteCode[] }>("/api/invites", { signal }),
    createInvite: (role: string) => request<InviteCode>("/api/invites", post(undefined, { role })),
    revokeInvite: (id: number) => request<{ ok: boolean }>("/api/invites/" + id + "/revoke", post()),
    audit: (filters: { action?: string; account?: string; case_no?: string; limit: number; offset: number },
      signal?: AbortSignal) => {
      const params = new URLSearchParams({ limit: String(filters.limit), offset: String(filters.offset) });
      for (const key of ["action", "account", "case_no"] as const) if (filters[key]) params.set(key, filters[key]!);
      return request<{ items: AuditEntry[]; total: number; limit: number; offset: number }>("/api/audit?" + params, { signal });
    },
    dashboard: (signal?: AbortSignal) => request<DashboardSnapshot>("/api/dashboard", { signal }),
    listCaseBatches: (day?: string, signal?: AbortSignal) => {
      const query = day ? "?day=" + encodeURIComponent(day) : "";
      return request<CaseBatchList>("/api/case-batches" + query, { signal });
    },
    getCaseBatch: (id: number | string, signal?: AbortSignal) =>
      request<{ batch: CaseBatchSummary }>("/api/case-batches/" + encodeURIComponent(String(id)), { signal }),
    renameCaseBatch: (id: number | string, name: string, signal?: AbortSignal) =>
      request<{ batch: CaseBatchSummary }>("/api/case-batches/" + encodeURIComponent(String(id)),
        { ...post(signal, { name }), method: "PATCH" }),
    deleteCaseBatch: (id: number | string, signal?: AbortSignal) =>
      request<CaseBatchDeleteResult>("/api/case-batches/" + encodeURIComponent(String(id)) + "/delete",
        post(signal)),
    renameCaseBatchDay: (day: string, name: string, signal?: AbortSignal) =>
      request<{ archive: CaseBatchDaySummary }>("/api/case-batches/day/" + encodeURIComponent(day),
        { ...post(signal, { name }), method: "PATCH" }),
    listCases: (filters: CaseFilters, page: number, size: number, admin: boolean, signal?: AbortSignal) =>
      request<CasePage>(archivePath(filters, page, size, admin), { signal }),
    caseDetail: (caseNo: string, signal?: AbortSignal) =>
      request<CaseDetail>("/api" + caseDetailPath(caseNo), { signal }),
    updateField: (caseNo: string, fieldKey: string, value: string, signal?: AbortSignal,
      adoption?: { candidate_group?: string; candidate_value?: string; merge_variants?: boolean }) =>
      request<CaseDetail>("/api" + caseDetailPath(caseNo) + "/fields/" + encodeURIComponent(fieldKey),
        { ...post(signal, { value, ...(adoption || {}) }), method: "PATCH" }),
    createCase: (input: { files: (File | { file: File; relativePath: string })[]; caseNo: string; note: string; caseType: CaseType;
      batchId?: number; batchName?: string; archiveName?: string; excluded?: { path: string; reason: string }[] },
      onProgress?: (percent: number) => void, signal?: AbortSignal) => {
      const form = materialForm(input.files);
      if (input.caseNo.trim()) form.append("case_no", input.caseNo.trim());
      form.append("note", input.note.trim());
      form.append("case_type", input.caseType);
      if (input.batchId) form.append("batch_id", String(input.batchId));
      if (input.batchName?.trim()) form.append("batch_name", input.batchName.trim());
      if (input.archiveName?.trim()) form.append("archive_name", input.archiveName.trim());
      if (input.excluded?.length) form.append("excluded", JSON.stringify(input.excluded));
      return postUpload("/api/cases", form, onProgress, signal);
    },
    addDocuments: (caseNo: string, input: { files: (File | { file: File; relativePath: string })[]; role: MaterialRole;
      excluded?: { path: string; reason: string }[] },
      onProgress?: (percent: number) => void, signal?: AbortSignal) => {
      const form = materialForm(input.files);
      form.append("role", input.role);
      if (input.excluded?.length) form.append("excluded", JSON.stringify(input.excluded));
      return postUpload("/api" + caseDetailPath(caseNo) + "/documents", form, onProgress, signal);
    },
    casePackage: (caseNo: string, signal?: AbortSignal) =>
      request<CasePackage>("/api" + caseDetailPath(caseNo) + "/package", { signal }),
    casePackageZip: (caseNo: string, version: string, signal?: AbortSignal) =>
      receive("/api" + caseDetailPath(caseNo) + "/package/zip?version=" + encodeURIComponent(version), { signal }, "application/zip"),
    casePackageManifest: (caseNo: string, version: string, signal?: AbortSignal) =>
      request<CaseManifest>("/api" + caseDetailPath(caseNo) + "/package/manifest?version=" + encodeURIComponent(version), { signal }),
    casePackageBatch: (caseNos: string[], signal?: AbortSignal) =>
      receive("/api/cases/package-batch", post(signal, { case_nos: caseNos }), "application/zip"),
    progressSheet: (range: { start?: string; end?: string; batchIds?: (string | number)[] }, signal?: AbortSignal) =>
      receive("/api/cases/progress-sheet", post(signal, {
        start: range.start || "", end: range.end || "", batch_ids: range.batchIds || []
      }),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    deleteCases: (caseNos: string[], signal?: AbortSignal) =>
      request<BatchDeleteResult>("/api/cases/delete-batch", post(signal, { case_nos: caseNos, confirm: true })),
    restoreCase: (caseNo: string, signal?: AbortSignal) =>
      request<CaseDetail>("/api" + caseDetailPath(caseNo) + "/restore", post(signal)),
    renameCaseFile: (caseNo: string, source: "document" | "sheet", id: number, name: string) =>
      request<CaseDetail>("/api" + caseDetailPath(caseNo) +
        (source === "document" ? "/documents/" : "/sheet-images/") + id + "/name",
        { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) }),
    setCaseMaterialType: (caseNo: string, id: number, kind: string) =>
      request<CaseDetail>("/api" + caseDetailPath(caseNo) + "/documents/" + id + "/type",
        { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ kind }) }),
    caseJobs: (caseNo: string, signal?: AbortSignal) =>
      request<CaseJobs>("/api" + caseDetailPath(caseNo) + "/jobs", { signal }),
    reprocessCase: (caseNo: string, force: boolean, signal?: AbortSignal) =>
      request<CaseReprocessResult>("/api" + caseDetailPath(caseNo) + "/reprocess?force=" + force, post(signal)),
    retryRecognitionJob: (id: number, signal?: AbortSignal) =>
      request<{ job: RecognitionJob }>("/api/jobs/" + encodeURIComponent(id) + "/retry", post(signal)),
    cancelRecognitionJob: (id: number, signal?: AbortSignal) =>
      request<{ job: RecognitionJob }>("/api/jobs/" + encodeURIComponent(id) + "/cancel", post(signal)),
    armDemoRecognitionFailure: (caseNo: string, signal?: AbortSignal) =>
      request<{ ok: boolean }>("/api/demo" + caseDetailPath(caseNo) + "/fail-next-recognition", post(signal)),
    listUploadBatches: (signal?: AbortSignal, includeFinished = false) =>
      request<{ items: BatchSummary[] }>(batches + "?active_only=" + !includeFinished, { signal }),
    createUploadBatch: (manifest: BatchManifest, signal?: AbortSignal) =>
      request<{ batch: BatchDetail }>(batches, post(signal, manifest)),
    getUploadBatch: (batch: string, signal?: AbortSignal) =>
      request<{ batch: BatchDetail }>(batchPath(batch), { signal }),
    listUploadContainers: (signal?: AbortSignal, includeFinished = false) =>
      request<{ items: BatchContainer[] }>(batches + "/containers?active_only=" + !includeFinished, { signal }),
    createUploadContainer: (body: { name: string; size: number; case_type: "own" | "client";
      pdf_mode?: "auto" | "attachments" | "pages"; note?: string; batch_name?: string; archive_name?: string }, signal?: AbortSignal) =>
      request<{ container: BatchContainer }>(batches + "/containers", post(signal, body)),
    getUploadContainer: (token: string, signal?: AbortSignal) =>
      request<{ container: BatchContainer }>(batches + "/containers/" + encodeURIComponent(token), { signal }),
    putUploadContainerChunk: async (token: string, index: number, blob: Blob, checksum: string,
      signal?: AbortSignal) => {
      const controller = new AbortController();
      const abort = () => controller.abort(signal?.reason);
      const timer = setTimeout(() => controller.abort("chunk_timeout"), 10_000);
      signal?.addEventListener("abort", abort, { once: true });
      if (signal?.aborted) abort();
      try {
        return await request<{ container: BatchContainer }>(
          batches + "/containers/" + encodeURIComponent(token) + "/chunks/" + index, {
            method: "PUT", body: blob, signal: controller.signal,
            headers: { "Content-Type": "application/octet-stream", "X-Chunk-SHA256": checksum }
          });
      } catch (error) {
        if (controller.signal.aborted && !signal?.aborted) {
          throw new BondHttpError(408, "上传分片超时，正在重试");
        }
        throw error;
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
      }
    },
    completeUploadContainer: (token: string, signal?: AbortSignal) =>
      request<{ container: BatchContainer }>(batches + "/containers/" + encodeURIComponent(token) + "/complete", post(signal)),
    updateUploadContainerPreview: (token: string,
      body: { cases: { folder_key: string; folder_name: string; file_tokens: string[] }[] }, signal?: AbortSignal) =>
      request<{ container: BatchContainer }>(batches + "/containers/" + encodeURIComponent(token) + "/preview",
        { method: "PUT", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    confirmUploadContainer: (token: string, signal?: AbortSignal) =>
      request<{ batch: BatchDetail }>(batches + "/containers/" + encodeURIComponent(token) + "/confirm", post(signal)),
    cancelUploadContainer: (token: string, signal?: AbortSignal) =>
      request<{ container: BatchContainer }>(batches + "/containers/" + encodeURIComponent(token) + "/cancel", post(signal)),
    deleteUploadContainer: (token: string, signal?: AbortSignal) =>
      request<{ deleted: boolean }>(batches + "/containers/" + encodeURIComponent(token) + "/delete", post(signal)),
    listUploadMixed: (signal?: AbortSignal, includeFinished = false) =>
      request<{ items: BatchMixed[] }>(batches + "/mixed?active_only=" + !includeFinished, { signal }),
    createUploadMixed: (body: { case_type: "own" | "client"; root_name: string;
      note?: string; batch_name?: string; archive_name?: string;
      entries: { relative_path: string; size: number }[] }, signal?: AbortSignal) =>
      request<{ mixed: BatchMixed }>(batches + "/mixed", post(signal, body)),
    getUploadMixed: (token: string, signal?: AbortSignal) =>
      request<{ mixed: BatchMixed }>(batches + "/mixed/" + encodeURIComponent(token), { signal }),
    getUploadMixedEntry: (token: string, entry: string, signal?: AbortSignal) =>
      request<{ entry: BatchMixedEntry }>(batches + "/mixed/" + encodeURIComponent(token) + "/entries/" + encodeURIComponent(entry), { signal }),
    putUploadMixedChunk: async (token: string, entry: string, index: number, blob: Blob, checksum: string,
      signal?: AbortSignal) => {
      const controller = new AbortController();
      const abort = () => controller.abort(signal?.reason);
      const timer = setTimeout(() => controller.abort("chunk_timeout"), 10_000);
      signal?.addEventListener("abort", abort, { once: true });
      if (signal?.aborted) abort();
      try {
        return await request<{ entry: BatchMixedEntry }>(
          batches + "/mixed/" + encodeURIComponent(token) + "/entries/" + encodeURIComponent(entry) +
            "/chunks/" + index, {
            method: "PUT", body: blob, signal: controller.signal,
            headers: { "Content-Type": "application/octet-stream", "X-Chunk-SHA256": checksum }
          });
      } catch (error) {
        if (controller.signal.aborted && !signal?.aborted) {
          throw new BondHttpError(408, "上传分片超时，正在重试");
        }
        throw error;
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
      }
    },
    completeUploadMixed: (token: string, signal?: AbortSignal) =>
      request<{ mixed: BatchMixed }>(batches + "/mixed/" + encodeURIComponent(token) + "/complete", post(signal)),
    updateUploadMixedPreview: (token: string,
      body: { cases: { folder_key: string; folder_name: string; file_tokens: string[] }[] }, signal?: AbortSignal) =>
      request<{ mixed: BatchMixed }>(batches + "/mixed/" + encodeURIComponent(token) + "/preview",
        { method: "PUT", signal, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    confirmUploadMixed: (token: string, signal?: AbortSignal) =>
      request<{ batch: BatchDetail }>(batches + "/mixed/" + encodeURIComponent(token) + "/confirm", post(signal)),
    cancelUploadMixed: (token: string, signal?: AbortSignal) =>
      request<{ mixed: BatchMixed }>(batches + "/mixed/" + encodeURIComponent(token) + "/cancel", post(signal)),
    deleteUploadMixed: (token: string, signal?: AbortSignal) =>
      request<{ deleted: boolean }>(batches + "/mixed/" + encodeURIComponent(token) + "/delete", post(signal)),
    getUploadFile: (batch: string, file: string, signal?: AbortSignal) =>
      request<{ file: BatchFile }>(filePath(batch, file), { signal }),
    putUploadChunk: async (batch: string, file: string, index: number, blob: Blob, checksum: string,
      signal?: AbortSignal) => {
      const controller = new AbortController();
      const abort = () => controller.abort(signal?.reason);
      const timer = setTimeout(() => controller.abort("chunk_timeout"), 10_000);
      signal?.addEventListener("abort", abort, { once: true });
      if (signal?.aborted) abort();
      try {
        return await request<{ file: BatchFile }>(filePath(batch, file) + "/chunks/" + index, {
          method: "PUT", body: blob, signal: controller.signal,
          headers: { "Content-Type": "application/octet-stream", "X-Chunk-SHA256": checksum }
        });
      } catch (error) {
        if (controller.signal.aborted && !signal?.aborted) {
          throw new BondHttpError(408, "上传分片超时，正在重试");
        }
        throw error;
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
      }
    },
    completeUploadFile: (batch: string, file: string, signal?: AbortSignal) =>
      request<{ file: BatchFile }>(filePath(batch, file) + "/complete", post(signal)),
    skipUploadFile: (batch: string, file: string, reason: string, signal?: AbortSignal) =>
      request<{ file: BatchFile }>(filePath(batch, file) + "/skip", post(signal, { reason: reason.slice(0, 200) })),
    putUploadSheetChunk: async (batch: string, index: number, blob: Blob, checksum: string,
      signal?: AbortSignal) => {
      const controller = new AbortController();
      const abort = () => controller.abort(signal?.reason);
      const timer = setTimeout(() => controller.abort("chunk_timeout"), 10_000);
      signal?.addEventListener("abort", abort, { once: true });
      if (signal?.aborted) abort();
      try {
        return await request<{ sheet: BatchSheet }>(batchPath(batch) + "/sheet/chunks/" + index, {
          method: "PUT", body: blob, signal: controller.signal,
          headers: { "Content-Type": "application/octet-stream", "X-Chunk-SHA256": checksum }
        });
      } catch (error) {
        if (controller.signal.aborted && !signal?.aborted) {
          throw new BondHttpError(408, "上传分片超时，正在重试");
        }
        throw error;
      } finally {
        clearTimeout(timer);
        signal?.removeEventListener("abort", abort);
      }
    },
    completeUploadSheet: (batch: string, signal?: AbortSignal) =>
      request<{ sheet: BatchSheet; rows?: number }>(batchPath(batch) + "/sheet/complete", post(signal)),
    getUploadSheet: (batch: string, signal?: AbortSignal) =>
      request<{ sheet: BatchSheet }>(batchPath(batch) + "/sheet", { signal }),
    finalizeUploadCase: (batch: string, group: string, signal?: AbortSignal) =>
      request<BatchCaseResult>(batchPath(batch) + "/cases/" + encodeURIComponent(group) + "/finalize", post(signal)),
    cancelUploadBatch: (batch: string, signal?: AbortSignal) =>
      request<{ batch: BatchDetail }>(batchPath(batch) + "/cancel", post(signal)),
    deleteUploadBatch: (batch: string, signal?: AbortSignal) =>
      request<{ deleted: boolean }>(batchPath(batch) + "/delete", post(signal)),
    deleteUploadBatches: (tokens: string[], signal?: AbortSignal) =>
      request<{ deleted: string[]; missing: { token: string; reason: string }[] }>("/api/upload-batches/delete", post(signal, { tokens })),
    sheetImageFile: (caseNo: string, position: number, signal?: AbortSignal) =>
      receive("/api" + caseDetailPath(caseNo) + "/sheet-images/" + encodeURIComponent(position), { signal }, "image/png"),
    documentFile: (id: number, signal?: AbortSignal) =>
      receive(documentFilePath(id), { signal }, "*/*"),
    documentPage: (id: number, page: number, signal?: AbortSignal) =>
      receive("/api/documents/" + encodeURIComponent(id) + "/page?page=" + encodeURIComponent(page), { signal }, "image/jpeg"),
    documentText: (id: number, signal?: AbortSignal) =>
      request<{ text: string; lines?: [number, string][]; locations?: Record<number, string> }>("/api/documents/" + encodeURIComponent(id) + "/text", { signal }),
    registryCounts: (signal?: AbortSignal) => request<{ counts: RegistryCounts }>("/api/registry/case-counts", { signal })
    ,addressReviews: (filters: { company?: string; state?: string; status?: string; limit: number; offset: number }, signal?: AbortSignal) => {
      const params = new URLSearchParams({ limit: String(filters.limit), offset: String(filters.offset) });
      for (const key of ["company", "state", "status"] as const) if (filters[key]) params.set(key, filters[key]!);
      return request<{ items: AddressReviewItem[]; total: number; counts: Record<string, number> }>("/api/address-reviews?" + params, { signal });
    },
    addressReview: (caseNo: string, signal?: AbortSignal) =>
      request<AddressReviewDetail>("/api/address-reviews/" + encodeURIComponent(caseNo), { signal }),
    verifyAddress: (caseNo: string, addressField: string, force = false) =>
      request<AddressReviewDetail>("/api/address-reviews/" + encodeURIComponent(caseNo) + "/external",
        post(undefined, { address_field: addressField, force })),
    saveAddressReview: (caseNo: string, status: "same" | "different" | "pending", reason: string) =>
      request<AddressReviewDetail>("/api/address-reviews/" + encodeURIComponent(caseNo), post(undefined, { status, reason })),
    smartySettings: (signal?: AbortSignal) => request<SmartySettings>("/api/smarty/settings", { signal }),
    saveSmartySettings: (settings: Partial<Pick<SmartySettings, "endpoint" | "daily_budget" |
      "concurrency" | "interval">> & { auth_id?: string; auth_token?: string }) =>
      request<SmartySettings>("/api/smarty/settings", { ...post(undefined, settings), method: "PUT" }),
    testSmarty: () => request<{
      status: string; reason?: string; http_status?: number; elapsed_ms?: number;
      checks?: { label: string; pass: boolean; reason: string; value?: unknown }[];
    }>("/api/smarty/test", post(undefined, {})),
    previewSmartyBatch: (caseNos?: string[]) =>
      request<SmartyBatchPreview>("/api/smarty/batches", post(undefined, { case_nos: caseNos || [], preview_only: true })),
    createSmartyBatch: (caseNos?: string[]) =>
      request<SmartyBatch>("/api/smarty/batches", post(undefined, { case_nos: caseNos || [], confirmed: true })),
    smartyBatch: (id: number, signal?: AbortSignal) => request<SmartyBatch>("/api/smarty/batches/" + id, { signal }),
    commandSmartyBatch: (id: number, action: "pause" | "resume" | "cancel") =>
      request<SmartyBatch>("/api/smarty/batches/" + id + "/" + action, post(undefined, {})),
    addressEvidenceSession: (signal?: AbortSignal) =>
      request<AddressEvidenceDetail["session"]>("/api/address-evidence/session", { signal }),
    openAddressEvidenceLogin: (domain?: "smarty" | "opencorporates" | "google_maps") =>
      request<AddressEvidenceDetail["session"] & { takeover_url?: string }>("/api/address-evidence/session/open",
        post(undefined, domain ? { domain } : {})),
    resumeAddressEvidenceSession: () =>
      request<AddressEvidenceDetail["session"]>("/api/address-evidence/session/resume", post(undefined, {})),
    addressChallengeCommand: (task: number, challenge: number, action: "open" | "resume") =>
      request<{ id: number; viewer?: string }>(`/api/address-evidence/session/challenges/${task}/${challenge}/${action}`,
        { ...post(undefined, { viewer: action === "open" }), signal: AbortSignal.timeout(10000) }),
    addressChallengeView: (task: number, challenge: number, token: string, event: Record<string, unknown>, signal?: AbortSignal) =>
      request<{ image?: string; ok?: boolean; host?: string; result_ready?: boolean }>(`/api/address-evidence/session/challenges/${task}/${challenge}/view`,
        post(signal, { token, event })),
    addressChallengeStatus: (task: number, challenge: number, command: number) =>
      request<{ status: string; result: { status: string; reason: string } | null }>(
        `/api/address-evidence/session/challenges/${task}/${challenge}/${command}`,
        { signal: AbortSignal.timeout(8000) }),
    addressEvidenceHealth: (signal?: AbortSignal) =>
      request<{ healthy: boolean; status: string; browser_available: boolean; queue_backlog: number;
        profile_writable: boolean; temp_writable: boolean; network_mode?: string | null;
        browser_state?: "running" | "idle" | "unavailable";
        profile_probe?: "unprobed" | "writable" | "unwritable";
        temp_probe?: "unprobed" | "writable" | "unwritable";
        queue_counts?: AddressEvidenceQueueCounts;
        browser_version?: string | null; heartbeat_age_seconds?: number | null;
        auto_pause_reason?: string | null;
        runtime: { active_workers: number; max_workers: number;
          sites: Record<string, AddressSiteRuntime> } }>(
          "/api/address-evidence/health", { signal }),
    addressEvidenceSettings: (signal?: AbortSignal) =>
      request<AddressEvidenceSettings>("/api/address-evidence/settings", { signal }),
    setAddressEvidenceAuto: (enabled: boolean, signal?: AbortSignal) =>
      request<AddressEvidenceSettings>("/api/address-evidence/settings",
        { ...post(undefined, { auto_enabled: enabled }), signal }),
    saveAddressEvidenceSettings: (settings: Partial<Pick<AddressEvidenceSettings,
      "max_workers" | "smarty_limit" | "opencorporates_limit" | "maps_limit" |
      "auto_daily_limit" | "pause_on_storage">>) =>
      request<AddressEvidenceSettings>("/api/address-evidence/settings", post(undefined, settings)),
    previewAddressBackfill: () =>
      request<BackfillPreview>("/api/address-evidence/backfills/preview", post(undefined, {})),
    createAddressBackfill: (caseNos: string[]) =>
      request<BackfillBatch>("/api/address-evidence/backfills",
        post(undefined, { case_nos: caseNos, confirmed: true })),
    addressBackfill: (id: number, signal?: AbortSignal) =>
      request<BackfillBatch>("/api/address-evidence/backfills/" + id, { signal }),
    commandAddressBackfill: (id: number, action: "pause" | "resume" | "cancel") =>
      request<BackfillBatch>("/api/address-evidence/backfills/" + id + "/" + action,
        post(undefined, {})),
    setAddressBackfillConcurrency: (id: number, maxWorkers: number) =>
      request<BackfillBatch>("/api/address-evidence/backfills/" + id + "/concurrency",
        post(undefined, { max_workers: maxWorkers })),
    addressEvidence: (caseNo: string, signal?: AbortSignal) =>
      request<AddressEvidenceDetail>("/api/address-evidence/cases/" + encodeURIComponent(caseNo), { signal }),
    preflightAddressEvidence: (caseNo: string, signal?: AbortSignal) =>
      request<AddressEvidencePreflight>("/api/address-evidence/cases/" +
        encodeURIComponent(caseNo) + "/preflight", { signal }),
    collectAddressEvidence: (caseNo: string, automatic = false) =>
      request<AddressEvidenceBatch>("/api/address-evidence/cases/" + encodeURIComponent(caseNo) +
        (automatic ? "/collect/auto" : "/collect"),
        post(undefined, {})),
    retryAddressEvidence: (caseNo: string, kind: AddressEvidenceKind) =>
      request<AddressEvidenceBatch>("/api/address-evidence/cases/" + encodeURIComponent(caseNo) + "/retry/" + kind,
        post(undefined, {})),
    refreshStreetViews: (caseNos: string[]) =>
      request<AddressEvidenceBatch>("/api/address-evidence/batches/streets", post(undefined, { case_nos: caseNos })),
    chooseStreetView: (caseNo: string, version: number, index: number) =>
      request<AddressEvidenceDetail>("/api/address-evidence/cases/" + encodeURIComponent(caseNo) +
        "/versions/" + version + "/street-main", post(undefined, { index })),
    invalidateAddressEvidence: (caseNo: string, version: number, invalid = true) =>
      request<AddressEvidenceDetail>("/api/address-evidence/cases/" + encodeURIComponent(caseNo) +
        "/versions/" + version + "/invalid", post(undefined, { invalid })),
    noteAddressEvidence: (caseNo: string, version: number, note: string) =>
      request<AddressEvidenceDetail>("/api/address-evidence/cases/" + encodeURIComponent(caseNo) +
        "/versions/" + version + "/note", { ...post(undefined, { note }), method: "PATCH" }),
    uploadAddressEvidence: (caseNo: string, kind: AddressEvidenceKind, file: File) => {
      const form = new FormData();
      form.append("files", file, file.name);
      return request<AddressEvidenceDetail>("/api/address-evidence/cases/" + encodeURIComponent(caseNo) +
        "/manual/" + kind, { method: "POST", body: form });
    },
    previewAddressEvidenceBatch: (caseNos?: string[]) =>
      request<AddressEvidenceBatchPreview>("/api/address-evidence/batches",
        post(undefined, { case_nos: caseNos || [], preview_only: true })),
    createAddressEvidenceBatch: (caseNos?: string[], options?: {
      launchGroup: string;
      scope: AddressEvidenceControlScope;
    }) =>
      request<AddressEvidenceBatch>("/api/address-evidence/batches",
        post(undefined, {
          case_nos: caseNos || [],
          confirmed: true,
          launch_group: options?.launchGroup,
          scope: options?.scope,
        })),
    previewAddressControl: (scope: AddressEvidenceControlScope, filters: Record<string, string>,
      caseNos: string[], offset: number, pageSize: number) =>
      request<AddressControlPreview>("/api/address-evidence/batches/control/preview",
        post(undefined, { scope, filters, case_nos: caseNos, offset, page_size: pageSize })),
    confirmAddressControl: (token: string) =>
      request<AddressControlReceipt>("/api/address-evidence/batches/control/confirm",
        post(undefined, { token })),
    addressEvidenceActivity: (signal?: AbortSignal) =>
      request<AddressEvidenceActivity>("/api/address-evidence/activity", { signal }),
    stopAddressEvidenceControl: (launchGroup: string) =>
      request<{ launch_group: string; stopped: boolean; batch_ids: number[]; status: string }>(
        "/api/address-evidence/batches/stop", post(undefined, { launch_group: launchGroup })),
    addressEvidenceBatch: (id: number, signal?: AbortSignal) =>
      request<AddressEvidenceBatch>("/api/address-evidence/batches/" + id, { signal }),
    commandAddressEvidenceBatch: (id: number, action: "pause" | "resume" | "cancel") =>
      request<AddressEvidenceBatch>("/api/address-evidence/batches/" + id + "/" + action, post(undefined, {}))
  };
}

type BondApi = ReturnType<typeof createBondApi>;
interface SessionState {
  user: BondUser | null;
  phase: "new" | "ready" | "unavailable";
  epoch: number;
}

export const createSessionState = (): SessionState => ({ user: null, phase: "new", epoch: 0 });

export function createSession(api: Pick<BondApi, "me" | "login" | "logout">, state: SessionState) {
  let pending: Promise<BondUser | null> | null = null;

  function setUser(user: BondUser | null) {
    state.user = user;
    state.phase = "ready";
    state.epoch += 1;
  }

  return {
    state,
    resume(force = false) {
      if (pending) return pending;
      if (state.phase !== "new" && !force) return Promise.resolve(state.user);
      const epoch = state.epoch;
      pending = api.me().then(({ user }) => {
        if (epoch === state.epoch) setUser(user);
        return state.user;
      }).catch(error => {
        if (epoch === state.epoch) {
          setUser(null);
          if (error?.status !== 401) state.phase = "unavailable";
        }
        return state.user;
      }).finally(() => { pending = null; });
      return pending;
    },
    async login(username: string, password: string) {
      const { user } = await api.login(username, password);
      setUser(user);
      return user;
    },
    async logout() {
      // Stop work tied to this session before the server acknowledges logout.
      setUser(null);
      await api.logout();
    },
    clear() {
      setUser(null);
    }
  };
}
