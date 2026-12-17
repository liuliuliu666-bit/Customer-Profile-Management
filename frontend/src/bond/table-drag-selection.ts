// 表格鼠标框选的纯计算：矩形、行命中、选择合并与边缘自动滚动。
// 组件层只负责 DOM 坐标和表格勾选 API；这里不依赖具体业务或页面生命周期。

export interface SelectionRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface DragRowBand {
  key: string;
  documentTop: number;
  documentBottom: number;
}

export const DRAG_THRESHOLD_PX = 6;
export const AUTO_SCROLL_EDGE_PX = 64;
export const AUTO_SCROLL_MAX_PX = 24;

export function selectionRect(startX: number, startY: number, currentX: number, currentY: number): SelectionRect {
  const left = Math.min(startX, currentX);
  const right = Math.max(startX, currentX);
  const top = Math.min(startY, currentY);
  const bottom = Math.max(startY, currentY);
  return { left, top, right, bottom, width: right - left, height: bottom - top };
}

export function scrollAnchoredSelectionRects(
  startX: number,
  startDocumentY: number,
  currentX: number,
  currentY: number,
  scrollY: number
) {
  return {
    visual: selectionRect(startX, startDocumentY - scrollY, currentX, currentY),
    document: selectionRect(startX, startDocumentY, currentX, currentY + scrollY)
  };
}

export function rowsInSelectionRect(rows: DragRowBand[], rect: SelectionRect, scrollY: number) {
  return new Set(rows.filter(row => row.key
    && rect.bottom > row.documentTop - scrollY
    && rect.top < row.documentBottom - scrollY).map(row => row.key));
}

export function mergeDraggedSelection(initial: Set<string>, hits: Set<string>, additive: boolean) {
  if (!additive) return new Set(hits);
  return new Set([...initial, ...hits]);
}

export function autoScrollSpeed(
  pointerY: number,
  viewportTop = 0,
  viewportBottom = globalThis.innerHeight ?? 0,
  edge = AUTO_SCROLL_EDGE_PX,
  maxSpeed = AUTO_SCROLL_MAX_PX
) {
  if (viewportBottom <= viewportTop || edge <= 0 || maxSpeed <= 0) return 0;
  if (pointerY < viewportTop + edge) {
    const strength = Math.min(1, (viewportTop + edge - pointerY) / edge);
    return -Math.max(1, Math.round(maxSpeed * strength));
  }
  if (pointerY > viewportBottom - edge) {
    const strength = Math.min(1, (pointerY - (viewportBottom - edge)) / edge);
    return Math.max(1, Math.round(maxSpeed * strength));
  }
  return 0;
}

const interactiveSelector = [
  "a", "button", "input", "textarea", "select", "label", "[contenteditable='true']",
  ".el-checkbox", ".el-button", ".el-pagination", ".batch-drag-ignore",
].join(",");

const blockedDragRegionSelector = [
  ".page-heading", ".archive-stats", ".archive-card-head", ".archive-filters",
  ".el-pagination", ".list-error", ".el-dialog", ".el-overlay", ".el-popper",
  ".el-table__header-wrapper", ".el-table__footer-wrapper", ".bond-sidebar",
  ".bond-navbar", ".bond-global-batch"
].join(",");

export function isInteractiveDragTarget(target: EventTarget | null) {
  const element = target as { closest?: (selectors: string) => unknown } | null;
  return Boolean(element?.closest?.(interactiveSelector));
}

export function isBlockedDragRegion(target: EventTarget | null) {
  const element = target as { closest?: (selectors: string) => unknown } | null;
  return Boolean(element?.closest?.(blockedDragRegionSelector));
}
