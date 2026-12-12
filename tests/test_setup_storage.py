# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""setup の外付けの倉庫(scripts/setup.py の --storage <フォルダ> / --storage local / --refresh-storage)。速さ・フォーマットの調べと
エンジンの手順は偽物、倉庫と studio.local.toml は一時フォルダ。"""
import os
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from studio import storage
from studio.config import Settings, load_settings
from tests.test_setup import S, touch


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ext = self.root / "ssd" / "yuzu-models"
        self.local = self.root / "studio.local.toml"
        self.lines = []
        p = mock.patch.object(S, "say", lambda m="": self.lines.append(str(m)))
        p.start()
        self.addCleanup(p.stop)
        storage._connected_cache.clear()
        self.addCleanup(storage._connected_cache.clear)

    def text(self):
        return "\n".join(self.lines)


class TomlTest(Base):
    def test_write_local_value_adds_replaces_and_refuses_inline_tables(self):
        self.local.write_text("[components.h3]\ndir = '/x'\n", encoding="utf-8")
        self.assertTrue(S.write_local_value(self.local, "[storage]", "external_dir", S.toml_string("/media/a")))
        self.assertTrue(S.write_local_value(self.local, "[storage.placement]", "h3", S.toml_string("external")))
        self.assertTrue(S.write_local_value(self.local, "[storage.placement]", "ace", S.toml_string("external")))
        self.assertTrue(S.write_local_value(self.local, "[storage]", "external_dir", S.toml_string("/media/b")))
        cfg = load_settings(self.root)
        self.assertEqual(cfg.storage, {"external_dir": "/media/b", "placement": {"h3": "external", "ace": "external"}})
        self.assertEqual(cfg.components["h3"]["dir"], "/x")
        self.assertEqual(self.local.read_text(encoding="utf-8").count("[storage]"), 1)
        inline = self.root / "inline.toml"
        inline.write_text("[storage]\nplacement = { h3 = 'external' }\n", encoding="utf-8")
        self.assertFalse(S.write_local_value(inline, "[storage.placement]", "ace", "'external'"))


class CheckStorageTest(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(S.shutil, "disk_usage", return_value=types.SimpleNamespace(free=2e12))     # 2TB の SSD
        p.start()
        self.addCleanup(p.stop)

    def check(self, targets=("h3",), fs="ext4", speeds=(540.0, 900.0), **kw):
        return S.check_storage(self.ext, list(targets), plat="linux", speed=lambda d: speeds, fstype=lambda d, plat: fs, **kw)

    def test_a_good_drive(self):
        self.assertEqual(self.check(), self.ext)
        self.assertTrue(self.ext.is_dir())
        self.assertFalse(list(self.ext.iterdir()))                          # 確かめに書いたものは残さない
        self.assertIn("  フォーマット: ext4", self.lines)
        self.assertIn("  書き込み 540MB/s / 読み込み 900MB/s", self.lines)
        self.assertNotIn("※", self.text())

    def test_exfat_and_slow_reads_are_warned_but_allowed(self):
        self.assertEqual(self.check(fs="exfat", speeds=(300.0, 120.0)), self.ext)
        self.assertIn("NTFS(Windows)か ext4(Linux)", self.text())
        self.assertIn("読み込みが 300MB/s 未満です", self.text())

    def test_not_writable_and_too_small(self):
        blocker = touch(self.root / "ssd")                                   # フォルダのはずの場所がファイル
        self.assertIsNone(S.check_storage(blocker / "x", ["h3"], speed=lambda d: (1, 1), fstype=lambda d, p: None))
        self.assertIn("に書き込めません", self.text())
        blocker.unlink()
        with mock.patch.object(S.shutil, "disk_usage", return_value=types.SimpleNamespace(free=50e9)), \
                mock.patch.object(S, "ask_yes", return_value=False) as ask:
            self.assertIsNone(self.check(targets=("h3", "h3image")))
        ask.assert_called_once_with("  それでも続けますか?", default=False)
        self.assertIn("約 140GB", self.text())
        self.assertEqual(S.storage_need_gb(["h3", "ace", "llm"], ref=False, ace_xl=True), 68 + 45 + 5)

    def test_a_failed_speed_test_is_reported(self):
        def broken(d):
            raise OSError("I/O error")
        self.assertEqual(S.check_storage(self.ext, [], speed=broken, fstype=lambda d, p: None), self.ext)
        self.assertIn("速さを測れませんでした", self.text())

    def test_fs_type_from_findmnt_or_proc_mounts(self):
        run = mock.Mock(return_value=types.SimpleNamespace(returncode=0, stdout="exfat\n"))
        self.assertEqual(S.fs_type(self.root, "linux", run), "exfat")
        self.assertEqual(run.call_args[0][0], ["findmnt", "-no", "FSTYPE", "--target", str(self.root)])
        mounts = self.root / "mounts"
        mounts.write_text(f"/dev/sda1 / ext4 rw 0 0\n/dev/sdb1 {self.root} ntfs3 rw 0 0\n", encoding="utf-8")
        self.assertEqual(S._proc_mounts_fs(self.root / "sub", str(mounts)), "ntfs3")
        self.assertEqual(S._proc_mounts_fs(Path("/usr"), str(mounts)), "ext4")
        self.assertIsNone(S.fs_type(self.root, "darwin"))

    def test_speed_test_writes_and_reads_and_cleans_up(self):
        d = self.root / "speed"
        d.mkdir()
        w, r = S.speed_test(d, size=16 * 1024 ** 2)
        self.assertGreater(w, 0)
        self.assertGreater(r, 0)
        self.assertEqual(list(d.iterdir()), [])


class MainStorageTest(Base):
    """main の流れ。h3 / ace は components/ に取り込み済み(present)で、手順は run_step の偽物が受ける。"""

    def setUp(self):
        super().setUp()
        for repo in ("minimax-h3", "ACE-Step-1.5-fast"):
            (self.root / "components" / repo / ".git").mkdir(parents=True)
        self.steps = []
        self.pre = mock.Mock(return_value=True)
        p = mock.patch.object(S.shutil, "disk_usage", return_value=types.SimpleNamespace(free=2e12))
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("check_prerequisites", self.pre), ("print_summary", mock.Mock()), ("python312_env", lambda: {}),
                            ("sweep_h3_leftovers", mock.Mock()), ("gpu_info", lambda: None), ("offer_shortcut", mock.Mock()), ("setup_mv", mock.Mock(return_value=True)),
                            ("speed_test", lambda d, size=0, plat=None: (500.0, 900.0)), ("fs_type", lambda d, plat=None, run=None: "ext4"),
                            ("run_step", lambda step, d: self.steps.append((step, d)) or True)):
            p = mock.patch.object(S, name, value)
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, *argv, storage_conf=None):
        comps = {"h3": {"repo": "minimax-h3"}, "ace": {"repo": "ACE-Step-1.5-fast"}}
        self.cfg = Settings({"components": comps, "storage": storage_conf or {}}, self.root)
        with mock.patch.object(S, "load_settings", return_value=self.cfg):
            return S.main(list(argv))

    def env_of(self, label_part):
        return next(st.env for st, _ in self.steps if label_part in st.label)

    def test_storage_dir_writes_the_marker_and_placement_and_points_the_steps_at_the_store(self):
        self.assertEqual(self.run_main("--only", "h3", "--storage", str(self.ext)), 0)
        self.assertIsNotNone(storage.read_marker(self.ext))
        cfg = load_settings(self.root)
        self.assertEqual(cfg.storage["external_dir"], str(self.ext))
        self.assertEqual(cfg.storage["placement"], {"h3": "external"})
        env = self.env_of("モデルの準備")
        self.assertEqual(env["H3_TE_PREQUANT_DIR"], str(self.ext / "h3/prequant"))
        self.assertEqual(env["HF_HUB_CACHE"], str(self.ext / "hf-hub"))
        self.assertTrue(self.pre.call_args.kwargs["external"])          # 内蔵の空きはモデルの大きさと比べない
        self.assertIn("  MiniMax-H3(動画・静止画): 倉庫に入れます", self.lines)

    def test_without_only_engines_with_local_weights_stay_local(self):
        (self.root / "components/minimax-h3/models/prequant/transformer_int8").mkdir(parents=True)
        self.assertEqual(self.run_main("--storage", str(self.ext)), 0)
        self.assertEqual(load_settings(self.root).storage["placement"], {"ace": "external"})
        self.assertIn("重みがすでに内蔵にあるので、内蔵のまま使います", self.text())
        self.assertNotIn("HF_HUB_CACHE", self.env_of("h3: モデルの準備"))
        self.assertEqual(self.env_of("ace:")["ACESTEP_CHECKPOINTS_DIR"], str(self.ext / "ace/checkpoints"))

    def test_storage_local_with_only_writes_local_after_success(self):
        storage.write_marker(self.ext)
        conf = {"external_dir": str(self.ext), "placement": {"h3": "external", "ace": "external"}}
        self.local.write_text(f"[storage]\nexternal_dir = '{self.ext}'\n[storage.placement]\nh3 = 'external'\nace = 'external'\n", encoding="utf-8")
        self.assertEqual(self.run_main("--only", "h3", "--storage", "local", "--yes", storage_conf=conf), 0)
        self.assertNotIn("HF_HUB_CACHE", self.env_of("モデルの準備"))           # 内蔵に取り直す
        self.assertEqual(load_settings(self.root).storage["placement"], {"h3": "local", "ace": "external"})
        self.assertFalse(S.ASSUME_YES)                                       # --yes はその実行の間だけ
        S.offer_shortcut.assert_not_called()                                 # 画面からの入れ直しはアイコンを聞かない

    def test_storage_local_keeps_the_placement_when_setup_fails(self):
        conf = {"external_dir": str(self.ext), "placement": {"h3": "external"}}
        self.local.write_text(f"[storage]\nexternal_dir = '{self.ext}'\n[storage.placement]\nh3 = 'external'\n", encoding="utf-8")
        with mock.patch.object(S, "run_step", return_value=False):
            self.assertEqual(self.run_main("--only", "h3", "--storage", "local", "--yes", storage_conf=conf), 1)
        self.assertEqual(load_settings(self.root).storage["placement"], {"h3": "external"})

    def test_only_llm_with_storage_local_fetches_into_the_internal_tools_dir(self):
        from studio import llm
        seen = []
        conf = {"external_dir": str(self.ext), "placement": {"llm": "external"}}
        with mock.patch.object(S, "prefetch_llm", lambda cfg: seen.append(llm.tools_dir_of(cfg)) or True):
            self.assertEqual(self.run_main("--only", "llm", "--storage", "local", "--yes", storage_conf=conf), 0)
        self.assertEqual(seen, [self.root / "components" / "llm"])
        self.pre.assert_not_called()                                         # エンジンは触らない
        self.assertEqual(S.split_llm("h3,llm,upscale-rtxvsr"), (True, "h3,upscale-rtxvsr"))

    def test_a_bad_store_stops_before_anything_runs(self):
        blocker = touch(self.root / "ssd")
        self.assertEqual(self.run_main("--only", "h3", "--storage", str(blocker / "x")), 1)
        self.assertEqual(self.steps, [])
        self.assertFalse(self.local.exists())


class RefreshStorageTest(Base):
    def test_rewrites_files_in_place_and_keeps_their_times(self):
        f = touch(self.ext / "h3/prequant/transformer_int8/model.safetensors", "weights" * 1000)
        old = time.time() - 86400 * 400
        os.utime(f, (old, old))
        os.symlink(f, self.ext / "link.safetensors")
        storage.write_marker(self.ext)
        ino = f.stat().st_ino
        cfg = Settings({"storage": {"external_dir": str(self.ext)}}, self.root)
        self.assertEqual(S.refresh_storage(cfg), 0)
        self.assertEqual(f.read_text(), "weights" * 1000)
        self.assertNotEqual(f.stat().st_ino, ino)                            # 新しく書いた
        self.assertAlmostEqual(f.stat().st_mtime, old, delta=1)
        self.assertTrue(os.path.islink(self.ext / "link.safetensors"))
        self.assertFalse([p for p in self.ext.rglob("*.part")])
        self.assertIn("終わりました", self.text())

    def test_needs_a_connected_store(self):
        self.assertEqual(S.refresh_storage(Settings({}, self.root)), 1)
        self.assertEqual(S.refresh_storage(Settings({"storage": {"external_dir": str(self.ext)}}, self.root)), 1)
        self.assertIn("つながっていません", self.text())
        with mock.patch.object(S, "refresh_storage", return_value=0) as rs, mock.patch.object(S, "load_settings", return_value=Settings({}, self.root)):
            self.assertEqual(S.main(["--refresh-storage"]), 0)
        rs.assert_called_once()


class StatusAndShareTest(Base):
    def test_component_status_looks_inside_the_store(self):
        d = self.root / "h3"
        touch(d / "venv/bin/python")
        cfg = Settings({"storage": {"external_dir": str(self.ext), "placement": {"h3": "external", "ace": "external"}}}, self.root)
        self.assertEqual(S.component_status("h3", d, "linux", cfg=cfg), (True, False))
        (self.ext / "h3/prequant/transformer_int8").mkdir(parents=True)
        self.assertEqual(S.component_status("h3", d, "linux", cfg=cfg), (True, True))
        (self.ext / "ace/checkpoints/acestep-v15-turbo").mkdir(parents=True)
        self.assertTrue(S.component_status("ace", self.root / "ace", "linux", cfg=cfg)[1])
        self.assertFalse(S.component_status("h3", d, "linux")[1])           # cfg が無ければ今までどおりエンジンのフォルダ

    def test_te_is_not_shared_across_placements(self):
        cfg = Settings({"components": {"h3": {"dir": str(self.root / "h3")}, "h3image": {"dir": str(self.root / "img")}},
                        "storage": {"external_dir": str(self.ext), "placement": {"h3": "external"}}}, self.root)
        touch(self.ext / "h3/prequant/te_bnb-4bit_prune1/config.json")
        (self.root / "h3").mkdir()
        storage.write_marker(self.ext)
        self.assertEqual(S.share_h3_te(cfg, self.root / "h3", self.root / "img", self.local), {})
        self.assertIn("テキストエンコーダは共有しません", self.text())
        both = Settings({"components": {"h3": {"dir": str(self.root / "h3")}, "h3image": {"dir": str(self.root / "img")}},
                         "storage": {"external_dir": str(self.ext), "placement": {"h3": "external", "h3image": "external"}}}, self.root)
        out = S.share_h3_te(both, self.root / "h3", self.root / "img", self.local)
        self.assertEqual(out, {"H3IMG_TE_DIR": str((self.ext / "h3/prequant/te_bnb-4bit_prune1").resolve())})

    def test_step_env_leaves_explicit_values_alone(self):
        cfg = Settings({"components": {"h3image": {"env": {"HF_HUB_CACHE": "/mine"}}},
                        "storage": {"external_dir": str(self.ext), "placement": {"h3image": "external"}}}, self.root)
        env = S.storage_step_env("h3image", cfg)
        self.assertNotIn("HF_HUB_CACHE", env)
        self.assertEqual(env["H3IMG_CACHE_DIR"], str(self.ext / "h3image/cache"))          # 準備は倉庫に(作業場ではない)
        self.assertEqual(S.storage_step_env("ace", cfg), {})


if __name__ == "__main__":
    unittest.main()
