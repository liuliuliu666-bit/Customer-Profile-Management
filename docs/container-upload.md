# 单文件 ZIP 容器批量上传

## 适用范围

本入口把“一个外层 ZIP 内含多家公司目录”的文件接入现有批量入档链路，入口为
`/batch-upload` 的“单个 ZIP 容器”。本轮先覆盖 ZIP；Excel/Word 内嵌附件、PDF 附件拆分、
7z/RAR 和嵌套 ZIP 仍不在支持范围内，遇到后会在预览里列出排除原因或整包拒绝。

## 数据流

```text
选择 ZIP → 分片上传 → 安全展开并校验 → 预览公司分组/重复/问题/排除项
  → 用户确认 → 生成标准 upload_batches/upload_groups/upload_files
  → 原有 finalize → Store.store_upload 建档 → Worker OCR/分类/归属/地址复核
```

- 浏览器只在服务端完成展开后显示预览；不在浏览器解压，也不把 ZIP 成员路径直接用作磁盘路径。
- 确认导入前不创建 `cases`、不排队识别。确认后复用现有逐公司 `finalize`，重复项、问题件、
  编号顺序、地址证据、人工复核、材料包预览和导出都沿用原流程。
- 每个容器记录保留外层文件名、大小、SHA-256、成员原路径、成员摘要和导入状态；未确认的
  临时展开文件由 72 小时 TTL 或“清空容器”清理。

## 公司分组

1. 目录名含 `LLC`、`Inc`、`Corp`、`Ltd`、`L.L.C` 或业务序号前缀（如 `2026110401`）时，
   以该层目录作为公司根目录；公司内部子目录保留在 `relative_path`。
2. 没有公司标志时，按文件分布最多的目录层推断公司根目录；根级直属材料不静默塞入某家公司，
   列入排除项。
3. 找不到任何公司目录的扁平 ZIP 会合并为“待确认公司”并在预览中明确提示，必须由用户再点
   “确认导入并开始建档”才会进入业务库。
4. ZIP 根层的唯一可解析 `xlsx/xlsm` 自动识别为「公司地址表」；公司目录内部的表格仍按普通
   材料处理。地址表按现有表头/行序解析，支持目录名带日期序号前缀后匹配公司名或法人名；
   预览阶段会校验每个公司目录都能匹配到地址表行，匹配不到时拒绝确认，避免建到一半才失败。

## 截图归档

公司目录内独立的 `查重.png`、`地址查验.png`、`街景.png` 会同时作为普通图片材料进入识别，
并在确认导入时按文件名映射为 `duplicate_check`、`smarty`、`street_view` 截图随档保存；
识别结束后仍由 `review_sheet_images()` 按 OCR 正文复核，正文与文件名矛盾时以正文类别修正
并留下提示。`房产信息`、`法人信誉报告` 等文件继续由附件分类器按正文优先归类。

## 安全与限额

- 外层 ZIP 最大 4 GiB，解压后总量最大 16 GiB；每批最多 500 家公司、20,000 份材料；
  每家公司最多 200 份、512 MiB；常规单文件 40 MiB（`xlsx/xlsm` 按现有总上限 512 MiB）。
- 绝对路径、`..`、NUL、符号链接和加密 ZIP 整包返回 422；嵌套压缩包、未知扩展名和隐藏/系统
  文件列入预览排除项；超过安全压缩比（64 MiB 起按 500 倍）的成员按压缩炸弹拒绝。
- 单个损坏成员不丢弃整包，会保留在公司预览中标记为待补充并进入后续资料问题回执。

## API

- `POST /api/upload-batches/containers`：创建容器上传会话，参数 `name`、`size`、`case_type`、
  `note`、`batch_name`、`archive_name`。
- `PUT /api/upload-batches/containers/{token}/chunks/{index}`：分片上传，校验 `X-Chunk-SHA256`。
- `POST /api/upload-batches/containers/{token}/complete`：合并、安全展开、解析地址表并返回预览。
- `POST /api/upload-batches/containers/{token}/confirm`：确认后生成普通批次并返回 `batch`。
- `GET /api/upload-batches/containers/{token}`、`GET /api/upload-batches/containers`、
  `POST .../cancel`、`POST .../delete`：状态读取、恢复和清理。

所有接口沿用批量上传的 `case.create` 权限、账号归属范围、同源和 CSRF 校验。

## 验收

```powershell
.\.venv\Scripts\python.exe -m unittest backend.tests.test_upload_containers -v
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
pnpm --dir frontend build
```

合成用例覆盖：多公司目录与嵌套子路径、无地址表时独立截图归档、根层地址表与日期前缀匹配、
重复内容提示、空/坏文件、嵌套/未知排除、越界路径/绝对路径/符号链接/加密/超限拒绝、
分片续传/幂等、跨账号隔离、HTTP 路由和确认后复用 finalize 建档。
