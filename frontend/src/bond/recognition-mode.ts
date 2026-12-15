/** Pure Admin runtime label and scope supplied by the isolated launcher. */
const mode = import.meta.env.VITE_BOND_LOCAL_RECOGNITION;
// 两个回环验收端口的构建即使漏注环境变量，也必须保留分拣和扩展筛选。
const localPort = typeof location !== "undefined" && ["5183", "5184"].includes(location.port);
export const localRecognition = mode === "1" || mode === "acceptance" || localPort;
export const recognitionLabel = mode === "acceptance" ? "本地真实识别 · 合成验收" : "本地真实识别";
