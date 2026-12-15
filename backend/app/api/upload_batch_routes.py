"""批量入档接口。复用隔离服务的 Cookie 会话、同源写入校验和批次归属。

路径为 /api/upload-batches[/{batch}[/files/{file}[/chunks/{index}|/complete|/skip]
|/sheet[/chunks/{index}|/complete]|/cases/{group}/finalize|/cancel]]]，与前端合成
mock 的协议一致；分片 PUT 校验 X-Chunk-SHA256，终结返回单档建档结果。
「公司地址表」与材料目录同批上传：表格解析完成后 finalize 才允许建档。
归属与配额由存储层统一裁决。
"""
import re

from backend.app.storage.local_case_store import ApiError
from backend.app.storage.upload_batches import CHUNK_SIZE

PATH = re.compile(r"/api/upload-batches(?:/([a-f0-9]{32})"
                  r"(?:/files/([a-f0-9]{32})(?:/chunks/(\d{1,9})|/complete|/skip)?"
                  r"|/sheet(?:/chunks/(\d{1,9})|/complete)?"
                  r"|/cases/([a-f0-9]{32})/finalize|/cancel|/delete)?)?")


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
