// 将批次写接口和识别任务错误收敛为业务可读类别；服务端原文保留在末尾。
function detailText(detail: unknown) {
  if (typeof detail === "string") return detail.trim();
  if (detail && typeof detail === "object" && "message" in detail &&
      typeof detail.message === "string") {
    return detail.message.trim();
  }
  return "";
}

export function describeBatchFailure(failure: unknown) {
  const error = (failure ?? {}) as { status?: number; message?: string; detail?: unknown };
  const detail = detailText(error.detail);
  const fallback = error.message?.trim() || "批次操作失败";
  const message = detail || fallback;
  if (error.status === 403 && /CSRF/i.test(message)) return "CSRF 校验失败：" + message;
  if (error.status === 403 && /Origin|来源|正式入口/i.test(message)) {
    return "请求来源（Origin）不在允许列表：" + message;
  }
  if (error.status === 507) return "存储容量不足：" + message;
  if (error.status === 413 || /超过.{0,16}(?:上限|限制)|超出.{0,16}(?:上限|限制)/.test(message)) {
    return "文件或批次超出限制：" + message;
  }
  if (error.status === 400 && /路径|类型|格式|大小|不支持/.test(message)) {
    return "文件格式或大小不符合要求：" + message;
  }
  if (error.status === 400 && /最多|数量|上限|超过/.test(message)) return "超出批次上限：" + message;
  if (error.status === 401) return "登录已失效：" + message;
  if (error.status === 0) return "上传已中断：" + message;
  return message;
}

export function describeRecognitionFailure(message?: string | null) {
  const detail = message?.trim() || "识别任务未完成，可重试";
  if (/护照|passport/i.test(detail)) return "护照分类或配对失败：" + detail;
  if (/配对|pair/i.test(detail)) return "材料配对失败：" + detail;
  if (/OCR|读取|解码|引擎/i.test(detail)) return "OCR 或原件读取失败：" + detail;
  if (/分类|类型|版式|正文/i.test(detail)) return "材料分类失败：" + detail;
  return "识别失败：" + detail;
}
