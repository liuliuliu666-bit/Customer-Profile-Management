"""Windows BOND 街景隧道入口。只转发已认证的 Google HTTPS，密钥放在脚本旁的私有目录。"""
import asyncio
import base64
import hmac
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
ALLOWED = re.compile(rb"(?:[a-z0-9-]+\.)*(?:google\.com|googleapis\.com|gstatic\.com|googleusercontent\.com|ggpht\.com)")


def destination(line):
    """严格解析 CONNECT，重建上游请求，避免传递本机认证信息或任意目的地。"""
    match = re.fullmatch(rb"CONNECT ([a-z0-9.-]+):443 HTTP/1\.[01]", line)
    if match and ALLOWED.fullmatch(match[1]):
        return match[1]


async def pump(reader, writer):
    while data := await reader.read(65536):
        writer.write(data)
        await writer.drain()


async def handle(reader, writer, expected):
    """仅允许回环入站，TLS 字节原样转发，不记录查询、地址或令牌。"""
    upstream = None
    tasks = []
    try:
        headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 12)
        line, *fields = headers.split(b"\r\n")
        host = destination(line)
        if not host:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n\r\n")
            return
        if not any(hmac.compare_digest(field.partition(b":")[2].strip(), expected)
                   for field in fields if field.lower().startswith(b"proxy-authorization:")):
            writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="maps"\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
            return
        remote, upstream = await asyncio.wait_for(asyncio.open_connection(HOST, 7890), 5)
        upstream.write(b"CONNECT " + host + b":443 HTTP/1.1\r\nHost: " + host + b":443\r\n\r\n")
        reply = await asyncio.wait_for(remote.readuntil(b"\r\n\r\n"), 15)
        if reply.split(b" ")[1] != b"200":
            return
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        tasks = [asyncio.create_task(pump(reader, upstream)), asyncio.create_task(pump(remote, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        if upstream:
            upstream.close()


async def main():
    """SSH 保活检测断线后重连。端口被占用时失败退出该次连接，不接管已有监听。"""
    token = (ROOT / "token").read_bytes().strip()
    if len(token) < 32:
        raise ValueError("missing tunnel token")
    auth = b"Basic " + base64.b64encode(b"maps:" + token)
    ssh = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe"
    async with await asyncio.start_server(lambda r, w: handle(r, w, auth), HOST, 18974):
        while True:
            proc = await asyncio.create_subprocess_exec(
                str(ssh), "-F", "none", "-NT", "-i", str(ROOT / "id_maps"),
                "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=10",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                "-R", "127.0.0.1:18973:127.0.0.1:18974", sys.argv[1],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            (ROOT / "status").write_text(f"{os.getpid()} {proc.pid} {int(time.time())}")
            await proc.wait()
            await asyncio.sleep(10)


if __name__ == "__main__":
    asyncio.run(main())
