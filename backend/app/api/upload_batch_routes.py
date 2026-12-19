"""批量入档接口。复用隔离服务的 Cookie 会话、同源写入校验和批次归属。

路径为 /api/upload-batches[/{batch}[/files/{file}[/chunks/{index}|/complete|/skip]
|/sheet[/chunks/{index}|/complete]|/cases/{group}/finalize|/cancel]]]，与前端合成
mock 的协议一致；分片 PUT 校验 X-Chunk-SHA256，终结返回单档建档结果。
「公司地址表」与材料目录同批上传：表格解析完成后 finalize 才允许建档。
ZIP 单文件容器走 /containers 分片上传、解析预览、确认导入三个阶段；确认后
复用同一套 upload_groups / upload_files 和 finalize 链路。
归属与配额由存储层统一裁决。
"""
import re

from backend.app.storage.local_case_store import ApiError
from backend.app.storage.upload_batches import CHUNK_SIZE

PATH = re.compile(r"/api/upload-batches(?:/([a-f0-9]{32})"
                  r"(?:/files/([a-f0-9]{32})(?:/chunks/(\d{1,9})|/complete|/skip)?"
                  r"|/sheet(?:/chunks/(\d{1,9})|/complete)?"
                  r"|/cases/([a-f0-9]{32})/finalize|/cancel|/delete)?)?")
CONTAINER_PATH = re.compile(
    r"/api/upload-batches/containers(?:/([a-f0-9]{32})"
    r"(?:/chunks/(\d{1,9})|/(complete|confirm|preview|cancel|delete))?)?")
MIXED_PATH = re.compile(
    r"/api/upload-batches/mixed(?:/([a-f0-9]{32})"
    r"(?:/entries/([a-f0-9]{32})(?:/chunks/(\d{1,9}))?"
    r"|/(complete|preview|confirm|cancel|delete))?)?")


def dispatch(handler, batches, path, query, user):
    method = handler.command
    if path == "/api/upload-batches":
        if method == "GET":
            active_only = query.get("active_only", "true") != "false"
            limit = max(1, min(100, int(query.get("limit", 20))))
            return handler.json(batches.list(user, active_only, limit))
        if method == "POST":
            return handler.json({"batch": batches.create(user, handler.read_json(8 * 1024**2))}, 201)
        raise ApiError(404, "批量上传入口不存在")
    if path == "/api/upload-batches/delete" and method == "POST":
        return handler.json(batches.delete_many(handler.read_json(64 * 1024).get("tokens", []), user))
    if path == "/api/upload-batches/mixed":
        if method == "GET":
            active_only = query.get("active_only", "true") != "false"
            limit = max(1, min(100, int(query.get("limit", 20))))
            return handler.json(batches.list_mixed(user, active_only, limit))
        if method == "POST":
            return handler.json({"mixed": batches.create_mixed(user, handler.read_json(8 * 1024**2))}, 201)
        raise ApiError(404, "混合合集上传入口不存在")
    mixed_match = MIXED_PATH.fullmatch(path)
    if mixed_match:
        mixed_token, entry_token, chunk_index, action = mixed_match.groups()
        if mixed_token is None:
            raise ApiError(404, "混合合集上传入口不存在")
        if chunk_index is not None and method == "PUT":
            if entry_token is None:
                raise ApiError(404, "混合合集文件不存在")
            data = handler.body(CHUNK_SIZE + 1024)
            return handler.json(batches.put_mixed_chunk(
                mixed_token, entry_token, int(chunk_index), data,
                handler.headers.get("X-Chunk-SHA256"), user))
        if entry_token is not None and method == "GET":
            return handler.json({"entry": batches.get_mixed_entry(mixed_token, entry_token, user)})
        if action == "complete" and method == "POST":
            return handler.json(batches.complete_mixed(mixed_token, user))
        if action == "preview" and method == "PUT":
            return handler.json(batches.update_mixed_preview(
                mixed_token, handler.read_json(32 * 1024 * 1024), user))
        if action == "confirm" and method == "POST":
            return handler.json({"batch": batches.confirm_mixed(mixed_token, user)})
        if action == "cancel" and method == "POST":
            return handler.json(batches.cancel_mixed(mixed_token, user))
        if action == "delete" and method == "POST":
            return handler.json(batches.delete_mixed(mixed_token, user))
        if method == "GET":
            return handler.json({"mixed": batches.get_mixed(mixed_token, user)})
        raise ApiError(404, "混合合集操作不存在")
    if path == "/api/upload-batches/containers":
        if method == "GET":
            active_only = query.get("active_only", "true") != "false"
            limit = max(1, min(100, int(query.get("limit", 20))))
            return handler.json(batches.list_containers(user, active_only, limit))
        if method == "POST":
            return handler.json({"container": batches.create_container(user, handler.read_json(64 * 1024))}, 201)
        raise ApiError(404, "容器上传入口不存在")
    container_match = CONTAINER_PATH.fullmatch(path)
    if container_match:
        container_token, chunk_index, action = container_match.groups()
        if container_token is None:
            raise ApiError(404, "容器上传入口不存在")
        if chunk_index is not None and method == "PUT":
            data = handler.body(CHUNK_SIZE + 1024)
            return handler.json(batches.put_container_chunk(
                container_token, int(chunk_index), data, handler.headers.get("X-Chunk-SHA256"), user))
        if action == "complete" and method == "POST":
            return handler.json(batches.complete_container(container_token, user))
        if action == "preview" and method == "PUT":
            return handler.json({"container": batches.update_container_preview(
                container_token, handler.read_json(64 * 1024), user)})
        if action == "confirm" and method == "POST":
            return handler.json({"batch": batches.confirm_container(container_token, user)})
        if action == "cancel" and method == "POST":
            return handler.json({"container": batches.cancel_container(container_token, user)})
        if action == "delete" and method == "POST":
            return handler.json(batches.delete_container(container_token, user))
        if method == "GET":
            return handler.json({"container": batches.get_container(container_token, user)})
        raise ApiError(404, "容器操作不存在")
    match = PATH.fullmatch(path)
    if not match:
        raise ApiError(404, "批量上传入口不存在")
    batch_token, file_token, chunk_index, sheet_chunk_index, group_token = match.groups()
    if sheet_chunk_index is not None and method == "PUT":
        data = handler.body(CHUNK_SIZE + 1024)
        return handler.json(batches.put_sheet_chunk(batch_token, int(sheet_chunk_index), data,
                                                    handler.headers.get("X-Chunk-SHA256"), user))
    if path.endswith("/sheet/complete") and method == "POST":
        return handler.json(batches.complete_sheet(batch_token, user))
    if path.endswith("/sheet") and method == "GET":
        return handler.json({"sheet": batches.sheet_state(batch_token, user)})
    if file_token:
        if chunk_index is not None and method == "PUT":
            data = handler.body(CHUNK_SIZE + 1024)
            return handler.json(batches.put_chunk(batch_token, file_token, int(chunk_index), data,
                                                 handler.headers.get("X-Chunk-SHA256"), user))
        if path.endswith("/complete") and method == "POST":
            return handler.json(batches.complete(batch_token, file_token, user))
        if path.endswith("/skip") and method == "POST":
            return handler.json(batches.skip(batch_token, file_token, handler.read_json(4096).get("reason"), user))
        if method == "GET":
            return handler.json(batches.file_state(batch_token, file_token, user))
        raise ApiError(404, "上传文件操作不存在")
    if group_token and method == "POST":
        return handler.json(batches.finalize(batch_token, group_token, user))
    if path.endswith("/cancel") and method == "POST":
        return handler.json({"batch": batches.cancel(batch_token, user)})
    if path.endswith("/delete") and method == "POST":
        return handler.json(batches.delete(batch_token, user))
    if method == "GET":
        return handler.json({"batch": batches.get(batch_token, user, query.get("include_files") != "false")})
    raise ApiError(404, "批量上传操作不存在")
