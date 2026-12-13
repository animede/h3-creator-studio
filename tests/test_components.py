# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio.components import ComponentNotInstalled, ace_gpu_env, default_budget_gb, get_spec, h3_gpu_env, h3_profile
from studio.config import Settings


def make_settings(root: Path, **dirs) -> Settings:
    comps = {n: {"dir": str(root / n)} for n in ("h3", "h3image", "ace", "aivis")}
    return Settings({"components": comps}, root)


def touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("")


def without_alloc(env):
    """PYTORCH_CUDA_ALLOC_CONF は実行環境の値に左右されるので、比べるときは外す。"""
    return {k: v for k, v in env.items() if k != "PYTORCH_CUDA_ALLOC_CONF"}


class ComponentsTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.root = Path(self._t.name)
        self.cfg = make_settings(self.root)

    def tearDown(self):
        self._t.cleanup()

    def spec(self, name):
        return get_spec(name, self.cfg)

    def test_missing_dir_raises_with_hint(self):
        for name in ("h3", "h3image", "ace", "aivis"):
            sp = self.spec(name)
            with self.assertRaises(ComponentNotInstalled) as cm:
                sp.build_command(sp.dir)
            self.assertIn("studio.local.toml", cm.exception.hint)

    def test_missing_python_raises(self):
        (self.root / "h3").mkdir()
        sp = self.spec("h3")
        with self.assertRaises(ComponentNotInstalled) as cm:
            sp.build_command(sp.dir)
        self.assertIn("setup", cm.exception.hint)

    def test_h3_linux_and_windows(self):
        touch(self.root / "h3" / "venv" / "bin" / "python")
        touch(self.root / "h3" / ".venv" / "Scripts" / "python.exe")
        sp = self.spec("h3")
        with mock.patch.object(sys, "platform", "linux"):
            cmd = sp.build_command(sp.dir)
        self.assertEqual(cmd[0], str(self.root / "h3" / "venv" / "bin" / "python"))
        self.assertEqual(cmd[1:], ["-u", "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", "8611"])
        with mock.patch.object(sys, "platform", "win32"):
            cmd = sp.build_command(sp.dir)
        self.assertEqual(cmd[0], str(self.root / "h3" / ".venv" / "Scripts" / "python.exe"))
        # 内蔵 LLM は動かさず、管理役の LLM(8701)を指す
        with mock.patch("studio.components.smi_mib", return_value=None):       # GPU を測れない(この PC の GPU に左右されない)。構成の環境変数は足さない
            self.assertEqual(without_alloc(sp.env(sp.dir, sp.port)), {"H3_LLM_LOCAL": "0", "H3_LLM_URL": "http://127.0.0.1:8701"})

    def test_h3image(self):
        touch(self.root / "h3image" / ".venv" / "bin" / "python")
        sp = self.spec("h3image")
        cmd = sp.build_command(sp.dir)
        self.assertEqual(cmd[1:], ["-u", "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8633"])
        self.assertEqual((sp.unload_path, sp.reload_path), ("/api/admin/unload", "/api/admin/load"))
        with mock.patch.dict("os.environ", {}, clear=False) as env:
            env.pop("H3IMG_STEPS", None)
            self.assertEqual(without_alloc(sp.env(sp.dir, sp.port)),
                             {"H3IMG_LLM_BASE_URL": "http://127.0.0.1:8701/v1", "H3IMG_LLM_MODEL": "gemma-4-E4B",
                              "H3IMG_STEPS": "6"})                     # 既定のステップ数は 6(studio/h3imgcache.py)

    def test_ace(self):
        touch(self.root / "ace" / "run_api_server_fast.sh")
        touch(self.root / "ace" / "run_api_server_fast.bat")
        sp = self.spec("ace")
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(sp.build_command(sp.dir), ["bash", "run_api_server_fast.sh"])
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(sp.build_command(sp.dir), ["cmd", "/c", "run_api_server_fast.bat"])
        with mock.patch("studio.components.smi_mib", return_value=16376):
            self.assertEqual(sp.env(sp.dir, sp.port), {"ACESTEP_API_HOST": "127.0.0.1", "ACESTEP_API_PORT": "8001"})
        with mock.patch("studio.components.smi_mib", return_value=8192):     # 8GB のカードは省メモリ設定が付く
            self.assertEqual(sp.env(sp.dir, sp.port)["ACESTEP_QUANTIZATION"], "int8_weight_only")
        self.assertFalse(sp.can_unload)
        self.assertTrue(sp.health_ok({"data": {"models_initialized": True}}))
        self.assertFalse(sp.health_ok({"data": {"models_initialized": False}}))

    def test_h3_gpu_env_reference_edge(self):
        # 参照画像を読む大きさ: 14GiB 未満は 768、それ以上は Windows だけ 1024(既定の 2048 は Windows で 1 回の確保が約 6.9GB。2026-11-26 の実機 ×3)
        # 20〜24GB 級(18GiB 以上 28GiB 未満: Colab L4 22.5GiB / 24GB 単騎)では exclusive モードでも H3_PROFILE=16gb を指定する
        for plat in ("linux", "win32"):
            self.assertEqual(h3_gpu_env(8188, plat), {"H3_REF_IMAGE_SHORT_EDGE": "768"})
            self.assertEqual(h3_gpu_env(12288, plat), {"H3_REF_IMAGE_SHORT_EDGE": "768"})      # RTX 3060 12GB
            self.assertEqual(h3_gpu_env(14335, plat), {"H3_REF_IMAGE_SHORT_EDGE": "768"})
        self.assertEqual([h3_gpu_env(m, "win32") for m in (16380, 32607, 97887, None)], [{"H3_REF_IMAGE_SHORT_EDGE": "1024"}] * 4)
        self.assertEqual(h3_gpu_env(24564, "win32"), {"H3_REF_IMAGE_SHORT_EDGE": "1024", "H3_PROFILE": "16gb"})
        self.assertEqual([h3_gpu_env(m, "linux") for m in (16376, 32607, 97887, None)], [{}] * 4)     # Linux はエンジンの既定(2048)
        self.assertEqual(h3_gpu_env(23034, "linux"), {"H3_PROFILE": "16gb"})                 # Colab L4 22.5GiB
        self.assertEqual(h3_gpu_env(24564, "linux"), {"H3_PROFILE": "16gb"})                 # 24GB 単騎
        with mock.patch("studio.components.smi_mib", lambda field: 8188):
            env = get_spec("h3", Settings({}, Path("/r"))).env(Path("/x"), 8611)
            self.assertEqual(env["H3_REF_IMAGE_SHORT_EDGE"], "768")
        with mock.patch("studio.components.smi_mib", lambda field: 16376):
            self.assertNotIn("H3_REF_IMAGE_SHORT_EDGE", get_spec("h3", Settings({}, Path("/r"))).env(Path("/x"), 8611))
        with mock.patch("studio.components.smi_mib", lambda field: 23034):
            self.assertEqual(get_spec("h3", Settings({}, Path("/r"))).env(Path("/x"), 8611)["H3_PROFILE"], "16gb")

    def test_ace_gpu_env_only_below_10gib(self):
        recipe = {"ACESTEP_GPU_PROFILE": "12gb", "ACESTEP_LM_OFFLOAD_TO_CPU": "1", "ACESTEP_RESIDENT_COMPONENTS": "none",
                  "ACESTEP_VAE_DECODE_CHUNK_SIZE": "128", "ACESTEP_QUANTIZATION": "int8_weight_only"}
        self.assertEqual(ace_gpu_env(8188), recipe)          # RTX 3050 8GB / 3060 Ti など
        self.assertEqual(ace_gpu_env(10239), recipe)
        self.assertEqual(ace_gpu_env(10240), {})             # 10GiB 以上は ACE の自動選択に任せる
        self.assertEqual(ace_gpu_env(16376), {})
        self.assertEqual(ace_gpu_env(None), {})              # nvidia-smi が無ければ何も足さない

    def test_default_budgets_from_total_vram(self):
        gib = 1024
        self.assertEqual([default_budget_gb(n, 96 * gib) for n in ("h3", "h3image", "ace", "aivis")], [48, 31, 14, None])
        self.assertEqual([default_budget_gb(n, 80 * gib) for n in ("h3", "h3image", "ace")], [40, 28, 14])
        self.assertEqual([round(default_budget_gb(n, 48 * gib), 2) for n in ("h3", "h3image", "ace")], [24, 16.8, 14])
        self.assertEqual(default_budget_gb("h3", 200 * gib), 48)           # 上限(h3 は 48、h3image は 31)
        self.assertEqual(default_budget_gb("h3image", 200 * gib), 31)

    def test_h3_profile_is_the_largest_that_fits_the_budget(self):
        self.assertEqual([h3_profile(g) for g in (96, 90, 80, 48, 47.8, 40, 32, 24, 16, 12, 8, 6)],
                         ["96gb", "80gb", "80gb", "48gb", "32gb", "32gb", "32gb", "16gb", "16gb", "8gb", "8gb", "8gb"])
        # 既定の利用枠(nvidia-smi の総量 MiB): A100 40GB / L40S / A6000(H3 = 20〜24GiB)は 16gb、A100 80GB / RTX PRO 6000(40〜47.8GiB)は 32gb
        # (2026-11-26 の実測で、上げない)
        self.assertEqual([h3_profile(default_budget_gb("h3", mib)) for mib in (40960, 46068, 49140, 81920, 97887)], ["16gb"] * 3 + ["32gb"] * 2)

    def test_budget_env_for_share(self):
        gib = 1024
        h3, h3image, ace = self.spec("h3"), self.spec("h3image"), self.spec("ace")
        # H3_VRAM_LIMIT_GB は 10 進の GB で、CUDA の固定分(0.75GiB)を引いた分: (24 - 0.75) × 1.0737 = 24.96
        self.assertEqual(h3.budget_env(48 * gib), {"H3_PROFILE": "48gb", "H3_VRAM_LIMIT_GB": "50.73"})
        self.assertEqual(h3.budget_env(24 * gib), {"H3_PROFILE": "16gb", "H3_VRAM_LIMIT_GB": "24.96"})
        self.assertEqual(h3.budget_env(int(47.8 * gib)), {"H3_PROFILE": "32gb", "H3_VRAM_LIMIT_GB": "50.52"})
        self.assertEqual(h3.budget_env(7 * gib), {"H3_PROFILE": "8gb", "H3_VRAM_LIMIT_GB": "6.71"})
        self.assertEqual(h3image.budget_env(31 * gib), {"H3IMG_VRAM_GB": "31"})
        self.assertEqual(h3image.budget_env(int(16.8 * gib)), {"H3IMG_VRAM_GB": "16"})       # 整数の GiB(切り捨て)
        self.assertEqual(ace.budget_env(14 * gib), {"ACESTEP_GPU_PROFILE": "16gb"})
        self.assertEqual(ace.budget_env(13 * gib), {"ACESTEP_GPU_PROFILE": "12gb"})
        self.assertEqual(ace.budget_env(10 * gib), {"ACESTEP_GPU_PROFILE": "12gb"})
        small = ace.budget_env(9 * gib)                                                       # 10GiB 未満は、8GB のカード向けの省メモリ設定も
        self.assertEqual((small["ACESTEP_GPU_PROFILE"], small["ACESTEP_QUANTIZATION"], small["ACESTEP_RESIDENT_COMPONENTS"]),
                         ("12gb", "int8_weight_only", "none"))
        self.assertEqual(self.spec("aivis").budget_env(8 * gib), {})                          # CPU のエンジンに利用枠は無い

    def test_budget_override_comes_from_settings(self):
        cfg = Settings({"components": {"h3": {"dir": "x", "vram_budget_gb": 40}, "h3image": {"dir": "y"}}}, self.root)
        self.assertEqual((get_spec("h3", cfg).vram_budget_gb, get_spec("h3image", cfg).vram_budget_gb), (40.0, None))

    def test_aivis(self):
        touch(self.root / "aivis" / "Linux-x64" / "run")
        touch(self.root / "aivis" / "run.exe")
        sp = self.spec("aivis")
        with mock.patch.object(sys, "platform", "linux"):
            cmd = sp.build_command(sp.dir)
        self.assertEqual(cmd, [str(self.root / "aivis" / "Linux-x64" / "run"), "--host", "127.0.0.1", "--port", "10101"])
        with mock.patch.object(sys, "platform", "win32"):
            cmd = sp.build_command(sp.dir)
        self.assertEqual(cmd[0], str(self.root / "aivis" / "run.exe"))
        self.assertNotIn("--use_gpu", cmd)
        self.assertFalse(sp.uses_gpu)


if __name__ == "__main__":
    unittest.main()


class AgentSpecTest(unittest.TestCase):
    def test_agent_spec_enabled_flag_and_generated_config(self):
        import sys, tempfile
        from pathlib import Path
        from studio import components
        from studio.config import load_settings
        root = Path(tempfile.mkdtemp())
        (root / "studio.toml").write_text('port = 8700\n[components.agent]\nport = 8710\nenabled = false\n', encoding="utf-8")
        cfg = load_settings(root)
        self.assertFalse(components.agent_installed(cfg))                              # enabled = false: 部品として扱わない
        self.assertNotIn("agent", components.all_specs(cfg))
        (root / "studio.local.toml").write_text('[components.agent]\nenabled = true\n[agent]\nauto_approve = true\n', encoding="utf-8")
        cfg = load_settings(root)
        self.assertFalse(components.agent_installed(cfg))                              # creator_agent/ が無い
        (root / "creator_agent" / "yuzu_agent").mkdir(parents=True)
        (root / "creator_agent" / "yuzu_agent" / "__main__.py").write_text("")
        self.assertTrue(components.agent_installed(cfg))
        spec = components.get_spec("agent", cfg)
        self.assertEqual((spec.port, spec.uses_gpu, spec.health_path, spec.dir), (8710, False, "/", root / "creator_agent"))
        cmd = spec.build_command(spec.dir)
        self.assertEqual(cmd, [sys.executable, "-m", "yuzu_agent"])                    # 管理役の仮想環境で動く
        env = spec.env(spec.dir, 8710)
        self.assertEqual(env["YUZU_AGENT_CONFIG"], str(root / "outputs" / "agent" / "config.toml"))
        self.assertEqual(env["PYTHONPATH"], str(root / "creator_agent"))
        import tomllib
        conf = tomllib.loads((root / "outputs" / "agent" / "config.toml").read_text(encoding="utf-8"))     # 起動のたびに書く
        self.assertEqual((conf["llm"]["provider"], conf["llm"]["tools"], conf["app"]["auto_approve"], conf["app"]["port"]), ("studio", "core", True, 8710))
        self.assertEqual(conf["studio"]["url"], "http://127.0.0.1:8700")
        self.assertEqual(conf["app"]["data_dir"], str((root / "outputs" / "agent").resolve()))

    def test_agent_tools_mode(self):
        from studio import components
        from studio.config import Settings
        from pathlib import Path
        self.assertEqual(components.agent_tools_mode(Settings({"llm": {"model": "e4b"}}, Path("/x"))), "core")
        self.assertEqual(components.agent_tools_mode(Settings({"llm": {"model": "26b-a4b"}}, Path("/x"))), "full")
        self.assertEqual(components.agent_tools_mode(Settings({"llm": {"model": "e4b"}, "agent": {"tools": "full"}}, Path("/x"))), "full")
        # 自分の LLM は全部。接続先を持つ登録(base_url と model)が要る: 空の provider = "openai" は登録にならず同梱 LLM(縮退)になる(studio/agent_llm.py)
        self.assertEqual(components.agent_tools_mode(Settings({"agent": {"provider": "openai", "base_url": "http://x/v1", "model": "m"}}, Path("/x"))), "full")
        text = components.agent_config_text(Settings({"agent": {"provider": "openai", "base_url": "http://x/v1", "model": "m", "api_key_file": "~/k"}}, Path("/x")))
        self.assertIn('provider = "studio"', text)             # 接続先は書かない: エージェントが毎回管理役に聞く(POST /api/agent/llm/ensure)
        self.assertNotIn("base_url", text)
