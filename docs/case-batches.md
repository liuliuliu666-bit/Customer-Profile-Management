# 档案批次（大档案）

批次档案是上传与档案列表之间的一级业务分组。每次单档或批量上传都必须归入一个
批次；批次内只展示该批公司档案，历史未记录批次的档案保留在“历史未分组档案”。

## 使用入口

- `/batches`：批次档案列表，显示批次名称、创建时间、创建用户、公司数、待复核、
  已识别和问题数。
- `/batches/:id`：批次内档案列表。搜索、统计、批量导出和删除范围都限定在该批次。
- `/batches/ungrouped`：升级前未关联批次的档案，只能查看和处理，不自动猜测归属。
- `/`：保留“全部档案”全局视图，便于跨批次搜索。

单档上传时可选择“新建批次”或加入已有批次；名称为空时按北京时间自动生成。
批量文件夹上传会在创建上传任务时同步创建档案批次，所有逐案终结结果写入同一批次。

## 数据关系

- `case_batches`：批次主记录，保存归属账号、名称、备注和创建时间。
- `cases.batch_id`：公司档案到批次的可空外键；为空表示历史未分组。
- `upload_batches.archive_batch_id`：技术上传任务到档案批次的关联。删除上传任务记录
  不会删除批次，也不会解除已创建档案的归属。
- schema 版本从 1 升到 2；已有数据库启动时只增加表和列，不重写已有档案。

## API

- `GET /api/case-batches`：当前账号可见的批次汇总和未分组统计。
- `GET /api/case-batches/{id}`：单个批次汇总，越权按不存在处理。
- `POST /api/case-batches`：显式创建批次，需要 `case.create`。
- `GET /api/cases?batch_id={id|ungrouped}`：按批次范围返回档案和批次内统计。
- `POST /api/cases`：表单可带 `batch_id` 或 `batch_name`；都未提供时自动新建批次。

所有入口先校验 `address.view` 或 `case.create`，再在 SQL 中按普通用户、管理员和
超级管理员范围过滤。管理员不能通过猜测批次编号读取普通用户范围之外的档案。

## 验收

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
```

合成入口应验证：上传后生成新批次；新增档案只出现在对应批次；加入已有批次时公司数
增加；历史未分组仍可查看；详情返回进入原批次；其他账号不可使用或查看该批次。
