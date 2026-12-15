// 验证详情返回位置按账号、列表范围和有效期隔离，并且优先使用档案行锚点。
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  archiveListScope, archiveListScrollTarget, clearArchiveListPosition,
  readArchiveListPosition, saveArchiveListPosition
} from "../src/bond/archive-list-position.ts";

const admin = { id: 2, username: "example_admin", display_name: "合成管理员", role: "admin" };
const other = { ...admin, id: 3, username: "example_staff", role: "user" };

function memoryStorage() {
  const values = new Map();
  return {
    values,
    setItem: (key, value) => values.set(key, value),
    getItem: key => values.get(key) ?? null,
    removeItem: key => values.delete(key)
  };
}

test("列表位置按账号和列表范围隔离，并保留行锚点与回退滚动值", () => {
  const storage = memoryStorage();
  const position = { caseNo: "20261215032", viewportTop: 338.5, fallbackScrollY: 1420 };
  assert.equal(saveArchiveListPosition(admin, "archives", position, storage, 10_000), true);
  assert.deepEqual(readArchiveListPosition(admin, "archives", storage, 20_000), {
    account: "2:admin", scope: "archives", ...position, savedAt: 10_000
  });
  assert.equal(readArchiveListPosition(other, "archives", storage, 20_000), null);
  assert.equal(readArchiveListPosition(admin, "owners", storage, 20_000), null);
  assert.equal(archiveListScope("owners"), "owners");
  assert.equal(archiveListScope("archives"), "archives");
});

test("过期、未来时间和损坏快照不会恢复旧位置", () => {
  const storage = memoryStorage();
  const position = { caseNo: "20261215032", viewportTop: 300, fallbackScrollY: 900 };
  saveArchiveListPosition(admin, "archives", position, storage, 1_000);
  assert.equal(readArchiveListPosition(admin, "archives", storage, 1_000 + 30 * 60 * 1000 + 1), null);
  saveArchiveListPosition(admin, "archives", position, storage, 100_000);
  assert.equal(readArchiveListPosition(admin, "archives", storage, 0), null);

  const key = [...storage.values.keys()][0];
  storage.setItem(key, "{broken");
  assert.equal(readArchiveListPosition(admin, "archives", storage, 2_000), null);
});

test("只清理当前列表范围，滚动目标优先按可见档案行计算", () => {
  const storage = memoryStorage();
  const position = { caseNo: "20261215032", viewportTop: 340, fallbackScrollY: 1280 };
  saveArchiveListPosition(admin, "archives", position, storage, 1_000);
  saveArchiveListPosition(admin, "owners", { ...position, caseNo: "K91" }, storage, 1_000);
  clearArchiveListPosition(admin, "archives", storage);
  assert.equal(readArchiveListPosition(admin, "archives", storage, 2_000), null);
  assert.equal(readArchiveListPosition(admin, "owners", storage, 2_000)?.caseNo, "K91");

  assert.equal(archiveListScrollTarget(2_180, position), 1_840);
  assert.equal(archiveListScrollTarget(null, position), 1_280);
  assert.equal(archiveListScrollTarget(100, { viewportTop: 340, fallbackScrollY: Number.NaN }), 0);
  assert.equal(archiveListScrollTarget(null, { viewportTop: null, fallbackScrollY: -20 }), 0);
});
