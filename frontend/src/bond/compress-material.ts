// Same photo defaults as the legacy frontend's utils/compressImage.js.
const maxSide = 2500;
const minBytes = 600 * 1024;
const quality = 0.85;
const unsupported = new Set(["image/gif", "image/svg+xml", "image/heic", "image/heif"]);

async function openImage(file: File) {
  if (typeof createImageBitmap === "function") {
    try { return await createImageBitmap(file); } catch { /* fall back to browser image decoding */ }
  }
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

export async function compressMaterial(file: File) {
  if (import.meta.env.VITE_UPLOAD_COMPRESS === "0" || file.size < minBytes ||
    !file.type.startsWith("image/") || unsupported.has(file.type.toLowerCase())) return file;
  try {
    const source = await openImage(file);
    try {
      const width = "naturalWidth" in source ? source.naturalWidth : source.width;
      const height = "naturalHeight" in source ? source.naturalHeight : source.height;
      const scale = Math.min(1, maxSide / Math.max(width, height));
      if (!width || !height || (scale === 1 && file.size < minBytes * 2)) return file;
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(width * scale));
      canvas.height = Math.max(1, Math.round(height * scale));
      const context = canvas.getContext("2d");
      if (!context) return file;
      context.imageSmoothingQuality = "high";
      context.drawImage(source, 0, 0, canvas.width, canvas.height);
      const jpeg = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, "image/jpeg", quality));
      if (!jpeg || jpeg.size >= file.size) return file;
      return new File([jpeg], file.name.replace(/\.[^.]+$/, "") + ".jpg", { type: "image/jpeg", lastModified: file.lastModified });
    } finally {
      if ("close" in source) source.close();
    }
  } catch {
    return file;
  }
}
