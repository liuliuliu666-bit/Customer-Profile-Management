# 日期大档案与日期批次

档案按三级结构组织：**日期大档案 → 子档案（日期批次）→ 公司档案**。每天只有一个日期大档案；
同一账号在同一天按公司类型分别归入“客户公司”和“自有公司”两个独立子档案，不再把两种公司混放。
历史未记录批次的档案保留在“历史未分组档案”，旧库中已混合两种类型的批次保留为“历史未分类”子档案。

日期大档案和子档案都支持自定义名称。日期大档案默认名称为北京日期（`YYYY-MM-DD`），
子档案默认名称为 `YYYY-MM-DD 客户公司批次` 或 `YYYY-MM-DD 自有公司批次`；当天同一公司类型
首次上传可同时设置两类名称，创建后也可在列表重命名，留空恢复对应默认名称。

## 使用入口

- `/batches`：日期大档案列表，显示自定义名称、对应日期、子档案数、公司数、待复核、已识别和问题数；可重命名大档案。
- `/batches/day/:day`：某天大档案内的子档案列表，按公司类型显示独立批次；可重命名大档案或子档案，并删除子档案。
- `/batches/:id`：子档案内公司档案列表。搜索、统计、批量导出和删除范围都限定在当天该账号的该子档案。
- `/batches/ungrouped`：升级前未关联批次的档案，只能查看和处理，不自动猜测归属。
- `/`：保留“全部档案”全局视图，便于跨子档案搜索，并在筛选和进度表导出中显示公司类型。

单档上传与批量文件夹上传都会按表单选择的公司类型，复用当天同账号、同类型的子档案。
表单可带首次设置的大档案名称和子档案名称；如果该日期、该类型的记录已存在，不覆盖既有名称。
日期按北京时间计算。

## 数据关系

- `case_batches`：日期批次主记录，保存归属账号、自定义名称、备注、创建时间、`batch_day` 和 `case_type`（`own`、`client` 或历史空值）。
- `case_archive_days`：按日期保存日期大档案自定义名称及最后更新人和时间；名称未设置时回退显示日期。
- `cases.batch_id`：公司档案到子档案的可空外键；为空表示历史未分组。
- `upload_batches.archive_batch_id`：技术上传任务到子档案的关联。删除上传任务记录
  不会删除子档案，也不会解除已创建档案的归属。
- schema 版本升到 6；`case_batches.deleted_at` 用于软删除子档案，部分唯一索引为
  `(owner_id, batch_day, case_type) WHERE batch_day IS NOT NULL AND deleted_at IS NULL`，
  允许同一天按类型各保留一个活动子档案，也允许删除后重新建立同类型子档案。
  启动迁移会按关联档案的唯一公司类型回填旧批次；混合类型的旧批次保留空类型，不强制拆分或合并。

## API

- `GET /api/case-batches`：当前账号可见的日期大档案、日期批次汇总和未分组统计；`days` 条目带
  `name` 与 `custom_name`。
- `GET /api/case-batches?day=YYYY-MM-DD`：只返回指定北京日期内的日期批次，同时保留日期汇总。
- `GET /api/case-batches/day/YYYY-MM-DD`：单个日期大档案汇总，越权按不存在处理。
- `GET /api/case-batches/{id}`：单个日期批次汇总，越权按不存在处理。
- `POST /api/case-batches`：取得或创建当天日期批次，可带 `name`、`archive_name`、`case_type`，需要 `case.create`。
- `PATCH /api/case-batches/{id}`：自定义日期批次名称，空白恢复含公司类型的自动名称，需要 `case.edit` 与批次归属范围。
- `POST /api/case-batches/{id}/delete`：删除子档案并软删除其有效公司档案，需要 `case.delete` 与批次归属范围。
  有进行中上传任务或识别任务时返回 `409`，整次操作不产生部分删除。
- `PATCH /api/case-batches/day/YYYY-MM-DD`：自定义日期大档案名称，空白或日期本身恢复默认，需要
  `case.edit` 且当天存在当前账号可见批次。大档案按日期聚合，名称对该日期可见范围生效。
- `GET /api/cases?batch_id={id|ungrouped}`：按批次范围返回档案和批次内统计。
- `POST /api/cases`：表单必须带 `case_type`，可带 `batch_id`、`batch_name`、`archive_name`；当天该类型子档案不存在时自动创建，已有 `batch_id` 的公司类型不一致时拒绝。
- `POST /api/upload-batches`：创建批量上传任务时带 `case_type`，可带 `batch_name`、`archive_name`，绑定当天同类型的子档案。普通文件夹入口必须带 `company_sheet`；`source = "collection"` 的文件夹合集可省略地址表并按分组顺序排号，详见 [`folder-collection-upload.md`](folder-collection-upload.md)。
- `POST /api/upload-batches/containers` 及其分片、解析、确认接口：上传单个 ZIP、XLSX/XLSM、DOCX 或 PDF 容器，解析预览可调整公司分组，确认后复用同一 `upload_batches` 和逐案 `finalize`；详见 [`container-upload.md`](container-upload.md)。
- `/api/upload-batches/mixed`：上传本地文件夹、Excel、压缩包的混合合集，服务端展开压缩包并解析工作簿，统一预览、同名公司合并和待确认公司处理后再确认建档；详见 [`mixed-import.md`](mixed-import.md)。
- `POST /api/cases/progress-sheet`：`batch_ids` 必选一个或多个日期批次 ID，也可含
  `ungrouped`；可选 `start`、`end` 继续限制建档日期。导出查询同时叠加账号档案范围。

所有入口先校验 `address.view` 或 `case.create`，修改名称额外校验 `case.edit`，再在 SQL 中按
普通用户、管理员和超级管理员范围过滤。管理员不能通过猜测批次编号读取或重命名范围之外的档案。

## 验收

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
```

合成入口应验证：同账号同一天、同一公司类型多次上传统一归入同一子档案并保留首次名称；
同一天客户公司和自有公司分别进入不同子档案；次日创建新子档案；日期大档案与子档案名称可分别
重命名且空白恢复含公司类型的默认名称；名称更新同步到档案列表和详情归属；新增档案只出现在
对应公司类型子档案；旧混合批次保持未分类；其他账号不可使用、查看或重命名该子档案。
删除子档案时，子档案内有效公司档案同步进入回收站，原子档案从列表隐藏；同日同类型可立即重新上传建新子档案。
原编号未被占用时，从回收站恢复公司档案会优先归入同账号、同日期、同公司类型的活动子档案；没有活动子档案则恢复原子档案。
进度表导出必须显式选择子档案，未选择时前端拦截；同日子档案分别可选，单选、多选、未分组和跨账号隔离均需验证。
