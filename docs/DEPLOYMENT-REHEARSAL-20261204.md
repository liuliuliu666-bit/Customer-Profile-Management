# 2026-12-04 真实副本升级演练

## 结论边界

- 本次完成的是源码基线、真实副本升级演练和服务器部署包准备。
- 5183 仍是较早构建 `index-BegwiQWL.js`，没有切换到本提交。
- 20261204125 新字段结果在真实副本的重跑 job `#814` 中通过，5183 原页面未部署。
- 生产服务器尚未购买，未完成 Linux/Xvfb/Nginx/TLS 真机联调，不能标记为已部署。

## 源码与构建基线

| 项目 | 结果 |
| --- | --- |
| 起始 Git | `main@35cfeb5655362d56980d34aedf0f29186fbe13cd` |
| Python | 3.10.22 |
| Node | 24.22.3 |
| pnpm | 11.25.0 |
| 生产入口资源 | `/assets/index-DvIbairU.js` |
| 地址页资源 | `/assets/AddressReview-BKzYEEG-.js` |
| SQLite 源 schema | `PRAGMA user_version=0`（旧版本地机制） |
| 新代码 schema | `SCHEMA_VERSION=1` |

上一阶段演练制品：

| 项目 | 结果 |
| --- | --- |
| release commit | `ae5b96014abecd07eef5a7225197dae223dc9e47` |
| rollback commit | `35cfeb5655362d56980d34aedf0f29186fbe13cd` |
| 包文件 | `bond-ae5b96014abe.tar.gz` |
| tar.gz SHA-256 | `27a2f7c42ac871edc6b54022babc08b97ffe6af81dba518a71ca1b76b7e5cb23` |
| source tree SHA-256 | `864ed5a5341fa11c0b50d1c982f30c7008b16cbcf5e1189a65ac9fa4b7d4cf18` |
| frontend tree SHA-256 | `3ae644bcbd5c449bea804fec37b6f6ab5edf5e1eb0d5d5833d6a9a77be0e2e35` |
| 包内文件/目录项 | 283 |
| `SHA256SUMS` | 全部通过 |
| 静态 preflight | 通过，`host_checked=false` |
| 包内链接检查 | 20 个 Markdown，83 个本地链接，失败 0 |

包内不包含 `.local`、`.venv`、`node_modules`、SQLite、真实 secrets/qwen/smarty 配置。
`release-manifest.json` 明确标记 `deployment_status=not_deployed`、`deployed_at=null`。
该制品只对应 `ae5b960`，是本阶段前的演练包。正式部署必须从最终冻结提交重新运行
`deploy/release_tools.py build`，不得混用后续文档提交、main HEAD 或本机其它 dist。

完整回归：

- 后端：373 项通过。
- 前端：62 项通过。
- Vue 类型检查：通过。
- Vite 生产构建：通过。
- `git diff --check`：通过。

## 真实备份

源数据在不停机情况下使用 SQLite backup API 生成一致性快照。备份另存原件、上传/分拣状态、
挑战截图、浏览器 profile 和 `qwen.env`、`smarty.env`；清单不记录环境变量值。

| 项目 | 结果 |
| --- | --- |
| 备份目录 | 本机 `.local/deploy-upgrade-20261204/backup` |
| 备份数据库 SHA-256 | `114106146c3d96bc1a508f7b1d77077fed1ba51c4f67a4164e371ea2f2782124` |
| SQLite integrity | `ok` |
| 账户 | 74 |
| 业务档案 | 723 |
| 文档行 | 7,569 |
| 上传批次 | 31 |
| 上传文件行 | 6,626 |
| 地址证据版本 | 1,157 |
| 复制文件总数 | 14,009 |
| 文档原件校验 | 7,569 / 7,569 摘要匹配 |
| 二次完整性复核 | 无变化文件，`ok` |

恢复 drill：

- 从同一备份恢复到一个新的空目录，耗时 70.675 秒。
- 恢复后 14,009 个文件全部存在且摘要一致。
- SQLite integrity `ok`，7,569 份文档原件全部匹配。
- 恢复后仍是源 schema 0；由新版 API 启动后再迁移到 1。

## 直接启动迁移

在备份的独立恢复副本上连续初始化两次，不接触 5183。

| 检查 | 结果 |
| --- | --- |
| schema | `0 -> 1` |
| 第一次初始化 | 自动补齐 `address_evidence_control_previews` 等结构 |
| 第二次初始化 | 表数、关键行数和状态不变 |
| 账户、档案、文档、任务 | 行数不变 |
| 地址批次、任务项、证据版本 | 行数及状态分布不变 |
| 上传批次/文件 | 31 / 6,626 行不变 |
| integrity | `ok` |
| `#213/#1121` | `queued / attempts 0` 保持不变 |

修复点：独立 Worker 模式下，API 启动不再调用内联 `resume_queued`，因此不会把
`needs_login` 改回 running，也不会因启动 API 而取消重复活动项。

## 独立启动

| 组件 | 地址/端口 | 结果 |
| --- | --- | --- |
| API | `127.0.0.1:8893` | 启动成功，握手返回 200 |
| 前端生产 dist | `http://127.0.0.1:5193` | 启动成功，入口资源正确 |
| Worker 烟雾库 | 独立空库，调试端口 9233 | heartbeat idle，Chrome 158.0.8127.89 |
| 匿名 API | `/api/cases` | 401 |
| Worker 非法模式 | `BOND_BROWSER_HEADLESS=1` | 明确拒绝启动 |

Worker 心跳显示 `profile_writable=1`、`temp_writable=1`、`directories_probed=1`。
Windows 不能证明 Linux Xvfb 的可见画布质量，该项仍待服务器验收。

## 浏览器与权限

全部通过正常登录页登录独立生产构建：

| 账号 | 角色 | 可见普通档案 |
| --- | --- | ---: |
| 本机授权超级管理员 | superadmin | 725 |
| `rehearsal-admin` | admin | 179 |
| `rehearsal-user-a` | user | 1 |
| `rehearsal-user-b` | user | 1 |

- 普通账号互相访问对方档案为 404。
- 超级管理员访问真实成功档和异常档为 200。
- 档案列表、原件图片、OCR 文本和字段来源弹窗均通过。

## 成功档

`2026120102`：

- 11 份业务原件摘要匹配。
- 公司名称字段点击来源后，PDF 原文加载；OCR `text` 归一化后包含当前字段值。
- `#511/#512/#513/#515` 图片接口均返回 200。
- Smarty 最新判定为 `valid_commercial`。
- 主体核验仍无最新成功版本，不得展示为“主体通过”。

## 异常档重跑

在副本中将 `20261204125` 的州值按原值人工确认：

- 保存后：`verified / manual`。
- 普通重跑 job `#814`：succeeded。
- 重跑后人工州值仍为 `verified / manual`，值和重跑前一致。
- MO 注册号：extracted，2 个来源，1 份正式材料。
- 注册代理人：extracted，3 个来源，1 份正式材料。
- EIN：extracted，1 个来源，1 份材料，主体一致。
- 联系邮箱：extracted，1 个来源，来自“邮箱账户”材料标签。

5193 浏览器页面也逐项确认上述四项均显示为有值、无冲突标签；注册代理人地址仍是
“规则未覆盖”。这些结果只属于真实副本和新 API，不属于 5183 已部署页面。

## 地址范围

真实副本新增 165 个仅供演练、带 `CONTROL SAMPLE` 前缀的合成档案，以覆盖超过 150 档。
其余成功、异常证据来自真实副本。

| 范围 | 预览 | 实际入队 | 批次 | 停止后 |
| --- | ---: | ---: | --- | --- |
| 当前选中 | 2 | 2 | `#215` | cancelled |
| 当前页 | 20 | 20 | `#216` | cancelled |
| 前五页 | 100 | 100 | `#217` | cancelled |
| 全部筛选结果 | 165 | 165 | `#218` + `#219` = 150 + 15 | 均 cancelled |

四个范围的预览档号和实际任务项依赖数据库顺序逐项完全一致。停止控制组后，
`#213` 仍为 queued。副本中的等待登录、暂停和人工批次没有被停止操作改变。

## Worker 恢复

在独立空库中模拟旧 Worker 租约过期：

- 新 Worker 认领原任务。
- 已完成的 Smarty 不重复采集。
- OpenCorporates 公司、街景、OpenCorporates 人员、主体核验继续完成。
- 全部完成集为 5 类，批次最终 succeeded。
- `needs_login` 批次中的 queued 项没有被抢占。
- cancelled 批次中的项没有被重新认领。

该模拟不访问外站，不能替代真实站点改版和验证码验收。

## 仍为失败或未完成

- 5183 未部署新版前端和后端。
- 20261204125 的修复只在真实副本重跑中通过。
- 生产 Linux、Chrome/Xvfb、Nginx、TLS、可信代理和防火墙未联调。
- 正式服务器容量、域名、IP、证书、出口代理和部署账号未确定。
- Smarty/OpenCorporates/Google 的真实外站稳定性仍需生产出口验证。
- 真实全库补跑、字段批量回写和大规模外部采集不得由本次演练自动启动。
