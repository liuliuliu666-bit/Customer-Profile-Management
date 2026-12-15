// 对稳定排序后的可选目录执行区间选择。空值表示不可选，超限保留原选择。
export function proposeFolderRange(
  rows: readonly (string | null)[], baseline: ReadonlySet<string>, from: number, to: number, add: boolean,
  alreadyAdded: number, limit: number
) {
  const proposed = new Set(baseline);
  for (const key of rows.slice(Math.min(from, to), Math.max(from, to) + 1)) {
    if (!key) continue;
    if (add) proposed.add(key);
    else proposed.delete(key);
  }
  const total = proposed.size + alreadyAdded;
  return { total, selection: total <= limit ? proposed : null };
}

export function folderLimitMessage(total: number, current: number, limit: number) {
  return `每批最多 ${limit} 个公司目录。本次会选中 ${total} 个，需减少 ${total - limit} 个；` +
    `当前 ${current} 个选择已保留。`;
}
