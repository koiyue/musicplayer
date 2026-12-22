# -*- coding: utf-8 -*-
"""单元测试: Windows 文件关联(内存假注册表)、命令行解析、外部打开文件白名单."""
import os
import tempfile
import unittest
from unittest.mock import patch

from sources.desktop import file_assoc


class _FakeKey:
    def __init__(self, reg, path):
        self._reg = reg
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    KEY_WRITE = 1
    KEY_READ = 2
    KEY_SET_VALUE = 4
    REG_SZ = 1
    REG_NONE = 0

    def __init__(self):
        # path -> {name: (type, value)}
        self.keys = {}

    def _norm(self, subkey):
        return str(subkey).strip("\\")

    def CreateKeyEx(self, root, subkey, reserved=0, access=0):
        p = self._norm(subkey)
        parts = p.split("\\")
        for i in range(1, len(parts) + 1):
            self.keys.setdefault("\\".join(parts[:i]), {})
        return _FakeKey(self, p)

    def OpenKey(self, root, subkey, reserved=0, access=0):
        p = self._norm(subkey)
        if p not in self.keys:
            raise FileNotFoundError(p)
        return _FakeKey(self, p)

    def SetValueEx(self, key, name, reserved, typ, value):
        self.keys.setdefault(key.path, {})[name] = (typ, value)

    def QueryValueEx(self, key, name):
        vals = self.keys.get(key.path, {})
        if name not in vals:
            raise FileNotFoundError(name)
        typ, val = vals[name]
        return val, typ

    def DeleteValue(self, key, name):
        vals = self.keys.get(key.path, {})
        if name not in vals:
            raise FileNotFoundError(name)
        del vals[name]

    def EnumKey(self, key, idx):
        prefix = key.path + "\\"
        children = sorted({
            k[len(prefix):].split("\\", 1)[0]
            for k in self.keys
            if k.startswith(prefix)
        })
        if idx >= len(children):
            raise OSError("no more items")
        return children[idx]

    def DeleteKey(self, root, subkey):
        p = self._norm(subkey)
        prefix = p + "\\"
        if any(k.startswith(prefix) for k in self.keys):
            raise OSError("key not empty")
        if p not in self.keys:
            raise FileNotFoundError(p)
        del self.keys[p]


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
        self.assertTrue(st["command_match"])
        self.assertEqual(st["audio_default"], 1)
        self.assertEqual(st["audio_total"], len(file_assoc.AUDIO_EXTS))
        self.assertEqual(st["video_default"], 1)
        self.assertEqual(st["video_total"], len(file_assoc.VIDEO_EXTS))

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

    def test_open_default_apps_settings_uses_starter(self):
        reg = _FakeWinreg()
        opened = []

        def fake_starter(uri):
            opened.append(uri)

        with patch.object(file_assoc, "notify_shell_assoc_changed"), \
                patch.object(file_assoc, "build_launch_command",
                             return_value=('"C:\\Galaxveil.exe" "%1"', "C:\\Galaxveil.exe,0", True, "Galaxveil.exe")):
            res = file_assoc.open_default_apps_settings(reg=reg, starter=fake_starter)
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
