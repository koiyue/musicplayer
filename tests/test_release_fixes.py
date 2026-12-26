# -*- coding: utf-8 -*-
"""Windows Release 修复与皮肤旧文件清理回归测试."""
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from sources.core import common
from sources.desktop import com_activator, smtc
from sources.storage import stores
from sources.update import updater

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class SkinCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = self.tmp.name
        self.skin_dir = os.path.join(self.data_dir, "skins")
        os.makedirs(self.skin_dir, exist_ok=True)
        self.settings_file = os.path.join(self.data_dir, "settings.json")
        self.patch_s = mock.patch.multiple(
            stores.S,
            DATA_DIR=self.data_dir,
            SKIN_DIR=self.skin_dir,
            SETTINGS_FILE=self.settings_file,
        )
        self.patch_s.start()
        stores._pending_skin_file = ""

    def tearDown(self):
        stores._pending_skin_file = ""
        self.patch_s.stop()
        self.tmp.cleanup()

    def _touch(self, name, content=b"x"):
        fp = os.path.join(self.skin_dir, name)
        with open(fp, "wb") as f:
            f.write(content)
        return fp

    def test_replace_and_clear_skin_deletes_old_files(self):
        fp1 = self._touch("old.png")
        stores._save_settings({
            "skin": {"enabled": True, "type": "image", "url": "/skin?name=old.png", "fit": "cover"}
        })
        self.assertTrue(os.path.isfile(fp1))

        # 更换皮肤: 删除旧文件, 保留新文件
        fp2 = self._touch("new.mp4")
        stores._save_settings({
            "skin": {"enabled": True, "type": "video", "url": "/skin?name=new.mp4", "fit": "cover"}
        })
        self.assertFalse(os.path.exists(fp1))
        self.assertTrue(os.path.isfile(fp2))

        # 清除皮肤: 删除原文件
        stores._save_settings({
            "skin": {"enabled": False, "type": "", "url": "", "fit": "cover"}
        })
        self.assertFalse(os.path.exists(fp2))

    def test_draft_reupload_and_background_save_behavior(self):
        active_fp = self._touch("active.png")
        stores._save_settings({
            "skin": {"enabled": True, "type": "image", "url": "/skin?name=active.png", "fit": "cover"}
        })

        draft1 = self._touch("draft1.png")
        stores._track_uploaded_skin("draft1.png")
        # 后台进度保存(skin 未变化): 不得误删正在预览的 draft1 与 active
        stores._save_settings({"volume": 0.5}, merge=True)
        self.assertTrue(os.path.isfile(active_fp))
        self.assertTrue(os.path.isfile(draft1))

        # 连续上传新草稿: 删前一个未保存草稿, 保留 active 与 draft2
        draft2 = self._touch("draft2.png")
        stores._track_uploaded_skin("draft2.png")
        self.assertFalse(os.path.exists(draft1))
        self.assertTrue(os.path.isfile(draft2))
        self.assertTrue(os.path.isfile(active_fp))

        # 保存切换为 draft2: 删除 active
        stores._save_settings({
            "skin": {"enabled": True, "type": "image", "url": "/skin?name=draft2.png", "fit": "cover"}
        })
        self.assertFalse(os.path.exists(active_fp))
        self.assertTrue(os.path.isfile(draft2))

    def test_boot_cleanup_removes_orphan_files(self):
        keep = self._touch("keep.png")
        orphan = self._touch("orphan.png")
        removed = stores._cleanup_unused_skins(
            {"enabled": True, "type": "image", "url": "/skin?name=keep.png"}
        )
        self.assertEqual(removed, 1)
        self.assertTrue(os.path.isfile(keep))
        self.assertFalse(os.path.exists(orphan))

    def test_extract_skin_filename_rejects_traversal_and_disabled(self):
        self.assertEqual(stores._extract_skin_filename({"enabled": False, "url": "/skin?name=a.png"}), "")
        self.assertEqual(stores._extract_skin_filename({"enabled": True, "url": "/skin?name=../a.png"}), "")
        self.assertEqual(stores._extract_skin_filename({"enabled": True, "url": "https://evil/skin?name=a.png"}), "")
        self.assertEqual(stores._extract_skin_filename({"enabled": True, "url": "/skin?name=ok.webp"}), "ok.webp")
        self.assertEqual(stores._extract_skin_filename({"enabled": True, "data": "/skin?name=legacy.png"}), "legacy.png")


class ReleaseFixesTests(unittest.TestCase):
    def test_smtc_frozen_and_source_commands(self):
        exe = r"C:\Apps\Galaxveil\Galaxveil.exe"
        target_exe, args_str, cmd_str = smtc._relaunch_target(frozen=True, executable=exe)
        self.assertEqual(target_exe, os.path.abspath(exe))
        self.assertEqual(args_str, "")
        self.assertEqual(cmd_str, '"%s"' % os.path.abspath(exe))

        act_cmd = smtc._com_activator_command(frozen=True, executable=exe)
        self.assertEqual(act_cmd, '"%s" --com-activator %s' % (os.path.abspath(exe), smtc.ACTIVATOR_CLSID))
        self.assertTrue(smtc.ACTIVATOR_CLSID.startswith("{") and smtc.ACTIVATOR_CLSID.endswith("}"))

        class _FakeReg:
            HKEY_CURRENT_USER = 1
            KEY_SET_VALUE = 2
            REG_SZ = 1
            REG_EXPAND_SZ = 2

            def __init__(self):
                self.values = {}

            def CreateKeyEx(self, root, path, reserved, access):
                outer = self

                class _Ctx:
                    def __enter__(self_inner):
                        return path

                    def __exit__(self_inner, *a):
                        return False

                return _Ctx()

            def SetValueEx(self, key, name, reserved, typ, value):
                self.values[(key, name)] = value

        reg = _FakeReg()
        with mock.patch.object(smtc.sys, "frozen", True, create=True), \
             mock.patch.object(smtc.sys, "executable", exe), \
             mock.patch.object(smtc.os.path, "exists", return_value=True):
            smtc._register_activator(reg)
        self.assertIn((r"Software\Classes\CLSID\%s\LocalServer32" % smtc.ACTIVATOR_CLSID, ""), reg.values)
        self.assertIn((r"Software\Classes\AppID\%s" % smtc.ACTIVATOR_CLSID, "DllSurrogate"), reg.values)
        self.assertIn("--com-activator", reg.values[(r"Software\Classes\CLSID\%s\LocalServer32" % smtc.ACTIVATOR_CLSID, "")])
        self.assertEqual(com_activator.run(""), 1)

    def test_data_dir_env_portable_and_readonly_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"MUSICHUB_DATA_DIR": d}, clear=False):
                self.assertEqual(common.data_dir(), os.path.abspath(d))

        with mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\Test\AppData\Local"}, clear=False):
            os.environ.pop("MUSICHUB_DATA_DIR", None)
            common._DATA_DIR_CACHE.clear()
            with mock.patch.object(common, "_is_dir_writable", return_value=False), \
                 mock.patch.object(common, "app_base_dir", return_value=r"C:\Program Files\Galaxveil"), \
                 mock.patch.object(common.os, "name", "nt"), \
                 mock.patch.object(common.os, "makedirs"):
                resolved = common.data_dir()
            self.assertEqual(resolved, os.path.join(r"C:\Users\Test\AppData\Local", "Galaxveil", "data"))
            common._DATA_DIR_CACHE.clear()

    def test_updater_script_and_readonly_guard(self):
        script = updater._build_zip_update_script(
            1234, r"C:\stage\Galaxveil", r"C:\app\Galaxveil", r"C:\stage",
            r"C:\upd.zip", r'start "" "C:\app\Galaxveil\Galaxveil.exe"',
        )
        self.assertNotIn("timeout /t", script)
        self.assertIn("ping -n 2 127.0.0.1 >nul", script)
        self.assertIn("if errorlevel 8 goto fail", script)
        self.assertIn("GEQ 60", script)

        with tempfile.TemporaryDirectory() as d:
            upd_dir = os.path.join(d, "updates")
            os.makedirs(upd_dir, exist_ok=True)
            zp = os.path.join(upd_dir, "pkg.zip")
            with open(zp, "wb") as f:
                f.write(b"PK")
            with mock.patch.object(common, "_is_dir_writable", return_value=False):
                res = updater.install_desktop_update(zp, d)
            self.assertFalse(res["ok"])
            self.assertIn("无写入权限", res["error"])

    def test_static_from_sets_no_cache_header(self):
        from sources import server

        with tempfile.TemporaryDirectory() as web_dir:
            js = os.path.join(web_dir, "app.js")
            with open(js, "wb") as f:
                f.write(b"console.log(1);")
            h = server.Handler.__new__(server.Handler)
            sent = {}

            def _capture(code, body, ctype=None, extra=None):
                sent.update({"code": code, "body": body, "ctype": ctype, "extra": extra or {}})

            h._send = _capture
            h._static_from(web_dir, "app.js")
            self.assertEqual(sent["code"], 200)
            self.assertEqual(sent["extra"].get("Cache-Control"), "no-cache")

    def test_packaging_config_files(self):
        cfg = (REPO_ROOT / "assets" / "Galaxveil.exe.config").read_text(encoding="utf-8")
        self.assertIn('loadFromRemoteSources enabled="true"', cfg)

        spec = (REPO_ROOT / "Galaxveil.spec").read_text(encoding="utf-8")
        self.assertIn("('assets/Galaxveil.exe.config', '.')", spec)
        self.assertIn("'sources.desktop.com_activator'", spec)
        self.assertNotIn("upx=True", spec)
        self.assertGreaterEqual(spec.count("upx=False"), 2)

        wf = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("numpy", wf)
        self.assertNotIn("pystray", wf)
        self.assertIn("Galaxveil.exe.config", wf)
        self.assertIn("Version mismatch", wf)


if __name__ == "__main__":
    unittest.main()
