// 本地混合合集（文件夹 / Excel / 压缩包）的状态映射和展示辅助。
import type { BatchContainerPreview, BatchFile, BatchMixedEntry } from "./batch-types";

export function mixedEntryAsUploadFile(entry: BatchMixedEntry): BatchFile {
  return {
    token: entry.token,
    original_name: entry.original_name,
    relative_path: entry.relative_path,
    size: entry.size,
    status: entry.status,
    error: entry.error,
    sha256: entry.sha256,
    uploaded_bytes: entry.uploaded_bytes,
    uploaded_chunks: entry.uploaded_chunks,
    chunk_size: entry.chunk_size,
    chunk_count: entry.chunk_count,
    completed_chunks: entry.completed_chunks ?? [],
    missing_chunks: entry.missing_chunks ?? []
  };
}

export function mixedStatusLabel(status: string) {
  return ({
    uploading: "正在上传混合合集",
    uploaded: "文件已上传 · 待解析",
    parsed: "解析完成 · 待确认导入",
    problem: "解析失败",
    imported: "已导入批次",
    cancelled: "已取消",
    expired: "已过期"
  } as Record<string, string>)[status] || status;
}

export function mixedPreviewNotice(preview: BatchContainerPreview) {
  const parts = [
    `${preview.summary.companies} 家公司`,
    `${preview.summary.files} 份材料`
  ];
  if (preview.summary.inputs) {
    const input = preview.summary.inputs;
    parts.push(`${input.files} 个文件 / ${input.spreadsheets} 个 Excel / ${input.archives} 个压缩包`);
  }
  if (preview.sheet) parts.push(`地址表 ${preview.sheet.rows} 行`);
  else parts.push("未识别公司地址表");
  if (preview.summary.problem_files) parts.push(`${preview.summary.problem_files} 份待补充`);
  if (preview.summary.duplicate_files) parts.push(`${preview.summary.duplicate_files} 份重复内容`);
  if (preview.summary.ignored_files) parts.push(`${preview.summary.ignored_files} 项已排除`);
  return parts.join(" · ");
}

export function pendingCompanyCount(preview: BatchContainerPreview) {
  return preview.cases.filter(group => group.folder_name.trim() === "待确认公司").length;
}
