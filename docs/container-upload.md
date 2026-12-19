# 单文件容器（ZIP / Office / PDF）批量上传

## 适用范围

本入口把单文件容器接入现有批量入档链路，入口为 `/batch-upload` 的“单个容器文件”。当前支持：

- `.zip`：外层 ZIP 内按公司目录分组，可选根层公司地址表；
- `.xlsx` / `.xlsm`：读取 `xl/media`、`xl/embeddings` 和工作表/单元格关系；
- `.docx`：读取 `word/media`、`word/embeddings`；
- `.pdf`：读取 PDF `EmbeddedFiles` 内嵌附件，或按页拆分为独立 PDF 材料。

非压缩包的本地公司文件夹合集请使用同一页的「文件夹合集（无需地址表）」入口；文件夹、Excel
和压缩包混放时使用「混合合集」入口，契约见
[`mixed-import.md`](mixed-import.md) 和 [`folder-collection-upload.md`](folder-collection-upload.md)。
本文件只描述单文件容器协议。

嵌套 ZIP 最多自动展开 1 层；7z/RAR、更深层嵌套压缩包、部分第三方 Office 专有嵌入对象仍不在支持范围；
无法安全提取的对象会进入预览排除项，整包格式不支持或加密时拒绝解析。`xlsm` 和 `docx` 中的
宏、ActiveX 组件不会被提取或执行。

## 数据流

```text
选择容器 → 分片上传 → 按格式只读解析/安全展开 → 预览公司分组/重复/问题/排除项
  → 用户确认 → 生成标准 upload_batches/upload_groups/upload_files
  → 原有 finalize → Store.store_upload 建档 → Worker OCR/分类/归属/地址复核
```

- 浏览器不在客户端解包 Office/PDF/ZIP，也不把成员路径直接用作磁盘路径。预览页可以修改公司分组名称、移动文件或新增公司分组，调整通过服务端预览接口保存后再确认导入。
- Office/PDF 提取结果先落到标准化临时 ZIP，再复用 ZIP 的路径校验、公司分组、压缩预算、
  重复检测和摘要逻辑；确认前不创建 `cases`、不排队识别。
- 确认后复用现有逐公司 `finalize`，重复项、问题件、编号顺序、地址证据、人工复核、
  材料包预览和导出都沿用原流程。
- 每个容器记录保留外层文件名、大小、SHA-256、成员原路径、成员摘要和导入状态；未确认的
  临时展开文件由 72 小时 TTL 或“清空容器”清理。

## 各外层格式

| 外层格式 | 提取内容 | 分组与命名 |
| --- | --- | --- |
| ZIP | 公司目录内全部支持格式材料，根层唯一可解析 `xlsx/xlsm` 可作为公司地址表 | 按公司目录分组，保留内部相对路径 |
| XLSX / XLSM | `xl/media` 图片、`xl/embeddings` 内嵌文件；解析 DISPIMG、绘图锚点和 OLE 对象关系 | 按工作表行公司名分组；表头含查重/街景/地址查验/房产信息/法人信誉等时生成对应业务文件名，并在 `relative_path` 保留工作表与单元格位置 |
| DOCX | `word/media` 图片、`word/embeddings` 内嵌附件；OLE Package/Ole10Native 尝试按文件字节恢复 | 按文档文件名分组，`relative_path` 保留 `word-media` / `word-embeddings` 来源 |
| PDF | `EmbeddedFiles` 附件，或按页拆分为单页 PDF | 按 PDF 文件名分组；附件保留 `pdf-attachments`，拆分页保留 `pdf-pages/第NNN页.pdf` 来源 |

XLSX/XLSM 的表格行分组按 A 列公司名（或带公司后缀的单元格）推断；无法确定的成员进入
“待确认公司”或文档名分组，不静默塞入已有公司。公司目录名带日期序号前缀时，地址表匹配
仍兼容“2026110401 + 公司名”的格式。

## 公司分组

1. ZIP 目录名含 `LLC`、`Inc`、`Corp`、`Ltd`、`L.L.C` 或至少 10 位业务序号前缀
   （如 `2026110401`）时，以该层目录作为公司根目录；公司内部子目录保留在 `relative_path`。
2. 没有公司标志时，按文件分布最多的目录层推断公司根目录；根级直属材料不静默塞入某家公司，
   列入排除项。
3. 找不到任何公司目录的扁平 ZIP 会优先按标准文件名中的“公司——类型”前缀分组；无法识别
   前缀的文件归入“待确认公司”，并在预览中明确提示。预览页可继续改名、移动文件或新增分组，
   点击“应用分组调整”保存后再点“确认导入并开始建档”才会进入业务库。
4. ZIP 根层的唯一可解析 `xlsx/xlsm` 自动识别为「公司地址表」；公司目录内部的表格仍按普通
   材料处理。地址表按现有表头/行序解析；预览阶段会校验每个公司目录都能匹配到地址表行，
   匹配不到时拒绝确认，避免建到一半才失败。
5. Office/PDF 标准化路径的第一层就是分组目录；XLSX 按行公司名，DOCX/PDF 按外层文件名。

## 截图归档

公司目录、Excel 表格行和 Word 中提取的独立截图，只要文件名命中 `查重`、`地址查验`、
`街景` 等业务命名，就会在确认导入时登记为 `duplicate_check`、`smarty`、`street_view`
档案截图；识别结束后仍由 `review_sheet_images()` 按 OCR 正文复核，正文与文件名矛盾时以正文
类别修正并留下提示。`房产信息`、`法人信誉报告` 等文件继续由附件分类器按正文优先归类。

## 安全与限额

- 外层容器最大 4 GiB，解压后总量最大 16 GiB；每批最多 500 家公司、20,000 份材料；
  每家公司最多 200 份、512 MiB；常规单文件 40 MiB（`xlsx/xlsm` 按现有总上限 512 MiB）。
- 绝对路径、`..`、NUL、符号链接和加密 ZIP/PDF 整包返回 422；嵌套 ZIP 最多展开 1 层，嵌套内再次出现的压缩包、未知扩展名和隐藏/系统文件列入排除项；嵌套 ZIP 的越界路径、超预算或压缩炸弹拒绝，损坏或加密嵌套 ZIP 作为排除项保留。超过安全压缩比（64 MiB 起按 500 倍）的成员按压缩炸弹拒绝。
- Office 宏、ActiveX、脚本和可执行文件不执行、不进入材料；单个损坏成员不丢弃整包，会保留在
  公司预览中标记为待补充并进入后续资料问题回执。
- PDF 支持三种处理方式：`auto` 优先提取 `EmbeddedFiles`、无附件时按页拆分；`attachments` 仅提取内嵌附件；`pages` 强制按页拆分。PDF 不执行脚本，页面拆分受每公司 200 份材料和单文件 40 MiB 限制。

## API

- `POST /api/upload-batches/containers`：创建容器上传会话，参数 `name`、`size`、`case_type`、
  `pdf_mode`（`auto` / `attachments` / `pages`）、`note`、`batch_name`、`archive_name`。
- `PUT /api/upload-batches/containers/{token}/chunks/{index}`：分片上传，校验 `X-Chunk-SHA256`。
- `POST /api/upload-batches/containers/{token}/complete`：按外层格式和 `pdf_mode` 解析并返回预览。
- `PUT /api/upload-batches/containers/{token}/preview`：在确认前应用分组改名、文件移动或新增分组；只更新容器暂存清单。
- `POST /api/upload-batches/containers/{token}/confirm`：确认后生成普通批次并返回 `batch`。
- `GET /api/upload-batches/containers/{token}`、`GET /api/upload-batches/containers`、
  `POST .../cancel`、`POST .../delete`：状态读取、恢复和清理。

所有接口沿用批量上传的 `case.create` 权限、账号归属范围、同源和 CSRF 校验。

## 验收

```powershell
.\.venv\Scripts\python.exe -m unittest backend.tests.test_upload_containers backend.tests.test_container_documents -v
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
pnpm --dir frontend build
```

合成用例覆盖：ZIP 多公司目录、扁平文件名前缀分组、一层嵌套 ZIP 与预览分组改名/移动文件、XLSX 工作表行/单元格图片与内嵌附件、DOCX 媒体/内嵌对象与坏对象排除、PDF EmbeddedFiles 与按页拆分、重复内容提示、空/坏文件、嵌套/未知排除、越界路径/绝对路径/
符号链接/加密/超限拒绝、分片续传/幂等、跨账号隔离、HTTP 路由和确认后复用 finalize 建档。
