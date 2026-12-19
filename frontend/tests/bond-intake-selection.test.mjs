// Synthetic coverage for browser intake paths, grouping and the existing upload API.
import test from "node:test";
import assert from "node:assert/strict";
import { createBondApi } from "../src/bond/contract.ts";
import { batchManifest, matchResumeBatch } from "../src/bond/batch-directory.ts";
import { droppedMaterials, groupExclusions, intakeFolders, mergeIntakeFolders, mixedRootName, mixedSelection, pickerMaterials, singleMaterials } from "../src/bond/material-selection.ts";

function material(path, body = "synthetic") {
  const file = new File([body], path.split("/").at(-1), { lastModified: 1, type: "text/plain" });
  Object.defineProperty(file, "webkitRelativePath", { value: path });
  return file;
}

function fileEntry(name) {
  return { name, isFile: true, isDirectory: false, file: done => done(material(name)) };
}

function directoryEntry(name, pages) {
  return { name, isDirectory: true, createReader: () => {
    let page = 0;
    return { readEntries: done => done(pages[page++] ?? []) };
  } };
}

function transfer(entries) {
  return { items: entries.map(entry => ({ kind: "file", webkitGetAsEntry: () => entry, getAsFile: () => null })), files: [] };
}

test("drop captures all directory pages, preserves nested paths, and aborts unreadable trees", async () => {
  const result = await droppedMaterials(transfer([
    directoryEntry("Company A", [[directoryEntry("registration", [[fileEntry("articles.txt")], [fileEntry("ein.txt")]])],
      [directoryEntry("empty", [])]]),
    directoryEntry("Company B", [[fileEntry("owner.txt")]])
  ]));
  assert.deepEqual(result.entries.map(item => item.path), [
    "Company A/registration/articles.txt", "Company A/registration/ein.txt", "Company B/owner.txt"
  ]);
  assert.deepEqual(result.excluded, [{ path: "Company A/empty", reason: "空文件夹" }]);
  const broken = { ...fileEntry("later.txt"), file: (_, reject) => reject(new Error("read failed")) };
  await assert.rejects(droppedMaterials(transfer([fileEntry("good.txt"), broken])), /未能完整读取/);
  assert.throws(() => singleMaterials(result), /一个公司文件夹/);
});

test("intake grouping distinguishes independent companies from a chosen parent", () => {
  const selected = pickerMaterials([material("Parent/Company A/formation/registration.txt"),
    material("Parent/Company B/tax/ein.txt"), material("Parent/loose.txt"), material("Parent/Company B/ignore.exe")]);
  const result = intakeFolders(selected, "parent");
  assert.deepEqual(result.groups.map(group => [group.key, group.files.map(item => item.relativePath)]), [
    ["Parent/Company A", ["formation/registration.txt"]], ["Parent/Company B", ["tax/ein.txt"]]
  ]);
  assert.match(result.groups[1].rejected[0].reason, /不支持/);
  assert.match(result.excluded[0].reason, /未分配到公司/);
  assert.deepEqual(groupExclusions([result.groups[1]]), [{
    path: "Parent/Company B/ignore.exe",
    reason: "文件类型不支持",
  }]);
  const independent = intakeFolders(pickerMaterials([material("Company A/one/registration.txt"),
    material("Company B/two/one/tax.txt")]), "companies");
  assert.deepEqual(independent.groups.map(group => [group.key, group.files.map(item => item.relativePath)]), [
    ["Company A", ["one/registration.txt"]], ["Company B", ["two/one/tax.txt"]]
  ]);
  assert.throws(() => intakeFolders(pickerMaterials([material("A/one.txt"), material("B/two.txt")]), "parent"), /一个总文件夹/);
});

test("folder collection finds company directories below month or parent folders without an address sheet", () => {
  const selected = pickerMaterials([
    material("外包公司自有/11.4/2026110401Bushstone Meridian Advisory LLC/Bushstone Meridian Advisory LLC——ein.pdf"),
    material("外包公司自有/11.4/2026110401Bushstone Meridian Advisory LLC/补充/法人照片.jpg"),
    material("外包公司自有/11.4/2026110402Vashell Crest Business Services LLC/查重.png"),
    material("外包公司自有/11.4/直接散放.txt"),
    material("外包公司自有/11.5/2026110501Acme LLC/注册章程.pdf")
  ]);
  const result = intakeFolders(selected, "collection");
  assert.deepEqual(result.groups.map(group => [group.name, group.files.map(item => item.relativePath)]), [
    ["2026110401Bushstone Meridian Advisory LLC",
      ["Bushstone Meridian Advisory LLC——ein.pdf", "补充/法人照片.jpg"]],
    ["2026110402Vashell Crest Business Services LLC", ["查重.png"]],
    ["2026110501Acme LLC", ["注册章程.pdf"]]
  ]);
  assert.equal(result.groups[0].key, "外包公司自有/11.4/2026110401Bushstone Meridian Advisory LLC");
  assert.match(result.excluded[0].reason, /未分配到公司/);

  const monthRoot = intakeFolders(pickerMaterials([
    material("11.4/2026110401Bushstone Meridian Advisory LLC/ein.pdf")
  ]), "collection");
  assert.equal(monthRoot.groups[0].key, "11.4/2026110401Bushstone Meridian Advisory LLC");
});

test("mixed selection accepts folders, Excel, archives and rejects hidden, unsupported and duplicate paths", () => {
  const selection = pickerMaterials([
    material("11.4/2026110401One LLC/ein.pdf"),
    material("11.4/公司地址表.xlsx"),
    material("11.4/补充.zip"),
    material("11.4/资料.tar.gz"),
    material("11.4/旧格式.rar"),
    material("11.4/.DS_Store"),
    material("11.4/tool.exe"),
    material("11.4/2026110401One LLC/ein.pdf")
  ]);
  const result = mixedSelection(selection);
  assert.deepEqual(result.entries.map(item => item.path), [
    "11.4/2026110401One LLC/ein.pdf",
    "11.4/公司地址表.xlsx",
    "11.4/补充.zip",
    "11.4/资料.tar.gz",
    "11.4/旧格式.rar"
  ]);
  assert.equal(result.excluded.length, 3);
  assert.match(result.excluded[0].reason, /隐藏或系统/);
  assert.match(result.excluded[1].reason, /文件类型不支持/);
  assert.match(result.excluded[2].reason, /重复/);
  assert.equal(mixedRootName(result.entries), "11.4");
});

test("successive choices append complete groups while duplicate and colliding directories stay separate", async () => {
  const select = (...files) => intakeFolders(pickerMaterials(files), "companies").groups;
  const first = mergeIntakeFolders([], select(material("A/tax/ein.txt"))).groups;
  const next = mergeIntakeFolders(first, select(material("B/one/registry.txt")));
  assert.deepEqual(next.groups.map(group => group.name), ["A", "B"]);
  const duplicate = mergeIntakeFolders(next.groups, select(material("A/tax/ein.txt")));
  assert.match(duplicate.warnings[0], /重复选择/);
  assert.equal(duplicate.added.length, 0);
  const conflict = mergeIntakeFolders(next.groups, select(material("a/other/registry.txt")));
  assert.match(conflict.warnings[0], /同名目录冲突/);
  assert.deepEqual(conflict.groups[0].files.map(item => item.relativePath), ["tax/ein.txt"]);
  const sameDrop = await droppedMaterials(transfer([directoryEntry("A", [[fileEntry("first.txt")]]),
    directoryEntry("A", [[fileEntry("second.txt")]])]));
  const sameDropResult = mergeIntakeFolders([], intakeFolders(sameDrop, "companies").groups);
  assert.equal(sameDropResult.groups.length, 1);
  assert.match(sameDropResult.warnings[0], /同名目录冲突/);
  const manifest = batchManifest("", next.groups, "own");
  const remote = { cases: manifest.cases.map(group => ({ ...group,
    status: "uploading", files: group.files.map(file => ({ ...file, original_name: file.name, token: group.folder_key })) })) };
  assert.equal(matchResumeBatch(next.groups, remote).size, 2);
  assert.throws(() => matchResumeBatch(first, remote), /缺少文件夹/);
  assert.throws(() => matchResumeBatch([...next.groups, ...select(material("C/new.txt"))], remote), /原批次之外/);
});

test("single company keeps nested paths in its multipart request alongside loose files", async () => {
  const selection = singleMaterials(pickerMaterials([
    material("Company A/tax/ein.txt"), material("Company A/registration/articles.txt"), material("loose.txt"),
    material("Company A/.cache/private.txt")
  ]));
  assert.equal(selection.excluded.length, 1);
  assert.deepEqual(selection.files.map(item => item.relativePath), ["tax/ein.txt", "registration/articles.txt", "loose.txt"]);
  let upload;
  const api = createBondApi(fetch, () => {}, () => 0, () => ({
    upload: {}, open(_method, path) { assert.equal(path, "/api/cases"); }, setRequestHeader() {},
    send(form) {
      upload = form.getAll("files").map(file => file.name);
      this.status = 201;
      this.responseText = '{"case":{"case_no":"SYNTHETIC"}}';
      this.onload();
    }
  }));
  await api.createCase({ files: selection.files, caseType: "own", caseNo: "", note: "" });
  assert.deepEqual(upload, ["tax/ein.txt", "registration/articles.txt", "loose.txt"]);
});
