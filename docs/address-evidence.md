# 地址证据采集

## 不同路口街景样本

以下三张均来自既有成功街景版本，采样点分属洛杉矶、布鲁克林和恩西诺的不同路口，
用于回归建筑立面占图、全景画布和地址匹配。样本只保留街景画面，不含字段正文。

- 洛杉矶 Wilshire：`docs/address-evidence-samples/street-wilshire-la.png`
- 布鲁克林 Boerum：`docs/address-evidence-samples/street-boerum-brooklyn.png`
- 恩西诺 Ventura：`docs/address-evidence-samples/street-ventura-encino.png`
- 清晰建筑直拍：`docs/address-evidence-samples/street-boerum-brooklyn.png`，真实全景通过。
- 明确无街景：`docs/address-evidence-samples/street-no-panorama-ventura.png`，不得把地图当通过。
- 默认静态地图：`docs/address-evidence-samples/static-map-no-street.png`，即使有地址正文也失败。

## 验收示例

用户提供的五张版式示例保存在 `.local/address-evidence-examples/`：

- `图1-Smarty结果全绿.png`：结果卡全绿的标准范围，不包含站点导航。
- `图2-Smarty-RDI商业.png`：RDI=Commercial 的 JSON 证据范围。
- `图3-OpenCorporates结果区.png`：搜索条件与结果数区域。
- `图4-GoogleMaps地址.png`：进入街景前的地址位置。
- `图5-街景建筑安全裁切.png`：有建筑且四角控件移除的画面。

按此顺序核对 Smarty、OpenCorporates 公司和人员、地址位置及街景。街景没有真实全景时不能算成功。

## 当前验收约束

- 正常采集在后台可见渲染表面运行；只有验证码、登录失效或人工需要判断时才打开服务器桌面接管。
- 识别完成、主要办公地址完整、尚无有效证据且未被人工标无效时自动入队。地址不完整、识别未终态和重复任务不投递。
- Smarty 只截结果卡和 RDI 邻域，结论条必须明确显示通过或全部失败原因。
- OpenCorporates 公司和人员都只截地址/姓名输入、结果数和结果说明区，排除 Logo、导航、广告和页脚。
- Smarty API 对 429/5xx 和瞬时连接失败做最多 3 次指数退避；保留 `Retry-After`。
  urllib 连接失败时可回退 `curl`，关闭回退用 `BOND_SMARTY_CURL_FALLBACK=0`。
- Smarty 原始输入含套间号而标准地址丢失 `STE/SUITE/UNIT` 时转待复核，不直接按商业地址通过。
- OpenCorporates 单进程串行节流，连续 3 次可重试失败后熔断 120 秒。阈值分别由
  `BOND_OC_MIN_INTERVAL`、`BOND_OC_FAILURE_THRESHOLD`、`BOND_OC_COOLDOWN_SECONDS` 配置。
- Google 先搜索地点，再点击真实的 Street View 缩略图。必须出现大型全景画布才算成功，静态地图只作附注。
- 全景截图只取画布，安全裁掉四角控件，必须有建筑立面；无全景或全部方向无建筑都判失败。
- 单案固定顺序为 Smarty、公司、街景、人员，队列最多两并发。
- Smarty 官网模拟键盘操作只用于维持会话和避开反爬，正式证据使用 API 结构字段生成的稳定合成卡，不强制保存官网页面结果卡。有效性与 RDI 仍由 `smarty.decide` 判定。

登录和按角色分配的采集、查看、重跑、审核、配置权限放在校验通过后落实。

权限通过后，再执行全目录批量规则回收：上传保留完整目录结构的全部公司文件夹到隔离环境，逐档收集“OCR 成功但类型/字段未命中规则”和“自动类型与人工判定不一致”两类问题。按材料版式、州别、字段和文件名形态聚类，对照原件判断属于真无值、规则缺失还是规则误判，补夹具后再改规则。输出缺口台账、覆盖变化和回归结果，不直接猜值。

## 服务器部署边界

浏览器采集运行在服务器，用户电脑只访问 Web 页面，不依赖本机 Chrome 或浏览器配置。服务端使用独立采集工作进程、固定 Chrome 配置和全局并发队列，前端静态文件与业务接口同机部署。

默认使用 Chrome 可见渲染表面直连，Linux 由 Xvfb 承接。站点要求验证码或重新登录时，
采集暂停并生成服务器端接管会话；运维通过远程浏览器桌面处理，随后在页面恢复队列。
服务器需要提供 Chrome 守护、浏览器进程健康检查、临时目录写权限、进程自动重启和
挑战截图日志，不能把“电脑没开浏览器”当作用户侧故障。

## 参考实现集成口径

参考仓库 `Alanwei-aiSaascreator/checkforCommercialhouse` 只移植经过对照的算法。优先吸收 Smarty curl 通道、429 退避、缺套间号处理与合成卡，OpenCorporates 的真人输入、节流、验证页等待和熔断，街景的多朝向、黑图及重复占位图过滤。保留现有档案、证据版本、RDI 商业约束、权限和 Worker 边界，不复制其独立应用、SQLite 和 UI。

## 自动采集与并发控制

超级管理员有独立的全局自动采集开关，状态持久化到数据库并审计。

- 关闭后只为“未来自动入队”关门，不再为新的识别终态或详情页自动投递；已开始、已排队、等待接管和显式补跑批次继续按各自状态执行，停止必须由批次控制单独发起。
- 打开后先显示符合条件档案数和预计批次，不立即无界启动。用户确认后才能启动全库补跑。
- 全库补跑只选地址完整、识别终态、无有效证据、未被标无效且未在运行中的档案。批次可暂停、继续或取消，重启后继续原游标。
- 自动开关、显式批次和单案手动采集彼此独立。控制栏批次记录 `origin=control`、`launch_group` 和范围；只有该 `launch_group` 的“停止本次批次”会取消其排队或运行项，不影响手动、自动、补跑和等待接管任务。
- 显式批次范围固定为当前选中、当前页、前五页、全部筛选结果，单批最多 150 档。手动任务优先于自动任务。

并发分为总 Worker 并发和站点并发。推荐默认总并发 4，Smarty 2、OpenCorporates 1、Google Maps 2。服务器稳定后可调到总并发 6，本地保持 2–3。六个 Worker 可以并行，但同一站点仍受各自的锁和限流。

设置安全范围：总并发 1–8，各站点 1–4 且不超过总并发，自动每日上限 0–10000
（0 不限），存储不足默认暂停自动。空闲超过 5 秒关闭 Chrome，存在手动或允许的自动
任务时按需启动。

429、验证码、站点限流或人工接管触发对应站点自动降速。稳定若干成功后逐步恢复。接管期间只暂停目标站点队列，其他站点以及 API、上传不受影响。

站点降速会立即将有效并发减半、拉大最小间隔并按失败次数指数冷却（15 秒起，最高
300 秒）；连续成功 5 次恢复一级，最高不超过配置。状态和剩余秒数进入设置快照与健康接口。

存储低于阈值、Worker 不健康、挑战过多或每日预算达到上限时暂停自动队列。并发、站点上限、每日上限、暂停策略和全库补跑均只由超级管理员配置并写审计。

## 数据流

地址工作台按主要办公地址、通讯地址、`company.address`、EIN 税号信正文、登记材料正文依次恢复完整地址；每个候选保留来源字段、文件、页码、行或 bbox、评分和完整性。单案固定按
Smarty、OpenCorporates 公司、Google 街景、OpenCorporates 持证人串行采集；
队列总并发服从调度设置。每次采集先写 `running` 版本，结果、URL、查询词、时间、
结构化元数据和证据文件随后关联到同一档案。

在地址核验工作台打开档案时，只有全局自动采集开启且档案有完整地址、无有效证据和未完成项，
页面才调用 `/collect/auto`。接口校验档案权限、调度限制和证据状态，并在写入事务内复核
开关和重复项。识别终态后置流程复用同一自动投递规则，两者都以 `auto` 来源进入队列。
“重新采集此档”和单张重试属于显式手动操作，自动关闭时仍可使用。

表格每行调用统一预检接口后再决定是否创建单档任务。稳定拒绝码为
`recognition_incomplete`、`no_address`、`address_incomplete`、`valid_evidence`、
`active_task` 和 `permission_denied`。预检不写队列；通过后才创建任务，并在行内和顶部
活动区显示批次、当前档案、排队、运行、等待登录、成功、待复核或失败状态。

三个站点按站点分别保存完成集和挑战状态。一个站点等待登录或网络处理时，本次任务继续执行
其他站点，已成功的站点写入 `completed_kinds_json` 并保留页面结果。恢复时只继续尚未完成的
站点；整套 Worker 仍只在浏览器占用冲突或明确的全局接管条件下暂停。

Smarty 页面只取得原始结构字段。最终结论固定调用
`backend/app/services/smarty.py::decide`，不维护第二套有效商业地址规则。
页面文字与结构字段冲突时，`decide` 结果仍作为判定来源，同时将版本标成
`needs_review`。字段缺失直接失败，不发散猜测。

Smarty 查询使用公开输入框和 `View Results`。只读取结果卡与原始 JSON 中的
`metadata.rdi`。合成图为白底紧凑版，顶部只有地址和时间，随后是全宽结论条，
全部校验项逐行显示，高度随内容增长。右侧只保留标准地址和 RDI 证据裁剪。

## 会话

Playwright Python 使用本机 Chrome。持久配置在 `.local/browser-profile`，
运行临时文件在 `.local/browser-temp`。三站共用一个上下文，领域页面分别串行。
登录页、验证码、机器人验证和限流统一进入 `needs_login`，由人工在新窗口处理。
人工处理期间队列等待，继续后从原档案和原待采集项恢复。
三个站点均支持匿名访问，正常打开站点或继续原队列保持 `running`。只有真实
挑战或登录要求触发 `needs_login`。

正常采集在后台可见渲染表面运行。Linux 使用 `xvfb-run` 虚拟显示，Windows 使用
后台桌面；当前 Google 纯 headless 会返回空全景画布。需要人工处理挑战时，同一持久
配置会打开服务器桌面窗口，处理后继续原队列。

进入页面先等 DOM 稳定，自动关闭中英文 Cookie 层，再判断挑战。Smarty 明确显示
VPN、高风险网络或代理拦截时进入 `needs_network`，与登录失效分开呈现。网络挑战
等待后自动重试一次，仍失败才保留待处理状态。三站默认直连，只有
`BOND_BROWSER_USE_SYSTEM_PROXY=1` 时才读取系统代理，显式
`BOND_BROWSER_PROXY` 仍可单独指定固定代理。

每份证据版本和采集项都保存 URL、时间、挑战正文特征、浏览器版本和本机挑战截图。
浏览器进程退出后按租约恢复，已落盘的证据类型写入完成集，不由材料数量推断；
重启后只继续剩余类型。

证据图片在详情中按固定顺序直接以大图展示，固定比例占位避免加载时跳动。
图片端点仍校验登录 Cookie，证据文件允许私有短期缓存和 ETag 复用。

## 证据组与版本

- `smarty_evidence`：完整校验项和 RDI 的固定合成图。
- `opencorporates_company`：公司地址搜索的结果条件和前几条结果。
- `opencorporates_officer`：持证人完整姓名搜索与固定视窗截图。
- `subject_verification`：基于公司详情、人员任职和公司 Officers 的纯规则主体核验版本；本身无图片。
- `street_view`：先核对地图地点名和坐标，再从地点面板缩略图进入全景；组合检测大尺寸 canvas、控件和中心像素变化，拖动多方向评分并只截 canvas。无入口、静态 canvas 或占比不足时为失败，保存地图作为附加说明。

OpenCorporates 的 0 结果仍是成功证据。重试追加版本并把旧版本标为已替代。
人工补图也追加版本。材料包引用每种证据最新且未标无效的版本；最新版本被标无效时回退到上一条未无效版本，历史继续可从工作台查看。

人员查询优先取人工确认姓名，进度表只用于检索。结果区边界无法读取时失败，不退回整页截图。

### 街景建筑主图

采集进程独立读取现有视觉配置。仅地图查询移除套间号和邮编附加段，原地址保留在版本中。
`street_camera` 从地点详情取唯一建筑标记，解析室外全景机位，距离 3 至 175 米才计算朝向。
正面上仰 6°，视野随距离在 48° 至 90° 之间调整。实拍全景 ID 必须一致，位置和朝向偏差分别不超过 3 米和 3°。
正面未通过或低于 85 分时左右各尝试一次，侧移 9 至 24 米，不可用时在原位微调 18°。
从 `facade-v2` 起，机位距离标记不足 10 米时收窄到 48°，正面渲染异常重试一次。
初始方向均未通过时，有视觉配置且能取得评分或尚未取得画面，先补拍左右 90°，
再按 45° 间隔尝试其余方向。105 秒后不再启动新方向，最多保留 10 张候选。
从 `facade-v3` 起，方向偏离地址至少 90° 的环拍或超过 80 米的远景需要一致门牌才能自动通过。
其余朝向不强制读出门牌。先展示主图或推荐图及其他优选图，默认三张，可展开全部。
冲突图排最后且禁止选择，人工确认提交原始索引。旧版候选仍按原版本供人工选择。
`street_quality` 向已配置的视觉接口提交缩小的街景，门牌在本地比对。
评分涵盖建筑完整度、居中、大小、朝向、遮挡和清晰度。可辨认的部分立面、画面包含道路均可参选，
优先选择建筑主体清楚的照片。室内、严重遮挡、模糊、门牌冲突、目标不明及低于 50 分均不能自动通过。
缺配置、请求失败或响应不合规时保留候选待复核，边缘密度只用于排除空白画布。

候选图通过原有私有附件权限查看，按版本索引选择，不接受外部文件 ID。
人工主图追加版本并阻止自动覆盖，重新采集前先标无效。没有人工主图时，详情和材料包共用
`street_quality.default_index` 选本档有效候选中最高分的一张，排除门牌冲突和未评分图。
同分优先核验通过、门牌匹配、非道路主体，再按原顺序。默认主图可随包导出，待复核状态不变。
旧版有评分的候选在读取时选图，保留历史回执。Excel 原始图片独立导出。勾选档案后从“更多”仅重采街景，单批最多 150 档。
验收入口为 `test_street_camera.py`、`test_address_evidence.py` 和合成体验地址核验页。

## 主体核验

公司查询结果为零时，采集器只在原站的公司搜索路径、查询词、结果计数和可见边界均匹配时保存结果区截图。
公司核对记录显示“未查询到匹配公司”。零命中只表明本次检索没有匹配记录，不能证明公司不存在。

公司地址/公司名搜索超过 1 条时保留结果区复核；唯一命中后才打开公司详情，保存
法定名、注册号、成立日期、注册州、公司类型、状态和最近变更，只截详情主体与状态区。
状态固定映射 `active`、`inactive`、`dissolved`、`liquidated`、`strike_off`、`unknown`；
未知值不默认活跃。

法定名、注册号、成立日期、注册州、公司类型、状态、最近变更和 Officers 入口必须分别
定位到页面标签；任一标签缺失时公司详情明确失败。成立日期等值在未登录时显示登录提示仍可
保留，但标签必须存在。最近变更的相邻标签不能被当成时间值。

人员姓名搜索唯一命中后才打开人员详情，记录任职公司、角色和起止时间，再打开当前公司
Officers 核对持证人。持证人搜索为 0 且公司页 Agent Name 归一化一致时，允许用 Agent
Name 再查一次。法人姓名经 `legal_person_name` 统一大小写、重音与标点，去掉角色标记。
保留词序，双方至少两个词且首词、尾词分别一致即通过姓名检查。中间名可不同、缩写或省略。
证件原文和查询全名不变。人员详情及 Officers 仍兼容 MRZ 连写与页面分词的完整姓名。
首尾补查唯一命中后仍需核对公司、任职和角色；
多公司、多角色、重名、任职结束、Officers 缺失或角色不等价都转复核。

Officers 角色先归类为 `director`、`officer`、`president`、`ceo`、`managing_member`、
`manager`、`member`、`shareholder` 或 `unknown`。Director、Officer、President、CEO、
Managing Member、Manager、法定代表和授权人是通用负责人；普通 Member 只在已登记州策略
允许时通过。当前仅 California 的普通 Member 放开，其余州待业务确认。

`subject-verification-v4` 沿用 v3 字段，历史结论不自动重写。版本字段固定包含 `company_status`、`holder_companies`、
`company_officers`、`legal_representative`、`subject_consistent`、`dissolved`、
`evidence_version`、`person_evidence_version`、`rule_version`、`decision` 和原因。
公司、人员和 Officers 截图状态及三个来源 URL 同版本保存。`decision` 固定
`passed/needs_review/blocked/failed`，与页面文本分开保存。Dissolved、Liquidated、
Strike Off 阻断；Inactive、未知状态、无持证人和主体冲突待审；页面缺失或改版失败。
地址商业结果、同址公司数和公司状态在页面分项并列，不合并为单一总分。

决策同时保存 `role_policy_version`、`status_policy_version`、命中州/公司类型和完整策略
快照。配置变化只影响新任务，历史版本和旧决策保持可追溯。页面可跳转到当时策略版本。

地图入口使用 `/maps/search/?api=1&query=建筑地址`。页面落到默认地图、正文
不包含完整地址或正确门牌街道与邮编时直接失败。只有存在
`img[src*="streetviewpixels"]`、街景缩略图按钮或等价 `aria-label` 才进入全景。
街景 canvas 必须覆盖视口宽 80%、高 60%，并同时存在 Rotation、Zoom 或方向控件。

## 接口

- `POST /api/address-evidence/cases/{case}/versions/{version}/street-main` 传入从零开始的 index，需要 address.manual。
- `POST /api/address-evidence/batches/streets` 传入 case_nos，需要 address.retry 和 address.collect，自动跳过已通过新版核验、人工主图及活动任务。

- `GET /api/address-evidence/health`
- `GET /api/address-evidence/activity`
- `GET /api/address-evidence/takeover?token=...`
- `GET /api/address-evidence/session`
- `POST /api/address-evidence/session/challenges/{task_id}/{challenge_id}/{open|resume}`
- `GET /api/address-evidence/session/challenges/{task_id}/{challenge_id}/{command_id}`
- `POST /api/address-evidence/session/open`
- `POST /api/address-evidence/session/resume`
- `GET /api/address-evidence/cases/{case_no}`
- `GET /api/address-evidence/cases/{case_no}/preflight`
- `POST /api/address-evidence/cases/{case_no}/collect`
- `POST /api/address-evidence/cases/{case_no}/collect/auto`（可进入自动队列时返回 202，条件不满足时返回 409）
- `POST /api/address-evidence/cases/{case_no}/retry/{kind}`
- `POST /api/address-evidence/cases/{case_no}/versions/{id}/invalid`
- `PATCH /api/address-evidence/cases/{case_no}/versions/{id}/note`
- `POST /api/address-evidence/cases/{case_no}/manual/{kind}`
- `POST /api/address-evidence/batches/control/preview` 按地址列表的权限、筛选与排序保存四种范围之一，返回预览令牌、逐档预检和预计分批。选中范围也会与当前筛选取交集。
- `POST /api/address-evidence/batches/control/confirm` 只接收预览令牌，30 分钟内由原账号确认。事务内重新检查权限和采集状态，每批最多 150 档；返回批次号和逐档已启动、跳过或失败的原因。同一令牌重试会返回原回执。
- `POST /api/address-evidence/batches`
- `POST /api/address-evidence/batches/stop`（按批次操作权限和 `launch_group` 停止控制组，可从活动列表刷新找回）
- `GET /api/address-evidence/batches/{id}`
- `POST /api/address-evidence/batches/{id}/{pause|resume|cancel}`
- `GET|POST /api/address-evidence/settings`
- `POST /api/address-evidence/backfills/preview`
- `POST /api/address-evidence/backfills`
- `GET /api/address-evidence/backfills/{id}`
- `POST /api/address-evidence/backfills/{id}/{pause|resume|cancel|concurrency}`
- `GET /api/role-policies`
- `GET /api/role-policies/versions/{id}`
- `POST /api/role-policies/publish`

健康接口保留 `healthy`、`browser_available`、两个目录可写布尔值和旧的 `queue_backlog`。
Worker 随心跳以自身运行身份探测配置和临时目录，健康接口直接读取最近一次探测结果。
`profile_probe` 和 `temp_probe` 分别标示 `unprobed`、`writable` 或 `unwritable`。
浏览器空闲时 `browser_state=idle`，心跳新鲜且目录与存储就绪时仍可健康。
健康接口与调度设置同时返回 `queue_counts`，分别列出通过批次状态和自动调度门禁、
可被调度的排队项（`executable`）、已暂停项（`paused`）和等待登录或网络接管项
（`waiting_takeover`）。可调度项可能继续等待 Worker 或站点槽位，在途项单独计数。
当维护 Worker 心跳新鲜时，健康接口返回 `maintenance=true`，活动接口在
`worker.maintenance` 返回同一标记。排队且尝试次数为 0 的单档显示
“采集维护中，任务已排队，尚未开始截图”，并提供档案号、批次号、任务号与进度入口。
刷新通过有权限的活动批次重新定位任务。逐档预检和写事务内的活动任务检查共用去重约束。
站点进度只包含本次任务开始后的证据，历史图仍在证据区可回看。

Worker 心跳超过 20 秒显示 `stale`。接管令牌 30 分钟有效且只消费一次；浏览器调试
入口固定绑定 `127.0.0.1`，服务器部署需通过 SSH 转发或服务器桌面访问。
Worker 必须设置 `BOND_BROWSER_HEADLESS=0`；Linux 服务通过 `xvfb-run -a` 启动。

## 单档外站验证

有自动采集权限的账号可从地址页顶部修改开关。页面以接口保存回执显示实际状态，
维护期间符合条件的新任务仍可入队，维护 Worker 保持暂停领取。

活动列表按档案和站点显示登录待办。打开验证须具备接管、批次和档案权限。
API 提交绑定该任务及最新挑战的命令，独立 Worker 使用既有 Chrome profile 打开记录的挑战地址，
打开时如已回到同一查询的正常结果页，Worker 再核对标签页后直接返回 `resumed`。
验证中返回结果时，画面接口返回 `result_ready`，前端只发一次继续命令。遇到真实挑战仍需人工处理。
同站点共享浏览器会话，已验证页面仅对相同查询复用一次。无关任务不得复用搜索结果。
同批另有未完成任务时，只将当前挑战记为 `verified`。Worker 通过 `CLAIMABLE_BATCH`
恢复对应任务，保留已完成的站点和其他档案的等待状态。剩余档案无需验证时批次转为暂停，
在“采集详情”点击“继续剩余档案”并单独确认后继续。维护模式不接收验证或继续命令。
远程部署通过授权的服务器桌面接管，调试端口仍只在回环监听。
证据需要人工复核时通过档案证据区查看截图与原因。

## Smarty API 证据模式

地址证据默认继续使用既有的 Smarty 官网浏览器取证流程。为逐步重建 Smarty 能力，
Worker 支持可选的 `BOND_SMARTY_EVIDENCE_MODE=api`：该模式直接调用 BOND 的
Smarty 客户端和严格判定，生成脱敏的结构回执卡片，不打开 Smarty 官网浏览器。

该模式只切换 `smarty_evidence` 这一站点，街景、OpenCorporates、主体核验和现有批次、
权限、预算、证据版本均保持不变。未设置或设置为 `browser` 时，行为与原来一致。
建议先在合成数据和隔离 Worker 上启用 `api` 做回归，确认回执、预算和人工复核后再逐步扩大范围。
## Worker 部署

地址证据 Worker 必须作为独立进程运行，API 进程不再持有 Playwright。启动器会启动
并监督该进程，异常退出后自动重启。可直接使用：

```text
.venv/bin/python -B -u -m backend.app.workers.address_evidence_worker
```

Linux 使用 `deploy/bond-address-evidence-worker.service`，安装到
`/etc/systemd/system/` 后执行 `systemctl enable --now`。Windows 使用
`deploy/install-address-evidence-worker-nssm.ps1`。生产环境必须设置
`BOND_EVIDENCE_WORKER_MODE=subprocess` 和固定的
`BOND_BROWSER_DEBUG_PORT`，并显式关闭系统代理，除非出口方案已经验证。

运行巡检可调用 `GET /api/address-evidence/health`。`healthy=false`、`stale` 或任一目录实际不可写时不应上线。
无待处理任务时通过 `browser_state=idle` 识别正常的空闲状态。`scripts/check-address-evidence-health.ps1`
提供 NSSM 部署的同口径探针。

## 标准材料名

新证据沿用现有材料命名入口，名称分别为 `Smarty合并图`、
`OpenCorporates公司`、`OpenCorporates人员`。街景继续使用已确认的
`地址街景`。文件扩展名按实际格式转为小写，并纳入材料包摘要。

采集预检优先使用确认的主要办公地址、通讯地址和 `company.address`，再检查有主体归属和地址角色的 EIN 或登记正文。人工确认地址保留优先级。只有代理地址、材料主体不同、主体未确认或同级地址冲突时返回逐档原因，保留原件文件、页码及行号或区域。活动接口单列正在执行的站点、下一档和登录／网络等待。

## Google 街景专用隧道

仅在 Worker 环境设置 `BOND_MAPS_TUNNEL_TOKEN_FILE` 为私有令牌文件的绝对路径。
`BrowserSession._new_page` 为 google_maps 单独创建浏览器上下文，使用回环地址
127.0.0.1 的 18973 端口。Smarty 保持原上下文。OpenCorporates 默认保持原上下文，开启下述 Google 验证资源支持时使用独立目录。
未配置此项时沿用原有行为。配置后隧道中断时街景请求失败，不回退直连。
健康接口 network_mode 表示共用浏览器的出口，不能代替街景验证。

Windows 当前用户登录时运行私有目录中的 `pythonw.exe maps_tunnel.py 用户@主机`。
脚本同目录的 id_maps 是专用 SSH 私钥，token 与 Worker 的令牌文件一致。
两个文件只保存在各自授权环境。SSH 使用已核对的主机密钥，专用账号禁止交互登录，
仅允许回环 18973 的反向监听。客户端回环 18974 校验代理认证和 Google 域名，
只把 HTTPS CONNECT 发到本地 7890 代理。隧道退出后等待 10 秒重连。
电脑休眠、未登录或代理停止时无法采集街景，恢复后按需重试失败项。

验收使用公开地点，确认无凭据请求返回 407，独立上下文取得真实全景截图，
断线后可重新连接。停用时移除 Worker 的令牌路径并只重启该 Worker，
关闭专用隧道和登录快捷方式，撤销对应公钥。不得把令牌、密钥或截图提交到仓库。

### 加州州道地点匹配

档案街道为数字门牌加 HIGHWAY 或 HWY 和路线编号时，地图可能显示为 CA-编号。
只有同一行的门牌、路线、城市、CA 和五位邮编全部一致时才接受这种别名。
公路别名只用于匹配地图地点，不改写原地址，不放宽街景距离和全景画布检查。
普通街道复用 `STREET_ABBR` 的街道后缀和方向词。街名前的 Doctor 可对应 Dr，
街尾的 Dr 可对应 Drive。门牌和街道须完整一致，城市、州和五位邮编须在同一行，
且紧接街道或位于街道的下一行。不能用搜索历史中的街名和其他地点的邮编拼接匹配。
地点不匹配、无街景入口和无全景图像分别提示。仅有全景附件且缺少建筑审核规则的自动版本提示旧版。

## OpenCorporates 在线人工验证

地址核验的外站待办和 Officers 证据卡共用“打开验证窗口”。服务端以实际等待的
公司或人员任务为准。操作人点击站点画面完成验证，如需登录可点击输入框键入，
返回原查询结果时自动继续，也可点“已完成验证，继续此档”。单纯关闭弹窗不会继续采集。一次接管一档，
上一窗口在新任务打开、接管释放或 10 分钟后失效。仍有挑战时原批次保持等待。
站点可能再次要求验证。使用受信任的 BOND HTTPS 页面，禁止把验证码、登录凭据
或验证页截图粘贴到工单或聊天。

前台轮询仅为有接管权限的本人当前档案、当前批次或本页启动的控制栏任务自动打开一次。
重新打开仍需点击。站点冷却时旧挑战仅留历史，其他任务占用同站点时独立 Worker 归还租约。
OpenCorporates 排队满载时，采集等待 15、30 秒后各重试一次，持续繁忙转待复核。
打开、观看和提交验证时若站点繁忙，保留待办，稍后重新打开。Officers 异常版本使用法人查询姓名。

接口前缀为 `/api/address-evidence/session/challenges/{item}/{challenge}`。
带 `viewer: true` 的 POST /open 返回命令编号，在支持网页接管的 OpenCorporates
任务上额外返回短期 viewer 令牌。GET /{command} 轮询命令结果，成功打开后
POST /view 使用 JSON 请求体中的 token 和 event 获取 JPEG 帧或提交点击、
滚动、单键及文本。每次检查 CSRF、address.takeover、档案与批次范围、挑战状态、
命令时效和操作者。令牌只在内存使用，数据库保留绑定账号的摘要。
POST /resume 沿用原有站点和任务校验，不能用画面加载成功代替验证通过。

Linux 独立 Worker 在数据目录创建权限 0600 的 .oc-verification.sock，
与同一服务账号的 API 通信。画面与输入不进入队列、审计正文或磁盘。
关闭连接后不自动重放操作。Windows 本地 Worker 继续使用本机的 Chrome 窗口。
在合成环境验收权限拒绝、站点切换、人工点击键入、验证码未通过时阻断和通过后恢复。

## OpenCorporates 验证资源与 Smarty 投递简图

Linux Worker 通过 `BOND_OC_GOOGLE_RESOURCES=1` 和原有 `BOND_MAPS_TUNNEL_TOKEN_FILE`
启用独立的 oc-verification 持久浏览器目录。OpenCorporates 主域和子域直连，
Google 验证资源使用专用回环代理，非白名单外站由专用中继拒绝。
出现浏览器检查或登录时保持人工接管，不构造验证参数或自动点击。
除原站外只允许显示 HTTPS 的 www.google.com/recaptcha/challengepage 顶层页面，
返回原站并通过检查后方可继续。旧窗口须重新打开，首次启用独立目录可能需重新登录。

API 与 Worker 的 `BOND_EVIDENCE_FONT_DIR` 可指向项目内 NotoSansCJK 的
Regular 和 Bold TTC 所在目录。简图由已保存结构回执生成，路由为
`GET /api/address-evidence/cases/{case_no}/versions/{version}/summary`。
沿用 address.view 和档案可见范围，仅支持对应档案未作废的自动 Smarty 证据。
显示原查询、DPV 与脚注、城市州邮编和 USPS 地址，Vacant 等风险单列。
不补造 ZIP+4，不改写商业地址结论、原图或历史回执，不重复调用外站。
验收覆盖正常、空置、失败、无结构数据、简图下载和打开原图。
