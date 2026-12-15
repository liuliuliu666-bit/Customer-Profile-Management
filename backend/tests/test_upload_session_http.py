"""用回环 HTTP 验证上传拒绝能送达，以及接收过程中失效的会话不能写库。"""
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest import TestCase

from backend.app.api.local_case_api import Handler, MAX_BODY
from backend.app.storage.local_case_store import Store


class UploadSessionHTTP(TestCase):
    def test_upload_errors_deliver_status_and_expiry_before_write(self):
        entered = Event()

        class TestHandler(Handler):
            def body(self, limit):
                entered.set()
                return super().body(limit)

        with TemporaryDirectory() as temp:
            store = Store(Path(temp))
            store.add_account("tester", "synth-upload123")
            user, token = store.login("tester", "synth-upload123")
            with ThreadingHTTPServer(("127.0.0.1", 0), TestHandler) as server:
                server.store = store
                server.cookie_name = "test"
                server.csrf_cookie_name = "csrf"
                server.frontend_origin = "http://127.0.0.1:5184"
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    path = "/api/cases"
                    body = (b'--test-boundary\r\nContent-Disposition: form-data; name="case_type"\r\n\r\nclient\r\n'
                            b'--test-boundary\r\nContent-Disposition: form-data; name="files"; filename="test.txt"\r\n\r\n'
                            + b"synthetic " * 50_000 + b"\r\n--test-boundary--\r\n")
                    headers = {"Origin": server.frontend_origin,
                               "Content-Type": "multipart/form-data; boundary=test-boundary"}
                    csrf_headers = {"X-CSRF-Token": "csrf-token", "Cookie": "csrf=csrf-token"}

                    def connect():
                        connection = HTTPConnection(*server.server_address, timeout=5)
                        self.addCleanup(connection.close)
                        return connection

                    conn = connect()
                    conn.request("POST", path, body, headers)
                    response = conn.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()

                    conn = connect()
                    conn.request("POST", path, b"x", {**headers, **csrf_headers, "Cookie": "test=" + token + "; csrf=csrf-token",
                                                       "Content-Length": str(MAX_BODY + 1)})
                    response = conn.getresponse()
                    self.assertEqual(response.status, 413)
                    response.read()
                    entered.clear()

                    conn = connect()
                    conn.putrequest("POST", path)
                    for key, value in {**headers, **csrf_headers, "Cookie": "test=" + token + "; csrf=csrf-token",
                                       "Content-Length": str(len(body))}.items():
                        conn.putheader(key, value)
                    conn.endheaders(body[:32])
                    self.assertTrue(entered.wait(3))
                    store.logout(token)
                    conn.send(body[32:])
                    response = conn.getresponse()
                    self.assertEqual(response.status, 401)
                    response.read()
                    self.assertEqual(store.list_cases(user, {})["total"], 0)

                    _, fresh = store.login("tester", "synth-upload123")
                    conn = connect()
                    conn.request("POST", path, body, {**headers, **csrf_headers, "Cookie": "test=" + fresh + "; csrf=csrf-token"})
                    response = conn.getresponse()
                    self.assertEqual(response.status, 201)
                    response.read()
                    self.assertEqual(store.list_cases(user, {})["total"], 1)
                finally:
                    server.shutdown()
                    thread.join()
