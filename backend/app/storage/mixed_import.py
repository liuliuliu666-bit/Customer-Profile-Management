"""本地混合合集归一化：展开压缩包、识别 Excel，并复用 ZIP 容器分组。

入口是 ``prepare_mixed``。浏览器将每个本地文件分片上传后，本模块只处理这些文件
及其相对路径：安全展开 ZIP/TAR/GZ/BZ2/XZ（服务器有 7z 时同时支持 7Z/RAR）、识别
可解析的公司地址表、提取工作簿内嵌材料，再把合成文件树交给
``container_archive.prepare_archive`` 复用路径校验、分组、重复检测和预算。
确认前不写业务档案；无法归属的材料统一进入「待确认公司」供预览处理。
"""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
import bz2
import contextlib
import gzip
import lzma
import re
import shutil
import subprocess
import tarfile
import uuid
import zipfile

from backend.app.services import company_sheet, local_recognition as recognition, sorting_attachments
from backend.app.storage import container_archive
from backend.app.storage.container_archive import (
    ContainerError, MAX_ARCHIVE_BYTES, MAX_CONTAINER_MEMBERS, MAX_EXPANDED_BYTES,
    SYSTEM_NAMES, _check_zip_ratio, _company_marker_prefix, _flat_name_prefix,
    _ignored_reason, _normalize_member,
)
from backend.app.storage.local_case_store import MAX_FILES, MAX_TOTAL

ARCHIVE_SUFFIXES = {".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz"}
SPREADSHEET_SUFFIXES = {".xlsx", ".xlsm"}
PENDING_SENTINEL = "__BOND_PENDING_COMPANY__ LLC"
PENDING_KEY = "__pending__"
PENDING_NAME = "待确认公司"
MAX_NESTED_ARCHIVE_DEPTH = 1
READ_BLOCK = 1024 * 1024


def is_archive_name(name: str) -> bool:
    return archive_kind(name) != ""


def archive_kind(name: str) -> str:
    lower = str(name or "").casefold()
    if lower.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        return "tar"
    suffix = PurePosixPath(lower).suffix
    return {".zip": "zip", ".tar": "tar", ".gz": "gzip", ".bz2": "bzip2",
            ".xz": "xz", ".7z": "7z", ".rar": "rar"}.get(suffix, "")


def _safe_parts(name: str) -> tuple[str, ...]:
    value = str(name or "").replace("\\", "/")
    if "\x00" in value or value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ContainerError("压缩包包含绝对路径或无效字符")
    parts = tuple(part for part in value.split("/") if part not in ("", "."))
    if not parts:
        raise ContainerError("压缩包成员路径为空")
    if any(part == ".." for part in parts):
        raise ContainerError("压缩包包含越界路径（..）")
    return parts


def _member_reason(parts: tuple[str, ...]) -> str:
    if any(part.startswith(".") or part.casefold() in SYSTEM_NAMES for part in parts):
        return "隐藏或系统文件已忽略"
    if len(parts[-1]) > 240 or len("/".join(parts)) > 1024:
        return "文件名或路径超限"
    if any(ord(char) < 32 or ord(char) == 127 for char in parts[-1]):
        return "文件名包含控制字符"
    return ""


class _Budget:
    def __init__(self):
        self.files = 0
        self.bytes = 0

    def add(self, size: int, label: str):
        size = int(size or 0)
        if size < 0:
            raise ContainerError(f"「{label}」声明大小无效")
        if self.files + 1 > MAX_CONTAINER_MEMBERS:
            raise ContainerError(f"压缩包展开后成员过多，超过 {MAX_CONTAINER_MEMBERS:,} 项限制")
        if self.bytes + size > MAX_EXPANDED_BYTES:
            raise ContainerError(f"压缩包展开后总大小超过 {MAX_EXPANDED_BYTES // 1024**3} GiB 限制")
        self.files += 1
        self.bytes += size


def _copy_stream(source, target: Path, budget: _Budget, declared: int | None, label: str):
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with target.open("wb") as sink:
        while True:
            block = source.read(READ_BLOCK)
            if not block:
                break
            written += len(block)
            budget.bytes += len(block)
            if written > MAX_EXPANDED_BYTES or budget.bytes > MAX_EXPANDED_BYTES:
                raise ContainerError(f"压缩包展开后总大小超过 {MAX_EXPANDED_BYTES // 1024**3} GiB 限制")
            if declared is not None and written > declared:
                raise ContainerError(f"「{label}」实际大小超过声明")
            sink.write(block)
    return written


def _temp_target(work_root: Path, parts: tuple[str, ...]) -> Path:
    folder = work_root / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=True)
    suffix = PurePosixPath(parts[-1]).suffix.lower()
    return folder / ("member" + suffix)


def _copy_unbudgeted(source, target: Path, limit: int, label: str):
    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    with target.open("wb") as sink:
        while True:
            block = source.read(READ_BLOCK)
            if not block:
                break
            written += len(block)
            if written > limit:
                raise ContainerError(f"「{label}」超过压缩包大小限制")
            sink.write(block)
    return written


def _collect_zip(path: Path, work_root: Path, budget: _Budget, excluded: list[dict],
                 allowed: set[str], depth: int, label: str):
    records = []
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_CONTAINER_MEMBERS:
                raise ContainerError(f"压缩包成员过多，超过 {MAX_CONTAINER_MEMBERS:,} 项限制")
            if any(not info.is_dir() and info.flag_bits & 0x1 for info in infos):
                raise ContainerError("ZIP 压缩包已加密，请先解密后重新上传")
            for info in infos:
                if info.is_dir():
                    continue
                parts, problem = _normalize_member(info)
                if problem:
                    raise ContainerError(problem)
                member_path = "/".join(parts)
                if _ignored_reason(parts):
                    excluded.append({"path": f"{label} → {member_path}", "reason": "隐藏或系统文件已忽略"})
                    continue
                reason = _member_reason(parts)
                if reason:
                    excluded.append({"path": f"{label} → {member_path}", "reason": reason})
                    continue
                suffix = PurePosixPath(parts[-1]).suffix.lower()
                origin = f"{label} → {member_path}"
                if is_archive_name(parts[-1]):
                    if depth >= MAX_NESTED_ARCHIVE_DEPTH:
                        excluded.append({"path": origin, "reason": "嵌套压缩包超过一层，请先解开更深层压缩包"})
                        continue
                    _check_zip_ratio(info, origin)
                    target = _temp_target(work_root, parts)
                    with archive.open(info) as source:
                        _copy_unbudgeted(source, target, MAX_ARCHIVE_BYTES, origin)
                    nested = _collect_archive(target, archive_kind(parts[-1]), work_root, budget, excluded,
                                              allowed, depth + 1, origin)
                    stem = PurePosixPath(parts[-1]).stem or "嵌套压缩包"
                    for item in nested:
                        item["parts"] = (stem, *item["parts"])
                    records.extend(nested)
                    continue
                if suffix not in allowed:
                    excluded.append({"path": origin, "reason": "文件类型不支持"})
                    continue
                size = int(info.file_size or 0)
                budget.add(size, origin)
                _check_zip_ratio(info, origin)
                target = _temp_target(work_root, parts)
                with archive.open(info) as source:
                    written = _copy_stream(source, target, budget, size, origin)
                if written != size:
                    raise ContainerError(f"「{origin}」解压大小与声明不一致")
                records.append({"parts": parts, "path": target, "origin": origin})
    except ContainerError:
        raise
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError) as error:
        raise ContainerError("ZIP 压缩包损坏或无法读取") from error
    return records


def _collect_tar(path: Path, work_root: Path, budget: _Budget, excluded: list[dict],
                 allowed: set[str], depth: int, label: str):
    records = []
    try:
        with tarfile.open(path, "r:*") as archive:
            for member in archive:
                if member.isdir():
                    continue
                if member.issym() or member.islnk():
                    excluded.append({"path": f"{label} → {member.name}", "reason": "压缩包包含符号链接"})
                    continue
                if not member.isfile():
                    excluded.append({"path": f"{label} → {member.name}", "reason": "压缩包包含特殊文件"})
                    continue
                parts = _safe_parts(member.name)
                member_path = "/".join(parts)
                if _ignored_reason(parts):
                    excluded.append({"path": f"{label} → {member_path}", "reason": "隐藏或系统文件已忽略"})
                    continue
                reason = _member_reason(parts)
                if reason:
                    excluded.append({"path": f"{label} → {member_path}", "reason": reason})
                    continue
                suffix = PurePosixPath(parts[-1]).suffix.lower()
                origin = f"{label} → {member_path}"
                source = archive.extractfile(member)
                if source is None:
                    excluded.append({"path": origin, "reason": "压缩包成员无法读取"})
                    continue
                if is_archive_name(parts[-1]):
                    if depth >= MAX_NESTED_ARCHIVE_DEPTH:
                        excluded.append({"path": origin, "reason": "嵌套压缩包超过一层，请先解开更深层压缩包"})
                        continue
                    target = _temp_target(work_root, parts)
                    with source:
                        _copy_unbudgeted(source, target, MAX_ARCHIVE_BYTES, origin)
                    nested = _collect_archive(target, archive_kind(parts[-1]), work_root, budget, excluded,
                                              allowed, depth + 1, origin)
                    stem = PurePosixPath(parts[-1]).stem or "嵌套压缩包"
                    for item in nested:
                        item["parts"] = (stem, *item["parts"])
                    records.extend(nested)
                    continue
                if suffix not in allowed:
                    excluded.append({"path": origin, "reason": "文件类型不支持"})
                    continue
                size = int(member.size or 0)
                budget.add(size, origin)
                target = _temp_target(work_root, parts)
                with source:
                    written = _copy_stream(source, target, budget, size, origin)
                if written != size:
                    raise ContainerError(f"「{origin}」解压大小与声明不一致")
                records.append({"parts": parts, "path": target, "origin": origin})
    except ContainerError:
        raise
    except (tarfile.TarError, OSError, EOFError) as error:
        raise ContainerError("TAR 压缩包损坏或无法读取") from error
    return records


def _collect_single_compressed(path: Path, kind: str, work_root: Path, budget: _Budget,
                               excluded: list[dict], allowed: set[str], label: str):
    name = PurePosixPath(label).name
    for suffix in (".gz", ".bz2", ".xz"):
        if name.casefold().endswith(suffix):
            name = name[:-len(suffix)]
            break
    parts = _safe_parts(name or "解压文件")
    if _ignored_reason(parts):
        excluded.append({"path": label, "reason": "隐藏或系统文件已忽略"})
        return []
    if PurePosixPath(parts[-1]).suffix.lower() not in allowed and not is_archive_name(parts[-1]):
        excluded.append({"path": label, "reason": "文件类型不支持"})
        return []
    budget.add(0, label)
    target = _temp_target(work_root, parts)
    opener = {"gzip": gzip.open, "bzip2": bz2.open, "xz": lzma.open}[kind]
    try:
        with opener(path, "rb") as source:
            _copy_stream(source, target, budget, None, label)
    except ContainerError:
        raise
    except (OSError, EOFError, lzma.LZMAError) as error:
        raise ContainerError(f"{kind.upper()} 压缩文件损坏或无法读取") from error
    return [{"parts": parts, "path": target, "origin": label}]


def _collect_external(path: Path, kind: str, work_root: Path, budget: _Budget, excluded: list[dict],
                      allowed: set[str], depth: int, label: str):
    tool = next((shutil.which(name) for name in ("7z", "7zz", "7za") if shutil.which(name)), None)
    if not tool:
        raise ContainerError(f"{kind.upper()} 压缩包需要服务器安装 7z 解压组件")
    listing = subprocess.run([tool, "l", "-slt", "-y", str(path)], stdin=subprocess.DEVNULL,
                             text=True, capture_output=True, timeout=120, check=False)
    if listing.returncode != 0:
        raise ContainerError(f"{kind.upper()} 压缩包损坏、已加密或无法读取")
    listed_total = 0
    for line in listing.stdout.splitlines():
        if line.startswith("Size = "):
            with contextlib.suppress(ValueError):
                listed_total += int(line[7:].strip())
    if listed_total > MAX_EXPANDED_BYTES:
        raise ContainerError(f"压缩包展开后总大小超过 {MAX_EXPANDED_BYTES // 1024**3} GiB 限制")
    out_dir = work_root / ("external-" + uuid.uuid4().hex)
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted = subprocess.run([tool, "x", "-y", f"-o{out_dir}", str(path)], stdin=subprocess.DEVNULL,
                               text=True, capture_output=True, timeout=180, check=False)
    if extracted.returncode != 0:
        raise ContainerError(f"{kind.upper()} 压缩包损坏、已加密或无法解压")
    records = []
    for current in sorted(out_dir.rglob("*")):
        if current.is_dir():
            if current.is_symlink():
                raise ContainerError(f"{kind.upper()} 压缩包包含符号链接")
            continue
        if current.is_symlink():
            raise ContainerError(f"{kind.upper()} 压缩包包含符号链接")
        relative = current.relative_to(out_dir).as_posix()
        parts = _safe_parts(relative)
        if _ignored_reason(parts):
            excluded.append({"path": f"{label} → {'/'.join(parts)}", "reason": "隐藏或系统文件已忽略"})
            continue
        reason = _member_reason(parts)
        if reason:
            excluded.append({"path": f"{label} → {'/'.join(parts)}", "reason": reason})
            continue
        origin = f"{label} → {'/'.join(parts)}"
        suffix = PurePosixPath(parts[-1]).suffix.lower()
        if is_archive_name(parts[-1]):
            if depth >= MAX_NESTED_ARCHIVE_DEPTH:
                excluded.append({"path": origin, "reason": "嵌套压缩包超过一层，请先解开更深层压缩包"})
                continue
            nested = _collect_archive(current, archive_kind(parts[-1]), work_root, budget, excluded,
                                      allowed, depth + 1, origin)
            stem = PurePosixPath(parts[-1]).stem or "嵌套压缩包"
            for item in nested:
                item["parts"] = (stem, *item["parts"])
            records.extend(nested)
            continue
        if suffix not in allowed:
            excluded.append({"path": origin, "reason": "文件类型不支持"})
            continue
        size = current.stat().st_size
        budget.add(size, origin)
        records.append({"parts": parts, "path": current, "origin": origin})
    return records


def _collect_archive(path: Path, kind: str, work_root: Path, budget: _Budget, excluded: list[dict],
                     allowed: set[str], depth: int, label: str):
    if kind == "zip":
        return _collect_zip(path, work_root, budget, excluded, allowed, depth, label)
    if kind == "tar":
        return _collect_tar(path, work_root, budget, excluded, allowed, depth, label)
    if kind in ("gzip", "bzip2", "xz"):
        return _collect_single_compressed(path, kind, work_root, budget, excluded, allowed, label)
    if kind in ("7z", "rar"):
        return _collect_external(path, kind, work_root, budget, excluded, allowed, depth, label)
    raise ContainerError("压缩格式暂不支持")


def _unique_path(target: PurePosixPath, seen: set[str]) -> PurePosixPath:
    candidate = target.as_posix().strip("/")
    if candidate not in seen:
        seen.add(candidate)
        return PurePosixPath(candidate)
    stem, suffix = PurePosixPath(candidate).stem, PurePosixPath(candidate).suffix
    parent = PurePosixPath(candidate).parent
    for index in range(2, 100000):
        value = (parent / f"{stem} ({index}){suffix}").as_posix()
        if value not in seen:
            seen.add(value)
            return PurePosixPath(value)
    raise ContainerError("目录中存在过多同名文件")


def _archive_base(relative_path: PurePosixPath, members: list[dict], archive_name: str) -> PurePosixPath:
    parent = relative_path.parent
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', "_", PurePosixPath(archive_name).stem).strip(" .")[:100] or "压缩包"
    # 压缩包本身位于已识别公司目录内时，解出的内容自然归属外层公司。
    if _inside_company_path(relative_path):
        return parent / stem
    # 压缩包名本身或包内一层目录能识别公司时，保留归档名作为来源目录。
    if container_archive.COMPANY_HINT.search(stem):
        return parent / stem
    for item in members:
        dirs = item["parts"][:-1]
        if any(container_archive.COMPANY_HINT.search(part) for part in dirs[:2]):
            return parent / stem
        if item["parts"] and _flat_name_prefix(item["parts"][-1]) and container_archive.COMPANY_HINT.search(
                _flat_name_prefix(item["parts"][-1])):
            return parent / stem
    return parent / PENDING_SENTINEL / stem


def _inside_company_path(relative_path: PurePosixPath) -> bool:
    dirs = list(relative_path.parts[:-1])
    if any(container_archive.COMPANY_HINT.search(part) for part in dirs):
        return True
    # 根目录下的月份/日期层不属于公司；其余中间目录按公司目录处理。
    for part in dirs[1:]:
        if re.fullmatch(r"(?:20\d{6}|\d{1,2}[.\-_]\d{1,2})", part):
            continue
        return True
    return False


def _origin_for(case: dict, file: dict, origin_map: dict[str, str]) -> str:
    key = case.get("folder_key", "")
    relative = file.get("relative_path", "")
    if key and key != "__flat__":
        direct = f"{key}/{relative}"
        if direct in origin_map:
            return origin_map[direct]
    if relative in origin_map:
        return origin_map[relative]
    matches = [origin for path, origin in origin_map.items()
               if path == relative or path.endswith("/" + relative)]
    return matches[0] if len(matches) == 1 else (matches[0] if matches else relative)


def _material_file(token_value: str, original_name: str, relative_path: str, size: int,
                   digest: str | None, suffix: str, origin_path: str, *, status: str = "ready",
                   error: str | None = None, source_path: Path | None = None):
    row = {
        "token": token_value, "original_name": original_name, "relative_path": relative_path,
        "size": size, "status": status, "error": error, "sha256": digest,
        "mime": recognition.MIME.get(suffix, ""), "origin_path": origin_path,
    }
    if status == "ready":
        kind = sorting_attachments.sheet_kind_from_filename(original_name) if suffix in container_archive.IMAGE_SUFFIXES else None
        if kind:
            row["sheet_kind"] = kind
    return row


def _spreadsheet_score(relative_path: PurePosixPath, rows: list) -> int:
    score = len(rows) * 20 + sum(len(getattr(row, "images", {})) for row in rows) * 8
    stem = relative_path.stem
    if re.search(r"地址|公司|客户|名单|列表|表格|list|sheet", stem, re.I):
        score += 40
    return score - len(relative_path.parts)


def _process_workbook(spec: dict, *, staging_dir: Path, work_root: Path, allowed: set[str],
                      pending_files: list[dict], extra_cases: list[dict], warnings: list[str],
                      excluded: list[dict], ensure_capacity=None):
    relative = PurePosixPath(spec["relative_path"])
    origin = spec["origin"]
    inside = _inside_company_path(relative)
    sub_staging = work_root / ("xlsx-" + uuid.uuid4().hex)
    extracted = False
    try:
        preview = container_archive.prepare_archive(
            spec["path"], sub_staging, allowed_extensions=allowed,
            ensure_capacity=ensure_capacity, outer_name=relative.name, pdf_mode="auto")
        for issue in preview.get("excluded", []):
            excluded.append({"path": f"{origin} → {issue['path']}", "reason": issue["reason"]})
        for case in preview.get("cases", []):
            group_name = str(case.get("folder_name") or "待确认公司").strip() or "待确认公司"
            files = []
            for file in case.get("files", []):
                if file.get("status") == "problem":
                    continue
                source = sub_staging / "members" / f"{file['token']}.data"
                if not source.is_file():
                    continue
                file_origin = f"{origin} → {group_name}/{file.get('relative_path') or file.get('original_name')}"
                if inside:
                    fallback = relative.parent / (relative.stem or "表格") / file["original_name"]
                    pending_files.append({"path": fallback, "source": source, "origin": file_origin,
                                          "kind": "spreadsheet"})
                else:
                    files.append({
                        "original_name": file["original_name"],
                        "relative_path": file.get("relative_path") or file["original_name"],
                        "size": int(file.get("size") or 0),
                        "status": "ready",
                        "error": None,
                        "sha256": file.get("sha256") or "",
                        "mime": file.get("mime") or recognition.MIME.get(
                            PurePosixPath(file["original_name"]).suffix.lower(), ""),
                        "sheet_kind": file.get("sheet_kind"),
                        "origin_path": file_origin,
                        "source_path": source,
                    })
            if files:
                extra_cases.append({"folder_key": "xlsx:" + uuid.uuid4().hex[:12],
                                    "folder_name": group_name, "files": files})
                extracted = True
    except ContainerError:
        pass

    # 工作簿本身也是原始证据；xlsm 不直接作为材料保留，避免宏文件进入普通材料库。
    if relative.suffix.lower() == ".xlsm" and not inside:
        if not extracted:
            excluded.append({"path": origin, "reason": "XLSM 未识别为公司地址表，且没有可提取的内嵌材料"})
        return
    target = relative if inside else relative.parent / PENDING_SENTINEL / relative.name
    pending_files.append({"path": target, "source": spec["path"], "origin": origin, "kind": "spreadsheet"})


def _write_combined_zip(items: list[dict], destination: Path):
    seen = set()
    origin_map = {}
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_STORED, allowZip64=True) as archive:
        for item in items:
            raw = item["path"].as_posix() if isinstance(item["path"], PurePosixPath) else str(item["path"]).replace("\\", "/")
            target = _unique_path(PurePosixPath(raw.strip("/")), seen)
            info = zipfile.ZipInfo(target.as_posix(), date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o100644 << 16
            with Path(item["source"]).open("rb") as source, archive.open(info, "w") as sink:
                shutil.copyfileobj(source, sink, READ_BLOCK)
            origin_map[target.as_posix()] = item.get("origin") or target.as_posix()
    return origin_map


def _is_pending_case(case: dict) -> bool:
    return (PENDING_SENTINEL in str(case.get("folder_key", ""))
            or case.get("folder_key") in ("__flat__", PENDING_KEY)
            or str(case.get("folder_name", "")).strip() == PENDING_NAME)


def prepare_mixed(entries: list[dict], staging_dir, *, allowed_extensions: set[str],
                  ensure_capacity=None, reserve=None) -> dict:
    """归一化混合输入并返回与容器一致的预览结构。

    ``entries`` 每项包含 ``relative_path``、``original_name``、``size``、``status``、
    ``path``（已合并的本地分片文件）。返回的 ``cases`` 中每个文件都有 ``origin_path``，
    其内容落在 ``staging_dir/members/<token>.data``；地址表落在
    ``staging_dir/sheet/source.xlsx``，由调用方继续执行现有表格解析和 OCR 复核。
    """
    staging_dir = Path(staging_dir)
    if staging_dir.exists():
        shutil.rmtree(staging_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    work_root = staging_dir.parent / ("mixed-work-" + uuid.uuid4().hex)
    work_root.mkdir(parents=True, exist_ok=True)
    combined = staging_dir.parent / ("mixed-input-" + uuid.uuid4().hex + ".zip")
    pending_files, spreadsheet_specs, extra_cases, warnings, excluded = [], [], [], [], []
    counts = {"archives": 0, "spreadsheets": 0, "files": 0}
    budget = _Budget()
    try:
        for entry in entries:
            parts = _safe_parts(entry.get("relative_path") or entry.get("original_name") or "")
            relative = PurePosixPath(*parts)
            if entry.get("status") == "problem":
                excluded.append({"path": relative.as_posix(), "reason": entry.get("error") or "文件待补充"})
                continue
            source = Path(entry.get("path") or "")
            if not source.is_file():
                excluded.append({"path": relative.as_posix(), "reason": "上传文件已缺失，请重新上传"})
                continue
            if is_archive_name(relative.name):
                counts["archives"] += 1
                try:
                    members = _collect_archive(source, archive_kind(relative.name), work_root, budget,
                                               excluded, allowed_extensions, 0, relative.as_posix())
                except ContainerError as error:
                    excluded.append({"path": relative.as_posix(), "reason": str(error)})
                    continue
                base = _archive_base(relative, members, relative.name)
                for member in members:
                    target = base.joinpath(*member["parts"])
                    if PurePosixPath(member["parts"][-1]).suffix.lower() in SPREADSHEET_SUFFIXES:
                        spreadsheet_specs.append({"relative_path": target, "path": member["path"],
                                                  "origin": member["origin"]})
                    else:
                        pending_files.append({"path": target, "source": member["path"],
                                              "origin": member["origin"], "kind": "archive"})
                continue
            if relative.suffix.lower() in SPREADSHEET_SUFFIXES:
                counts["spreadsheets"] += 1
                spreadsheet_specs.append({"relative_path": relative, "path": source, "origin": relative.as_posix()})
                continue
            counts["files"] += 1
            pending_files.append({"path": relative, "source": source, "origin": relative.as_posix(), "kind": "file"})

        candidates, others = [], []
        for spec in spreadsheet_specs:
            relative = PurePosixPath(spec["relative_path"])
            rows = None
            if not _inside_company_path(relative):
                try:
                    rows = company_sheet.parse(Path(spec["path"]).read_bytes())
                except Exception:
                    rows = None
            if rows:
                candidates.append({**spec, "rows": rows, "score": _spreadsheet_score(relative, rows)})
            else:
                others.append(spec)
        primary = max(candidates, key=lambda item: (item["score"], -len(PurePosixPath(item["relative_path"]).parts))) if candidates else None
        sheet_meta = None
        sheet_source = None
        if primary:
            sheet_source = work_root / "sheet-source.xlsx"
            shutil.copy2(primary["path"], sheet_source)
            sheet_meta = {
                "original_name": PurePosixPath(primary["relative_path"]).name,
                "origin_path": primary["origin"],
                "size": int(Path(sheet_source).stat().st_size),
                "sha256": sha256(Path(sheet_source).read_bytes()).hexdigest(),
                "rows": 0,
            }
            for extra in candidates:
                if extra is primary:
                    continue
                warnings.append(f"检测到多份可解析的公司地址表，已自动选用「{sheet_meta['original_name']}」；"
                                f"其余表格「{PurePosixPath(extra['relative_path']).name}」保留为材料供预览确认。")
                others.append(extra)
        for spec in others:
            _process_workbook(spec, staging_dir=staging_dir, work_root=work_root,
                              allowed=allowed_extensions, pending_files=pending_files,
                              extra_cases=extra_cases, warnings=warnings, excluded=excluded,
                              ensure_capacity=ensure_capacity)

        if not pending_files:
            raise ContainerError("混合合集没有可导入的公司材料文件")
        origin_map = _write_combined_zip(pending_files, combined)
        preview = container_archive.prepare_archive(
            combined, staging_dir, allowed_extensions=allowed_extensions,
            ensure_capacity=ensure_capacity, reserve=reserve)

        pending_out, cases = [], []
        for case in preview.get("cases", []):
            files = []
            for file in case.get("files", []):
                row = dict(file)
                row["origin_path"] = _origin_for(case, file, origin_map)
                files.append(row)
            if _is_pending_case(case):
                pending_out.extend(files)
            else:
                case = dict(case)
                case["files"] = files
                case["file_count"] = len(files)
                case["total_bytes"] = sum(int(item.get("size") or 0) for item in files)
                cases.append(case)

        remaining_excluded = []
        with zipfile.ZipFile(combined) as combined_zip:
            for issue in preview.get("excluded", []):
                if issue.get("reason") != "根目录直属材料未分配到公司":
                    remaining_excluded.append(issue)
                    continue
                path = issue.get("path")
                try:
                    info = combined_zip.getinfo(path)
                except KeyError:
                    remaining_excluded.append(issue)
                    continue
                name = PurePosixPath(path).name
                suffix = PurePosixPath(name).suffix.lower()
                size = int(info.file_size or 0)
                token_value = uuid.uuid4().hex
                if size == 0:
                    pending_out.append(_material_file(token_value, name, path, size, None, suffix,
                                                      origin_map.get(path, path), status="problem",
                                                      error="空文件（0 字节），待补充资料"))
                    continue
                if size > container_archive._size_limit(suffix):
                    cap = container_archive._size_limit(suffix) // 1024**2
                    pending_out.append(_material_file(token_value, name, path, size, None, suffix,
                                                      origin_map.get(path, path), status="problem",
                                                      error=f"文件超过 {cap} MiB 上限，待补充资料"))
                    continue
                if ensure_capacity:
                    ensure_capacity(size)
                target = staging_dir / "members" / f"{token_value}.data"
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = sha256()
                with combined_zip.open(info) as source, target.open("wb") as sink:
                    while True:
                        block = source.read(READ_BLOCK)
                        if not block:
                            break
                        digest.update(block)
                        sink.write(block)
                if reserve:
                    reserve(size)
                pending_out.append(_material_file(token_value, name, path, size, digest.hexdigest(), suffix,
                                                  origin_map.get(path, path)))

        for spec in extra_cases:
            files = []
            for item in spec["files"]:
                source_path = Path(item["source_path"])
                if not source_path.is_file():
                    continue
                token_value = uuid.uuid4().hex
                size = source_path.stat().st_size
                if ensure_capacity:
                    ensure_capacity(size)
                target = staging_dir / "members" / f"{token_value}.data"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_path, target)
                digest = sha256(target.read_bytes()).hexdigest()
                if reserve:
                    reserve(size)
                files.append(_material_file(token_value, item["original_name"], item["relative_path"],
                                            size, digest, PurePosixPath(item["original_name"]).suffix.lower(),
                                            item["origin_path"]))
            if not files:
                continue
            if spec["folder_name"] == PENDING_NAME or PENDING_SENTINEL in spec["folder_name"]:
                pending_out.extend(files)
            else:
                cases.append({"folder_key": spec["folder_key"], "folder_name": spec["folder_name"],
                              "file_count": len(files), "total_bytes": sum(item["size"] for item in files),
                              "files": files})

        if pending_out:
            cases.append({"folder_key": PENDING_KEY, "folder_name": PENDING_NAME,
                          "file_count": len(pending_out), "total_bytes": sum(item["size"] for item in pending_out),
                          "files": pending_out})

        cases.sort(key=lambda item: (item["folder_name"] == PENDING_NAME,
                                     str(item["folder_name"]).casefold(), str(item["folder_key"])))
        by_name = defaultdict(list)
        for case in cases:
            if case["folder_name"] != PENDING_NAME:
                by_name[case["folder_name"].strip().casefold()].append(case["folder_name"])
        for name, values in by_name.items():
            if len(values) > 1:
                warnings.append(f"检测到 {len(values)} 个同名公司分组「{values[0]}」，可在预览中合并或改名。")

        digests = defaultdict(list)
        for case in cases:
            for file in case["files"]:
                if file.get("sha256") and file.get("status") == "ready":
                    digests[file["sha256"]].append(f"{case['folder_name']}/{file['relative_path']}")
        duplicates = [{"sha256": digest, "paths": sorted(paths)}
                      for digest, paths in digests.items() if len(paths) > 1]
        duplicates.sort(key=lambda item: item["paths"][0].casefold())

        if sheet_source and sheet_source.is_file():
            sheet_dir = staging_dir / "sheet"
            sheet_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sheet_source, sheet_dir / "source.xlsx")

        problem_files = sum(1 for case in cases for file in case["files"] if file.get("status") == "problem")
        summary = dict(preview.get("summary") or {})
        summary.update({
            "companies": len(cases),
            "files": sum(case["file_count"] for case in cases),
            "total_bytes": sum(case["total_bytes"] for case in cases),
            "problem_files": problem_files,
            "duplicate_files": sum(len(item["paths"]) - 1 for item in duplicates),
            "ignored_files": len(excluded) + len(remaining_excluded),
            "has_company_sheet": bool(sheet_meta),
            "sheet_rows": 0,
            "warnings": len(warnings),
            "inputs": counts,
        })
        return {
            "version": 1, "container_kind": "mixed", "cases": cases,
            "excluded": [*excluded, *remaining_excluded], "duplicates": duplicates,
            "sheet": sheet_meta, "summary": summary, "warnings": warnings,
        }
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(work_root)
        with contextlib.suppress(OSError):
            combined.unlink(missing_ok=True)
