# 日期大档案与日期批次

档案按三级结构组织：**日期大档案 → 日期批次 → 公司档案**。每天只有一个日期大档案；
同一账号在同一天的所有新建入档都归入同一个日期批次，不再因多次上传产生多个子档案。
历史未记录批次的档案保留在“历史未分组档案”。

## 使用入口

- `/batches`：日期大档案列表，显示日期、日期批次数、公司数、待复核、已识别和问题数。
- `/batches/day/:day`：某天大档案内的日期批次列表，每个账号每天一个批次。
- `/batches/:id`：日期批次内公司档案列表。搜索、统计、批量导出和删除范围都限定在当天该账号。
- `/batches/ungrouped`：升级前未关联批次的档案，只能查看和处理，不自动猜测归属。
- `/`：保留“全部档案”全局视图，便于跨批次搜索。

单档上传时可选择“新建批次”或加入已有批次；如果当天日期批次已经存在，会直接复用该批次。
批量文件夹上传同样复用当天日期批次，所有逐案终结结果写入同一批次。日期按北京时间计算。

## 数据关系

- `case_batches`：日期批次主记录，保存归属账号、名称、备注、创建时间和 `batch_day`。
- `cases.batch_id`：公司档案到日期批次的可空外键；为空表示历史未分组。
- `upload_batches.archive_batch_id`：技术上传任务到日期批次的关联。删除上传任务记录
  不会删除日期批次，也不会解除已创建档案的归属。
- schema 版本升到 3；启动时给旧批次补齐 `batch_day`，把同账号同一天的重复批次合并到
  最早记录，并同步改写档案和上传任务关联，最后建立 `(owner_id,batch_day)` 唯一索引。

## API

- `GET /api/case-batches`：当前账号可见的日期大档案、日期批次汇总和未分组统计。
- `GET /api/case-batches?day=YYYY-MM-DD`：只返回指定北京日期内的日期批次，同时保留日期汇总。
- `GET /api/case-batches/{id}`：单个日期批次汇总，越权按不存在处理。
- `POST /api/case-batches`：取得或创建当天日期批次，需要 `case.create`。
- `GET /api/cases?batch_id={id|ungrouped}`：按批次范围返回档案和批次内统计。
- `POST /api/cases`：表单可带 `batch_id` 或 `batch_name`；都未提供时自动新建批次。
- `POST /api/cases/progress-sheet`：`batch_ids` 必选一个或多个日期批次 ID，也可含
  `ungrouped`；可选 `start`、`end` 继续限制建档日期。导出查询同时叠加账号档案范围。

所有入口先校验 `address.view` 或 `case.create`，再在 SQL 中按普通用户、管理员和
超级管理员范围过滤。管理员不能通过猜测批次编号读取普通用户范围之外的档案。

## 验收

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
```

合成入口应验证：同账号同一天多次上传统一归入一个日期批次；次日创建新批次；新增档案
只出现在对应日期批次；历史未分组仍可查看；详情返回进入原批次；其他账号不可使用或查看
该批次。
进度表导出必须显式选择批次，未选择时前端拦截；单选、多选、未分组和跨账号隔离均需
验证。
