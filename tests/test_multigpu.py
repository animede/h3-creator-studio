# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""GPU が 2 枚以上ある PC でエンジンを 1 枚に寄せる処理と、仮想環境が不完全なときの文(2026-11-26)。"""
import os
import unittest
from pathlib import Path
from unittest import mock

from scripts import setup as S
from studio import gpu, i18n
from studio.scheduler import exit_message


class PinEnvTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(gpu.configure_devices, "auto")
        env = {k: v for k, v in os.environ.items() if k != "CUDA_VISIBLE_DEVICES"}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_one_gpu_untouched(self):
        self.assertEqual(gpu.pin_env({}, count=1), {})

    def test_two_gpus_pinned_to_managed(self):
        self.assertEqual(gpu.pin_env({}, count=2), {"CUDA_VISIBLE_DEVICES": "0", "CUDA_DEVICE_ORDER": "PCI_BUS_ID"})

    def test_studio_env_first_entry_is_managed(self):
        os.environ["CUDA_VISIBLE_DEVICES"] = "1"
        self.assertEqual(gpu._gpu_index(), 1)
        # 子の環境には os.environ が入るので、利用者の指定はそのまま
        self.assertEqual(gpu.pin_env(dict(os.environ), count=2), {})

    def test_component_env_untouched(self):
        self.assertEqual(gpu.pin_env({"CUDA_VISIBLE_DEVICES": "0,1"}, count=2), {})
        self.assertEqual(gpu.pin_env({"CUDA_VISIBLE_DEVICES": "-1"}, count=2), {})     # CPU 専用の LLM

    def test_devices_all(self):
        gpu.configure_devices("all")
        self.assertEqual(gpu.pin_env({}, count=2), {})

    def test_devices_index(self):
        gpu.configure_devices("1")
        self.assertEqual(gpu._gpu_index(), 1)
        self.assertEqual(gpu.pin_env({}, count=2), {"CUDA_VISIBLE_DEVICES": "1", "CUDA_DEVICE_ORDER": "PCI_BUS_ID"})

    def test_bad_value_warns(self):
        with self.assertLogs("studio.gpu", "WARNING"):
            self.assertEqual(gpu.parse_gpu_devices("second"), "auto")

    def test_parse_smi_count_index(self):
        g = gpu.parse_smi("0, PRO 6000, 1, 98000, 0\n1, A4000, 1, 16000, 0\n", 1)
        self.assertEqual((g["index"], g["count"], g["name"]), (1, 2, "A4000"))

    def test_procman_applies_pin(self):
        from studio import procman
        captured = {}

        class FakeSpec:
            name, label, dir, port, extra_env = "t", "T", ".", 1, {}
            def build_command(self, d): return ["x"]
            def env(self, d, p): return {}
        with mock.patch.object(gpu, "gpu_count", return_value=2), \
             mock.patch.object(procman.subprocess, "Popen", side_effect=lambda *a, **k: captured.update(k["env"]) or (_ for _ in ()).throw(OSError())), \
             mock.patch.object(procman, "LOG_DIR", procman.LOG_DIR):
            with self.assertRaises(OSError):
                procman.start(FakeSpec())
        self.assertEqual(captured["CUDA_VISIBLE_DEVICES"], "0")


class SetupPinTest(unittest.TestCase):
    """setup の手順も、管理役と同じ 1 枚に寄せる(Issue #4: RTX 5060 Ti 16GB × 2 で、画像のエンジンの準備が 2 枚目の GPU で OOM)。"""

    def setUp(self):
        self.addCleanup(gpu.configure_devices, "auto")
        env = {k: v for k, v in os.environ.items() if k not in ("CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER")}
        self.lines = []
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(gpu, "gpu_count", return_value=2),
                  mock.patch.object(S, "say", lambda s="": self.lines.append(s))):
            p.start()
            self.addCleanup(p.stop)

    def step_env(self, step, rc=0):
        with mock.patch.object(S.subprocess, "call", return_value=rc) as call:
            self.assertEqual(S.run_step(step, Path("/e")), rc == 0)
        return call.call_args.kwargs["env"]

    def test_step_runs_on_the_managed_gpu(self):
        env = self.step_env(S.Step("h3image: x", ["python"]))
        self.assertEqual((env["CUDA_VISIBLE_DEVICES"], env["CUDA_DEVICE_ORDER"]), ("0", "PCI_BUS_ID"))
        gpu.configure_devices("1")
        self.assertEqual(self.step_env(S.Step("h3image: x", ["python"]))["CUDA_VISIBLE_DEVICES"], "1")

    def test_one_gpu_and_devices_all_are_untouched(self):
        with mock.patch.object(gpu, "gpu_count", return_value=1):
            self.assertNotIn("CUDA_VISIBLE_DEVICES", self.step_env(S.Step("x", ["python"])))
        gpu.configure_devices("all")
        self.assertNotIn("CUDA_VISIBLE_DEVICES", self.step_env(S.Step("x", ["python"])))

    def test_user_choice_wins(self):
        self.assertEqual(self.step_env(S.Step("x", ["python"], env={"CUDA_VISIBLE_DEVICES": "0,1"}))["CUDA_VISIBLE_DEVICES"], "0,1")
        os.environ["CUDA_VISIBLE_DEVICES"] = "1"
        self.assertEqual(self.step_env(S.Step("x", ["python"]))["CUDA_VISIBLE_DEVICES"], "1")

    def test_retry_command_has_the_gpu_but_no_secrets(self):
        step = S.Step("h3image: x", ["python", "p.py"], env={"H3IMG_TE_DIR": "/te", "H3IMG_LLM_API_KEY": "secret"})
        with mock.patch.object(S, "is_win", lambda plat=None: False), mock.patch.object(S.h3imgcache, "_is_win", lambda plat=None: False):
            self.step_env(step, rc=1)
        out = "\n".join(self.lines)
        self.assertIn("  H3IMG_TE_DIR=/te CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=0 python p.py", out)
        self.assertNotIn("secret", out)

    def test_prepare_command_shows_the_gpu(self):
        env = gpu.pin_env({})
        self.assertEqual(S.h3imgcache.prepare_command(Path("/e"), 6, "linux", env),
                         "cd '/e' && CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=0 .venv/bin/python scripts/prepare_models.py --build-cache 6")
        self.assertIn("$env:CUDA_VISIBLE_DEVICES='0'; .\\.venv", S.h3imgcache.prepare_command(Path("C:/e"), 6, "win32", env))

    def test_gpu_info_reads_the_managed_gpu(self):
        rows = {"0": "RTX 5060 Ti, 16311\n", "1": "RTX 3060, 12288\n"}

        def run(argv, **kw):
            i = argv[argv.index("-i") + 1] if "-i" in argv else None
            if i is None:
                return mock.Mock(returncode=0, stdout="".join(rows.values()))
            return mock.Mock(returncode=0 if i in rows else 6, stdout=rows.get(i, "No devices were found\n"))
        with mock.patch.object(gpu, "find_nvidia_smi", return_value="nvidia-smi"), mock.patch.object(S.subprocess, "run", side_effect=run):
            self.assertEqual(S.gpu_info(), ("RTX 5060 Ti", 16311))
            gpu.configure_devices("1")
            self.assertEqual(S.gpu_info(), ("RTX 3060", 12288))
            gpu.configure_devices("7")                       # 無い番号なら、読める最初の GPU
            self.assertEqual(S.gpu_info(), ("RTX 5060 Ti", 16311))


class ExitMessageTest(unittest.TestCase):
    TAIL = "=== start\nC:\\x\\.venv\\Scripts\\python.exe: No module named uvicorn\n"

    def test_no_module(self):
        m = exit_message("MiniMax-H3-Image(画像)", "h3image", 1, self.TAIL)
        self.assertIn("Python 環境が不完全です(モジュール uvicorn がありません)", m)
        self.assertIn("setup.bat --only h3image", m)
        self.assertIn("./setup.sh --only h3image", m)
        en = i18n.tr(m, "en")
        self.assertIn("module uvicorn is missing", en)
        self.assertIn("Image (images)", en)

    def test_module_not_found_error(self):
        m = exit_message("X", "ace", 1, "ModuleNotFoundError: No module named 'torch.cuda'")
        self.assertIn("モジュール torch.cuda", m)

    def test_image_engine_without_text_encoder(self):
        from studio import h3imgcache
        tail = "RuntimeError: text_encoder キャッシュが見つかりません: C:\\e\\models\\te(H3IMG_TE_DIR)\n"
        self.assertEqual(exit_message("MiniMax-H3-Image(画像)", "h3image", 1, tail), h3imgcache.TE_MISSING_MESSAGE)
        self.assertEqual(exit_message("X", "ace", 1, tail), "X が途中で終了しました(終了コード 1)")   # 画像のエンジンだけ

    def test_other_exit(self):
        self.assertEqual(exit_message("X", "ace", 1, "Traceback\nRuntimeError: boom"), "X が途中で終了しました(終了コード 1)")


if __name__ == "__main__":
    unittest.main()
