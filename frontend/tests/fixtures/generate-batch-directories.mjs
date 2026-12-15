// 在当前仓库 .local 下生成鼠标拖划和批次限额的合成材料。
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const destination = fileURLToPath(new URL("../../../.local/batch-range-fixtures/", import.meta.url));
for (const [name, count] of [["Exactly-150", 150], ["Over-150", 151]]) {
  const parent = join(destination, name);
  for (let i = 1; i <= count; i++) {
    const sequence = String(i).padStart(3, "0");
    const company = join(parent, "Company-" + sequence);
    await mkdir(company, { recursive: true });
    await writeFile(join(company, "material.txt"), "SYNTHETIC ONLY\nCompany legal name: EXAMPLE BATCH " + sequence + " LLC\n");
  }
  const unusable = join(parent, "No-uploadable-material");
  await mkdir(unusable, { recursive: true });
  await writeFile(join(unusable, "unsupported.bin"), "SYNTHETIC UNSUPPORTED");
}
console.log("合成目录已生成于 .local/batch-range-fixtures/");
