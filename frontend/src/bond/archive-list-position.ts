// 档案列表滚动位置快照：仅在当前标签页内按账号和列表范围保存，供从详情返回时恢复。
// 输入只包含档案编号和视口坐标；存储失败、数据过期或损坏时静默退化为从列表顶部进入。
import type { BondUser } from "./contract";

export type ArchiveListScope = "archives" | "owners";

export interface ArchiveListPositionInput {
  caseNo: string;
  viewportTop: number | null;
  fallbackScrollY: number;
}

export interface ArchiveListPositionSnapshot extends ArchiveListPositionInput {
  account: string;
  scope: ArchiveListScope;
  savedAt: number;
}

type TabStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

const positionTtlMs = 30 * 60 * 1000;
const storagePrefix = "bond:archive-list-position:v1:";

function tabStorage(): TabStorage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

function archiveAccount(user: BondUser) {
  return user.id + ":" + user.role;
}

function positionKey(user: BondUser, scope: ArchiveListScope) {
  return storagePrefix + scope + ":" + archiveAccount(user);
}

function finiteNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

export function archiveListScope(routeName: unknown): ArchiveListScope {
  return routeName === "owners" ? "owners" : "archives";
}

/**
 * 保存点击详情前的行位置。`viewportTop` 是目标档案行距离视口顶部的位置，
 * `fallbackScrollY` 用于行因数据刷新而消失时恢复近似位置。
 */
export function saveArchiveListPosition(
  user: BondUser | null,
  scope: ArchiveListScope,
  position: ArchiveListPositionInput,
  storage = tabStorage(),
  now = Date.now()
) {
  if (!user || !position.caseNo.trim()) return false;
  const snapshot: ArchiveListPositionSnapshot = {
    account: archiveAccount(user),
    scope,
    caseNo: position.caseNo,
    viewportTop: finiteNumber(position.viewportTop) ? position.viewportTop : null,
    fallbackScrollY: finiteNumber(position.fallbackScrollY) ? Math.max(0, position.fallbackScrollY) : 0,
    savedAt: now
  };
  try {
    storage?.setItem(positionKey(user, scope), JSON.stringify(snapshot));
    return Boolean(storage);
  } catch {
    return false;
  }
}

export function readArchiveListPosition(
  user: BondUser | null,
  scope: ArchiveListScope,
  storage = tabStorage(),
  now = Date.now()
): ArchiveListPositionSnapshot | null {
  if (!user) return null;
  try {
    const saved = JSON.parse(storage?.getItem(positionKey(user, scope)) || "null");
    if (saved?.account !== archiveAccount(user) || saved?.scope !== scope
      || typeof saved?.caseNo !== "string" || !saved.caseNo.trim()
      || !finiteNumber(saved.savedAt) || saved.savedAt > now + 60_000
      || now - saved.savedAt > positionTtlMs) return null;
    return {
      account: saved.account,
      scope: saved.scope,
      caseNo: saved.caseNo,
      viewportTop: finiteNumber(saved.viewportTop) ? saved.viewportTop : null,
      fallbackScrollY: finiteNumber(saved.fallbackScrollY) ? Math.max(0, saved.fallbackScrollY) : 0,
      savedAt: saved.savedAt
    };
  } catch {
    return null;
  }
}

export function clearArchiveListPosition(
  user: BondUser | null,
  scope: ArchiveListScope,
  storage = tabStorage()
) {
  if (!user) return;
  try {
    storage?.removeItem(positionKey(user, scope));
  } catch {
    // Storage may be disabled by the browser.
  }
}

export function archiveListScrollTarget(
  anchorDocumentTop: number | null,
  position: Pick<ArchiveListPositionInput, "viewportTop" | "fallbackScrollY">
) {
  const fallback = finiteNumber(position.fallbackScrollY) ? Math.max(0, position.fallbackScrollY) : 0;
  return finiteNumber(anchorDocumentTop) && finiteNumber(position.viewportTop)
    ? Math.max(0, anchorDocumentTop - position.viewportTop)
    : fallback;
}
