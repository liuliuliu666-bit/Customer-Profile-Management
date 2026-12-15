import type { CaseDocument, CaseFieldSource } from "./contract";

const imageTypes = new Set(["image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp", "image/avif"]);

export function isDocumentImage(doc: CaseDocument) {
  const type = (doc.mime || "").split(";")[0].trim().toLowerCase();
  return imageTypes.has(type) || /\.(png|jpe?g|webp|gif|bmp|avif|tiff?)$/i.test(doc.filename);
}

function cleanFilename(value?: string) {
  const leaf = value?.split(/[\\/]/).pop()?.replace(/[\x00-\x1f\x7f]/g, "").trim();
  return leaf && leaf !== "." && leaf !== ".." ? leaf : "";
}

export function inspectDocumentFile(headers: Headers, fallback: string) {
  const type = (headers.get("content-type") || "").split(";")[0].trim().toLowerCase();
  const disposition = headers.get("content-disposition") || "";
  const inline = disposition.split(";")[0].trim().toLowerCase() === "inline";
  const params = new Map<string, string>();
  for (const match of disposition.matchAll(/;\s*([a-z*]+)\s*=\s*(?:"((?:\\.|[^"\\])*)"|([^;]+))/gi)) {
    params.set(match[1].toLowerCase(), match[2]?.replace(/\\(["\\])/g, "$1") ?? match[3].trim());
  }
  const extended = /^utf-8'[^']*'(.*)$/i.exec(params.get("filename*") || "");
  let preferred = "";
  if (extended) {
    try {
      preferred = cleanFilename(decodeURIComponent(extended[1]));
    } catch {
      // An invalid extended name should not hide the regular name or metadata fallback.
    }
  }
  return {
    format: inline && type === "application/pdf" ? "pdf" as const
      : inline && imageTypes.has(type) ? "image" as const : "download" as const,
    filename: preferred || cleanFilename(params.get("filename")) || cleanFilename(fallback) || "原件"
  };
}

export async function readDocumentPreview(response: Response, filename: string) {
  const { format } = inspectDocumentFile(response.headers, filename);
  if (format === "download" || (format === "pdf" && navigator.pdfViewerEnabled === false)) {
    await response.body?.cancel();
    throw new Error("当前浏览器无法预览此文件，可选择「下载原件」。");
  }
  const blob = await response.blob();
  if (!blob.size || (format === "pdf" && !(await blob.slice(0, 1024).text()).includes("%PDF-"))) {
    throw new Error("无法预览此文件，可下载原件查看");
  }
  return { format, blob };
}

export function fieldSourceEntries(sources: CaseFieldSource[] = [], documents: CaseDocument[] = []) {
  return sources.flatMap(source => {
    const document = source.document_id == null ? undefined : documents.find(item => item.id === source.document_id);
    const name = source.filename || document?.filename;
    return name ? [{ name, document, ...(source.page ? { evidence: source } : {}) }] : [];
  });
}

/** The legacy API can still supply just a filename or document ID. */
export function sourceLocation(source?: CaseFieldSource) {
  if (source?.line) return "第 " + source.line + " 行";
  return source?.page ? "第 " + source.page + " 页" : "";
}

export function createDocumentRequest(getEpoch: () => number) {
  let active: AbortController | undefined;

  function cancel() {
    active?.abort();
    active = undefined;
  }

  return {
    cancel,
    start() {
      cancel();
      const request = new AbortController();
      const epoch = getEpoch();
      active = request;
      return {
        signal: request.signal,
        current: () => active === request && !request.signal.aborted && epoch === getEpoch()
      };
    }
  };
}
