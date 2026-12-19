"""单文件容器的标准化展开、公司目录分组和导入预览。

入口是 ``prepare_archive``：识别 ZIP/Office/PDF 外层容器，在不越过本地授权目录和
解压预算的前提下，把成员标准化并展开到临时目录，生成可供前端确认的标准清单。
该层不写业务数据库；确认导入、档案编号和识别队列由 ``UploadBatchStore``
衔接。安全边界优先于容错：越界路径、符号链接、加密包和超预算容器整包拒绝，
单个损坏或空文件则保留在清单里标记为待补充，避免用户误以为材料已成功入库。
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tempfile
import uuid
import zipfile
import zlib

from backend.app.services import company_sheet, local_recognition as recognition, sorting_attachments
from backend.app.storage import container_documents
from backend.app.storage.local_case_store import MAX_FILES, MAX_TOTAL, upload_file_limit

# 外层容器与解压后预算。压缩包按整个上传链路限制；展开后的总量仍受
# 服务器本地容量保护，避免只检查单个公司而放过压缩炸弹。
SUPPORTED_CONTAINER_SUFFIXES = set(container_documents.OUTER_SUFFIXES)
MAX_ARCHIVE_BYTES = 4 * 1024**3
MAX_EXPANDED_BYTES = 16 * 1024**3
MAX_CONTAINER_MEMBERS = 50_000
MAX_COMPRESSION_RATIO = 500
RATIO_MIN_BYTES = 64 * 1024**2
READ_BLOCK = 1024 * 1024
MAX_SHEET_BYTES = 512 * 1024**2
NESTED_SUFFIXES = {".zip", ".7z", ".rar", ".tar", ".gz", ".bz2", ".xz"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".jfif", ".jpe", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".heic", ".heif"}
SYSTEM_NAMES = {"__macosx", "desktop.ini", "thumbs.db"}
# 文件夹名通常带公司法定后缀或业务序号前缀；命中后以该层作为公司根目录。
# 中文只匹配明确的公司法定形式，避免把「外包公司自有」这类外层目录误认成公司。
COMPANY_HINT = re.compile(
    r"\b(?:LLC|L\.?L\.?C\.?|INC\.?|CORP(?:ORATION)?\.?|LTD\.?|LIMITED|LLP|PLLC)\b|"
    r"^\d{10,}(?:\D|$)|有限责任公司|有限公司",
    re.I,
)


class ContainerError(ValueError):
    """ZIP 无法安全或完整地进入上传批次，消息可直接展示给操作人。"""


def _decode_name(info):
    """恢复中文 Windows ZIP 常见的 CP437 兼容解码结果。

    ZIP 未设置 UTF-8 标志时，``zipfile`` 会按 CP437 解码原始字节。若字节实际
    来自 GBK/GB18030 或 UTF-8，这里只做可逆的二次解码；失败时保留原显示名。
    """
    name = info.filename or ""
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for encoding in ("gb18030", "utf-8"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return name


def _normalize_member(info):
    """返回 (路径片段, 错误消息)；拒绝绝对路径、回溯、NUL 和符号链接。"""
    decoded = _decode_name(info).replace("\\", "/")
    if "\x00" in decoded or decoded.startswith("/") or re.match(r"^[A-Za-z]:", decoded):
        return None, "压缩包包含绝对路径或无效字符"
    parts = [part for part in decoded.split("/") if part not in ("", ".")]
    if not parts:
        return None, "压缩包成员路径为空"
    if any(part == ".." for part in parts):
        return None, "压缩包包含越界路径（..）"
    mode = (info.external_attr >> 16) & 0xFFFF
    if stat.S_ISLNK(mode):
        return None, "压缩包包含符号链接"
    return parts, ""


def _ignored_reason(parts):
    """隐藏文件与操作系统元数据沿用目录上传的排除口径。"""
    for part in parts:
        if part.startswith(".") or part.casefold() in SYSTEM_NAMES:
            return "隐藏或系统文件已忽略"
    return ""


def _company_marker_prefix(parts):
    dirs = parts[:-1]
    for index, part in enumerate(dirs):
        if COMPANY_HINT.search(part):
            return dirs[:index + 1]
    return []


def _prefix_for(parts, fallback_depth):
    """按公司法定名/业务前缀定位公司根目录；无标志时按主流文件层回退。"""
    dirs = parts[:-1]
    marker = _company_marker_prefix(parts)
    if marker:
        return marker
    if dirs and fallback_depth and len(dirs) >= fallback_depth:
        return dirs[:fallback_depth]
    return []


def _safe_suffix(name):
    return PurePosixPath(name).suffix.lower()


def _size_limit(suffix):
    return upload_file_limit(suffix)


def _read_member(archive, entry, target, *, max_bytes=None, reserve=None):
    """流式解压一个成员并返回 (sha256, 实际字节)；CRC/截断异常上抛。"""
    declared = int(entry["size"])
    limit = declared if max_bytes is None else min(declared, max_bytes)
    digest = sha256()
    written = 0
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with archive.open(entry["info"]) as source, target.open("wb") as sink:
            while True:
                block = source.read(READ_BLOCK)
                if not block:
                    break
                written += len(block)
                if written > limit:
                    raise ContainerError("ZIP 成员解压大小超过声明或安全限制")
                digest.update(block)
                sink.write(block)
    except ContainerError:
        target.unlink(missing_ok=True)
        raise
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError):
        target.unlink(missing_ok=True)
        raise
    if written != declared:
        target.unlink(missing_ok=True)
        raise ContainerError("ZIP 成员解压大小与声明不一致")
    if reserve is not None:
        reserve(written)
    return digest.hexdigest(), written


def _group_name(prefix):
    return prefix[-1] if prefix else "待确认公司"


def _sort_key(value):
    return (str(value).casefold(), str(value))


def _flat_group_label(value):
    text = re.sub(r"[\x00-\x1f\x7f]+", "", str(value or "")).strip(" .")
    return text[:100] or "待确认公司"


def _flat_name_prefix(name):
    """扁平 ZIP 中按标准材料名（公司——类型.ext）提取公司前缀。"""
    stem = PurePosixPath(name or "").stem.strip()
    for separator in ("——", "--", "—", " - "):
        if separator in stem:
            prefix = stem.split(separator, 1)[0].strip(" _-—")
            if (len(prefix) >= 3 and not re.fullmatch(r"[\d\s._-]+", prefix)
                    and prefix.casefold() not in {"file", "document", "材料", "附件"}):
                return prefix
    return ""


def _copy_zip_entry(source_archive, info, target_archive, name):
    target = zipfile.ZipInfo(name, date_time=info.date_time)
    target.compress_type = zipfile.ZIP_DEFLATED
    target.external_attr = info.external_attr
    with source_archive.open(info) as source, target_archive.open(target, "w") as sink:
        shutil.copyfileobj(source, sink, READ_BLOCK)


def _contains_nested_zip(archive_path):
    try:
        with zipfile.ZipFile(archive_path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                parts, problem = _normalize_member(info)
                if problem or _ignored_reason(parts):
                    continue
                if _safe_suffix(parts[-1]) == ".zip":
                    return True
    except (zipfile.BadZipFile, OSError):
        return False
    return False


def _check_zip_ratio(info, label):
    compressed = int(info.compress_size or 0)
    if (info.file_size >= RATIO_MIN_BYTES and compressed > 0
            and info.file_size / compressed > MAX_COMPRESSION_RATIO):
        raise ContainerError(f"ZIP 成员「{label}」压缩比异常，疑似压缩炸弹")


def _expand_nested_zips(outer_path, expanded_path, staging_dir):
    """把外层 ZIP 的一层嵌套 ZIP 展开到等价临时 ZIP。

    深度限制为一层：嵌套 ZIP 内再次出现的压缩包保留为普通成员，后续清单会将其
    列入排除项。所有成员路径、加密状态、成员数和展开总量都在写入前校验。
    """
    staging_dir.parent.mkdir(parents=True, exist_ok=True)
    total_size = 0
    entry_count = 0
    nested_count = 0
    excluded_nested = []
    try:
        with zipfile.ZipFile(outer_path) as outer, zipfile.ZipFile(
                expanded_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as target:
            for info in outer.infolist():
                if info.is_dir():
                    continue
                parts, problem = _normalize_member(info)
                if problem:
                    raise ContainerError(problem)
                path = "/".join(parts)
                ignored = _ignored_reason(parts)
                if not ignored and _safe_suffix(parts[-1]) == ".zip":
                    _check_zip_ratio(info, path)
                    temp_name = tempfile.NamedTemporaryFile(
                        delete=False, dir=staging_dir.parent, suffix=".nested.zip").name
                    nested_path = Path(temp_name)
                    try:
                        with outer.open(info) as source, nested_path.open("wb") as sink:
                            shutil.copyfileobj(source, sink, READ_BLOCK)
                        try:
                            nested = zipfile.ZipFile(nested_path)
                        except (zipfile.BadZipFile, OSError):
                            excluded_nested.append({"path": path, "reason": "嵌套 ZIP 损坏或不是有效 ZIP"})
                            continue
                        with nested:
                            if any(not item.is_dir() and item.flag_bits & 0x1 for item in nested.infolist()):
                                excluded_nested.append({"path": path, "reason": "嵌套 ZIP 已加密，请先解密后重新上传"})
                                continue
                            for item in nested.infolist():
                                if item.is_dir():
                                    continue
                                nested_parts, nested_problem = _normalize_member(item)
                                if nested_problem:
                                    raise ContainerError(f"嵌套 ZIP「{path}」{nested_problem}")
                                nested_stem = _flat_group_label(PurePosixPath(parts[-1]).stem)
                                combined = "/".join([*parts[:-1], *([nested_stem] if parts[:-1] else []),
                                                     *nested_parts])
                                if len(combined) > 1024:
                                    raise ContainerError(f"嵌套 ZIP「{path}」成员路径超限")
                                total_size += int(item.file_size or 0)
                                entry_count += 1
                                if entry_count > MAX_CONTAINER_MEMBERS:
                                    raise ContainerError(f"嵌套 ZIP 展开后成员过多，超过 {MAX_CONTAINER_MEMBERS:,} 项限制")
                                if total_size > MAX_EXPANDED_BYTES:
                                    raise ContainerError(
                                        f"嵌套 ZIP 展开后总大小超过 {MAX_EXPANDED_BYTES // 1024**3} GiB 限制")
                                _check_zip_ratio(item, f"{path}!{combined}")
                                _copy_zip_entry(nested, item, target, combined)
                        nested_count += 1
                    except ContainerError:
                        raise
                    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, OSError):
                        raise ContainerError(f"嵌套 ZIP「{path}」读取失败，请重新打包后上传") from None
                    finally:
                        nested_path.unlink(missing_ok=True)
                    continue
                total_size += int(info.file_size or 0)
                entry_count += 1
                if entry_count > MAX_CONTAINER_MEMBERS:
                    raise ContainerError(f"ZIP 成员过多，超过 {MAX_CONTAINER_MEMBERS:,} 项限制")
                if total_size > MAX_EXPANDED_BYTES:
                    raise ContainerError(f"ZIP 解压后总大小超过 {MAX_EXPANDED_BYTES // 1024**3} GiB 限制")
                _check_zip_ratio(info, path)
                _copy_zip_entry(outer, info, target, path)
    except ContainerError:
        expanded_path.unlink(missing_ok=True)
        raise
    return nested_count, excluded_nested


def prepare_archive(archive_path, staging_dir, *, allowed_extensions,
                    ensure_capacity=None, reserve=None, outer_name=None, pdf_mode="auto") -> dict:
    """识别外层容器并返回标准文件清单。

    ZIP 直接安全展开；XLSX/XLSM、DOCX 和 PDF 先由 ``container_documents``
    只读提取内嵌附件/媒体到临时标准化 ZIP，再复用同一套路径校验、公司分组、
    预算和摘要逻辑。输出 ``cases``、``excluded``、``duplicates``、``sheet``
    和 ``summary``；每个可导入成员落到 staging，确认后才会进入业务库。
    """
    archive_path = Path(archive_path)
    staging_dir = Path(staging_dir)
    if not archive_path.is_file():
        raise ContainerError("容器上传文件不存在，请重新上传")
    try:
        kind = container_documents.detect_container_kind(archive_path, outer_name=outer_name)
    except container_documents.ContainerDocumentError as error:
        raise ContainerError(str(error)) from None
    if kind == "zip":
        if _contains_nested_zip(archive_path):
            expanded = staging_dir.parent / "expanded-container.zip"
            expanded.unlink(missing_ok=True)
            try:
                nested_count, nested_excluded = _expand_nested_zips(archive_path, expanded, staging_dir)
                result = _prepare_zip_archive(expanded, staging_dir, allowed_extensions=allowed_extensions,
                                               ensure_capacity=ensure_capacity, reserve=reserve)
            finally:
                expanded.unlink(missing_ok=True)
            if nested_count:
                result["warnings"].append(f"已自动展开 {nested_count} 个嵌套 ZIP（最多 1 层）")
            if nested_excluded:
                result["excluded"] = [*nested_excluded, *result.get("excluded", [])]
                result["summary"]["ignored_files"] = len(result["excluded"])
            result["summary"]["warnings"] = len(result["warnings"])
        else:
            result = _prepare_zip_archive(archive_path, staging_dir, allowed_extensions=allowed_extensions,
                                           ensure_capacity=ensure_capacity, reserve=reserve)
        result["container_kind"] = "zip"
        return result
    normalized = staging_dir.parent / "normalized-container.zip"
    normalized.unlink(missing_ok=True)
    try:
        try:
            meta = container_documents.normalize_document_container(
                archive_path, normalized, allowed_extensions=allowed_extensions,
                max_total=MAX_EXPANDED_BYTES, outer_name=outer_name, pdf_mode=pdf_mode)
        except container_documents.ContainerDocumentError as error:
            raise ContainerError(str(error)) from None
        result = _prepare_zip_archive(normalized, staging_dir, allowed_extensions=allowed_extensions,
                                       ensure_capacity=ensure_capacity, reserve=reserve, fixed_group_depth=1)
    finally:
        normalized.unlink(missing_ok=True)
    result["container_kind"] = meta["kind"]
    result["warnings"] = list(dict.fromkeys([*meta.get("warnings", []), *result.get("warnings", [])]))
    result["excluded"] = [*meta.get("excluded", []), *result.get("excluded", [])]
    result["summary"]["ignored_files"] = len(result["excluded"])
    result["summary"]["warnings"] = len(result["warnings"])
    return result


def _prepare_zip_archive(archive_path, staging_dir, *, allowed_extensions,
                         ensure_capacity=None, reserve=None, fixed_group_depth=None) -> dict:
    """安全展开 ZIP 并返回标准清单；供外层 ZIP 和 Office/PDF 标准化 ZIP 复用。"""
    archive_path = Path(archive_path)
    staging_dir = Path(staging_dir)
    if not archive_path.is_file():
        raise ContainerError("容器上传文件不存在，请重新上传")
    if staging_dir.exists():
        for child in staging_dir.iterdir():
            if child.is_dir():
                import shutil
                shutil.rmtree(child)
            else:
                child.unlink()
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        archive = zipfile.ZipFile(archive_path)
    except (zipfile.BadZipFile, OSError):
        raise ContainerError("ZIP 压缩包损坏或不是有效 ZIP 文件") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_CONTAINER_MEMBERS:
            raise ContainerError(f"压缩包成员过多，超过 {MAX_CONTAINER_MEMBERS:,} 项限制")
        if any(not info.is_dir() and info.flag_bits & 0x1 for info in infos):
            raise ContainerError("ZIP 压缩包已加密，请先解密后重新上传")

        entries, excluded, seen_paths = [], [], set()
        for info in infos:
            if info.is_dir():
                continue
            parts, problem = _normalize_member(info)
            if problem:
                raise ContainerError(problem)
            path = "/".join(parts)
            ignored = _ignored_reason(parts)
            if ignored:
                excluded.append({"path": path, "reason": ignored})
                continue
            if path in seen_paths:
                excluded.append({"path": path, "reason": "压缩包内成员路径重复"})
                continue
            seen_paths.add(path)
            name = parts[-1]
            suffix = _safe_suffix(name)
            if suffix in NESTED_SUFFIXES:
                reason = ("嵌套 ZIP 最多展开 1 层，请先解开更深层压缩包" if suffix == ".zip"
                          else "压缩格式暂不支持，请先解包后重新上传")
                excluded.append({"path": path, "reason": reason})
                continue
            if suffix not in allowed_extensions:
                excluded.append({"path": path, "reason": "文件类型不支持"})
                continue
            if (len(name) > 240 or len(path) > 1024
                    or any(ord(char) < 32 or ord(char) == 127 for char in name)):
                excluded.append({"path": path, "reason": "文件名或路径超限"})
                continue
            size = int(info.file_size or 0)
            if size < 0:
                raise ContainerError("ZIP 成员大小无效")
            entries.append({
                "info": info, "parts": parts, "path": path, "name": name,
                "suffix": suffix, "size": size,
            })

        # 根目录 xlsx/xlsm 优先作为「公司地址表」候选；公司目录内的表格按材料处理。
        non_sheet = [item for item in entries if item["suffix"] not in (".xlsx", ".xlsm")]
        marker_depths = [len(marker) for item in non_sheet
                         if (marker := _company_marker_prefix(item["parts"]))]
        if fixed_group_depth:
            fallback_depth = fixed_group_depth
        elif marker_depths:
            fallback_depth = min(marker_depths)
        else:
            depth_counts = defaultdict(int)
            for item in non_sheet:
                depth = len(item["parts"]) - 1
                if depth > 0:
                    depth_counts[depth] += 1
            fallback_depth = max(depth_counts.items(), key=lambda pair: (pair[1], -pair[0]))[0] if depth_counts else 0
        for item in entries:
            item["prefix"] = _prefix_for(item["parts"], fallback_depth)
            item["is_sheet_candidate"] = (not item["prefix"]
                                          and item["suffix"] in (".xlsx", ".xlsm"))
        has_grouped = any(item["prefix"] for item in entries if not item["is_sheet_candidate"])
        root_materials = [item for item in entries if not item["prefix"] and not item["is_sheet_candidate"]]

        groups = defaultdict(list)
        sheet_candidates = []
        warnings = []
        flat_mode = bool(non_sheet and not has_grouped)
        flat_prefixes = {}
        if flat_mode:
            raw_prefixes = {id(item): _flat_name_prefix(item["name"]) for item in non_sheet}
            counts = Counter(prefix.casefold() for prefix in raw_prefixes.values() if prefix)
            canonical = {}
            for prefix in raw_prefixes.values():
                if prefix:
                    canonical.setdefault(prefix.casefold(), prefix)
            for item in non_sheet:
                prefix = raw_prefixes.get(id(item), "")
                if prefix and (counts[prefix.casefold()] >= 2 or COMPANY_HINT.search(prefix)):
                    flat_prefixes[id(item)] = _flat_group_label(canonical[prefix.casefold()])
        flat_named = 0
        flat_pending = 0
        for item in entries:
            if item["is_sheet_candidate"]:
                sheet_candidates.append(item)
                continue
            if not item["prefix"]:
                if flat_mode:
                    named = flat_prefixes.get(id(item), "")
                    if named:
                        item["prefix"] = [named]
                        item["relative_path"] = item["name"]
                        flat_named += 1
                    else:
                        item["prefix"] = ["__flat__"]
                        item["relative_path"] = "/".join(item["parts"])
                        flat_pending += 1
                else:
                    excluded.append({"path": item["path"], "reason": "根目录直属材料未分配到公司"})
                    continue
            else:
                item["relative_path"] = "/".join(item["parts"][len(item["prefix"]):])
            groups["/".join(item["prefix"])].append(item)
        if flat_named:
            warnings.append(
                "压缩包未发现公司目录，已按文件名公司前缀分为 "
                f"{len({key for key in groups if key != '__flat__'})} 组；请确认分组后再导入。")
        if flat_pending:
            warnings.append(
                f"压缩包未发现公司目录，另有 {flat_pending} 份材料未能按公司前缀识别，已归入待确认公司；请确认分组后再导入。")

        total_size = sum(item["size"] for item in entries)
        if total_size > MAX_EXPANDED_BYTES:
            raise ContainerError(
                f"ZIP 解压后总大小超过 {MAX_EXPANDED_BYTES // 1024**3} GiB 限制")
        for item in entries:
            compressed = int(item["info"].compress_size or 0)
            if (item["size"] >= RATIO_MIN_BYTES and compressed > 0
                    and item["size"] / compressed > MAX_COMPRESSION_RATIO):
                raise ContainerError(f"ZIP 成员「{item['path']}」压缩比异常，疑似压缩炸弹")
        if ensure_capacity is not None:
            ensure_capacity(total_size)

        prepared_groups = []
        if len(groups) > 500:
            raise ContainerError("每批最多 500 个公司目录，请拆成新 ZIP 后重新上传")
        total_files = 0
        for key in sorted(groups, key=_sort_key):
            members = sorted(groups[key], key=lambda item: _sort_key(item["relative_path"]))
            total_files += len(members)
            if len(members) > MAX_FILES:
                raise ContainerError(f"公司目录「{_group_name(members[0]['prefix'])}」超过每公司 {MAX_FILES} 份材料")
            company_bytes = sum(item["size"] for item in members)
            if company_bytes > MAX_TOTAL:
                raise ContainerError(
                    f"公司目录「{_group_name(members[0]['prefix'])}」总大小超过 {MAX_TOTAL // 1024**2} MiB 限制")
            prepared_groups.append((key, members))
        if total_files > 20_000:
            raise ContainerError("每批最多 20,000 份材料，请拆成新 ZIP 后重新上传")
        if total_files == 0:
            raise ContainerError("ZIP 内没有可导入的公司材料文件")

        # 解压到按 token 隔离的临时路径，避免 ZIP 内文件名直接参与磁盘路径。
        cases = []
        ready_digests = defaultdict(list)
        problem_count = 0
        for key, members in prepared_groups:
            public_files = []
            prefix = members[0]["prefix"]
            for item in members:
                size, suffix = item["size"], item["suffix"]
                token = uuid.uuid4().hex
                status, error = "ready", None
                digest = None
                if size == 0:
                    status, error = "problem", "空文件（0 字节），待补充资料"
                elif size > _size_limit(suffix):
                    cap = _size_limit(suffix) // 1024**2
                    status, error = "problem", f"文件超过 {cap} MiB 上限，待补充资料"
                else:
                    target = staging_dir / "members" / f"{token}.data"
                    try:
                        digest, _ = _read_member(archive, item, target, reserve=reserve)
                    except ContainerError:
                        raise
                    except Exception:
                        status, error = "problem", "压缩包成员损坏或无法解压"
                if status == "problem":
                    problem_count += 1
                if digest:
                    ready_digests[digest].append(item["path"])
                file_row = {
                    "token": token,
                    "original_name": item["name"],
                    "relative_path": item["relative_path"],
                    "size": size,
                    "status": status,
                    "error": error,
                    "sha256": digest,
                    "mime": recognition.MIME.get(suffix, ""),
                }
                sheet_kind = sorting_attachments.sheet_kind_from_filename(item["name"]) if suffix in IMAGE_SUFFIXES else None
                if sheet_kind:
                    file_row["sheet_kind"] = sheet_kind
                public_files.append(file_row)
            cases.append({
                "folder_key": key,
                "folder_name": "待确认公司" if key == "__flat__" else _group_name(prefix),
                "file_count": len(public_files),
                "total_bytes": sum(item["size"] for item in members),
                "files": public_files,
            })

        # 解析根目录可选的公司地址表；无效候选不阻断材料导入，但留下明确排除原因。
        sheet = None
        valid_sheets = []
        for item in sheet_candidates:
            suffix = item["suffix"]
            if item["size"] == 0:
                excluded.append({"path": item["path"], "reason": "公司地址表为空文件"})
                continue
            if item["size"] > min(MAX_SHEET_BYTES, _size_limit(suffix)):
                excluded.append({"path": item["path"], "reason": "公司地址表超过大小限制"})
                continue
            target = staging_dir / "sheet-candidates" / f"{uuid.uuid4().hex}.data"
            try:
                digest, _ = _read_member(archive, item, target, reserve=reserve)
                raw = target.read_bytes()
                rows = company_sheet.parse(raw)
            except ContainerError:
                raise
            except Exception as error:
                target.unlink(missing_ok=True)
                message = str(error) if isinstance(error, company_sheet.SheetError) else "表格无法读取"
                excluded.append({"path": item["path"], "reason": "不是可解析的公司地址表：" + message})
                continue
            valid_sheets.append((item, target, digest, len(rows)))
        if len(valid_sheets) > 1:
            raise ContainerError("压缩包内有多份可解析的公司地址表，无法确定使用哪一份")
        if valid_sheets:
            item, target, digest, row_count = valid_sheets[0]
            sheet_dir = staging_dir / "sheet"
            sheet_dir.mkdir(parents=True, exist_ok=True)
            final_sheet = sheet_dir / "source.xlsx"
            if target.exists():
                target.replace(final_sheet)
            sheet = {
                "original_name": item["name"],
                "size": item["size"],
                "sha256": digest,
                "rows": row_count,
            }
        elif sheet_candidates:
            warnings.append("根目录下的 xlsx/xlsm 无法解析为公司地址表，已作为排除项列出。")
        if root_materials and has_grouped:
            warnings.append("压缩包根目录直属材料未分配公司，已列入排除项。")

        duplicates = [
            {"sha256": digest, "paths": sorted(paths, key=_sort_key)}
            for digest, paths in ready_digests.items() if len(paths) > 1
        ]
        duplicates.sort(key=lambda item: _sort_key(item["paths"][0]))
        summary = {
            "companies": len(cases),
            "files": sum(case["file_count"] for case in cases),
            "total_bytes": sum(case["total_bytes"] for case in cases),
            "problem_files": problem_count,
            "duplicate_files": sum(len(item["paths"]) - 1 for item in duplicates),
            "ignored_files": len(excluded),
            "has_company_sheet": bool(sheet),
            "sheet_rows": sheet["rows"] if sheet else 0,
            "warnings": len(warnings),
        }
        return {
            "version": 1,
            "cases": cases,
            "excluded": excluded,
            "duplicates": duplicates,
            "sheet": sheet,
            "summary": summary,
            "warnings": warnings,
        }
