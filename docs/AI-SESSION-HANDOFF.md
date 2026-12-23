# 新 Codex/GPT 会话接手说明

## 2026-12-02 接手与验收入口

- 工作目录：`D:\work\company_projects\bond-address-hardening`
- 分支：`main`
- 本轮验收起点：`05af6fc`
- 远端：`origin/main`
- 验收开始时工作区干净，Gitee main 查询与本地起点一致
- 地址自动采集：关闭
- 自动批次：5 个残留批次已暂停
- 5183：200
- 活跃自动批次：0
- Chrome：空闲时 0

不要恢复这 5 个暂停批次，除非用户明确要求。

## 必须先读

1. `AGENTS.md`
2. `HANDOFF.md`
3. `docs/AI-SESSION-HANDOFF.md`
4. `docs/PROJECT-HANDOFF-20261201.md`
5. `docs/BOOTSTRAP-NEW-MACHINE.md`
6. `docs/roles-permissions.md`
7. `docs/address-evidence.md`
8. `docs/launch-gate-rollback.md`

## 已完成

- 单档、批量、500 目录、断网续传和容量保护。
- 本地 OCR、材料类型、字段证据、人工值和冲突复核。
- 标准目录和材料包。
- 地址证据 Worker、Smarty、OpenCorporates、街景、主体核验。
- 三级角色、账号审核、权限隔离、审计和仪表盘。
- 自动采集开关、批次来源、全库补跑、并发调度和站点降速。
- 主体角色策略版本，按注册州和公司类型配置。
- systemd、NSSM、Nginx、Xvfb、健康告警和回滚模板。

最近验证：完整后端 333 项、前端 58 项、类型检查、构建和浏览器验收入口。提交记录可运行 `git log` 查看。

## 当前行为

- 自动关闭时，不因识别完成生成自动批次。
- 手动采集仍可用，只有手动任务才启动 Chrome。
- 服务重启只恢复手动批次，自动批次保持暂停。
- 超级管理员独有开关和并发策略，切换写审计。

## 本轮验收记录

- 5184 使用独立合成库、Chrome profile、临时目录和调试端口。超级管理员页面的开关可切换，刷新保留状态，审计页可查。管理员和普通账号的开关写接口返回 403。验收结束关闭自动采集。关闭后，合成材料识别成功且地址完整，后置流程新增 0 个地址采集项。
- 冷启动时目录实际可写，但 Worker 在首个任务启动浏览器前未初始化目录探针值，健康接口显示两个目录标志及 `healthy` 为 false。手动任务启动后，浏览器在队列终态后约 6.2 秒退出，健康接口随后为 true。
- 管理员可读当前及历史主体策略，发布返回 403。普通账号读取返回 403。超级管理员在隔离库发布新版本后，旧主体决策保留原快照。
- 真实库只读预览共 506 档，候选 321 档，按单批 500 档上限预计 1 批、1605 项证据。排除已有有效证据 165 档、地址不完整 15 档、已在处理 5 档。真实全库补跑等待用户确认。
- 合成小批验证二次确认、暂停、继续、取消、跨进程续游标、已完成证据不重做、手动优先。3 档对账为成功 1、待审 1、失败 1、剩余 0。OpenCorporates 四路竞争实际峰值 1，注入一次 429 后 Smarty 有效并发从 2 降至 1。合成采集结果用于验证调度。并发回归复现了后一档先完成会跳过较早档案的问题。修复后，较早档案租约过期仍可恢复，已完成档案不重复采集。网页打开档案触发的采集当前走手动采集接口，关闭开关时这类已入队任务按手动任务处理。
- 真实库已发布主体策略为 v4。California LLC Member 属负责人，Delaware 和其他州 LLC Member 待审。各州 Corporation 的 Manager 和 Member 待审，LLP 的 Partner 与 Managing Partner 均属负责人。California 的 Other 或未知类型按州通配条目把 Member 列为负责人，需业务确认适用范围。待业务确认普通 Member 是否须再附授权材料，Delaware 和其他州能否按州放开，Corporation 的 Manager 或 Member 是否有例外，以及 LLP 的普通 Partner 是否需要额外授权。Delaware 的 Other 或未知类型遇 Inactive 时转补件，已知 LLC、Corporation、LLP 按公司类型通用规则转待审。各项待确认口径沿用已发布策略。

## 本轮继续验收

- 起点 `main@b552994`，本地与 Gitee 一致。5183 与 5184 登录页均为 200，
  旧健康接口在空闲时误报。真实库的旧积压值 5 对应 5 个暂停项，真实库开关保持关闭。
- 目录探测现在随 Worker 心跳独立运行，健康接口展示未探测、可写和不可写、浏览器状态，
  并提供可执行、已暂停、等待接管计数。旧健康字段保留。
- 地址核验工作台的详情触发走独立自动入口，关闭时打开档案不会新建任务，
  开启时由后端复核并记为自动来源。显式采集按钮仍走手动入口。
- 本轮只读预览与上轮一致。506 档中候选 321 档，预计 1 批、1605 项证据。
  165 档已有有效证据、15 档地址不完整、5 档已在处理。真实全库补跑和恢复既有批次分别等待确认。
- 主体 v4 的命中条目、适用范围和待确认问题见 [账号角色与权限隔离](roles-permissions.md#真实库-v4-待业务确认)。

## 接下来

按完整交接书的顺序执行：

1. 浏览器验收开关、权限和空闲不启动 Chrome。
2. 完成全库补跑与站点并发实档。
3. 处理业务待确认的角色口径。
4. 目标服务器部署、迁移、TLS、Xvfb、告警和接管演练。
5. 实现公司状态、人员一致性和照片/证件核验剩余功能。
6. 最后处理地址准入、Bond、清关、电话和邮箱。

## 运行

普通 PowerShell：

```powershell
.\scripts\start-local.ps1
```

入口 `http://127.0.0.1:5183/login`。自动开关保持关闭。

真实账号登录信息从本机授权环境取得。

## 规则

- 不覆盖他人改动，不强推，不改写共享历史。
- 真实 PII、数据库、密钥和 `.local` 不入 Git。
- 每轮先查工作区，跑完整测试，再中文提交推送。
- 浏览器可见流程必须实际操作验收。
- 真实库写入前核对备份和恢复步骤。

## 新会话开场提示词

```text
接手 BOND 新版项目。工作目录 D:\work\company_projects\bond-address-hardening。先按顺序读取 AGENTS.md、HANDOFF.md、docs/AI-SESSION-HANDOFF.md、docs/PROJECT-HANDOFF-20261201.md、docs/BOOTSTRAP-NEW-MACHINE.md、docs/roles-permissions.md、docs/address-evidence.md、docs/launch-gate-rollback.md。

先用 git status、git remote 和 git ls-remote 核对最新基线与 GitHub 实时 main，再核对 5183 和队列状态。沿用已发布主体策略，待业务确认的口径见本页。真实全库补跑启动和 5 个既有暂停批次的恢复分别等待用户明确确认。
```
