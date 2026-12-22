import os
import tempfile
import unittest
from pathlib import Path

from moments import icloud, smb
from moments.library import Catalog
from tests.sample import CID, clip, still


class TestSmb(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.recv = self.root / "smb_in"
        self.recv.mkdir()
        self.cat = Catalog(self.root / "db")

    def test_generators_and_validators_and_script_safety(self):
        for _ in range(10):
            sn = smb.generate_share_name()
            un = smb.generate_temp_username()
            pw = smb.generate_password()
            self.assertEqual(smb.validate_share_name(sn), sn)
            self.assertEqual(smb.validate_temp_username(un), un)
            self.assertGreaterEqual(len(pw), 14)
            self.assertTrue(any(c.isupper() for c in pw))
            self.assertTrue(any(c.islower() for c in pw))
            self.assertTrue(any(c.isdigit() for c in pw))
            # Avoid visually ambiguous characters for mobile typing
            for amb in ("0", "O", "1", "I", "l"):
                self.assertNotIn(amb, sn)
                self.assertNotIn(amb, un)
                self.assertNotIn(amb, pw)
        for bad in ("Moments-12", "bad;rm", "Moments-abcd", ""):
            with self.assertRaises(ValueError):
                smb.validate_share_name(bad)
        for bad_u in ("Administrator", "Moments_ab", "Moments_1;whoami", ""):
            with self.assertRaises(ValueError):
                smb.validate_temp_username(bad_u)

        script = smb.build_helper_script()
        # Never grant Everyone and always keep firewall rule scoped to Private + LocalSubnet
        self.assertNotIn("'Everyone'", script)
        self.assertNotIn('"Everyone"', script)
        self.assertIn("-Profile Private -RemoteAddress LocalSubnet", script)
        self.assertIn("Remove-LocalUser", script)
        self.assertIn("Remove-NetFirewallRule", script)
        self.assertIn("ConvertFrom-Json", script)
        self.assertIn("FileMode]::OpenOrCreate", script)
        self.assertIn("SetLength(0)", script)
        self.assertIn("S-1-5-32-545", script)

    def test_detect_network_profile_handles_falsy_zero_public(self):
        from unittest import mock
        with mock.patch("moments.smb.subprocess.check_output", return_value=b'{"Name":"HomeWiFi","NetworkCategory":0}'):
            cat, lbl = smb.detect_network_profile()
            self.assertEqual(cat, "Public")
            self.assertIn("公用网络", lbl)
        with mock.patch("moments.smb.subprocess.check_output", return_value=b'[{"Name":"LAN","NetworkCategory":1}]'):
            cat, lbl = smb.detect_network_profile()
            self.assertEqual(cat, "Private")
            self.assertIn("专用网络", lbl)
        with mock.patch("moments.smb.subprocess.check_output", return_value=b'{"Name":"Corp","NetworkCategory":2}'):
            cat, lbl = smb.detect_network_profile()
            self.assertEqual(cat, "DomainAuthenticated")
            self.assertIn("域网络", lbl)

    def test_start_stop_persistence_and_leftover_blocking(self):
        calls = []

        def fake_runner(cfg):
            calls.append(dict(cfg))
            if cfg["action"] == "start":
                return dict(
                    ok=True,
                    share_name=cfg["share_name"],
                    path=cfg["path"],
                    username=cfg["username"],
                    user_sid="S-1-5-21-1000-2000-3000-1005",
                    created_user=True,
                    added_ntfs_sid="S-1-5-21-1000-2000-3000-1005",
                    created_fw_rule="Moments-SMB-" + cfg["share_name"],
                    network_category="Private",
                    error="",
                )
            return dict(ok=True, warnings=[], error="")

        state, pw = smb.start_share(
            self.cat, self.recv, create_temp_user=True, display_ip="192.168.1.9", runner=fake_runner
        )
        self.assertTrue(pw and state.created_user and state.created_fw_rule)
        loaded = smb.load_session(self.cat.folder)
        self.assertEqual(loaded.share_name, state.share_name)
        self.assertEqual(loaded.added_ntfs_sid, "S-1-5-21-1000-2000-3000-1005")
        # Plaintext password must NEVER be saved to disk!
        raw_json = smb.session_path(self.cat.folder).read_text(encoding="utf-8")
        self.assertNotIn(pw, raw_json)

        # Second start refused while leftover exists
        with self.assertRaises(smb.SmbError) as ctx:
            smb.start_share(self.cat, self.recv, runner=fake_runner)
        self.assertEqual(ctx.exception.code, "leftover")

        # Partial stop warning keeps session file intact for retry
        warns = smb.stop_share(
            self.cat, state, runner=lambda cfg: dict(ok=False, warnings=["移除共享失败"], error="移除共享失败")
        )
        self.assertEqual(warns, ["移除共享失败"])
        self.assertIsNotNone(smb.load_session(self.cat.folder))

        # Clean stop removes session file
        warns = smb.stop_share(self.cat, state, runner=fake_runner)
        self.assertEqual(warns, [])
        self.assertIsNone(smb.load_session(self.cat.folder))
        self.assertEqual(calls[-1]["action"], "stop")
        self.assertTrue(calls[-1]["created_user"])
        self.assertEqual(calls[-1]["created_fw_rule"], state.created_fw_rule)

    def test_public_network_and_unsafe_dirs_rejected(self):
        with self.assertRaises(smb.SmbError) as ctx:
            smb.start_share(
                self.cat, self.recv,
                runner=lambda cfg: dict(ok=False, error_code="public_network", error="公用网络"),
            )
        self.assertEqual(ctx.exception.code, "public_network")
        self.assertIsNone(smb.load_session(self.cat.folder))

        with self.assertRaises(ValueError):
            smb.start_share(self.cat, self.cat.folder, runner=lambda _: self.fail("should not invoke runner"))
        sync_dir = self.root / "sync_dir"
        sync_dir.mkdir()
        icloud.add_root(self.cat, sync_dir, mode="sync")
        with self.assertRaises(ValueError):
            smb.start_share(self.cat, sync_dir, runner=lambda _: self.fail("should not invoke runner"))

    def test_session_sanitizes_tampered_fields(self):
        p = smb.session_path(self.cat.folder)
        p.write_text(
            '{"share_name":"Moments-AB12","path":"C:\\\\x","username":"RealUser","created_user":true,"created_fw_rule":"FPS-SMB-In-TCP","added_ntfs_sid":"bad"}',
            encoding="utf-8",
        )
        loaded = smb.load_session(self.cat.folder)
        self.assertIsNotNone(loaded)
        self.assertFalse(loaded.created_user)  # Non-Moments_* user must never be flagged for deletion
        self.assertEqual(loaded.created_fw_rule, "")  # Built-in rule must never be removed
        self.assertEqual(loaded.added_ntfs_sid, "")

    def test_directory_watcher_writing_to_ready_and_live_pair_count(self):
        pre = self.recv / "old.jpg"
        still(pre)
        watcher = smb.DirectoryWatcher(self.recv)
        files, ready_bytes, pairs = watcher.poll()
        self.assertEqual((files, ready_bytes, pairs), ([], 0, 0))

        # New Live Photo pair arrives -> first poll marks writing, second poll marks ready + 1 live pair
        p = self.recv / "IMG_500.HEIC"
        m = self.recv / "IMG_500.MOV"
        still(p, cid=CID)
        clip(m, CID)
        files1, bytes1, pairs1 = watcher.poll()
        self.assertEqual(len(files1), 2)
        self.assertTrue(all(f.status == "writing" for f in files1))
        self.assertEqual((bytes1, pairs1), (0, 0))

        files2, bytes2, pairs2 = watcher.poll()
        self.assertTrue(all(f.status == "ready" for f in files2))
        self.assertEqual(bytes2, p.stat().st_size + m.stat().st_size)
        self.assertEqual(pairs2, 1)

        # Updating file size reverts to writing until stable again
        with open(m, "ab") as fp:
            fp.write(b"more")
        files3, _, pairs3 = watcher.poll()
        by_name = {f.name: f.status for f in files3}
        self.assertEqual(by_name["IMG_500.HEIC"], "ready")
        self.assertEqual(by_name["IMG_500.MOV"], "writing")
        self.assertEqual(pairs3, 0)


if __name__ == "__main__":
    unittest.main()
