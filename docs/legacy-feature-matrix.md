# BOND 旧功能迁移对照表

旧库源码基线为 bond-web 的 0ae85ab。表内旧文件名相对于旧仓库。页面位于 frontend/src/views，API 位于 backend/app/api，服务位于 backend/app/services，验收依据中的旧测试位于相应前后端目录。具体路径和行号见[旧 FastAPI 接口索引](legacy-api-index.md)。

**已接入**附本轮实际验证范围。**部分接入**表示存在只读入口、独立受理实现或仅接入部分操作。**待接入**表示已核对旧契约但新版入口尚未实现。**待确认**注明负责确认的人。表中的「档案权限」指管理员可访问全部档案，普通用户只可访问自己的档案。实际访问由后端鉴权。

## 权限、档案、上传与识别

护照姓名与进度表验收见 `test_local_recognition.py`、`test_progress_sheet.py`。印刷行配对时姓、名须分别命中机读区姓名，排除护照格言。历史自动姓名含格言时，进度表 E 列依次回退到原始表、来源文件夹，无可用值提示核对。保留人工值与 F 列原始表，不回写档案。

| 旧功能与入口 | 源码与测试依据 | 适用角色与业务行为 | 新版入口与迁移状态 | 验收用例 |
| --- | --- | --- | --- | --- |
| 登录、退出、会话恢复 /login | LoginView.vue、store/auth.js、auth.py、routes.py 的 /auth/login、/me、/logout；test_auth.py、test_security_p0a.py | 登录使用 HttpOnly Cookie，保留限速、禁用、会话失效和退出撤销 | **已接入** /login；bond-contract.test.mjs、bond-proxy.test.mjs 通过合成验证，真实代理前轮仅验证无 Cookie 返回 401 | 两类账号登录、刷新、退出、失效和重复使用已撤销 Cookie |
| 注册、初始开户 /register | RegisterView.vue，/api/auth/config、/api/auth/register；test_security_p0b.py | 首个账号成为管理员；后续注册由配置决定 | **待接入** /register | 空库首账号、关闭注册、重名和角色 |
| 用户管理、重置密码、档案转移 /users 及档案详情 | UsersView.vue、CaseDetailView.vue，/api/users、/api/cases/{case_no}/owner；test_auth.py、test_security_p0a.py | 管理员；创建、角色、启停、重置密码和向有效用户转移归属；保留会话撤销 | **待接入** /users 和详情管理区 | 普通用户被拒绝、角色变更、归属后原持有人丢失访问 |
| 档案列表、查询、状态、分页 / | DashboardView.vue、store/listState.js、GET /api/cases；dashboard-filters.test.js、case-meta-columns.test.js、test_case_list_stats.py | 档案权限；搜索编号/公司/法人/类型/错误；管理员可按创建用户查；统计按可见全量 | **已接入** / 和 /admin/owners；合成 API 与浏览器覆盖筛选和分页，真实带身份联调待执行 | 普通用户与管理员列表范围，多条件、空结果、翻页，详情返回恢复 |
| 只读档案详情 /cases/:caseNo | CaseDetailView.vue、DocumentList.vue、FieldGroup.vue、ValidationList.vue；routes.py 的 _require_case、_case_detail；db.py 的 list_documents、load_fields、load_validations | 档案权限；不存在和无权限均 404 档案不存在，失效 401；来源及状态只读 | **已接入** /cases/:caseNo；bond-contract.test.mjs 和 bond-proxy.test.mjs 覆盖合成数据、同体 404 和失效；真实详情待隔离联调 | 直接链接、刷新、返回筛选与页码；元数据、空字段、敏感值、来源和校验 |
| 原件预览、下载、OCR 文本、主档/见证人 | DocumentList.vue、CaseDetailView.vue、FieldGroup.vue；GET /api/documents/{id}/file、/text；routes.py 的 _serve_file；test_security_p1.py | 档案权限；按 MIME 和 Content-Disposition 预览或下载；越权或缺失返回 404；保留见证人标识和敏感字段遮挡 | **已接入** 档案详情的源文件及字段来源入口；bond-documents.test.mjs 覆盖合成接口、文件头、文档关联、会话和请求竞态。隔离 FastAPI 待联调 | PDF/图片、原下载名、按需读取 OCR、空文本、关闭和切换时清理、404/401、字段跳转 |
| 档案附件及街景截图 | CaseDetailView.vue、AddressCheckView.vue；/api/attachments/*；test_case_address_check.py | 档案权限；附件独立于源文件进行管理 | **待接入** 档案附件区和地址核验 | 附件查看、下载、增删和越权 |
| 删除与批量删除、关联邮件影响预览 / | DashboardView.vue；/api/cases/delete-impact、/bulk-delete、DELETE /api/cases/{case_no}；test_case_delete_impact.py、test_case_delete.py | 档案权限；影响未知或涉及邮件时保持旧确认机制，保留文件清理警告 | **待接入** 列表批量操作 | 混合权限、预览失败、确认、级联和清理警告 |
| 单档新建、追加/见证人上传 /new 和详情 | NewCaseView.vue、CaseDetailView.vue、uploadWithProgress.js；POST /api/cases、/api/cases/{case_no}/documents；test_security_p1.py、test_document_repair.py、new-case-type.test.js | 登录建档；自有/客户类型、自动编号或带权限复用指定编号；追加按档案权限；格式、大小、重复文件与角色由后端校验 | **已接入** 「新建入档 → 单档」、详情「追加材料」；bond-upload.test.mjs 验证合成契约，实际 FastAPI 待隔离联调 | multipart 字段、自动/指定编号、主档/见证人、文件限制与非法格式、重复跳过、越权 404、过期 401 |
| 文件夹批传、断点恢复、跳过、取消 /new | NewCaseView.vue、store/batchUpload.js、batchFolderUpload.js、resumableBatchUpload.js、upload_batch_routes.py、upload_batches.py；test_upload_batch_routes.py、resumableBatchUpload.test.js | 会话和批次归属，分片校验、逐案创建、跳过单文件，取消保留已建档案 | **已接入** 「新建入档 → 批量」，登录布局共享任务和全局进度，拒收后待跳过回执，逐案展示资料问题。上级目录可拖划和 Shift 连选，新建上限 500 家，旧批次按原清单续传。另新增「文件夹合集（无需地址表）」入口，支持直接选择 `11.4` 或包含月份目录的总文件夹，按公司目录分组并登记标准命名截图，契约见 [`folder-collection-upload.md`](folder-collection-upload.md)。新增「混合合集（文件夹 / Excel / 压缩包）」入口：服务端安全展开 ZIP/TAR/GZ/BZ2/XZ、可选 7Z/RAR，自动解析 Excel 地址表和内嵌材料，预览中合并同名公司并保留待确认公司；契约见 [`mixed-import.md`](mixed-import.md)。单文件容器入口（ZIP / XLSX/XLSM / DOCX / PDF）继续提取公司目录、内嵌附件或图片，预览分组与排除项，确认后复用批传、识别、复核和导出链路，契约见 [`container-upload.md`](container-upload.md)。新版真实服务端限额和拒收协议待批量联调。独立受理另保留证据分组 | 限额 499/500/501、跨页上传、退出及失效、刷新恢复、文件变更、单文件拒收、批次级暂停、取消保留档案 |
| OCR、任务状态、重跑、重试、取消 | CaseDetailView.vue、recognition_graph.py、ocr.py、job_queue.py；/api/jobs/*、/api/cases/{case_no}/jobs、/reprocess；test_pipeline.py、test_ocr_barcode.py、test_job_queue.py | 档案权限；文本层优先，PDF/图片/DOCX/TXT 等旧格式及加密、低清退化；驾照正反/合并、护照、见证人、条码；沿用本机引擎与 OCR 缓存，人工值优先 | **部分接入** 5182 保留单档和批量模拟任务。5183 接入独立单档 Worker，5184 合成材料通过真实文本层和 RapidOCR 验收。任务按编号跟踪，支持强制 OCR、重试和取消。历史版式及批量真实 OCR 待接 | 同步返回、按任务 ID 跟踪、重跑保留人工值、失败/取消保留已有结果、409 状态变化、换档停止轮询、格式回归 |
| 标准字段、分类、合并与校验 | backend/app/fields.py、classify.py、extractors/、normalize.py、merge.py、validation.py；test_extractors.py、test_normalize.py、test_pipeline.py | 旧字段分组、必填、证件/EIN 格式、条码、姓名/地址/州一致性及名称控制码；保留其他州和旧种类 | **部分接入** 管理后台展示；独立受理实现加州优先的证据分流，其他州和旧全量校验待接 | 多来源、缺失、州/归属冲突、低置信和其他州回归 |
| 历史驾照缓存回填与材料缺件 | scripts/backfill_recognition_cache.py、local_recognition.py、case_requirements.py；test_backfill_recognition_cache.py | 离线使用可定位正文与本机条码定类；分散栏位以明确签发州和可定位姓名、号码、日期补足正面证据；按唯一主档证件比对号码、姓名和日期；保留人工类型和人工字段 | **部分接入** 本机副本 dry-run 及事务回填；详情沿用材料摘要和字段来源接口；真实库应用待确认 | 单正面缺背面、单背面待确认、匹配与号码冲突、两张正面、证据不足、增删无关档无影响、打开原件证据、二次回填零变化 |
| 手动上传后的材料命名与缺件 | local_recognition.py、sorting_photos.py、case_requirements.py、demo.py、case_packages.py | 驾照区分缺背面、背面待确认及已配对；法人照片由本机人像检测（随机文件名/少量背景文字可自动归类）与证件信号共同佐证；SSN 按唯一证件、出生日期和 OCR 容错姓名自动归属；保留类型键、原件和追溯字段；详情显示自动归档就绪状态 | **已接入** 5184 独立库实档上传、OCR、来源和 ZIP 内容摘要验收；后端全量与前端回归 | 12 项标准名、小写扩展名、同类序号、完整公司目录名、含字/随机名法人照片、正反配对、MRZ 字符修复、SSN 容错归属、自动归档状态 |
| 标准附件名自动分类与人员归属 | sorting_attachments.py、local_recognition.py、sorting_identity.py | 标准街景/信誉报告名只在无明显其他材料证据时兜底；唯一证件号码加多项日期可校正姓名 OCR 错位；照片和 SSN 只在唯一完整身份时自动归属 | **已接入** 真实 12 份示例无人工类型、无材料包例外验收 | 街景单字、空正文信誉报告、EIN/证件/章程混淆守卫、号码与日期冲突、多证件、条码缺失 |
| 上线前号牌、字段与回填收口 | case_packages.py、sorting_identity.py、field_confidence.py、backfill_recognition_cache.py | 旧编号目录保留类型字母；PDF417 原色和预处理重试；不可读背面只给唯一号码候选；同号前导零归一 | **演练完成** 310 档副本可幂等应用，真实库待确认；5184 实档配对和导包通过 | 238 旧编号、旋转低对比条码、唯一与多正面候选、前导零与其他单字差异、备份回滚 |
| 人工确认、保存和复校 | FieldGroup.vue、CaseDetailView.vue、PATCH /api/cases/{case_no}/fields/{field_key}、manual_edit.py；test_manual_edit.py、test_security_p1.py | 档案权限；服务端标准化和复校；敏感值审计只记变更；重跑时已填写的人工值优先，清空值可重新识别 | **已接入** 首屏原件图片、字段来源、对照编辑、保存和校验回显。地址核验用合成响应验收，隔离 FastAPI 待联调 | 来源冲突、非法格式、换档响应、人工值保留、敏感遮挡与复校 |
| 正式归档、强制入档、归档 JSON 导出 | CaseDetailView.vue、routes.py 的 archive、export_case、db.py；test_pipeline.py、test_security_p1.py | 档案权限；有识别值，无错误才正常入档；错误为 409，带错误强制入档仅管理员且审计；JSON bond-archive-v1 | **部分接入** 已有独立标准目录与纳入/排除确认；正式库状态、审计、导出待接 | 错误与空字段、强制入档权限、清单变更、旧 JSON 兼容 |

## 填表、地址、登记与扩展

| 旧功能与入口 | 源码与测试依据 | 适用角色与业务行为 | 新版入口与迁移状态 | 验收用例 |
| --- | --- | --- | --- | --- |
| PDF 填表、预检、建议、模板检查、文件下载与历史 /forms | FormsView.vue、/api/forms/*、forms.py、form_autofill.py、form_routing.py、form_suggest.py、config/forms/、templates/forms/；test_forms.py、test_form_gating.py | 登录及档案/历史权限；模板检查限管理员；映射/变量、确认门槛、下载与导出记录删除 | **待接入** /forms 和下载 | 入档/未入档、表单门槛和勾选框、下载、历史权限 |
| 地址核验、列表单条/批量、结果快照、官方回执 /address-check（列表按档案编号升序排列后分页，默认每页 100 条，可选 20、50、100、200、500、1000 条。切换后返回首页，“批量采集”选择范围后进入预览，按 page_size 计算当前页和前五页。“采集详情”展开状态和批次，登录验证和“停止采集”常驻任务区。可停止单批、控制组或打开对话框时可见的全部批次，分别调用批次 cancel 或控制组 stop 接口。保留已保存证据，不改变自动入队开关。Smarty 与清理入口在“更多”。OpenCorporates 按法人姓名检索 Officers，保留任职列表截图，同名多条需复核。公司资料仅作结构化交叉核对，历史详情图保留原文件，旧档可单独重新采集 Officers。截图前核对姓名与结果行，姓名不符转复核。全名零匹配可按首尾姓名补查。首尾分别一致即通过姓名核对，唯一命中后继续核对公司和任职，重名多条或零命中需复核。街景入口失败时按楼栋重查，允许从已匹配的地点标记打开 100 米内的全景，路线页不作无街景结论。街景加载前后共用全景判断，兼容地点页 59a、293a 等带全景数据的视角。Smarty 等待结果区和结构字段加载。街景仅展示有效全景，平面地图不作街景证据。截图和视角评分只保留全景画布，排除地址侧栏、小地图、底栏、指南针、缩放与反馈浮层。原件红框按实际页面比例显示并合并同页地址行） | AddressCheckView.vue、DashboardView.vue、/api/address/*、/api/cases/{case_no}/address-check、/api/address-check/batch；address_verify.py、case_address_check.py、smarty_browser.py；test_address_verify.py、test_case_address_check.py | 登录及档案权限；保留旧配额、快照、标准化、共享办公判断及关联证件有效期 | **部分接入** 新版已有严格 Smarty 单档/批量后台、回执历史、缓存、预算、设置、人工复核，以及 NY 送达/CP575 地址规则；旧官网页截图与正式档案写回待接 | 单条/批量、暂停续传取消、重启恢复、无配置、配额、401/402/429、住宅/Mixed/RDI/CMRA/R7 |
| OSM 辅助、Google 街景和人工截图 | AddressCheckView.vue、osm_verify.py、/api/address/osm、/streetview、附件接口；test_osm_verify.py、streetview.test.js | 登录及档案权限，明确外部调用、协助线索、图片代理和人工截图 | **待接入** 核验及附件区。待确认：业务负责人确认外发字段，运维确认隔离配置 | 坐标、降级、配置缺失、代理、原件和附件越权 |
| 公司登记、历史、粘贴、结果清理 /registry-lookup 及详情 | RegistryLookupView.vue、CaseRegistryLookup.vue、registry_routes.py、registry_ca.py、registry_de.py、registry_opencorp.py、registry_paste.py；test_case_registry_lookup.py、test_registry_paste.py、case-registry-view.test.js | 登录及档案权限；旧 CA/DE、OpenCorporates、按地址/法人、缓存、导入、零结果历史与删除 | **部分接入** 列表登记计数；其余待接 /registry-lookup 及详情 | 缓存、零结果日志、粘贴格式、关联权限、清理和重查 |
| Chrome/Edge 扩展、授权令牌与桥接 | extension/bond-registry/manifest.json、background.js、content.js、content_bond.js、popup.js；/api/registry/token、/captures、/query-log；extension-logic.test.js、test_registry_capture.py | 令牌状态/发放/撤销；扩展查询后回传档案、结果数和历史；保留权限和令牌隔离 | **待接入** 详情与设置授权。待确认：扩展维护者与运维确认分发渠道和接入域名 | Chrome/Edge、未安装、桥接重复、超时、令牌撤销、跨用户和空结果 |

## 邮件、联系人、Bond 与设置

邮件沿用旧网关契约、docs/mail-agent-design.md 和后端的角色/资源守卫。每次发信保留现有显式确认、草稿和审计约束，自动发送保持关闭。以下不执行对真实网关的操作。

| 旧功能与入口 | 源码与测试依据 | 适用角色与业务行为 | 新版入口与迁移状态 | 验收用例 |
| --- | --- | --- | --- | --- |
| 联系人 /contacts、档案联系人与联络簿 | ContactsView.vue、CaseMailSection.vue、mail_routes.py、mail_address_book_routes.py；test_mail_api_contacts.py、test_mail_case_address_book.py、contact-pager.test.js | 登录及档案权限；增删改、搜索/分页/去重、档案绑定和按邮箱/档案聚合 | **部分接入** 详情字段已接联系方式与明确 N/A 状态，房产资料只取固定电话行；联系人和联络簿待接入 | 房产电话、客服号排除、N/A、归属、分页及重复数据 |
| 收件人文档、候选确认、批量导入和下载 | mail_recipient_routes.py、mail_recipient_import_routes.py、mail_profile_document_routes.py；test_mail_recipient_import.py、test_mail_recipient_imports.py、test_mail_profile_documents.py | 档案权限；从文件取候选，需人工确认，原文件独立保管 | **待接入** 联系人与详情邮件区 | 候选选择、重复、格式、文件越权和失败可恢复 |
| 发件人档案和文档 /sender-profiles | SenderProfilesView.vue、mail_sender_profile_routes.py、mail_sender_profile_import_routes.py、mail_profile_document_routes.py；test_mail_sender_profiles.py、test_mail_sender_profile_imports.py、test_mail_profile_documents.py | 依各端点守卫；资料 CRUD、文件提取/去重/清理；独立档案会话保留旧访问语义 | **待接入** /sender-profiles | 文档业务权限、提取、导入、独立会话 |
| 邮件会话、已读、投递、附件、归档与恢复 /mail | MailView.vue、mail_thread_routes.py、mail_thread_manage_routes.py；test_mail_thread_list.py、test_mail_thread_read.py、test_mail_delivery_refresh.py、test_mail_thread_profile_independent.py | 档案会话受档案权限；发件人档案会话按旧独立规则；筛选、阅读、状态、附件、归档/批量归档和单条恢复 | **待接入** /mail、详情邮箱区 | 会话权限、分页正文、附件、归档恢复、投递失败 |
| 英文草稿、文件、手工发送与回复 | mail_draft_routes.py、mail_send_routes.py、mail_intro_draft_routes.py、mail_send.py；test_mail_draft_api.py、test_mail_send_guard.py | 会话权限及发件配置；英文草稿编辑/接受/拒绝、独立首封、附件、显式确认发信和审计 | **待接入** /mail 草稿及确认 | 草稿零发送、防重复、附件/格式、隔离网关的失败恢复 |
| 批次首封、群发、定时跟进 | mail_batch_routes.py、mail_campaign_routes.py、mail_followup_routes.py，及对应 scheduler；test_mail_batch_first_contact.py、test_mail_campaigns.py、test_mail_followup.py | 档案/会话权限；候选、草稿、确认、暂停/恢复/停止/重试、时区/配额/原子占用 | **待接入** 邮件批次和跟进。待确认：邮件负责人确认验收场景与发送开关 | 隔离网关、确认前零发送、时区日上限、失败草稿、重试 |
| 岗位邮箱、SMTP、域名健康、网关收件与同步 | mail_routes.py、mail_inbound.py、mail_poller.py、mail_worker.py、mail_transport.py；test_mail_inbound.py、test_mail_poller.py、test_mail_health_summary.py、test_mail_smtp_accounts.py | 账号及 SMTP 管理写入按管理员守卫；网关验签、去重，轮询同步，域名探测、健康诊断 | **待接入** 邮件设置。待确认：运维提供隔离网关和配置 | 签名、越权、脱敏、轮询和重复投递 |
| 回复分类、产品介绍、表单/需求文档 | mail_auto_reply_routes.py、mail_intro_profile_routes.py、mail_requirement_routes.py、mail_form_agent.py；test_mail_auto_reply.py、test_mail_requirement_docs.py、test_mail_form_agent.py | 会话和档案权限；重新分类、产品介绍、需求文件解析/重跑/删除；旧门槛和草稿审核 | **待接入** 邮件策略与档案文档区 | 模糊或错档资料、重解析、表单门槛、无自动发信 |
| Bond 申请 /bond | BondView.vue、bond_routes.py、bond_applications.py；test_bond_applications.py | 管理员；批建、筛选、到期待办、阶段推进、草稿/模板、凭据与显式发送 | **待接入** /bond | 越权、阶段错误、批量重复、凭据遮挡、隔离 SMTP |
| 系统设置 /settings | SettingsView.vue、/api/settings、/api/meta、settings_store.py、model_routing.py；test_secrets.py、test_model_routing.py | 设置管理员；外部服务配置、掩码、更新和模型路由/回退；只读能力另行暴露 | **待接入** /settings。待确认：运维确认隔离配置和密钥管理流程 | 角色、被遮挡字段更新、配置失效和回退 |
| 性能 /performance | PerformanceView.vue、/api/admin/performance/*、recognition_performance.py、upload_performance.py；test_recognition_performance.py、test_upload_performance.py | 管理员；识别、模型路由、上传耗时和时间窗 | **待接入** /performance | 非管理员拒绝、空数据、时间窗与统计口径 |
| 健康、备份、SQLite/PostgreSQL 离线迁移 | /api/health、scripts/backup.py、scripts/migrate_sqlite_to_postgres.py；test_backup.py、test_postgres_backend.py、test_sqlite_to_postgres.py | 按接口或运维权限执行，保留数据校验和回滚 | **待确认** 由运维确认监控、备份、回滚入口 | 隔离库迁移、校验、备份恢复和回滚 |

## 今日优化与正式入档的差距

独立受理工作台继续由 start.ps1 启动。页面位于 `workbench-ui/`，已有能力由 `backend/app/workbench.py` 和 `backend/app/services/` 下的识别、归属与 Smarty 规则实现。此前脱敏验收处理 12 份真实材料，其中两份同名加州登记材料生成了本机技术验收副本，主工作台仍待业务确认。首批加州范围用于验证新规则；旧系统原有非加州范围保留在迁移清单中。

| 今日优化 | 独立工作台已实现 | 正式入档还需验证 |
| --- | --- | --- |
| 混装材料按证据分组 | Pure Admin 「材料分拣」使用隔离会话；按 EIN、州登记号及公司正文建议，批次对账、逐份证据、人工决定及独立导出已接入 | 业务授权案例待逐份验收；正式档案写入仍需单独验收归属、编号、跨批重复和审计 |
| 字段定位到原件、证据不足转人工 | 工作台支持 PDF/图像区域、TXT 行号、字段遮挡和人工归属依据；新版本地详情已按自有文档 ID 打开原件证据页或文本行。旧接口返回文档级来源时跳到来源文件 | 正式档案的证据与版本、摘要、历史文档 ID 映射待验证；证据不足保留待复核 |
| 过期及有效期异常拦截 | 已实现过期、护照超过 10 年、驾照超过 8 年及缺失/不可辨日期拦截 | 正式后端应复核同一规则并留痕。待确认：业务负责人确认与旧管理员强制入档的适用关系 |
| 输出前确认纳入与排除 | 预览、revision、确认和标准目录/清单目前只写本机 | 需确认业务清单的正式保存方式、入档原子性、审计、重复提交和部分失败恢复；输出副本和正式入档区分 |
| Smarty 严格判定及凭证 | DPV、Active、Vacant、PO Box、CMRA、R7、城市州邮编、USPS 标准化与 RDI 分层判定；独立回执、缓存、预算和人工引用已接 | 携带查询时间、证据和最近回执到正式档案。待确认：业务负责人批准公司地址外发，运维提供真实 Key 后做 Smoke |

## 原件与 OCR 文本验收

- 合成测试覆盖文件头和下载名、OCR 原文与空结果、字段关联、过期会话、迟到响应，以及普通用户访问他人文件和 OCR 接口时的 404。pnpm test 共 15 项通过，pnpm typecheck 和 pnpm build 通过。
- 本机 Chrome 用合成档案 K9001 验收从字段打开 PDF、图片解码、按响应头的文件名实际下载、文件丢失提示、OCR 按需读取及错误显示、快速切换请求、关闭或换档清理和 401 跳转。
- 隔离 FastAPI 尚待联调。待确认：测试负责人提供只含合成档案的后端和账号，用于验证两个文档接口的响应头、权限和会话。

## 单档上传与识别状态验收

- 统一「新建入档」入口承接 `/new` 和 `/batch-upload`。单档支持多文件拖放和递归导入一个公司目录。相对路径用于清单核对和 multipart 提交，旧 FastAPI 存档时只保留文件名。

- `pnpm test` 共 20 项通过，`pnpm typecheck` 通过。合成测试覆盖 multipart 字段、字节进度、文件类型与大小错误、普通用户越权 404、过期 401、自动或指定编号、重复跳过，以及同步或排队响应。
- 本机 Chrome 从 5182 首页新建客户档案。验证提交只发出一次 POST、排队到识别完成、识别结果和 OCR 文本、追加见证人、重复主档被跳过，以及返回列表后重新打开和刷新同一档案。另用隔离的合成后端覆盖同步完成和异步失败提示。
- 隔离 FastAPI 写入联调待执行。待确认：测试负责人提供隔离后端和合成账号，验证实际存储、后台 Worker 与失败恢复。5182 的档案和材料随合成进程重启重置。

## 文件夹批传验收

- Chrome 在 5182 验证拖划选中 4 家、边缘滚动选中 15 家、单项取消、Shift 选中 6 家和普通滚动保持选择。150 家合成批次生成了 150 个不同档案，耗时约 46 秒，首尾两档各自打开后均有自己的材料。151 家被拦截，已添加目录占用限额。
- 前端 41 项测试、类型检查、构建与 Python 19 项通过。分片续传、跨页进度和坏文件拒收在合成体验回归。旧版 151 家原清单可续传由单测覆盖；新版真实批量 API 联调需在服务端验证新建上限和旧清单兼容。

- 新建入档的批量模式区分独立公司目录与上级目录，支持多目录拖放、逐次添加、移除和同名冲突提示。归属按显式目录分组，公司内子目录保留在清单中。已提交清单固定，恢复可分次重选原公司目录，通过摘要后只补传缺片。
- `pnpm test` 38 项通过，`pnpm typecheck` 和 `pnpm build` 通过。Chrome 在 5182 用原生拖放与目录选择验收两种入口、单档多文件、单公司嵌套目录、批量一次拖入及逐次选择、上级目录分组、移除及同名冲突。两家公司建档后逐一核对文件，另回归跨页上传、拒收隔离和刷新后重选原目录续传。隔离 FastAPI 联调和实际 OCR 接入后续进行。

- 稳定性回归运行 `pnpm test`，34 项通过，`pnpm typecheck` 和 `pnpm build` 通过。覆盖重试次数、拒收的文件范围、跳过及分片回执、摘要取消、同大小变更和中文清单校验。
- Chrome 在 5182 从批传页切到列表和详情后核对实时进度，返回时接回同一任务。合成坏文件被拒收后，通过网络记录确认跳过回执先于后续材料请求，且资料问题出现在批次和档案。刷新后显式选择批次并重选原目录，只补传缺失分片。
- 独立合成实例用 Chrome 验证 507 暂停保留现场、401 失效和退出停止上传、换号后批次隔离、取消后已建档案仍可查看，以及摘要进度、取消和活跃上传时的浏览器刷新提示。
- 旧 FastAPI 保持现有契约。合成后端用明确携带文件令牌和可跳过标记的拒收响应验收自动跳过。旧服务能从文件状态确认已登记的问题，泛化的 4xx、签名或批次错误会暂停。实际拒收与无可信摘要的重传能力待隔离验证。摘要仍按账号和批次保存在原存储。

- `pnpm test` 共 24 项通过，`pnpm typecheck` 通过。合成测试覆盖旧目录层级、排除项和空文件、路径和大小校验、分片与完整文件 SHA-256、瞬时失败重试、只上传缺失分片、跳过、逐案终结的幂等性，以及跨账号 404 和取消保留已建档案。
- Chrome 在 5182 从档案列表打开批量上传，保存首个分片后刷新。选择同名同大小但内容修改的样例时，续传入口保持禁用。重新选择原合成批次后，通过浏览器网络记录核对首个分片只提交一次，两个档案逐案创建并可打开。在另一个批次中验证取消提示和已建档案保留，再用普通账号验证无法读取或列出该批次。
- Chrome 另用本机两份合成子目录验证原生目录选择，回归单档新建、追加见证人、重复跳过、OCR 和重新打开档案。
- 已有部分分片但没有可信摘要的旧批次会提示无法续传。正常恢复使用原浏览器及原目录。隔离 FastAPI 待联调，需用合成资料验证真实存储、服务端磁盘限制、过期清理和 Worker。

## 识别任务管理验收

- `pnpm test` 共 27 项通过，`pnpm typecheck` 和 `pnpm build` 通过。合成测试核对三个写入接口、两个 force 值、排队和同步结果、失败重试沿用原编号、取消和状态竞争的 409、失效 401、越权及缺失任务的 404，以及人工字段和原件保留。
- Chrome 从 5182 首页打开 K9001，验证重新识别后字段和校验刷新、单次合成失败及重试、取消排队任务时保留上一轮结果，以及强制 OCR 请求发出 `force=true` 并保留人工确认的邮箱。在独立合成实例补验同步完成、取消 409 后重新获取状态、切换档案时停止旧轮询和操作收到 401 后回登录。
- 同一版本在 Chrome 回归单档新建与追加材料、批量中断续传及逐案打开，并在两种入口各自创建的档案上验证重新识别和取消。
- 隔离 FastAPI 待联调。待确认：测试负责人提供隔离实例和合成档案，用于验证真实 Worker、原件重读、人工字段合并和已有档案的状态更新。旧识别管线成功重跑后会清除已入档标记，新版对已入档档案在确认框说明该行为。

## 人工字段复核验收

- `pnpm test` 30 项通过，`pnpm typecheck` 和 `pnpm build` 通过。合成测试核对 PATCH 请求、服务端归一值、人工状态和复校、保存无需 OCR、模拟地址核验、401/404 和两种重跑后的人工值。
- Chrome 在 5182 验证 K9001 首屏源图片、原件查看、在编辑框旁对照来源图、重复保存拦截、非法值保留输入、敏感字段遮挡、刷新持久结果和普通及强制重跑。修正 EIN 后，错误数从 1 变成 0，档案状态从待复核变为已识别。独立合成实例额外验证请求失败、换档时迟到的保存响应、普通用户的 404 与失效回登录。
- 隔离 FastAPI 待联调。验证实际复校、敏感审计和 Worker 合并需使用合成材料，地址核验使用模拟或关闭外部调用的隔离配置。正式入档继续在后续跟踪。

## 材料分拣验收

- 档案标准导出与材料分拣统一将 `statement` 命名为「信息申报表」，同类附件依次命名为「公司名——信息申报表.pdf」「公司名——信息申报表2.pdf」。

- 本地复跑已授权 21 份材料，证据建议由 0 增至 9、待确认由 17 降至 8，三个组通过导出预览。已知例外为缺少签发日期、签发值不清、没有可靠归属依据以及没有可读正文。Qwen 默认关闭，待脱敏样本与公司授权后另行测增益。
- 5182 为固定模拟。5184 使用已有合成材料走实际本地 OCR，验证拖入目录、六份材料两组、原件定位、人工归属、确认导出、刷新恢复、匿名 401 和其他账号 404。保留原件；待确认和另一公司原件未进入本组输出。
- 5183 已提供独立「材料分拣」入口，使用本地账号。待确认：业务负责人提供授权混装案例和逐份正确归属；在核对前不计算准确率。[演示路径与业务核对表](material-sorting.md)

## 下一阶段迁移顺序

| 待迁移缺口 | 后续验收 |
| --- | --- |
| 真实批量上传接入档案 Worker | 5183 已接通逐案终结与真实识别，批次详情核对选择数、建档数和各档识别状态。新批次 150 家上限由服务端强制。旧 FastAPI 中未完成的批次继续在原服务续传。真实材料试跑与合成验收见[交接](../HANDOFF.md#真实批量入档)。 |
| 大图和源文件识别状态 | 已接入本地单档和批量，超 OCR 预算图片生成安全缩放副本，原件证据仍可定位。逐文件诊断和五家公司本机试跑结果见[交接](../HANDOFF.md#2026-11-27-大图识别与文件诊断)。 |
| 按旧字段注册表恢复字段覆盖 | 对照旧字段注册表、字段分组和测试补齐公司、个人、联系方式及见证人字段，核对来源、敏感遮挡、人工确认与重跑结果。 |

独立单档真实识别的浏览器验收和已测格式见[本地识别验收与接入](local-recognition.md)。新版 Worker、存储、账号与旧 FastAPI 各自运行。5184 已验证原件证据、会话和归属、缓存/强制 OCR、人工值保留、失败重试。旧 FastAPI、批量真实 OCR 和正式归档继续待验。

单档核心字段已按旧注册表恢复七项，覆盖注册州、州登记号、注册日期、出生日期、证件号、邮箱和电话。真实 12 份材料已在本机对照旧纯抽取函数，五项旧候选中四项通过新规则并保留证据。其余旧注册表字段及旧 FastAPI 整体结果仍部分接入。真实完整字段的人工准确率待确认，由业务负责人逐项核对。结果和限制见[单档核心字段](local-recognition.md#单档核心字段)。

单档和真实批量现共用正文主体、公司类型、EIN 通知日期及名称控制码、三类角色地址和本机驾照正反面核对。公司名称跨行时显示合并后的原件区域，冲突和缺少可定位候选时留给人工复核。历史档案复跑、两条上传入口和新抽盲样范围见[公司主体与关键字段验收](../HANDOFF.md#2026-11-27-公司主体与关键字段验收)。

新版已接入本机驾照地址、个人资料及严格的背面号码补位。详情依据可定位的当前值与独立原件分级评分，历史档案沿用保守评估。单档和批量支持同样的字段和人工确认保留规则。原件复跑与测速见[个人字段和独立证据评分](../HANDOFF.md#2026-11-27-个人字段和独立证据评分)。

材料分拣的附件支持可定位地址、独立人员证据和本机驾照正反面配对。工作台已区分归属例外和导出阻塞，允许填理由后确认归属并保留阻塞。按文件摘要核对随机改名样例，验收口径见[材料分拣](material-sorting.md#随机改名材料与例外处理)。

5183 改用新版工作区的专用解释器，通过真实 HTTP 复跑基准。运行能力与条码结果写入批次对账。已批准的脱敏地址区可选 Qwen 补读，生成的候选继续由本地街址及公司规则判定。实际盲测、云端增益与现有的批量正式入档是独立验收项。

两批独立真实材料已完成本地盲测，样本均未出现串档。第一批完成一张获准地址裁图的真实补读与原件定位，归组增益为 0。第二批无符合补读条件的裁图。真实批量正式入档沿用分拣后手动新建的现行边界。见[独立样本与真实补读](material-sorting.md#2026-11-26-独立样本与真实补读)。

1. 在隔离 FastAPI 中回归历史格式、Worker 的状态竞争、强制 OCR、人工字段归一化、敏感审计和复校。
2. 接受理工作台的证据核对，并继续迁移正式入档。

随后把现有受理工作台作为独立入口接入后台导航，复用原件证据定位及核验能力，完成只读跳转后对接正式写入。交接以档案归属、清单 revision、摘要、证据、审计和失败恢复为准。待确认：后端维护者确认现有 API 能否按批次原子保存清单和证据；需要变更时先评估契约并取得批准。待确认：测试负责人提供隔离后端、合成账号及业务核对批次，按 85% 关键字段准确率、串档数、人工复核率及整批耗时验收。

## 2026-12-04 地址与识别候选复验

- 地址页的四种范围共用地址列表权限、筛选和排序；预览冻结范围，确认逐档复核并按 150 档切分控制批次。刷新后可停止任一有权限的控制组，自动开关只影响未来自动入队。验收见 [交接](../HANDOFF.md#2026-12-04-地址批次验收与字段裁决)。
- 字段识别按候选归属、证据质量及独立同值原件裁决；硬候选保留原件位置。密苏里州登记号与注册代理人使用机关表头及栏位，EIN 继续核对税号信主体，“邮箱账户”属于联系材料标签。

### 街景网络隔离

Google 地点核对按街道名称中的位置区分 Doctor 和 Drive，兼容州内常见道路后缀、方向缩写和套间省略。
保留门牌、城市、州和邮编约束。无全景附件时不提示旧版街景。验收见
`test_browser_session.py` 的地址缩写及加州公路用例和 `bond-address-review.test.mjs`。

街景采集可使用独立浏览器上下文与认证隧道。其他核验站点沿用原出口。
验收见 [地址核验](address-evidence.md#google-街景专用隧道) 和 `backend/tests/test_maps_tunnel.py`。

街景核验支持加州州道编号别名。地点未匹配与地点已匹配但未找到街景入口分开提示。
建筑主图按目标坐标定向，正面不足时补拍两侧。旧版和不合格自动街景需复核或重采，人工主图受保护。详见[街景建筑主图](address-evidence.md#街景建筑主图)。
验收见 `backend/tests/test_browser_session.py` 和 `frontend/tests/bond-address-review.test.mjs`。

OpenCorporates 登录及验证码接管已接入地址核验待办与 Officers 卡片。
地址表按截图表头独立取列，仅无匹配时沿用 M/N/O。房源照片按列顺序逐张入档为街景，空列跳过，法人公司查重不作普通查重。上传清单用编号区分多图，档案包按类型和位置分别导出地址查验、地址街景及查重。验收见 backend/tests/test_upload_batches.py。
Officers 采集从档案详情优先取人工确认姓名，同级依次取个人完整姓名、持证人姓名、名与姓（含可选中间名）。进度表法人仅可补充检索，不能单独通过主体核验。来源冲突时暂停人员查询并提示复核，核对后可重新采集。回归入口为 backend/tests/test_address_evidence.py。
权限、过期及隔离验收见 `backend/tests/test_verification_view.py`、
`backend/tests/test_address_evidence.py` 和 `frontend/tests/bond-address-review.test.mjs`。

OpenCorporates 的 Google 验证组件支持独立网络通道，主站直连并由人工验证。
Smarty 增加按历史回执生成和下载的投递简图，完整核验图保留。
见 [接管与简图说明](address-evidence.md#opencorporates-验证资源与-smarty-投递简图)。

### 法人照片与护照补页

`local_recognition` 在推断无文字护照补页前调用 `sorting_photos`。YuNet 四向检测，按原图比例筛选并合并重复框。取人脸置信度最高的方向，同分时优先保留多脸证据，所选方向有多张有效人脸时不自动归类。近景单脸占比至少 4%，检测置信度至少 0.65。
横竖版小脸均要求宽高至少 24 像素、占比至少 0.8%、脸中心横向位于 15% 至 85%、纵向位于 10% 至 75%，置信度至少 0.90 才可自动归类。弱信号或未检出时最多补一次局部放大，按原图坐标复核。
证件、表单和地图文字优先排除。背景文字超过 12 行或 400 字符时只接受高置信单脸，超过 32 行或 600 字符时不自动归类。Haar 回退不放宽近景条件。
疑似人像保留原材料类型并记录 `portrait_review`，不推断为护照补页。`case_requirements.summarize` 在主档无确认照片且有未人工改判的疑似照片时，通过 `materials.review` 返回“法人照片待确认”，阻止自动归档。已识别照片仍单独核对归属。
历史档案需重新识别。验收见 `test_sorting_photos.py`、`test_local_recognition.py` 与档案列表、详情的材料核对提示。

### 法人姓名与公司名确认

同档税务责任人、持证人、地址表法人及同名公司跨档核对均使用 `legal_person_name`。
公司名、法人姓名和护照配对姓名比对忽略大小写，保留原始证据。法人首尾词分别一致即可通过姓名检查，中间词的数量和拼写不影响结果。
若持证人名与中间名粘连，只有地址表完整姓名去除名间空格后逐字一致、姓氏一致，且唯一税务责任人佐证首尾或全名时，才在识别结果中补空格并提示核对。多候选或被拦截的姓名不参与修复，历史档案需重新识别。
`local_recognition` 在识别时检查档案内冲突，`local_case_store` 在读取时复核同名公司，
`subject_verification` 沿用独立的公司编号、任职与重名审核。SSN 和护照号码、出生日期核对规则保持原样。
验收见 `test_local_recognition.py` 与 `test_subject_verification.py`。

### 地址核验接管与街景补拍

OpenCorporates 批量验证支持单档恢复，其他档案保留进度。原查询返回正常结果后自动继续，
零命中保存公司结果截图。验收见 `test_verification_view.py`、`test_browser_session.py` 的零结果用例
和 `test_address_evidence.py` 的多档恢复用例。

独立采集进程在认领前检查验证窗口所属任务。取消后撤销窗口授权，不将挑战标为已通过。
等待站点验证时，其他可执行批次继续采集未受影响的站点，已完成的站点不重复采集。
OpenCorporates 等待期间一并延后依赖公司详情的主体核验。人工登录与网络接管仍需操作人恢复。

新版区分 OpenCorporates 队列满载、人工验证和恢复后冷却。有接管权限的用户可在当前任务
自动打开一次验证窗口。Officers 错误回执保留姓名。街景支持近距离变焦和多方向补拍，
能够辨认楼栋且达到 50 分的照片可参选。偏离至少 90° 的环拍和远景未核实门牌时仅供人工选图。
未人工指定时，最高分有效候选作为默认主图展示和导出，待复核状态独立保留。人工指定优先。
默认预览三张，可展开全部。验收见 `test_browser_session.py`、`test_address_scheduler.py`、
`test_address_evidence.py`、`test_street_camera.py` 和 `bond-address-review.test.mjs`。
