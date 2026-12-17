// 验证表格框选矩形、滚动行命中、Ctrl 追加和边缘自动滚动计算。
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  autoScrollSpeed, mergeDraggedSelection, rowsInSelectionRect,
  scrollAnchoredSelectionRects, selectionRect, isInteractiveDragTarget, isBlockedDragRegion
} from "../src/bond/table-drag-selection.ts";

test("框选矩形支持正向和反向拖动并归一化坐标", () => {
  assert.deepEqual(selectionRect(120, 300, 20, 100), {
    left: 20, top: 100, right: 120, bottom: 300, width: 100, height: 200
  });
});

test("框选按当前滚动位置命中相交行，不命中未相交行", () => {
  const rows = [
    { key: "A", documentTop: 100, documentBottom: 140 },
    { key: "B", documentTop: 140, documentBottom: 180 },
    { key: "C", documentTop: 180, documentBottom: 220 }
  ];
  assert.deepEqual([...rowsInSelectionRect(rows, selectionRect(10, 120, 80, 190), 0)], ["A", "B", "C"]);
  assert.deepEqual([...rowsInSelectionRect(rows, selectionRect(10, 120, 80, 190), 80)], ["C"]);
  assert.deepEqual([...rowsInSelectionRect(rows, selectionRect(10, 140, 80, 145), 0)], ["B"]);
});

test("普通框选替换旧选择，Ctrl 框选保留并追加旧选择", () => {
  const initial = new Set(["A", "B"]);
  const hits = new Set(["B", "C"]);
  assert.deepEqual([...mergeDraggedSelection(initial, hits, false)], ["B", "C"]);
  assert.deepEqual([...mergeDraggedSelection(initial, hits, true)], ["A", "B", "C"]);
});

test("自动滚动只在边缘触发并随距离增加速度", () => {
  assert.equal(autoScrollSpeed(400, 0, 800, 64, 24), 0);
  assert.ok(autoScrollSpeed(20, 0, 800, 64, 24) < 0);
  assert.ok(autoScrollSpeed(790, 0, 800, 64, 24) > 0);
  assert.ok(Math.abs(autoScrollSpeed(-50, 0, 800, 64, 24)) >= Math.abs(autoScrollSpeed(40, 0, 800, 64, 24)));
});

test("页面自动下滚后文档起点随滚动上移，已选行不会从框选范围丢失", () => {
  const rows = [
    { key: "A", documentTop: 100, documentBottom: 140 },
    { key: "B", documentTop: 140, documentBottom: 180 },
    { key: "C", documentTop: 180, documentBottom: 220 },
    { key: "D", documentTop: 220, documentBottom: 260 }
  ];
  const rects = scrollAnchoredSelectionRects(40, 120, 120, 140, 100);
  assert.deepEqual(rects.document, {
    left: 40, top: 120, right: 120, bottom: 240, width: 80, height: 120
  });
  assert.deepEqual(rects.visual, {
    left: 40, top: 20, right: 120, bottom: 140, width: 80, height: 120
  });
  assert.deepEqual([...rowsInSelectionRect(rows, rects.document, 0)], ["A", "B", "C", "D"]);
});

test("交互控件不启动框选，普通单元格可以启动", () => {
  const cell = { closest: () => null };
  const checkbox = { closest: () => ({}) };
  assert.equal(isInteractiveDragTarget(cell), false);
  assert.equal(isInteractiveDragTarget(checkbox), true);
});

test("页面空白边距可以框选，筛选区和表头等控制区域不启动框选", () => {
  const margin = { closest: () => null };
  const filter = { closest: selector => selector.includes(".archive-filters") ? {} : null };
  assert.equal(isInteractiveDragTarget(margin), false);
  assert.equal(isBlockedDragRegion(margin), false);
  assert.equal(isBlockedDragRegion(filter), true);
});
