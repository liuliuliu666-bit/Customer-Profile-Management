# BOND 新版档案管理后台

BOND 面向美国公司和相关人员档案，覆盖单档及文件夹批量入档、本地 OCR、字段证据定位、人工复核、混装材料分拣、地址与主体核验，以及档案包导出。管理员可按权限管理账户、批次、规则和审计。

**第一次接手** · [快速开始](#快速开始) · [入口与环境](#入口与环境) · [业务操作](#业务操作) · [测试与验收](#测试与验收) · [部署与维护](#部署与维护) · [项目现状报告](docs/PROJECT-STATUS-20261204.md)

## 入口与环境

| 场景 | 启动命令 | 页面 | 数据与后端 |
| --- | --- | --- | --- |
| 界面演示、批传故障演练 | `pnpm demo` | [5182](http://127.0.0.1:5182/) | 内存合成接口，服务重启后重置 |
| 合成材料、真实 OCR 引擎 | `pnpm local:recognition --acceptance` | [5184](http://127.0.0.1:5184/) | 8872，默认 `.local/recognition-acceptance/` |
| 获授权的真实材料 | `pnpm local:recognition` | [5183](http://127.0.0.1:5183/) | 8871，默认 `.local/recognition/` |
| 前端开发 | `pnpm dev` | [5180](http://127.0.0.1:5180/) | 连接既有回环 API，默认 8010，可设置 `BOND_API_TARGET` |
| 独立受理工作台 | `.\start.ps1` | [8770](http://127.0.0.1:8770/) | 独立服务和资料目录，可指定 `-Port` |

端口对应使用场景，所运行的构建版本以当次启动和验收记录为准。`pnpm local:recognition`
在启动时重新生成生产 `dist`，由同源静态服务提供页面并把 `/api/` 转发到对应回环 API；
不再使用 Vite preview。5183 与 5184 各自维护数据库、原件、账号、任务及会话。

## 快速开始

准备 Git、Node.js 24、pnpm 和 Python 3.10。地址证据 Worker 需要 Chrome；Linux 的可见渲染环境还需要 Xvfb。下列命令在 Windows PowerShell 中执行。

```powershell
git clone https://github.com/liuliuliu666-bit/Customer-Profile-Management.git bond-address-hardening
cd bond-address-hardening
git checkout main
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
pnpm install --frozen-lockfile --ignore-scripts
```

已有仓库从仓库根目录执行依赖安装即可。Linux 使用 `.venv/bin/python`；环境及 Chrome 依赖见 [新机器启动手册](docs/BOOTSTRAP-NEW-MACHINE.md)。

### 本地真实识别

1. 运行 `pnpm local:recognition --acceptance`，打开 [5184](http://127.0.0.1:5184/)。新建的默认合成库使用示例账号 `local-review`，示例密码 `Synthetic-review-5183`。
2. 在另一个终端执行下方命令生成合成样例。进入「新建入档」，同档上传公司登记 PDF、扫描税号信和驾照图片。识别结束后点字段来源，核对原件页码或框选位置。另建一档上传 `04-broken.pdf` 可验收失败和重试。
3. 处理获授权的业务材料时使用 [5183](http://127.0.0.1:5183/)。首次启用空库时按终端提示设置 `local-review` 本机密码。默认使用本仓库 `.venv`，也可通过 `BOND_LOCAL_PYTHON` 指定解释器绝对路径。

```powershell
.\.venv\Scripts\python.exe -B -m backend.tests.generate_recognition_fixtures .local\recognition-fixtures
```

5182 可从登录页直接进入合成体验。档案 `K9001` 可验证人工修订、重跑、失败重试与取消。批量页内置合成批次及坏文件样例，可演练暂停、刷新和续传。

## 业务操作

| 功能 | 操作入口 | 结果 |
| --- | --- | --- |
| 档案与原件 | 档案列表 → 档案详情 | 查看材料、OCR 文本、识别进度、字段候选和证据；可预览或下载授权原件 |
| 大档案 | 大档案 → 日期 → 子档案（日期批次）→ 公司档案 | 每天一个日期大档案，同一账号每天按客户公司和自有公司分别形成独立子档案；名称可自定义、子档案可删除并联动回收站，公司档案、搜索、统计和导出按子档案隔离，旧数据保留在未分组视图 |
| 单档和追加材料 | 「新建入档」`/new` 或档案详情 | 按公司保存原件、摘要和识别任务；追加材料可区分主档和见证人 |
| 批量上传 | `/batch-upload` | 选择多家公司目录，逐档建档、分片传输与回执对账；刷新后重选原目录可续传 |
| 字段复核 | 详情 → 识别字段 → 编辑 → 保存并校验 | 修订后保留人工确认值；普通重跑复用缓存，强制 OCR 重新读取原件 |
| 混装材料分拣 | 「材料分拣」`/sorting` | 按材料证据判定归属，可人工复核，随后导出本机目录或 ZIP |
| 地址和主体核验 | 「地址核验」`/address-reviews` | 单档采集、显式批次、证据版本、各站点进度和待复核原因 |
| 档案包 | 档案详情 → 材料包 | 按规则预览条目和有效证据，再导出文件和清单 |
| 账号和审计 | 「账号管理」`/accounts`、「审计记录」`/audit` | 邀请、审批、账户管理与获授权操作记录 |

### 上传与识别边界

- 单次入档或单个公司目录上限 200 份、合计 512 MiB。常规单份上限 40 MiB，XLSX 可到 512 MiB。文件夹批次上限 500 个公司目录、20,000 份文件，分片大小由服务端回执确定（当前 8 MiB）。
- 支持 PDF、JPG/JPEG、PNG、GIF、TXT、DOC、DOCX、RTF、XLS、XLSX 和可解码的无扩展名文本。ZIP 经成员路径、解压预算与摘要检查后走正常上传入口。Office 读取正文或单元格，嵌入对象和图片保留在原件。PDF 识别和页图定位最多 50 页。详细格式及像素预算见 [本地识别说明](docs/local-recognition.md)。
- 上传、读取、类型识别、字段提取及归属裁决各有状态。候选低分、归属待核、来源冲突、规则未覆盖、读不出正文及处理超限都可以在对应层排查。带证据的候选仍需满足字段和主体规则才会自动回填。
- 批传清单固定后，以同一浏览器、账号和原目录恢复。单家公司超限时可先建一档，再追加剩余材料。跨公司重复摘要须核对归属。

### 地址证据和主体核验

- 逐档操作从列表「采集此档」或详情进入。采集前检查识别状态、地址、既有有效证据和活动任务。看到 `needs_login` 或网络接管时，按 [地址证据手册](docs/address-evidence.md) 处理相应站点。
- 显式批次支持选中档、当前页、前五页、全部筛选结果。验收时比对预览档号和入队回执。运行版本的已知问题见 [项目现状报告](docs/PROJECT-STATUS-20261204.md#地址采集与主体核验)。
- 超级管理员可设置自动投递与调度，自动开关控制未来自动入队。显式批次停止与全库补跑有各自的范围和确认入口。
- 证据分为 Smarty、OpenCorporates 公司、Google 街景、OpenCorporates 人员和主体核验。截图存档、地址判定及主体通过是三项不同结果。主体核验按公司状态、登记信息、人员身份和当时生效的州别角色策略裁决。

### 账户与权限

普通用户处理本人档案和附件，管理员管理普通账户及其可见业务范围，超级管理员拥有完整业务范围及专属仪表盘，并可管理高级配置。具体权限以服务端矩阵和受授权的自定义权限为准。参见 [账号角色与权限隔离](docs/roles-permissions.md)。

首次在本机授权库提升已存在的账户时，由有权限的操作人执行以下命令。根据启动配置填写实际数据根目录并重新登录。

```powershell
.\.venv\Scripts\python.exe scripts\promote_superadmin.py --root .local\recognition --username '已有账号名'
```

### 独立受理工作台

运行 `.\start.ps1` 后可在 8770 上传文件夹，查看识别规则和证据、核对公司分组，预览并确认归档。合成混装样例覆盖多公司、EIN 冲突及证件例外。输出在 `.local/intake/archives/<批次ID>/<档案编号>/`，包含 `documents/` 和 `manifest.json`。Smarty 可使用合成响应，也可在业务批准后登记外发授权并导入核验响应。详见 [受理与旧功能迁移对照](docs/legacy-feature-matrix.md)。

## 项目结构

| 路径 | 职责 |
| --- | --- |
| `frontend/src/bond/`、`frontend/src/layout/` | Vue 3 业务页、路由、API 契约、后台布局和全局上传进度 |
| `frontend/tests/` | 前端回归、合成 API 与样例 |
| `backend/app/api/`、`backend/app/storage/` | 本地 API、会话鉴权、SQLite、文件、上传及任务 |
| `backend/app/services/`、`backend/app/agents/` | OCR、规则、候选裁决、地址调度及可选视觉补读 |
| `backend/app/workers/` | 地址采集进程与任务处理 |
| `backend/app/workbench.py`、`workbench-ui/` | 独立受理服务及页面 |
| `backend/tests/`、`scripts/` | 后端回归、合成数据、启动和运维脚本 |
| `config-examples/`、`deploy/`、`docs/` | 配置模板、生产部署、交接和验收手册 |
| `.local/` | Git 忽略的本机库、原件、浏览器资料、报告和临时构建 |

前端基于 [Pure Admin Thin](https://github.com/pure-admin/pure-admin-thin) 的 Vue 3、Vite、TypeScript 和 Element Plus。独立工作台界面参考 [Unslop](https://github.com/heydamir/unslop)。原始许可保留在 [LICENSE](LICENSE)。

## 测试与验收

```powershell
pnpm test
pnpm typecheck
pnpm build
.\.venv\Scripts\python.exe -B -m unittest discover -s backend\tests
git diff --check
```

生产前端构建默认输出到 `frontend/dist/`。合成验收依次测试登录与越权、单档上传与字段定位、目录批传和失败续传、人工值重跑保留、地址预检与批次控制、导出包以及备份恢复。在 CI 或隔离库模拟外站响应，可单独验证接管、冷却和单站失败时其他站点继续运行。独立工作台回归使用 `python -m unittest backend.tests.test_demo backend.tests.test_workbench -v` 和 `node --check workbench-ui/app.js`。

## 部署与维护

- 生产模板为 Nginx HTTPS、回环 API、Worker 服务和 Chrome/Xvfb，提供 systemd、Windows NSSM 和健康检查。参考 [部署模板](deploy/README.md) 与 [发布门禁与回滚](docs/launch-gate-rollback.md)。
- 服务器采购后的完整操作顺序、负责人和回滚条件见 [生产部署 Runbook](docs/PRODUCTION-RUNBOOK.md)；真实副本升级结果见 [升级演练](docs/DEPLOYMENT-REHEARSAL-20261204.md)。
- 当前 5183 切换前任务、上传和证据指纹见 [切换前状态](docs/CUTOVER-STATE-20261204.md)；使用 `deploy/cutover_state.py` 在切换前后生成同口径 JSON。
- 2026-12-04 的最终 5183 受控部署、真实页面验收、备份和回滚制品见
  [5183 部署报告](docs/DEPLOYMENT-5183-20261204.md)。
- SQLite、原件及证据需要成套备份。生产数据目录默认示例为 `/srv/bond-data`，由 API 和 Worker 共用。恢复时核验完整性、数据库和原件摘要，保留相对路径。参考 [存储与恢复手册](docs/deployment-storage-handoff.md)。
- 按需要使用 [配置模板](config-examples/) 配置 Smarty 和 GLM/Qwen 视觉服务，在有效授权下启用相应外部服务。本地 OCR 在本机运行，地址外站及可选视觉补读按配置连接外部服务。真实库、原件、密钥和浏览器资料留在授权环境。
- 地址 Worker 状态可看 `GET /api/address-evidence/health`。匿名调用需要会话的接口返回 401 属于正常鉴权；403 需核对用户权限或配置的 Origin；507 先查存储余量。Chrome 调试端口仅用于回环或受控转发。

## 常用 API

浏览器通过同源 `/api` 访问。鉴权和数据范围由服务端统一检查，写入使用页面会话和 CSRF 头。

| 场景 | 接口 |
| --- | --- |
| 登录、会话、退出 | `POST /api/auth/login`、`GET /api/auth/me`、`POST /api/auth/logout` |
| 档案、原件与 OCR | `/api/cases`、`/api/cases/{case_no}/documents`、`/api/documents/{id}/file`、`/text`、`/page` |
| 字段修订及任务 | `PATCH /api/cases/{case_no}/fields/{field_key}`、`GET /api/cases/{case_no}/jobs`、`POST /api/cases/{case_no}/reprocess` |
| 批传与导出 | `/api/upload-batches`、`/api/cases/{case_no}/package` |
| 地址采集与运营 | `/api/address-evidence/activity`、`/api/address-evidence/batches`、`/api/address-evidence/health` |

更完整的契约见 [旧接口迁移索引](docs/legacy-api-index.md) 和 [地址 API](docs/address-evidence.md#接口)。

## 文档索引

| 想查什么 | 阅读入口 |
| --- | --- |
| 当前进度、运行状态、未完成事项和验收口径 | [项目现状报告](docs/PROJECT-STATUS-20261204.md) |
| 接手顺序、交接记录、开发要求 | [AGENTS](AGENTS.md) · [开发交接](HANDOFF.md) · [AI 会话交接](docs/AI-SESSION-HANDOFF.md) · [项目交接书](docs/PROJECT-HANDOFF-20261201.md) |
| 功能规划、旧系统迁移及接口 | [开发计划](docs/development-plan.md) · [功能对照](docs/legacy-feature-matrix.md) · [旧接口索引](docs/legacy-api-index.md) |
| 识别、分拣和人工复核 | [本地识别](docs/local-recognition.md) · [材料分拣](docs/material-sorting.md) |
| 地址、角色策略与权限 | [地址证据手册](docs/address-evidence.md) · [权限矩阵](docs/roles-permissions.md) |
| 装机、发布和恢复 | [新机器启动](docs/BOOTSTRAP-NEW-MACHINE.md) · [部署](deploy/README.md) · [存储](docs/deployment-storage-handoff.md) · [回滚](docs/launch-gate-rollback.md) |
