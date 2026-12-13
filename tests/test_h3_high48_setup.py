# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""setup --h3-high48(高画質(48GB)の重みを手で足す)の判断と、studio/lite_setup.py の install_h3_high48 の手順。
取得も量子化もしない(道具は偽物)。この PC の ~/minimax-h3 と HF のキャッシュには触らない(すべて tmp)。"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from studio import h3cache, lite_setup
from tests.test_setup import S



def touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


BUILD_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "h3_high48_build.py"


class ParseAndSkipTest(unittest.TestCase):
    def test_flag_is_off_by_default(self):
        self.assertFalse(S.parse_args([]).h3_high48)
        a = S.parse_args(["--only", "h3", "--h3-high48"])
        self.assertTrue(a.h3_high48)
        self.assertFalse(a.h3_4bit or a.h3_best)

    def test_skip_reason_only_when_the_flag_does_not_apply(self):
        A = lambda **k: types.SimpleNamespace(**{"h3_high48": True, **k})
        ok = (True, False, 48 * 1024, ["h3"])
        self.assertIsNone(S.h3_high48_skip_reason(A(h3_high48=False), False, True, None, []))
        self.assertIsNone(S.h3_high48_skip_reason(A(), *ok))
        self.assertIsNone(S.h3_high48_skip_reason(A(), True, False, 44 * 1024, ["h3"]))          # 境は 44GiB ちょうどから
        self.assertIn("44GiB", S.h3_high48_skip_reason(A(), True, False, 44 * 1024 - 1, ["h3"]))
        self.assertIn("VRAM が分かりません", S.h3_high48_skip_reason(A(), True, False, None, ["h3"]))
        self.assertIn("ライト版", S.h3_high48_skip_reason(A(), True, True, 96 * 1024, ["h3"]))
        self.assertIn("--no-models", S.h3_high48_skip_reason(A(), False, False, 96 * 1024, ["h3"]))
        self.assertIn("--only に h3", S.h3_high48_skip_reason(A(), True, False, 96 * 1024, ["ace"]))
        self.assertIn("高画質(48GB)の重みは入れません", S.h3_high48_skip_reason(A(), True, False, None, ["h3"]))

    def test_needs_4bit_unless_it_is_installed_in_the_same_run(self):
        A = lambda **k: types.SimpleNamespace(**{"h3_high48": True, "h3_4bit": False, "h3_best": False, **k})
        self.assertTrue(S.h3_high48_needs_4bit(A(), False))
        self.assertFalse(S.h3_high48_needs_4bit(A(), True))
        self.assertFalse(S.h3_high48_needs_4bit(A(h3_4bit=True), False))
        self.assertFalse(S.h3_high48_needs_4bit(A(h3_best=True), False))
        self.assertFalse(S.h3_high48_needs_4bit(A(h3_high48=False), False))
        self.assertIn("--h3-4bit", S.H3_HIGH48_NEEDS_4BIT)

    def test_the_command_is_one_constant(self):
        self.assertEqual(h3cache.HIGH48_COMMAND, "setup --only h3 --h3-high48")        # ほかの案内(setup --h3-4bit)と同じ書き方
        self.assertIn(h3cache.HIGH48_COMMAND.split("setup ")[1], (S.__doc__ or ""))
        for text in (h3cache.HIGH48_MISSING_TEMPLATE, h3cache.missing_message("", high48=True)):
            self.assertIn("setup.bat --only h3 --h3-high48(Linux は ./setup.sh --only h3 --h3-high48)", text)
            self.assertNotIn("python scripts/setup.py", text)


class FakeTools:
    def __init__(self):
        self.lines, self.steps, self.fail_on = [], [], None
        self.Step = lambda label, argv, cwd=".", env=None: types.SimpleNamespace(label=label, argv=argv, cwd=cwd, env=env or {})

    def say(self, line):
        self.lines.append(line)

    def run_step(self, step, comp_dir):
        self.steps.append((step, comp_dir))
        if "fake" in step.env:
            self.on_run(step)
        return step.label != self.fail_on

    on_run = staticmethod(lambda step: None)


class InstallHigh48Test(unittest.TestCase):
    """手順: できていれば飛ばす → 資源を確かめる → 取得 → 量子化(GPU の小さなスクリプト)→ bf16 のシャードを 1 つずつ消す。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.d = self.root / "minimax-h3"
        touch(self.d / "core" / "pruned.py")
        self.pq = self.d / "models" / "prequant"
        self.hub = self.root / "hub"
        self.env = {"HF_HUB_CACHE": str(self.hub), "fake": "1"}
        snap = self.hub / "models--multimodalart--MiniMax-H3-Pruned" / "snapshots" / "abc" / "transformer_ref"
        self.snap = snap
        self.blobs = self.hub / "models--multimodalart--MiniMax-H3-Pruned" / "blobs"
        self.tools = FakeTools()
        self.tools.on_run = self.on_run
        self.free = mock.Mock(return_value=200.0)
        self.ram = mock.Mock(return_value=64.0)
        self.same = mock.Mock(return_value=True)
        self.py = "/engine/venv/bin/python"

    def on_run(self, step):
        """偽の取得(シャードと小さいファイルを置く)と、偽の量子化(キャッシュを置く)。失敗させる手順は何も置かない。"""
        if step.label == self.tools.fail_on:
            return
        if "取得" in step.label:
            for i in range(1, 4):
                blob = touch(self.blobs / f"sha{i}", b"x" * 10)
                self.snap.mkdir(parents=True, exist_ok=True)
                link = self.snap / f"diffusion_pytorch_model-0000{i}-of-00003.safetensors"
                if not link.is_symlink():                 # 取ってあれば、取得は何もしない(本物の snapshot_download と同じ)
                    os.symlink(blob, link)
            for small in ("config.json", "modeling_minimax_h3_pruned.py", "adaln_affine.safetensors", "diffusion_pytorch_model.safetensors.index.json"):
                touch(self.snap / small)
        elif "量子化" in step.label:
            for name in h3cache.HIGH48_FILES:
                touch(self.pq / h3cache.HIGH48_CACHE / name)

    def run_install(self, **kw):
        kw = {"free_fn": self.free, "ram_fn": self.ram, "same_fn": self.same, **kw}
        return lite_setup.install_h3_high48(None, self.tools, self.d, self.pq, self.env, self.py, **kw)

    def test_full_run_fetches_quantizes_and_removes_the_shards_by_name(self):
        self.assertTrue(self.run_install())
        fetch, build = [st for st, _ in self.tools.steps]
        self.assertEqual(fetch.argv[:2], [self.py, "-c"])
        self.assertIn("multimodalart/MiniMax-H3-Pruned", fetch.argv[2])
        self.assertIn("transformer_ref/*", fetch.argv[2])
        self.assertEqual(build.argv, [self.py, str(lite_setup.HIGH48_BUILD_SCRIPT), "--out", str(self.pq)])
        self.assertEqual(self.tools.steps[1][1], self.d)                 # エンジンのフォルダが cwd
        self.assertEqual(build.env["HF_HUB_CACHE"], str(self.hub))
        # シャード 3 つは symlink も実体も消え、小さい 4 つは残る
        self.assertEqual(sorted(p.name for p in self.snap.iterdir()),
                         ["adaln_affine.safetensors", "config.json", "diffusion_pytorch_model.safetensors.index.json", "modeling_minimax_h3_pruned.py"])
        self.assertEqual(list(self.blobs.iterdir()), [])
        said = "\n".join(self.tools.lines)
        for i in range(1, 4):
            self.assertIn(f"消しました: diffusion_pytorch_model-0000{i}-of-00003.safetensors", said)
        self.assertTrue(h3cache.high48_ready(self.d, {"H3_TRANSFORMER_PREQUANT_DIR": str(self.pq)}))

    def test_nothing_else_is_touched(self):
        other = touch(self.hub / "models--MiniMaxAI--MiniMax-H3" / "snapshots" / "x" / "transformer_ref" / "diffusion_pytorch_model-00001-of-00009.safetensors")
        base_cache = touch(self.pq / "transformer_ref_pruned_ck_w4a8" / "pruned_ck_w4a8_state.safetensors")
        self.assertTrue(self.run_install())
        self.assertTrue(other.is_file())               # 最高画質の bf16(別のリポジトリ)には触らない
        self.assertTrue(base_cache.is_file())          # 4bit にも触らない

    def shards(self):
        return [p for p in self.snap.iterdir() if "-of-" in p.name] if self.snap.is_dir() else []

    def test_already_built_is_skipped_and_only_setups_own_shards_are_removed(self):
        mark = self.pq / lite_setup.HIGH48_FETCH_MARK
        for name in h3cache.HIGH48_FILES:
            touch(self.pq / h3cache.HIGH48_CACHE / name)
        self.assertTrue(self.run_install())
        self.assertEqual(self.tools.steps, [])
        self.assertIn("あります", "\n".join(self.tools.lines))
        self.on_run(types.SimpleNamespace(label="取得"))               # 前からあったシャード(印が無い): 黙って消さない
        self.assertTrue(self.run_install())
        self.assertEqual(self.tools.steps, [])
        self.assertEqual(len(self.shards()), 3)
        self.assertIn("前からあったので残します", "\n".join(self.tools.lines))
        touch(mark)                                                        # この手順が取得した取り残し(印がある): 消す
        self.assertTrue(self.run_install(keep_source=True))             # keep_source なら残す
        self.assertEqual(len(self.shards()), 3)
        self.assertTrue(self.run_install())
        self.assertEqual(self.shards(), [])
        self.assertFalse(mark.exists())

    def test_shards_that_were_there_before_are_kept_after_a_build(self):
        self.on_run(types.SimpleNamespace(label="取得"))               # 自分で取ってあった人
        self.assertTrue(self.run_install())
        self.assertEqual(len(self.tools.steps), 2)
        self.assertEqual(len(self.shards()), 3)
        self.assertFalse((self.pq / lite_setup.HIGH48_FETCH_MARK).exists())
        self.assertIn("前からあったので残します", "\n".join(self.tools.lines))

    def test_a_rerun_after_a_failed_build_still_removes_what_setup_fetched(self):
        self.tools.fail_on = "h3: 8bit に量子化してキャッシュに保存(scripts/h3_high48_build.py。GPU を使います)"
        self.assertFalse(self.run_install())
        self.assertEqual(len(self.shards()), 3)
        self.assertTrue((self.pq / lite_setup.HIGH48_FETCH_MARK).is_file())
        self.tools.fail_on = None
        self.assertTrue(self.run_install())
        self.assertEqual(self.shards(), [])
        self.assertFalse((self.pq / lite_setup.HIGH48_FETCH_MARK).exists())

    def test_an_incomplete_cache_is_not_skipped(self):
        touch(self.pq / h3cache.HIGH48_CACHE / "config.json")           # state と meta が無い = 作りかけ
        self.assertTrue(self.run_install())
        self.assertEqual(len(self.tools.steps), 2)

    def test_not_enough_disk_stops_before_anything_runs(self):
        self.free.return_value = 55.0                                     # 38 + 20 + 余白 4 = 64 が要る(同じディスク)
        self.assertFalse(self.run_install())
        self.assertEqual(self.tools.steps, [])
        self.assertIn("ディスクの空きが足りません", "\n".join(self.tools.lines))
        self.free.return_value = 64.0
        self.assertTrue(self.run_install())

    def test_two_disks_are_checked_separately(self):
        self.same.return_value = False
        self.free.side_effect = lambda p: 45.0 if Path(p) == self.hub else 5.0
        self.assertFalse(self.run_install())
        self.assertIn("量子化キャッシュの置き場所", "\n".join(self.tools.lines))
        self.assertEqual(self.tools.steps, [])
        self.free.side_effect = lambda p: 45.0 if Path(p) == self.hub else 22.0
        self.assertTrue(self.run_install())

    def test_not_enough_memory_stops(self):
        self.ram.return_value = 44.0
        self.assertFalse(self.run_install())
        self.assertEqual(self.tools.steps, [])
        self.assertIn("空きメモリが足りません", "\n".join(self.tools.lines))
        self.ram.return_value = 45.0
        self.assertTrue(self.run_install())
        self.ram.return_value = None                                       # 測れなければ止めない(スクリプトが再び確かめる)
        self.assertTrue(self.run_install())

    def test_a_failed_fetch_or_build_keeps_the_shards(self):
        self.tools.fail_on = "h3: 8bit に量子化してキャッシュに保存(scripts/h3_high48_build.py。GPU を使います)"
        self.assertFalse(self.run_install())
        self.assertEqual(len([p for p in self.snap.iterdir() if "-of-" in p.name]), 3)      # 量子化が失敗したら、消さない
        self.tools.fail_on = [st.label for st, _ in self.tools.steps][0]
        self.tools.steps.clear()
        self.assertFalse(self.run_install())
        self.assertEqual(len(self.tools.steps), 1)                          # 取得で止まる(量子化は流さない)

    def test_a_build_that_leaves_no_cache_keeps_the_shards(self):
        self.tools.on_run = lambda step: self.on_run(step) if "取得" in step.label else None
        self.assertFalse(self.run_install())
        self.assertEqual(len([p for p in self.snap.iterdir() if "-of-" in p.name]), 3)
        self.assertIn("消さずに残します", "\n".join(self.tools.lines))

    def test_an_old_engine_is_refused(self):
        os.remove(self.d / "core" / "pruned.py")
        self.assertFalse(self.run_install())
        self.assertEqual(self.tools.steps, [])
        self.assertIn("古く", "\n".join(self.tools.lines))

    def test_shards_are_listed_by_name_with_the_engines_hub_rules(self):
        self.on_run(types.SimpleNamespace(label="取得"))
        names = [p.name for p in lite_setup.high48_shards({"HF_HUB_CACHE": str(self.hub)})]
        self.assertEqual(names, [f"diffusion_pytorch_model-0000{i}-of-00003.safetensors" for i in (1, 2, 3)])
        self.assertEqual(lite_setup.high48_shards({"HF_HUB_CACHE": str(self.root / "none")}), [])
        self.assertNotIn("*", "".join(names))

    def test_constants_match_the_spec(self):
        self.assertEqual((lite_setup.HIGH48_HF_GB, lite_setup.HIGH48_CACHE_GB, lite_setup.HIGH48_RAM_GB), (38, 20, 45))
        self.assertEqual(lite_setup.HIGH48_REPO, "multimodalart/MiniMax-H3-Pruned")


class BuildScriptTest(unittest.TestCase):
    """scripts/h3_high48_build.py の meta.json が、エンジン(core/runner.py の _transformer_prequant_metadata(pruned=True))と同じ鍵と値になる。"""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("h3_high48_build_for_test", BUILD_SCRIPT)
        cls.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.m)

    def test_meta_has_the_engines_keys(self):
        spec = types.SimpleNamespace(meta_quant_config="Int8DynamicActivationInt8WeightConfig+convrot", convrot=True)
        meta = self.m.build_meta(spec, "multimodalart/MiniMax-H3-Pruned", 256, "0.18", "2.12", "/hub/a", "/hub/b")
        self.assertEqual(meta, {
            "model_id": "MiniMaxAI/MiniMax-H3", "source_snapshot": "/hub/a", "torchao_version": "0.18", "torch_version": "2.12",
            "quant_config": "Int8DynamicActivationInt8WeightConfig+convrot",
            "modules_to_not_convert": ["audio_proj_in", "audio_proj_out", "context_embedder", "norm_out", "proj_in", "proj_out",
                                       "time_embedder", "time_proj", "token_refiner"],
            "pruned_repo": "multimodalart/MiniMax-H3-Pruned", "pruned_snapshot": "/hub/b", "convrot_group_size": 256})
        self.assertNotIn("convrot_group_size", self.m.build_meta(types.SimpleNamespace(meta_quant_config="x", convrot=False), "r", 256, "a", "b", None, None))

    def test_the_script_names_match_the_engine_when_it_is_here(self):
        engine = Path.home() / "minimax-h3" / "core"
        if not (engine / "runner.py").is_file():
            self.skipTest("この PC にエンジンが無い")
        src = (engine / "runner.py").read_text(encoding="utf-8")
        for key in ("model_id", "source_snapshot", "torchao_version", "torch_version", "quant_config", "modules_to_not_convert",
                    "pruned_repo", "pruned_snapshot", "convrot_group_size"):
            self.assertIn(f'"{key}"', src, key)
        self.assertIn('"Int8DynamicActivationInt8WeightConfig+convrot"', (engine / "pruned.py").read_text(encoding="utf-8"))
        self.assertEqual(self.m.QUANT, "int8dyn-convrot")
        for name in self.m.MODULES_TO_NOT_CONVERT:
            self.assertIn(f'"{name}"', src, name)

    def test_the_script_uses_the_engines_own_save_path_and_writes_atomically(self):
        text = BUILD_SCRIPT.read_text(encoding="utf-8")
        for needle in ("load_pruned_ref_fresh", "save_pruned_ref_cache", ".tmp", "tmp.rename(out)", "try_to_load_from_cache"):
            self.assertIn(needle, text)


if __name__ == "__main__":
    unittest.main()
