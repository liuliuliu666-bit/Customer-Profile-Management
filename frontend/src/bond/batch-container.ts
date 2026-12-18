// ZIP 单文件容器上传的状态映射和展示辅助。
// 容器分片协议复用 batch-transfer 的分片重试；这里只把容器状态适配为文件状态，
// 不在浏览器解压 ZIP，避免把潜在压缩炸弹和归属分组逻辑放到客户端。
import type { BatchContainer, BatchContainerPreview, BatchFile } from "./batch-types";

export function containerAsUploadFile(state: BatchContainer): BatchFile {
  const status = state.status === "parsed" || state.status === "imported"
    ? "uploaded" : state.status;
  return {
    token: state.token,
    original_name: state.original_name,
    relative_path: state.original_name,
    size: state.size,
    status,
    error: state.error,
    sha256: state.sha256,
    uploaded_bytes: state.uploaded_bytes,
    uploaded_chunks: state.uploaded_chunks,
    chunk_size: state.chunk_size,
    chunk_count: state.chunk_count,
    completed_chunks: state.completed_chunks ?? [],
    missing_chunks: state.missing_chunks ?? []
  };
}

export function containerStatusLabel(status: string) {
  return ({
    uploading: "正在上传 ZIP",
    uploaded: "ZIP 已上传 · 待解析",
    parsed: "解析完成 · 待确认导入",
    problem: "解析失败",
    imported: "已导入批次",
    cancelled: "已取消",
    expired: "已过期"
  } as Record<string, string>)[status] || status;
}

export function containerPreviewNotice(preview: BatchContainerPreview) {
  const parts = [
    `${preview.summary.companies} 家公司`,
    `${preview.summary.files} 份材料`,
    preview.sheet ? `地址表 ${preview.sheet.rows} 行` : "未包含公司地址表"
  ];
  if (preview.summary.problem_files) parts.push(`${preview.summary.problem_files} 份待补充`);
  if (preview.summary.duplicate_files) parts.push(`${preview.summary.duplicate_files} 份重复内容`);
  if (preview.summary.ignored_files) parts.push(`${preview.summary.ignored_files} 项已排除`);
  return parts.join(" · ");
}
