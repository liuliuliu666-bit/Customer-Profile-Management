# 文件夹合集（无需公司地址表）批量上传

本入口用于把本地已按公司整理好的文件夹合集直接接入批量建档，不要求先打包为 ZIP，
也不要求另传公司地址表。典型结构是月份或项目上级目录下直接放置多个公司目录，例如
`外包公司自有/11.4/2026110401Bushstone Meridian Advisory LLC/...`。

如需在同一总目录里混合上传公司文件夹、Excel 和压缩包，请使用 [`mixed-import.md`](mixed-import.md) 的混合合集入口。

## 使用入口

- 在「新建入档 → 批量」的上传方式中选择「文件夹合集（无需地址表）」。
- 选择或拖入直接包含公司子目录的上级文件夹，例如 `11.4`；也可以选择包含
  `11.4`、`11.5` 等月份目录的总文件夹。系统会在其下继续识别公司目录。
- 浏览器先显示公司分组及文件数量，确认后才创建上传批次并分片上传；创建后沿用现有
  断点续传、逐案 `finalize`、识别 Worker、人工复核和材料包导出链路。
- 如果手头有公司地址表，继续使用「文件夹 + 公司地址表」入口，以保留表格行序、
  联系信息和表格截图；「文件夹合集」不会自动要求或读取地址表。

## 公司目录识别与归属

1. 用户选择的根目录本身不会被当作公司。系统在根目录下的中间目录中寻找第一个匹配项：
   至少 10 位日期/业务序号前缀（如 `2026110401Bushstone...`），或 `LLC`、`Inc`、
   `Corp`、`Ltd`、`Limited`、`LLP`、`PLLC` 及中文公司法定形式。
2. 找到匹配项后，该层及以上的完整相对路径作为公司分组键，文件仍保留公司目录内的
   相对路径；例如选择 `外包公司自有` 时会得到
   `外包公司自有/11.4/2026110401Bushstone Meridian Advisory LLC` 分组，而不是把
   `11.4` 误当成公司。
3. 未命中公司标志时回退到所选根目录的直接子目录，兼容既有 `Parent/Company/...`
   命名。位于公司目录之外、隐藏、系统、重复路径或不支持格式的文件进入排除明细，
   不会被静默塞入某家公司。
4. 同名公司目录继续按冲突处理，不自动合并；提交前可在确认框中选择公司子集，
   或在文件清单中移除不需要的目录。

## 无地址表时的建档规则

- 后端把 `source = "collection"` 与普通 `source = "folder"` 区分：普通文件夹 +
  地址表入口仍强制要求已解析的公司地址表；文件夹合集可省略 `company_sheet`。
- 没有地址表时按本次分组清单中的公司顺序（`upload_groups` 行序）连续排号，从当天
  已占用最大序号之后开始，不受网络完成先后影响。
- 公司目录内文件名符合 `查重`、`地址查验`、`街景` 等标准命名时，在建档时登记为
  `duplicate_check`、`smarty`、`street_view` 档案截图；识别完成后继续由现有 OCR
  正文复核，正文与文件名矛盾时以正文修正并保留提示。
- 批次备注写入「来源文件夹合集：<根目录名>；来源文件夹：<公司目录名>」，便于追溯；
  归档仍按公司类型进入当天对应日期子档案。

## 续传与边界

- 已创建的文件夹合集批次按服务端原始分组清单续传；刷新或换页后需重新选择原上级
  目录，系统会核对目录键、相对路径、文件名、大小和文件摘要。改用另一种根目录层级
  （例如原来选 `11.4`，续传时改选 `外包公司自有`）会因分组键不同而拒绝。
- 每批最多 500 家公司、20,000 份材料；每家公司最多 200 份、512 MiB。格式、大小和
  排除口径与普通文件夹批量上传一致。
- 本入口不扫描服务器本地绝对路径，也不读取未选的目录；浏览器只提交相对路径和文件
  内容。`source_name` 最长 240 字并拒绝控制字符。

## API 契约

`POST /api/upload-batches` 在原有清单基础上新增可选的合集字段：

```json
{
  "case_type": "own",
  "note": "11.4 合集",
  "source": "collection",
  "source_name": "11.4",
  "cases": [
    {
      "folder_key": "11.4/2026110401Bushstone Meridian Advisory LLC",
      "folder_name": "2026110401Bushstone Meridian Advisory LLC",
      "files": [
        {
          "name": "Bushstone Meridian Advisory LLC——ein.pdf",
          "relative_path": "Bushstone Meridian Advisory LLC——ein.pdf",
          "size": 12345,
          "mime": "application/pdf"
        }
      ]
    }
  ]
}
```

`company_sheet` 可省略；省略时返回的批次 `source = "collection"`、`sheet = null`，
其余分片、`finalize`、取消、删除和恢复接口不变。`source` 仅接受 `folder` 或
`collection`，单文件容器继续走 `/api/upload-batches/containers` 独立协议。

## 验收

```powershell
.\.venv\Scripts\python.exe -m unittest backend.tests.test_upload_batches backend.tests.test_upload_containers -v
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests
pnpm --dir frontend test
pnpm --dir frontend typecheck
pnpm --dir frontend build
```

回归覆盖选择 `11.4` 与上级总目录的嵌套公司识别、散落文件排除、无地址表建档排号、
截图登记、来源备注、续传清单匹配，以及普通「文件夹 + 地址表」入口的必填约束不被放宽。
