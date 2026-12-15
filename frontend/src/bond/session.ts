import { reactive, watch } from "vue";
import { BondHttpError, clearArchiveList, createBondApi, createSession, createSessionState } from "./contract";

const state = reactive(createSessionState());
let expired = () => {};
export const api = createBondApi(fetch, () => {
  session.clear();
  expired();
}, () => state.epoch, undefined, true);
export const session = createSession(api, state);

// 直接查询 Cookie 会话。上传表单留在原标签页，另一个账号不能借用其待上传选择。
export async function verifyUploadSession(signal: AbortSignal) {
  const selectedBy = state.user?.id;
  try {
    const { user } = await api.me(signal);
    if (!selectedBy || user.id !== selectedBy) throw new BondHttpError(401, "请在新标签页重新登录原账号，再回到此页继续。");
  } catch (error) {
    if (error instanceof BondHttpError && error.status === 401) {
      throw new BondHttpError(401, "登录已失效或账号已切换。请在新标签页登录原账号，再回到此页继续。");
    }
    throw error;
  }
}

watch(() => state.user, (user, previous) => {
  if (previous && (!user || user.id !== previous.id || user.role !== previous.role)) clearArchiveList();
}, { flush: "sync" });

export function onSessionExpired(handler: () => void) {
  expired = handler;
}
