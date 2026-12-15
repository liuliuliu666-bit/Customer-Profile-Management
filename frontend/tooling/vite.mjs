// 根目录启动器经此模块使用 Pure Admin 的依赖和 Vite 配置。
import { fileURLToPath } from "node:url";
export { build, preview } from "vite";

export const frontendRoot = fileURLToPath(new URL("../", import.meta.url));
