import hashlib
import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote

from moments import icloud, transfer
from moments.library import Catalog, Control
from tests.sample import still


class TestTransfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.recv = self.root / "incoming"
        self.lib_src = self.root / "existing"
        self.recv.mkdir()
        self.lib_src.mkdir()
        self.cat = Catalog(self.root / "db")

    def _start_session(self, **kw):
        sess = transfer.TransferSession(
            self.cat, self.recv, bind_host="127.0.0.1", display_ip="127.0.0.1", **kw
        )
        sess.start()
        self.addCleanup(sess.stop)
        return sess

    def test_sanitize_filename(self):
        self.assertEqual(transfer.sanitize_filename("IMG_0001.HEIC"), "IMG_0001.HEIC")
        self.assertEqual(transfer.sanitize_filename(quote("海边日落.jpg")), "海边日落.jpg")
        self.assertEqual(transfer.sanitize_filename("CON.jpg"), "_CON.jpg")
        self.assertEqual(transfer.sanitize_filename("photo.jpg  . "), "photo.jpg")
        for bad in ("", "..", "../evil.jpg", "..\\evil.jpg", "a\x00b.jpg"):
            with self.assertRaises(transfer.TransferError):
                transfer.sanitize_filename(bad)
        for bad_ext in ("script.exe", "run.bat", "noext"):
            with self.assertRaises(transfer.TransferError) as ctx:
                transfer.sanitize_filename(bad_ext)
            self.assertEqual(ctx.exception.status, 415)

    def test_allowed_clients_and_safe_dir_and_qr(self):
        for ok in ("127.0.0.1", "::1", "::ffff:192.168.1.5", "192.168.31.10", "10.0.0.2", "172.16.8.1"):
            self.assertTrue(transfer.is_allowed_client(ok), ok)
        for bad in ("8.8.8.8", "1.1.1.1", "169.254.1.2", "224.0.0.1", "not-an-ip"):
            self.assertFalse(transfer.is_allowed_client(bad), bad)

        with self.assertRaises(ValueError):
            transfer.safe_receive_dir(self.cat, self.cat.folder)
        sub = self.cat.folder / "sub"
        sub.mkdir()
        with self.assertRaises(ValueError):
            transfer.safe_receive_dir(self.cat, sub)
        sync_dir = self.root / "my_cloud_sync"
        sync_dir.mkdir()
        icloud.add_root(self.cat, sync_dir, mode="sync")
        with self.assertRaises(ValueError):
            transfer.safe_receive_dir(self.cat, sync_dir)
        ic_named = self.root / "iCloud Photos"
        ic_named.mkdir()
        with self.assertRaises(ValueError):
            transfer.safe_receive_dir(self.cat, ic_named)
        self.assertEqual(transfer.safe_receive_dir(self.cat, self.recv), self.recv.resolve())

        svg = transfer.qr_svg_bytes("http://192.168.1.2:12345/s/abc")
        self.assertIn(b"<svg", svg)
        self.assertIn(b"</svg>", svg)

    def test_http_put_dedup_collision_and_security(self):
        # Seed an un-hashed file in catalog to verify lazy dedup against existing library
        lib_photo = self.lib_src / "lib_photo.jpg"
        still(lib_photo)
        self.cat.add_source(self.lib_src)
        self.cat.scan(Control())
        lib_bytes = lib_photo.read_bytes()

        sess = self._start_session(idle_seconds=60)
        base_path = f"/s/{sess.token}"

        def req(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", sess.port, timeout=10)
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            return resp.status, data

        # Wrong token and forbidden methods
        self.assertEqual(req("GET", "/s/wrongtoken/")[0], 403)
        self.assertEqual(req("DELETE", base_path + "/api/upload")[0], 405)
        self.assertEqual(req("OPTIONS", base_path + "/api/upload")[0], 405)

        # Mobile page loads cleanly
        st, html = req("GET", base_path + "/")
        self.assertEqual(st, 200)
        self.assertIn("手机传图".encode("utf-8"), html)

        # First upload: new photo
        p1 = b"\xff\xd8\xff\xe0" + b"A" * 2048
        st, body = req("PUT", f"{base_path}/api/upload?name=IMG_10.JPG", p1, {"X-File-Name": "IMG_10.JPG"})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "received")
        self.assertEqual((self.recv / "IMG_10.JPG").read_bytes(), p1)

        # Duplicate of session file
        st, body = req("PUT", f"{base_path}/api/upload?name=copy.JPG", p1)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "duplicate")
        self.assertFalse((self.recv / "copy.JPG").exists())

        # Duplicate of un-hashed local library file
        st, body = req("PUT", f"{base_path}/api/upload?name=dup_lib.jpg", lib_bytes)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(body)["status"], "duplicate")
        self.assertFalse((self.recv / "dup_lib.jpg").exists())

        # Same filename with different content -> renamed, never overwritten
        p2 = b"\xff\xd8\xff\xe0" + b"B" * 2048
        st, body = req("PUT", f"{base_path}/api/upload?name=IMG_10.JPG", p2)
        self.assertEqual(st, 200)
        res = json.loads(body)
        self.assertEqual(res["saved_name"], "IMG_10_2.JPG")
        self.assertEqual((self.recv / "IMG_10.JPG").read_bytes(), p1)
        self.assertEqual((self.recv / "IMG_10_2.JPG").read_bytes(), p2)

        # Unsupported extension rejected
        st, _ = req("PUT", f"{base_path}/api/upload?name=evil.exe", b"MZ1234")
        self.assertEqual(st, 415)
        self.assertFalse(list(self.recv.glob("*.part")))

        # Check stop invalidates token and closes port
        old_token = sess.token
        port = sess.port
        sess.stop()
        self.assertFalse(sess.check_token(old_token))
        with self.assertRaises(OSError):
            http.client.HTTPConnection("127.0.0.1", port, timeout=2).connect()

    def test_multipart_streaming_and_raw_post_and_pairing(self):
        sess = self._start_session(require_pairing=True, idle_seconds=60)
        base_path = f"/s/{sess.token}"

        def req(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", sess.port, timeout=15)
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            conn.close()
            return resp.status, data

        # Unauthenticated upload blocked
        self.assertEqual(req("PUT", f"{base_path}/api/upload?name=a.jpg", b"12345")[0], 401)
        # Wrong PIN rejected
        st, _ = req("POST", f"{base_path}/api/pair", json.dumps({"code": "000000" if sess.pairing_code != "000000" else "111111"}), {"Content-Type": "application/json"})
        self.assertEqual(st, 401)
        # Valid PIN passes
        st, _ = req("POST", f"{base_path}/api/pair", json.dumps({"code": sess.pairing_code}), {"Content-Type": "application/json"})
        self.assertEqual(st, 200)

        # Multipart spanning multiple 1 MiB chunks with RFC 5987 Chinese filename
        payload = (b"0123456789abcdef" * (90 * 1024))  # 1.44 MiB
        boundary = "----MomentsBoundaryTest"
        fname = "海边视频.mov"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="note"\r\n\r\nhello\r\n'
            f"--{boundary}\r\n"
            f"Content-Disposition: form-data; name=\"file\"; filename=\"fallback.mov\"; filename*=UTF-8''{quote(fname)}\r\n"
            f"Content-Type: video/quicktime\r\n\r\n"
        ).encode("utf-8") + payload + f"\r\n--{boundary}--\r\n".encode("utf-8")

        st, resp = req(
            "POST",
            f"{base_path}/api/upload",
            body,
            {
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "X-Pairing-Code": sess.pairing_code,
            },
        )
        self.assertEqual(st, 200)
        saved = self.recv / fname
        self.assertTrue(saved.is_file())
        self.assertEqual(hashlib.sha256(saved.read_bytes()).hexdigest(), hashlib.sha256(payload).hexdigest())

        # Raw POST binary body (Shortcuts compatibility)
        raw_pic = b"\xff\xd8\xff\xe0" + b"S" * 512
        st, resp = req(
            "POST",
            f"{base_path}/api/upload?name=shortcut.jpg",
            raw_pic,
            {"Content-Type": "image/jpeg", "X-Pairing-Code": sess.pairing_code},
        )
        self.assertEqual(st, 200)
        self.assertEqual((self.recv / "shortcut.jpg").read_bytes(), raw_pic)

    def test_disk_full_and_idle_timeout(self):
        timed_out = threading.Event()
        sess = self._start_session(
            idle_seconds=0.3,
            free_space_fn=lambda _: 100,
            on_timeout=timed_out.set,
        )
        conn = http.client.HTTPConnection("127.0.0.1", sess.port, timeout=5)
        conn.request("PUT", f"/s/{sess.token}/api/upload?name=big.jpg", body=b"X" * 500)
        resp = conn.getresponse()
        resp.read()
        conn.close()
        self.assertEqual(resp.status, 507)
        self.assertFalse(list(self.recv.glob("*.part")))
        self.assertTrue(timed_out.wait(3.0))
        self.assertTrue(sess.stopped)


if __name__ == "__main__":
    unittest.main()
