# 日期大档案与日期批次

档案按三级结构组织：**日期大档案 → 日期批次 → 公司档案**。每天只有一个日期大档案；
同一账号在同一天的所有新建入档都归入同一个日期批次，不再因多次上传产生多个子档案。
历史未记录批次的档案保留在“历史未分组档案”。

日期大档案和日期批次都支持自定义名称。默认名称为北京日期（`YYYY-MM-DD`）和
`YYYY-MM-DD 批次`；当天首次上传可同时设置，创建后也可在列表重命名，留空恢复默认。

## 使用入口

- `/batches`：日期大档案列表，显示自定义名称、对应日期、日期批次数、公司数、待复核、已识别和问题数；可重命名大档案。
- `/batches/day/:day`：某天大档案内的日期批次列表，每个账号每天一个批次；可重命名大档案或日期批次。
- `/batches/:id`：日期批次内公司档案列表。搜索、统计、批量导出和删除范围都限定在当天该账号。
- `/batches/ungrouped`：升级前未关联批次的档案，只能查看和处理，不自动猜测归属。
- `/`：保留“全部档案”全局视图，便于跨批次搜索。

单档上传与批量文件夹上传都会复用当天同一账号的日期批次。表单可带首次设置的大档案名称
和日期批次名称；如果当天记录已存在，不覆盖既有名称。日期按北京时间计算。

## 数据关系

- `case_batches`：日期批次主记录，保存归属账号、自定义名称、备注、创建时间和 `batch_day`。
- `case_archive_days`：按日期保存日期大档案自定义名称及最后更新人和时间；名称未设置时回退显示日期。
- `cases.batch_id`：公司档案到日期批次的可空外键；为空表示历史未分组。
- `upload_batches.archive_batch_id`：技术上传任务到日期批次的关联。删除上传任务记录
  不会删除日期批次，也不会解除已创建档案的归属。
- schema 版本升到 4；新表随启动幂等创建，已有批次字段继续沿用。版本 3 的同日批次合并逻辑保持不变。

## API

- `GET /api/case-batches`：当前账号可见的日期大档案、日期批次汇总和未分组统计；`days` 条目带
  `name` 与 `custom_name`。
- `GET /api/case-batches?day=YYYY-MM-DD`：只返回指定北京日期内的日期批次，同时保留日期汇总。
- `GET /api/case-batches/day/YYYY-MM-DD`：单个日期大档案汇总，越权按不存在处理。
- `GET /api/case-batches/{id}`：单个日期批次汇总，越权按不存在处理。
- `POST /api/case-batches`：取得或创建当天日期批次，可带 `name`、`archive_name`，需要 `case.create`。
- `PATCH /api/case-batches/{id}`：自定义日期批次名称，空白恢复自动名称，需要 `case.edit` 与批次归属范围。
- `PATCH /api/case-batches/day/YYYY-MM-DD`：自定义日期大档案名称，空白或日期本身恢复默认，需要
  `case.edit` 且当天存在当前账号可见批次。大档案按日期聚合，名称对该日期可见范围生效。
- `GET /api/cases?batch_id={id|ungrouped}`：按批次范围返回档案和批次内统计。
- `POST /api/cases`：表单可带 `batch_id`、`batch_name`、`archive_name`；当天批次不存在时自动创建。
- `POST /api/upload-batches`：创建批量上传任务时可带 `batch_name`、`archive_name`，在当天首次上传时写入两个名称。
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

合成入口应验证：同账号同一天多次上传统一归入一个日期批次并保留首次名称；次日创建新批次；
日期大档案与日期批次名称可分别重命名且空白恢复默认；名称更新同步到档案列表和详情归属；
新增档案只出现在对应日期批次；历史未分组仍可查看；其他账号不可使用、查看或重命名该批次。
进度表导出必须显式选择批次，未选择时前端拦截；单选、多选、未分组和跨账号隔离均需验证。
