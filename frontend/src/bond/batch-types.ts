import type { CaseType, RecognitionJob } from "./contract";

export interface BatchManifest {
  note: string;
  batch_name?: string;
  archive_name?: string;
  case_type: CaseType;
  /** 文件夹合集无需地址表；普通文件夹入口仍由服务端强制校验 company_sheet。 */
  source?: "folder" | "collection";
  source_name?: string;
  company_sheet?: { name: string; size: number };
  cases: { folder_key: string; folder_name: string; files: {
    name: string; relative_path: string; size: number; mime: string;
  }[] }[];
}

/** 「公司地址表」xlsx：与材料目录并排的第二个必传上传口。 */
export interface BatchSheet {
  token: string;
  original_name: string;
  size: number;
  status: string;
  error?: string | null;
  sha256?: string | null;
  uploaded_bytes: number;
  uploaded_chunks: number;
  chunk_size: number;
  chunk_count: number;
  completed_chunks?: number[];
  missing_chunks?: number[];
}

export interface BatchFile {
  token: string;
  original_name: string;
  relative_path: string;
  size: number;
  status: string;
  error?: string | null;
  sha256?: string | null;
  uploaded_bytes: number;
  uploaded_chunks: number;
  chunk_size: number;
  chunk_count: number;
  completed_chunks?: number[];
  missing_chunks?: number[];
}

export interface BatchCase {
  token: string;
  folder_key: string;
  folder_name: string;
  status: string;
  case_no?: string | null;
  recognition_status?: string | null;
  recognition_job_id?: number | null;
  recognition_message?: string | null;
  file_count: number;
  received_count?: number;
  mounted_count?: number;
  dedupe_count?: number;
  core_present?: number;
  core_total?: number;
  quality_reasons?: string[];
  uploaded_bytes: number;
  total_bytes: number;
  files?: BatchFile[];
}

export interface BatchSummary {
  token: string;
  archive_batch_id?: number | null;
  status: string;
  case_type: CaseType;
  source?: "folder" | "collection" | "container" | "mixed";
  source_name?: string;
  note?: string;
  total_cases: number;
  total_files: number;
  total_bytes: number;
  uploaded_bytes: number;
  created_at?: string;
  expires_at?: string;
}

export interface BatchAccounting {
  manifest_files: number;
  received_files: number;
  deduped_files: number;
  mounted_files: number;
  cases: number;
  built_cases: number;
  recognized_cases: number;
  recognized_clean: number;
  needs_review: number;
  recognition_failed: number;
  recognition_pending: number;
  core_present: number;
  core_total: number;
  incomplete_cases: number;
  quality_reasons: Record<string, number>;
  source_insufficient_cases: number;
  low_confidence_fields: number;
  subject_conflicts: number;
  value_conflicts: number;
  agent_calls: number;
  agent_success: number;
  agent_timeout: number;
  agent_ms: number;
}

export interface BatchDetail extends BatchSummary {
  cases: BatchCase[];
  accounting?: BatchAccounting;
  sheet?: BatchSheet | null;
}

export interface BatchCaseResult {
  status: string;
  case_no: string;
  job: RecognitionJob | null;
  file_issues?: BatchFileIssue[];
}

export interface BatchFileIssue {
  name: string;
  reason: string;
}

/** ZIP 单文件容器的公共状态；预览接口返回前会保留已接收分片供续传。 */
export interface BatchContainer {
  token: string;
  status: string;
  case_type: CaseType;
  note?: string;
  batch_name?: string;
  archive_name?: string;
  pdf_mode?: "auto" | "attachments" | "pages" | string;
  original_name: string;
  size: number;
  error?: string | null;
  sha256?: string | null;
  uploaded_bytes: number;
  uploaded_chunks: number;
  created_at?: string;
  expires_at?: string;
  chunk_size: number;
  chunk_count: number;
  completed_chunks?: number[];
  missing_chunks?: number[];
  batch_token?: string | null;
  imported_at?: string | null;
  preview?: BatchContainerPreview;
}

export interface BatchContainerFile {
  token: string;
  original_name: string;
  relative_path: string;
  size: number;
  status: "ready" | "problem";
  error?: string | null;
  sha256?: string | null;
  mime?: string;
  sheet_kind?: "smarty" | "street_view" | "duplicate_check" | null;
  origin_path?: string;
}

export interface BatchContainerCase {
  folder_key: string;
  folder_name: string;
  file_count: number;
  total_bytes: number;
  files: BatchContainerFile[];
}

export interface BatchContainerPreview {
  version?: number;
  container_kind?: "zip" | "xlsx" | "docx" | "pdf" | string;
  cases: BatchContainerCase[];
  excluded: { path: string; reason: string }[];
  duplicates: { sha256: string; paths: string[] }[];
  sheet?: { original_name: string; origin_path?: string; size: number; sha256: string; rows: number } | null;
  summary: {
    companies: number;
    files: number;
    total_bytes: number;
    problem_files: number;
    duplicate_files: number;
    ignored_files: number;
    has_company_sheet: boolean;
    sheet_rows: number;
    warnings: number;
    inputs?: { archives: number; spreadsheets: number; files: number };
  };
  warnings: string[];
}

/** 本地混合合集（文件夹 + Excel + 压缩包）会话；上传后可生成统一预览再确认导入。 */
export interface BatchMixedEntry {
  token: string;
  relative_path: string;
  original_name: string;
  size: number;
  status: string;
  error?: string | null;
  sha256?: string | null;
  uploaded_bytes: number;
  uploaded_chunks: number;
  chunk_size: number;
  chunk_count: number;
  completed_chunks?: number[];
  missing_chunks?: number[];
}

export interface BatchMixed {
  token: string;
  status: string;
  case_type: CaseType;
  note?: string;
  batch_name?: string;
  archive_name?: string;
  root_name: string;
  error?: string | null;
  created_at?: string;
  expires_at?: string;
  batch_token?: string | null;
  imported_at?: string | null;
  total_files: number;
  total_bytes: number;
  uploaded_bytes: number;
  uploaded_files: number;
  entries?: BatchMixedEntry[];
  preview?: BatchContainerPreview;
}
