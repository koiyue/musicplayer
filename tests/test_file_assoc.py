# -*- coding: utf-8 -*-
"""单元测试: Windows 文件关联(内存多根假注册表 HKCU/HKLM)、UAC 提权流程、命令行解析与外部打开文件白名单."""
import os
import tempfile
import unittest
from unittest.mock import patch

from sources.desktop import file_assoc


class _FakeKey:
    def __init__(self, root, path):
        self.root = root
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"
    KEY_WRITE = 1
    KEY_READ = 2
    KEY_SET_VALUE = 4
    REG_SZ = 1
    REG_NONE = 0

    def __init__(self):
        # root -> {path: {name: (type, value)}}
        self._hives = {
            self.HKEY_CURRENT_USER: {},
            self.HKEY_LOCAL_MACHINE: {},
        }

    @property
    def keys(self):
        """向后兼容: 返回 HKCU 视图."""
        return self._hives[self.HKEY_CURRENT_USER]

    @property
    def hklm_keys(self):
        return self._hives[self.HKEY_LOCAL_MACHINE]

    def _hive(self, root):
        return self._hives[root]

    def _norm(self, subkey):
        return str(subkey).strip("\\")

    def CreateKeyEx(self, root, subkey, reserved=0, access=0):
        hive = self._hive(root)
        p = self._norm(subkey)
        parts = p.split("\\")
        for i in range(1, len(parts) + 1):
            hive.setdefault("\\".join(parts[:i]), {})
        return _FakeKey(root, p)

    def OpenKey(self, root, subkey, reserved=0, access=0):
        hive = self._hive(root)
        p = self._norm(subkey)
        if p not in hive:
            raise FileNotFoundError(p)
        return _FakeKey(root, p)

    def SetValueEx(self, key, name, reserved, typ, value):
        self._hive(key.root).setdefault(key.path, {})[name] = (typ, value)

    def QueryValueEx(self, key, name):
        vals = self._hive(key.root).get(key.path, {})
        if name not in vals:
            raise FileNotFoundError(name)
        typ, val = vals[name]
        return val, typ

    def DeleteValue(self, key, name):
        vals = self._hive(key.root).get(key.path, {})
        if name not in vals:
            raise FileNotFoundError(name)
        del vals[name]

    def EnumKey(self, key, idx):
        hive = self._hive(key.root)
        prefix = key.path + "\\"
        children = sorted({
            k[len(prefix):].split("\\", 1)[0]
            for k in hive
            if k.startswith(prefix)
        })
        if idx >= len(children):
            raise OSError("no more items")
        return children[idx]

    def DeleteKey(self, root, subkey):
        hive = self._hive(root)
        p = self._norm(subkey)
        prefix = p + "\\"
        if any(k.startswith(prefix) for k in hive):
            raise OSError("key not empty")
        if p not in hive:
            raise FileNotFoundError(p)
        del hive[p]


_FAKE_BUILD_CMD = (
    '"C:\\Galaxveil.exe" "%1"',
    "C:\\Galaxveil.exe,0",
    True,
    "Galaxveil.exe",
)


class FileAssocTests(unittest.TestCase):
    def test_register_status_and_unregister_source_mode(self):
        reg = _FakeWinreg()
        # 模拟其他应用已存在的 OpenWithProgids 项, 卸载时不得误删
        other_key = r"Software\Classes\.mp3\OpenWithProgids"
        reg.keys[other_key] = {"OtherPlayer.Audio": (reg.REG_NONE, b"")}

        with patch.object(file_assoc, "notify_shell_assoc_changed") as mock_notify:
            res = file_assoc.register_file_associations(
                reg=reg,
                frozen=False,
                executable=r"C:\Python\python.exe",
                main_py=r"D:\app\main.py",
                icon_path=r"D:\app\assets\app.ico",
            )
        self.assertTrue(res["ok"])
        self.assertFalse(res["frozen"])
        self.assertEqual(res["scope"], "hkcu")
        self.assertIn("pythonw.exe", res["command"])
        mock_notify.assert_called_once()

        # Capabilities 与 RegisteredApplications 已写入
        self.assertEqual(
            reg.keys[file_assoc.REGISTERED_APPS_KEY][file_assoc.APP_NAME],
            (reg.REG_SZ, file_assoc.CAPABILITIES_KEY),
        )
        fa = reg.keys[file_assoc.CAPABILITIES_KEY + r"\FileAssociations"]
        for ext in file_assoc.AUDIO_EXTS:
            self.assertEqual(fa[ext], (reg.REG_SZ, file_assoc.AUDIO_PROG_ID))
            self.assertIn(
                file_assoc.AUDIO_PROG_ID,
                reg.keys[r"Software\Classes\%s\OpenWithProgids" % ext],
            )
        for ext in file_assoc.VIDEO_EXTS:
            self.assertEqual(fa[ext], (reg.REG_SZ, file_assoc.VIDEO_PROG_ID))
            self.assertIn(
                file_assoc.VIDEO_PROG_ID,
                reg.keys[r"Software\Classes\%s\OpenWithProgids" % ext],
            )
        # 源码模式不应污染 Applications\pythonw.exe
        self.assertFalse(any(k.startswith(r"Software\Classes\Applications") for k in reg.keys))

        # 模拟用户已把 .mp3 与 .mp4 设为 Galaxveil 默认
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp3\UserChoice"] = {
            "ProgId": (reg.REG_SZ, file_assoc.AUDIO_PROG_ID),
        }
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp4\UserChoice"] = {
            "ProgId": (reg.REG_SZ, file_assoc.VIDEO_PROG_ID),
        }
        st = file_assoc.get_association_status(
            reg=reg,
            frozen=False,
            executable=r"C:\Python\python.exe",
            main_py=r"D:\app\main.py",
            icon_path=r"D:\app\assets\app.ico",
        )
        self.assertTrue(st["ok"])
        self.assertTrue(st["registered"])
        self.assertTrue(st["hkcu_registered"])
        self.assertFalse(st["hklm_registered"])
        self.assertTrue(st["command_match"])
        self.assertEqual(st["audio_default"], 1)
        self.assertEqual(st["audio_total"], len(file_assoc.AUDIO_EXTS))
        self.assertEqual(st["video_default"], 1)
        self.assertEqual(st["video_total"], len(file_assoc.VIDEO_EXTS))
        self.assertEqual(st["locked_count"], 0)

        # 卸载后不留 Galaxveil 项, 且保留其他应用 OpenWithProgids
        with patch.object(file_assoc, "notify_shell_assoc_changed") as mock_notify2:
            ures = file_assoc.unregister_file_associations(reg=reg, frozen=False)
        self.assertTrue(ures["ok"])
        mock_notify2.assert_called_once()
        self.assertNotIn(r"Software\Classes\%s" % file_assoc.AUDIO_PROG_ID, reg.keys)
        self.assertNotIn(r"Software\Classes\%s" % file_assoc.VIDEO_PROG_ID, reg.keys)
        self.assertNotIn(file_assoc.CAPABILITIES_KEY, reg.keys)
        self.assertIn("OtherPlayer.Audio", reg.keys[other_key])
        self.assertNotIn(file_assoc.AUDIO_PROG_ID, reg.keys[other_key])

    def test_register_and_unregister_frozen_mode(self):
        reg = _FakeWinreg()
        res = file_assoc.register_file_associations(
            reg=reg,
            notify=False,
            frozen=True,
            executable=r"C:\Program Files\Galaxveil\Galaxveil.exe",
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["frozen"])
        self.assertEqual(res["command"], '"C:\\Program Files\\Galaxveil\\Galaxveil.exe" "%1"')
        self.assertIn(r"Software\Classes\Applications\Galaxveil.exe", reg.keys)
        ures = file_assoc.unregister_file_associations(
            reg=reg,
            notify=False,
            frozen=True,
            executable=r"C:\Program Files\Galaxveil\Galaxveil.exe",
        )
        self.assertTrue(ures["ok"])
        self.assertNotIn(r"Software\Classes\Applications\Galaxveil.exe", reg.keys)

    def test_default_precedence_with_user_choice_latest_and_hives(self):
        reg = _FakeWinreg()
        # HKLM 默认设成 Galaxveil
        reg.hklm_keys[r"Software\Classes\.flac"] = {"": (reg.REG_SZ, file_assoc.AUDIO_PROG_ID)}
        reg.hklm_keys[r"Software\Classes\.mp3"] = {"": (reg.REG_SZ, file_assoc.AUDIO_PROG_ID)}
        reg.hklm_keys[r"Software\Classes\.mp4"] = {"": (reg.REG_SZ, file_assoc.VIDEO_PROG_ID)}
        reg.hklm_keys[r"Software\Classes\.mkv"] = {"": (reg.REG_SZ, file_assoc.VIDEO_PROG_ID)}
        # HKCU Classes 覆盖 .mkv 为其他应用
        reg.keys[r"Software\Classes\.mkv"] = {"": (reg.REG_SZ, "Other.Video")}
        # UserChoice 覆盖 .mp3 为其他应用
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp3\UserChoice"] = {
            "ProgId": (reg.REG_SZ, "WMP11.AssocFile.MP3"),
        }
        # UserChoiceLatest\ProgId 优先级高于 UserChoice: .mp4 被新锁为其他应用, .wav 覆盖旧 UserChoice 为 Galaxveil
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp4\UserChoice"] = {
            "ProgId": (reg.REG_SZ, file_assoc.VIDEO_PROG_ID),
        }
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp4\UserChoiceLatest\ProgId"] = {
            "ProgId": (reg.REG_SZ, "AppX.MediaPlayer"),
        }
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.wav\UserChoice"] = {
            "ProgId": (reg.REG_SZ, "Other.Audio"),
        }
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.wav\UserChoiceLatest\ProgId"] = {
            "ProgId": (reg.REG_SZ, file_assoc.AUDIO_PROG_ID),
        }

        with patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            st = file_assoc.get_association_status(reg=reg)
        self.assertEqual(st["audio_default"], 2)  # .flac (HKLM) + .wav (UserChoiceLatest)
        self.assertEqual(st["video_default"], 0)  # .mkv overridden by HKCU, .mp4 by UserChoiceLatest
        self.assertEqual(st["locked_exts"], [".mp3", ".mp4"])
        self.assertEqual(st["locked_count"], 2)

    def test_register_and_unregister_hklm_claim_unclaimed(self):
        reg = _FakeWinreg()
        # 预置其他应用在 HKLM .mp3 的 OpenWithProgids 与 .avi 的默认值
        reg.hklm_keys[r"Software\Classes\.mp3\OpenWithProgids"] = {"Other.MP3": (reg.REG_NONE, b"")}
        reg.hklm_keys[r"Software\Classes\.avi"] = {"": (reg.REG_SZ, "Other.AVI")}

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            res = file_assoc.register_file_associations(
                reg=reg, scope="hklm", claim_unclaimed=True,
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["scope"], "hklm")
            self.assertEqual(
                reg.hklm_keys[r"Software\Classes\.mp3"][""],
                (reg.REG_SZ, file_assoc.AUDIO_PROG_ID),
            )
            self.assertEqual(
                reg.hklm_keys[r"Software\Classes\.mkv"][""],
                (reg.REG_SZ, file_assoc.VIDEO_PROG_ID),
            )
            # 绝不触碰 UserChoice / UserChoiceLatest
            self.assertFalse(any("UserChoice" in k for k in reg.keys))
            self.assertFalse(any("UserChoice" in k for k in reg.hklm_keys))

            # 卸载前把 .avi 改回其他应用, 验证卸载时不会误删其他应用默认值
            reg.hklm_keys[r"Software\Classes\.avi"] = {"": (reg.REG_SZ, "Other.AVI")}
            ures = file_assoc.unregister_file_associations(reg=reg, scope="hklm")
            self.assertTrue(ures["ok"])

        self.assertNotIn("", reg.hklm_keys[r"Software\Classes\.mp3"])
        self.assertIn("Other.MP3", reg.hklm_keys[r"Software\Classes\.mp3\OpenWithProgids"])
        self.assertNotIn(file_assoc.AUDIO_PROG_ID, reg.hklm_keys[r"Software\Classes\.mp3\OpenWithProgids"])
        self.assertEqual(reg.hklm_keys[r"Software\Classes\.avi"][""], (reg.REG_SZ, "Other.AVI"))
        self.assertNotIn(file_assoc.CAPABILITIES_KEY, reg.hklm_keys)
        self.assertNotIn(r"Software\Classes\%s" % file_assoc.AUDIO_PROG_ID, reg.hklm_keys)

    def test_set_default_media_app_all_bound_via_uac(self):
        reg = _FakeWinreg()
        elevate_calls = []
        opened = []

        def fake_elevator(flag):
            elevate_calls.append(flag)
            code = file_assoc.run_elevated_cli([flag], reg=reg)
            return {"ok": code == 0, "exit_code": code}

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            res = file_assoc.set_default_media_app(
                reg=reg,
                starter=opened.append,
                elevator=fake_elevator,
                is_admin=False,
            )

        self.assertTrue(res["ok"])
        self.assertTrue(res["elevated"])
        self.assertTrue(res["all_bound"])
        self.assertFalse(res["opened_settings"])
        self.assertEqual(elevate_calls, [file_assoc.ELEVATED_REGISTER_FLAG])
        self.assertEqual(opened, [])
        self.assertTrue(res["status"]["hklm_registered"])
        self.assertEqual(res["status"]["audio_default"], len(file_assoc.AUDIO_EXTS))
        self.assertEqual(res["status"]["video_default"], len(file_assoc.VIDEO_EXTS))

    def test_set_default_media_app_with_locked_user_choice_opens_machine_settings(self):
        reg = _FakeWinreg()
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp3\UserChoice"] = {
            "ProgId": (reg.REG_SZ, "WMP11.AssocFile.MP3"),
        }
        reg.keys[r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\.mp4\UserChoiceLatest\ProgId"] = {
            "ProgId": (reg.REG_SZ, "AppX.MediaPlayer"),
        }
        opened = []

        def fake_elevator(flag):
            code = file_assoc.run_elevated_cli([flag], reg=reg)
            return {"ok": code == 0, "exit_code": code}

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "_is_win11", return_value=True), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            res = file_assoc.set_default_media_app(
                reg=reg,
                starter=opened.append,
                elevator=fake_elevator,
                is_admin=False,
            )

        self.assertTrue(res["ok"])
        self.assertTrue(res["elevated"])
        self.assertFalse(res["all_bound"])
        self.assertTrue(res["opened_settings"])
        self.assertEqual(opened, ["ms-settings:defaultapps?registeredAppMachine=Galaxveil"])
        self.assertEqual(res["status"]["locked_count"], 2)
        self.assertEqual(res["status"]["locked_exts"], [".mp3", ".mp4"])
        self.assertEqual(res["status"]["audio_default"], len(file_assoc.AUDIO_EXTS) - 1)
        self.assertEqual(res["status"]["video_default"], len(file_assoc.VIDEO_EXTS) - 1)
        # 未被锁定的格式已在 HKCU 与 HKLM 写入默认值, 锁定的 .mp3/.mp4 在 HKCU 未写入默认值
        self.assertNotIn("", reg.keys[r"Software\Classes\.mp3"])
        self.assertNotIn("", reg.keys[r"Software\Classes\.mp4"])
        self.assertEqual(reg.keys[r"Software\Classes\.flac"][""], (reg.REG_SZ, file_assoc.AUDIO_PROG_ID))
        self.assertEqual(reg.keys[r"Software\Classes\.mkv"][""], (reg.REG_SZ, file_assoc.VIDEO_PROG_ID))

    def test_set_default_media_app_uac_cancelled(self):
        reg = _FakeWinreg()
        opened = []

        def fake_elevator(flag):
            return {"ok": False, "cancelled": True, "error": "已取消管理员授权"}

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            res = file_assoc.set_default_media_app(
                reg=reg,
                starter=opened.append,
                elevator=fake_elevator,
                is_admin=False,
            )

        self.assertFalse(res["ok"])
        self.assertTrue(res["cancelled"])
        self.assertEqual(opened, [])
        self.assertTrue(res["status"]["hkcu_registered"])
        self.assertFalse(res["status"]["hklm_registered"])

    def test_set_default_media_app_already_admin_skips_elevator(self):
        reg = _FakeWinreg()
        elevate_called = []

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            res = file_assoc.set_default_media_app(
                reg=reg,
                elevator=lambda f: elevate_called.append(f) or {"ok": False},
                is_admin=True,
            )

        self.assertTrue(res["ok"])
        self.assertTrue(res["all_bound"])
        self.assertEqual(elevate_called, [])
        self.assertTrue(res["status"]["hklm_registered"])

    def test_run_elevated_cli_and_unregister_all(self):
        reg = _FakeWinreg()
        self.assertEqual(file_assoc.run_elevated_cli(["--unknown"], reg=reg), 2)

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            self.assertEqual(
                file_assoc.run_elevated_cli([file_assoc.ELEVATED_REGISTER_FLAG], reg=reg),
                0,
            )
            file_assoc.register_file_associations(reg=reg, scope="hkcu")
            st_before = file_assoc.get_association_status(reg=reg)
            self.assertTrue(st_before["hkcu_registered"])
            self.assertTrue(st_before["hklm_registered"])

            elevate_calls = []

            def fake_elevator(flag):
                elevate_calls.append(flag)
                code = file_assoc.run_elevated_cli([flag], reg=reg)
                return {"ok": code == 0, "exit_code": code}

            ures = file_assoc.unregister_all_file_associations(
                reg=reg, elevator=fake_elevator, is_admin=False,
            )

        self.assertTrue(ures["ok"])
        self.assertEqual(elevate_calls, [file_assoc.ELEVATED_UNREGISTER_FLAG])
        self.assertFalse(ures["registered"])
        self.assertFalse(ures["hkcu_registered"])
        self.assertFalse(ures["hklm_registered"])

    def test_open_default_apps_settings_uses_starter(self):
        reg = _FakeWinreg()
        opened = []

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command", return_value=_FAKE_BUILD_CMD):
            res = file_assoc.open_default_apps_settings(reg=reg, starter=opened.append)
        self.assertTrue(res["ok"])
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith("ms-settings:defaultapps"))

    def test_extract_media_args_and_open_file_registry(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mp3 = os.path.join(tmpdir, "song.mp3")
            mp4 = os.path.join(tmpdir, "video.mp4")
            txt = os.path.join(tmpdir, "notes.txt")
            for p in (mp3, mp4, txt):
                with open(p, "wb") as f:
                    f.write(b"1234")
            missing = os.path.join(tmpdir, "missing.mp3")
            found = file_assoc.extract_media_args(["main.py", "--debug", txt, missing, mp3, mp3, mp4])
            self.assertEqual(found, [os.path.abspath(mp3), os.path.abspath(mp4)])

            registry = file_assoc.OpenFileRegistry(max_items=2)
            items = registry.enqueue(found)
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["extra"]["kind"], "audio")
            self.assertEqual(items[1]["extra"]["kind"], "video")
            t_audio = items[0]["extra"]["open_token"]
            t_video = items[1]["extra"]["open_token"]
            self.assertEqual(registry.resolve(t_audio), (os.path.abspath(mp3), "audio/mpeg"))
            self.assertEqual(registry.resolve(t_video), (os.path.abspath(mp4), "video/mp4"))
            self.assertIsNone(registry.resolve("invalid-token"))
            pending = registry.pop_pending()
            self.assertEqual(len(pending), 2)
            self.assertEqual(registry.pop_pending(), [])


if __name__ == "__main__":
    unittest.main()
