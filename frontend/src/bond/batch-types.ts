import type { CaseType, RecognitionJob } from "./contract";

export interface BatchManifest {
  note: string;
  batch_name?: string;
  archive_name?: string;
  case_type: CaseType;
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
