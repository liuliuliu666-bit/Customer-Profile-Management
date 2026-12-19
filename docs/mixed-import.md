# 本地混合合集（文件夹 / Excel / 压缩包）一键导入

本入口用于把一个本地总文件夹里混合存在的公司目录、Excel 工作簿和压缩包统一上传，由服务端
安全展开、自动解析并生成一份预览，用户确认分组后才创建档案。它不等同于前端把不同文件分别
提交到多个入口：那会产生多个批次、重复编号和无法统一处理的同名/归属问题。

## 使用入口

- 在「新建入档 → 批量」的上传方式中选择「混合合集（文件夹 / Excel / 压缩包）」。
- 选择包含混合内容的总文件夹；页面也提供「选择混合文件（不含目录）」用于只选多个文件。
- 浏览器只按 `webkitRelativePath` 收集文件、检查隐藏/系统/不支持和重复路径，不上传绝对路径，
  不在客户端解压或解析。服务端完成分片校验、压缩包展开和 Excel 解析后返回预览。
- 预览中可以修改公司名称、移动材料、合并同名公司、新增分组；`待确认公司` 始终作为独立分组
  保留。所有调整通过「应用分组调整」保存后再点击「确认导入并开始建档」。

## 支持格式

- 普通材料沿用批量上传格式：PDF、JPG/JPEG/JFIF/JPE、PNG、GIF、WebP、BMP、TIFF、HEIC/HEIF、
  TXT、RTF、DOC/DOCX、XLS/XLSX/PPT/PPTX 等当前识别支持的格式。
- 压缩/归档：
  - `.zip`、`.tar`、`.tar.gz`/`.tgz`、`.tar.bz2`/`.tbz2`、`.tar.xz`/`.txz` 使用 Python 标准库
    安全读取；
  - `.gz`、`.bz2`、`.xz` 单文件压缩流支持安全解压预算；
  - `.7z`、`.rar` 在服务器安装 `7z`/`7zz`/`7za` 时支持，未安装时该压缩包进入预览排除项，
    不阻塞同批其他材料。部署环境需安装 `p7zip-full`（RAR 还需对应 7z RAR 插件）。
- 压缩包内嵌套一层压缩包会继续展开；更深层嵌套进入排除项。符号链接、绝对路径、`..`、
  加密包、特殊文件和超过解压预算的内容不会进入材料库。

## Excel 自动解析

1. 位于合集根目录、可被 `company_sheet.parse` 解析出公司行的 `xlsx/xlsm` 自动作为公司地址表
   候选；有多份候选时按公司行数、截图数量和文件名提示择优，其余表格继续作为材料或提取来源，
   并在预览 warnings 中说明。
2. 公司目录内的工作簿不会误当作全局地址表；服务端先提取 `xl/media` 图片、`xl/embeddings`
   内嵌文件和 `DISPIMG`/绘图关系，再把原工作簿与提取材料一起保留。无法提取时保留原工作簿。
3. 根目录的普通工作簿会尝试按工作表行公司名/内嵌材料生成候选公司分组；无法归属的材料进入
   「待确认公司」。
4. `.xlsm` 不执行宏、ActiveX 或脚本；没有可提取内容且不能作为地址表时进入排除项，不把宏文件
   直接作为普通材料。
5. 地址表截图校验和所有后续识别复用本机 OCR/视觉模型：`sheet_image_classifier.verify_rows`
   对表格截图做正文复核，确认导入后的材料继续进入现有 Worker、模型复核、字段提取和人工复核。

## 公司归属与合并

- 公司目录按 10 位日期/业务序号前缀或 `LLC/Inc/Corp/Ltd/Limited/LLP/PLLC` 等标志识别；没有
  公司标志时回到所选根目录的直接子目录。
- 压缩包位于公司目录内时，展开内容归属外层公司；压缩包在合集根目录时，包内公司目录可拆成
  多个公司组；扁平包仅在包名或文件名能确认公司时自动归属，否则进入「待确认公司」。
- 根目录散落的普通材料不会丢弃，确认预览时归入「待确认公司」，由用户改名或移动到公司分组。
- 不同来源出现同名公司时**不静默合并**：预览显示同名提示，用户可点击「合并同名分组」或
  「合并到其他分组」，也可改名保持独立。确认导入前同名公司必须完成合并或改名，避免编号和
  地址表行匹配歧义。
- 同公司重复内容在确认后沿用现有入档去重并保留回执；跨公司字节相同只提示，不删除。

## 数据流与 API

```text
本地文件夹/文件 → 浏览器相对路径清单 → 混合会话分片上传（SHA-256）
  → 服务端展开压缩包/解析 Excel/合成公司分组 → 预览（可合并、改名、移动、保留待确认公司）
  → 确认生成 upload_batches / upload_groups / upload_files
  → 原有逐案 finalize → Store.store_upload → OCR/分类/归属/模型复核
```

新增接口组 `/api/upload-batches/mixed`：

- `POST /api/upload-batches/mixed`：创建会话，提交 `case_type`、`root_name`、可选名称/备注和
  `entries: [{relative_path, size}]`；
- `GET /api/upload-batches/mixed`：列出当前账号可恢复的混合会话；
- `GET /api/upload-batches/mixed/{token}`：读取会话、文件上传进度和解析预览；
- `GET /api/upload-batches/mixed/{token}/entries/{entry}`：读取单个文件分片状态；
- `PUT /api/upload-batches/mixed/{token}/entries/{entry}/chunks/{index}`：PUT 分片，
  校验 `X-Chunk-SHA256`，最后一片自动合并；
- `POST /api/upload-batches/mixed/{token}/complete`：上传完成后解析并返回统一预览；
- `PUT /api/upload-batches/mixed/{token}/preview`：保存分组改名、文件移动、合并后的分组清单；
- `POST /api/upload-batches/mixed/{token}/confirm`：幂等确认，生成普通 `upload_batches`，
  `source = "mixed"`、`source_name = root_name`；
- `POST /api/upload-batches/mixed/{token}/cancel|delete`：取消/删除暂存会话。

会话和条目存于独立添加的 `upload_mixed_sessions`、`upload_mixed_entries` 表；`upload_files`
增加 `origin_path` 可空字段保存来源链（例如 `11.4/补充.zip → .../ein.pdf`），确认后 `finalize`
沿用 `container/collection` 的扩展来源处理，允许匹配地址表的公司按表信息建档、未匹配或
「待确认公司」按分组顺序建档，不因缺少地址表行阻断整批。

## 安全与限额

- 只接受浏览器上传的相对路径；禁止绝对路径、`..`、NUL 和控制字符，不读取服务器任意路径。
- 单会话最多 20,000 个输入文件，原始总大小最大 4 GiB；解压/标准化后总量最大 16 GiB；
  每家公司最多 200 份、512 MiB，每批最多 500 家公司。单文件遵循现有 40 MiB（工作簿 512 MiB）
  入档上限，超限文件在预览标为待补充。
- 压缩包读取有成员数、单成员/总量、压缩比、嵌套层数、超时和路径校验；未知或损坏压缩包进入
  排除项。
- 会话需要 `case.create`、同源和 CSRF 校验，按 owner/admin 范围隔离；72 小时 TTL 清理暂存；
  确认前不创建 `cases` 和识别任务，确认幂等重试不会重复建组。

## 验收

```powershell
.\.venv\Scripts\python.exe -m unittest backend.tests.test_upload_mixed backend.tests.test_upload_batches backend.tests.test_upload_containers -v
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
pnpm --dir frontend build
```

合成用例覆盖公司目录 + ZIP + 地址表 xlsx、根目录待确认公司、同名公司预览合并、Excel 工作簿
内嵌图片提取、TAR.GZ、损坏/越界 ZIP、RAR 无解压组件时排除、分片上传/续传、HTTP 路由、确认后
复用 finalize 建档，以及浏览器端「合并同名分组 → 应用 → 确认导入」完整流程。
