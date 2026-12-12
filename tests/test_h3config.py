# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""H3 の構成(標準の構成 / 最高画質)・画の傾向・仕上がり・32GB 級の大きさの上限(studio/h3config.py)。"""
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio import components, config, h3config, main, mv
from studio.config import Settings, load_settings
from studio.handlers import h3
from tests.test_mv import MvBase

GIB = 1024
T5090 = 32607            # RTX 5090(32GB 級)
T24 = 24 * GIB
CRISP, SOFT = h3config.LOOK_FILES["crisp"], h3config.LOOK_FILES["soft"]


def make_cfg(root: Path, h3_section: dict = None, env: dict = None, lite: bool = False, cache: str = None) -> Settings:
    """h3 のフォルダ(root/h3)を持つ設定。cache = "safetensors" / "pt" なら 4bit の重みを置く。"""
    comp = {"dir": str(root / "h3")}
    if env:
        comp["env"] = env
    data = {"components": {"h3": comp}, "h3": h3_section or {}}
    if lite:
        data["edition"] = {"lite": True}
    if cache:
        for name in h3config.W4A8_CACHES:
            d = root / "h3" / "models" / "prequant" / name
            d.mkdir(parents=True, exist_ok=True)
            (d / ("pruned_ck_w4a8_state." + cache)).write_bytes(b"x")
    return Settings(data, root)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        p = mock.patch.dict(os.environ)       # エンジンの置き場所の環境変数に左右されない
        p.start()
        self.addCleanup(p.stop)
        for k in ("H3_TRANSFORMER_PREQUANT_DIR", "H3_TE_PREQUANT_DIR", "H3_PROFILE"):
            os.environ.pop(k, None)


class TotalMibTest(Base):
    """総 VRAM の取り方を 1 つにする(h3config.total_mib): 管理役の値 → 無ければ nvidia-smi → sched が無ければ None。"""

    def test_sched_value_then_smi_then_none(self):
        self.assertEqual(h3config.total_mib(types.SimpleNamespace(total_mib=T5090)), T5090)
        with mock.patch("studio.gpu.smi_mib", return_value=97887) as smi:
            self.assertEqual(h3config.total_mib(types.SimpleNamespace(total_mib=None)), 97887)
            smi.assert_called_once_with("total")
            self.assertIsNone(h3config.total_mib(None))                  # テスト・道具の単体: 測らない
            smi.assert_called_once()

    def test_resolve_can_preview_a_saved_value_before_writing(self):
        cfg = make_cfg(self.root, cache="safetensors")
        self.assertEqual(h3config.resolve(cfg, T5090)["config"], "standard")
        self.assertEqual(h3config.resolve(cfg, T5090, saved_override={"config": "best"})["config"], "best")
        self.assertEqual(h3config.resolve(cfg, T5090, saved_override={"config": None, "look": "soft"})["look"], "soft")      # None は「そのまま」
        self.assertEqual(h3config.saved(cfg), {"config": None, "look": "crisp"})                                             # 書いていない

    def test_fast_note_only_where_fast_has_no_effect(self):
        std, best = make_cfg(self.root, cache="safetensors"), make_cfg(self.root, {"config": "best"}, cache="safetensors")
        self.assertEqual(h3config.fast_note(std, T5090, "fast"), "")
        self.assertEqual(h3config.fast_note(best, T5090, "fast"), h3config.FAST_INEFFECTIVE)
        self.assertEqual(h3config.fast_note(std, 24 * GIB, "fast"), h3config.FAST_INEFFECTIVE)
        self.assertEqual(h3config.fast_note(best, T5090, "standard"), "")
        self.assertEqual(h3config.describe("best", "custom"), "最高画質・書いた LoRA")


class ResolveTest(Base):
    def test_not_available_below_28gib_lite_or_unknown(self):
        for total in (None, 0, 28 * GIB - 1, 24 * GIB, 8 * GIB):
            r = h3config.resolve(make_cfg(self.root, cache="safetensors"), total)
            self.assertFalse(r["available"], total)
            self.assertEqual((r["config"], r["look"], r["env"]), ("best", "soft", {}))
        lite = h3config.resolve(make_cfg(self.root, lite=True, cache="safetensors"), T5090)
        self.assertFalse(lite["available"])
        self.assertEqual(lite["env"], {})
        self.assertTrue(h3config.resolve(make_cfg(self.root), 28 * GIB)["available"])      # 境は 28GiB ちょうどから

    def test_default_follows_the_4bit_cache(self):
        no = h3config.resolve(make_cfg(self.root), T5090)
        self.assertEqual((no["config"], no["look"], no["warning"]), ("best", "crisp", None))
        self.assertEqual(no["env"], {"H3_TURBO_LORA_FILE": CRISP})          # 最高画質でも画の傾向は env で選ぶ
        for ext in ("safetensors", "pt"):
            with tempfile.TemporaryDirectory() as t:
                r = h3config.resolve(make_cfg(Path(t), cache=ext), T5090)
                self.assertEqual((r["config"], r["w4a8"]), ("standard", True), ext)
                self.assertEqual(r["env"], {"H3_TURBO_LORA_FILE": CRISP, "H3_PROFILE": "w4a8"})

    def test_chosen_standard_without_4bit_falls_back_with_a_warning(self):
        r = h3config.resolve(make_cfg(self.root, {"config": "standard"}), T5090)
        self.assertEqual(r["config"], "best")
        self.assertNotIn("H3_PROFILE", r["env"])
        self.assertIn("4bit", r["warning"])
        ok = h3config.resolve(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090)      # 4bit があっても、最高画質を選べば最高画質
        self.assertEqual((ok["config"], ok["warning"], "H3_PROFILE" in ok["env"]), ("best", None, False))

    def test_the_4bit_base_is_needed_too(self):
        # MV 用モデル(ref)だけでは足りない: 標準の構成は文章から動画でも 4bit の本体(base)を読む
        with tempfile.TemporaryDirectory() as t:
            cfg = make_cfg(Path(t), {"config": "standard"})
            d = Path(t) / "h3" / "models" / "prequant" / h3config.W4A8_CACHE
            d.mkdir(parents=True)
            (d / "pruned_ck_w4a8_state.safetensors").write_bytes(b"x")
            r = h3config.resolve(cfg, T5090)
            self.assertEqual((r["config"], r["w4a8"]), ("best", False))
            self.assertIn("transformer_base_pruned_ck_w4a8", r["warning"])

    def test_look_chooses_the_lora_file(self):
        self.assertEqual(h3config.resolve(make_cfg(self.root, {"look": "soft"}), T5090)["env"]["H3_TURBO_LORA_FILE"], SOFT)
        self.assertEqual(h3config.resolve(make_cfg(self.root, {"look": "nonsense"}), T5090)["look"], "crisp")      # 読めない値は既定

    def test_hand_written_env_wins_and_is_reported(self):
        cfg = make_cfg(self.root, {"config": "standard"}, env={"H3_PROFILE": "32gb", "H3_TURBO_LORA_FILE": SOFT}, cache="safetensors")
        r = h3config.resolve(cfg, T5090)
        self.assertEqual((r["config"], r["look"]), ("best", "soft"))      # 実際に動くのは書いた env
        self.assertEqual(set(r["manual"]), {"H3_PROFILE", "H3_TURBO_LORA_FILE"})
        spec = components.get_spec("h3", cfg)
        with mock.patch("studio.components.smi_mib", return_value=T5090):
            merged = {**spec.env(spec.dir, spec.port), **spec.extra_env}      # procman.start と同じ重ね方(書いた env が後)
        self.assertEqual((merged["H3_PROFILE"], merged["H3_TURBO_LORA_FILE"]), ("32gb", SOFT))
        w = h3config.resolve(make_cfg(self.root, env={"H3_PROFILE": "w4a8"}), T5090)       # 手書きの w4a8 は標準の構成として扱う
        self.assertEqual(w["config"], "standard")


class SettingsFileTest(Base):
    def test_save_writes_the_local_toml_and_memory(self):
        cfg = make_cfg(self.root)
        h3config.save(cfg, "standard", "soft")
        text = (self.root / "studio.local.toml").read_text(encoding="utf-8")
        self.assertIn("[h3]", text)
        self.assertEqual(cfg.h3, {"config": "standard", "look": "soft"})
        again = load_settings(self.root)
        self.assertEqual(h3config.saved(again), {"config": "standard", "look": "soft"})
        h3config.save(cfg, look="crisp")         # 片方だけ。もう片方は残る
        self.assertEqual(h3config.saved(load_settings(self.root)), {"config": "standard", "look": "crisp"})
        with self.assertRaises(ValueError):
            h3config.save(cfg, "fast")

    def test_write_local_value_keeps_other_sections(self):
        (self.root / "studio.local.toml").write_text("[components.h3]\ndir = 'x'\n\n[h3]  # メモ\nconfig = 'best'\n", encoding="utf-8")
        cfg = Settings({}, self.root)
        h3config.save(cfg, "standard")
        data = load_settings(self.root)
        self.assertEqual(data.h3["config"], "standard")
        self.assertEqual(data.components["h3"]["dir"], "x")


class SpecEnvTest(Base):
    def spec(self, cfg):
        return components.get_spec("h3", cfg)

    def env(self, cfg, total):
        sp = self.spec(cfg)
        with mock.patch("studio.components.smi_mib", return_value=total):
            return sp.env(sp.dir, sp.port)

    def test_exclusive_env(self):
        std = make_cfg(self.root, cache="safetensors")
        e = self.env(std, T5090)
        self.assertEqual((e["H3_PROFILE"], e["H3_TURBO_LORA_FILE"]), ("w4a8", CRISP))
        best = self.env(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090)
        self.assertNotIn("H3_PROFILE", best)
        self.assertEqual(best["H3_TURBO_LORA_FILE"], CRISP)
        self.assertEqual(self.env(make_cfg(self.root, {"look": "soft"}), T5090)["H3_TURBO_LORA_FILE"], SOFT)

    def test_below_28gib_and_lite_are_unchanged(self):
        for total in (T24, 12 * GIB, None):
            e = self.env(make_cfg(self.root, cache="safetensors"), total)
            self.assertNotIn("H3_TURBO_LORA_FILE", e, total)
            self.assertNotEqual(e.get("H3_PROFILE"), "w4a8", total)
        self.assertEqual(self.env(make_cfg(self.root, cache="safetensors"), T24)["H3_PROFILE"], "16gb")      # 24GB 級の 16gb 級はそのまま
        lite = self.env(make_cfg(self.root, lite=True, env={"H3_PROFILE": "lite"}, cache="safetensors"), T5090)
        self.assertNotIn("H3_TURBO_LORA_FILE", lite)
        self.assertNotIn("H3_PROFILE", lite)         # ライト版の lite は [components.h3.env] から来る(spec.extra_env)

    def test_share_budget_env_replaces_the_tier_with_w4a8(self):
        sp = self.spec(make_cfg(self.root, cache="safetensors"))
        with mock.patch("studio.components.smi_mib", return_value=96 * GIB):
            e = sp.budget_env(48 * GIB)
        self.assertEqual(e["H3_PROFILE"], "w4a8")
        self.assertEqual(e["H3_VRAM_LIMIT_GB"], components.h3_budget_env(48 * GIB)["H3_VRAM_LIMIT_GB"])      # 上限はいままでの計算のまま
        best = self.spec(make_cfg(self.root, {"config": "best"}, cache="safetensors"))
        with mock.patch("studio.components.smi_mib", return_value=96 * GIB):
            self.assertEqual(best.budget_env(48 * GIB), components.h3_budget_env(48 * GIB))
        with tempfile.TemporaryDirectory() as t:
            no4 = self.spec(make_cfg(Path(t)))
            with mock.patch("studio.components.smi_mib", return_value=48 * GIB):
                self.assertEqual(no4.budget_env(24 * GIB)["H3_PROFILE"], components.h3_profile(24))      # 4bit が無ければ、級の名前のまま

    def test_share_default_budget_is_at_least_31gib_in_standard(self):
        std, best = self.spec(make_cfg(self.root, cache="safetensors")), self.spec(make_cfg(self.root, {"config": "best"}, cache="safetensors"))
        with mock.patch("studio.components.smi_mib", return_value=40 * GIB):
            self.assertEqual(std.budget_default(40 * GIB), 31)            # 40GiB の半分 = 20 → 31
            self.assertEqual(best.budget_default(40 * GIB), 20)
        with mock.patch("studio.components.smi_mib", return_value=96 * GIB):
            self.assertEqual(std.budget_default(96 * GIB), 48)            # 半分が 48 なら、そのまま
        small = self.spec(make_cfg(self.root, cache="safetensors"))
        with mock.patch("studio.components.smi_mib", return_value=T24):
            self.assertEqual(small.budget_default(T24), 12)               # 28GiB 未満は、いままでの値

    def test_start_note_warns_only_when_the_choice_cannot_be_kept(self):
        sp = self.spec(make_cfg(self.root, {"config": "standard"}))
        with mock.patch("studio.components.smi_mib", return_value=T5090):
            self.assertIn("4bit", sp.start_note())
        sp2 = self.spec(make_cfg(self.root))
        with mock.patch("studio.components.smi_mib", return_value=T5090):
            self.assertIsNone(sp2.start_note())


class LeanBlockTest(Base):
    """H3 が使える VRAM(exclusive = 総 VRAM、share = 利用枠)が 40GiB 以上なら lean block を外す。"""

    def spec(self, **kw):
        return components.get_spec("h3", make_cfg(self.root, cache="safetensors", **kw))

    def exclusive(self, total, **kw):
        sp = self.spec(**kw)
        with mock.patch("studio.components.smi_mib", return_value=total):
            return sp.env(sp.dir, sp.port)

    def test_exclusive_boundary_at_40gib(self):
        self.assertNotIn("H3_LEAN_BLOCK", self.exclusive(T5090))                  # 32GB の exclusive は外さない
        self.assertNotIn("H3_LEAN_BLOCK", self.exclusive(40 * GIB - 1))
        self.assertEqual(self.exclusive(40 * GIB)["H3_LEAN_BLOCK"], "0")
        self.assertEqual(self.exclusive(96 * GIB)["H3_LEAN_BLOCK"], "0")

    def test_best_config_never_touches_lean_block(self):
        cfg = make_cfg(self.root, {"config": "best"}, cache="safetensors")
        sp = components.get_spec("h3", cfg)
        with mock.patch("studio.components.smi_mib", return_value=96 * GIB):
            self.assertNotIn("H3_LEAN_BLOCK", sp.env(sp.dir, sp.port))
            self.assertNotIn("H3_LEAN_BLOCK", sp.budget_env(47 * GIB))

    def test_share_uses_the_budget_not_the_total(self):
        sp = self.spec()
        with mock.patch("studio.components.smi_mib", return_value=96 * GIB):
            self.assertEqual(sp.budget_env(int(47.8 * GIB))["H3_LEAN_BLOCK"], "0")      # 96GB の share(利用枠 47.8GiB)は外す
        with mock.patch("studio.components.smi_mib", return_value=48 * GIB):
            e = sp.budget_env(31 * GIB)                                                    # 48GB の share(利用枠 31GiB)は外さない
            self.assertEqual(e["H3_LEAN_BLOCK"], h3config.LEAN_DEFAULT)
            self.assertEqual(sp.budget_env(40 * GIB - 1)["H3_LEAN_BLOCK"], h3config.LEAN_DEFAULT)
            self.assertEqual(sp.budget_env(40 * GIB)["H3_LEAN_BLOCK"], "0")
        # 総 VRAM が大きくても、share の spec.env の 0 は budget_env が明示の値で上書きする
        with mock.patch("studio.components.smi_mib", return_value=48 * GIB):
            merged = {**sp.env(sp.dir, sp.port), **sp.budget_env(31 * GIB)}
        self.assertEqual(merged["H3_LEAN_BLOCK"], h3config.LEAN_DEFAULT)

    def test_hand_written_lean_block_wins(self):
        sp = self.spec(env={"H3_LEAN_BLOCK": "4096"})
        with mock.patch("studio.components.smi_mib", return_value=96 * GIB):
            merged = {**sp.env(sp.dir, sp.port), **sp.extra_env}
        self.assertEqual(merged["H3_LEAN_BLOCK"], "4096")

    def test_size_cap_follows_the_usable_vram(self):
        cfg = make_cfg(self.root, cache="safetensors")
        self.assertEqual(h3config.size_cap(cfg, 48 * GIB, "share"), 15.5e6)         # 48GB の share: 利用枠 31GiB → 上限あり
        self.assertIsNone(h3config.size_cap(cfg, 48 * GIB, "exclusive"))            # 48GB の exclusive: 総 VRAM 48GiB → なし
        self.assertIsNone(h3config.size_cap(cfg, 96 * GIB, "share"))                # 96GB の share(利用枠 48GiB)
        self.assertEqual(h3config.size_cap(cfg, T5090, "exclusive"), 15.5e6)
        self.assertEqual(h3config.usable_mib(cfg, 48 * GIB, "share"), 31 * GIB)
        with self.assertRaises(ValueError):
            h3.check_vram_budget("h3.ref2va", {"width": 1344, "height": 1344, "seconds": 10}, 48 * GIB, cfg, mode="share")
        h3.check_vram_budget("h3.ref2va", {"width": 1344, "height": 1344, "seconds": 10}, 48 * GIB, cfg, mode="exclusive")


class RequestTest(Base):
    def test_reference_edge_only_in_standard(self):
        std = make_cfg(self.root, cache="safetensors")
        self.assertEqual(h3config.reference_edge(std, T5090, "standard"), 2048)
        self.assertEqual(h3config.reference_edge(std, T5090, "fast"), 1024)
        self.assertEqual(h3config.reference_edge(std, T5090, None), 2048)
        self.assertIsNone(h3config.reference_edge(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090, "fast"))
        self.assertIsNone(h3config.reference_edge(std, T24, "fast"))
        self.assertIsNone(h3config.reference_edge(make_cfg(self.root, lite=True, cache="safetensors"), T5090, "fast"))
        with self.assertRaises(ValueError):
            h3config.reference_edge(std, T5090, "draft")

    def test_h3_request_carries_the_edge(self):
        std = make_cfg(self.root, cache="safetensors")
        ctx = types.SimpleNamespace(sched=types.SimpleNamespace(total_mib=T5090))
        with mock.patch.object(config, "settings", std):
            self.assertEqual(h3.reference_edge_field(ctx, "fast"), {"reference_image_short_edge": "1024"})
            self.assertEqual(h3.reference_edge_field(ctx, "standard"), {"reference_image_short_edge": "2048"})
            with mock.patch("studio.gpu.smi_mib", return_value=None):      # 管理役に総 VRAM が無ければ測り直す。測れなければ付けない
                self.assertEqual(h3.reference_edge_field(types.SimpleNamespace(sched=types.SimpleNamespace(total_mib=None)), "fast"), {})
        with mock.patch.object(config, "settings", make_cfg(self.root, {"config": "best"}, cache="safetensors")):
            self.assertEqual(h3.reference_edge_field(ctx, "fast"), {})

    def test_normalize_keeps_finish_for_reference_modes_only(self):
        with mock.patch.object(h3.h3cache, "check_ref_cache"):
            out = h3.normalize("h3.ref2va", {"prompt": "p", "references": ["a"], "finish": "fast"})
            self.assertEqual(out["finish"], "fast")
            self.assertEqual(h3.normalize("h3.ref2va", {"prompt": "p", "references": ["a"]})["finish"], "standard")
            with self.assertRaises(ValueError):
                h3.normalize("h3.ref2va", {"prompt": "p", "references": ["a"], "finish": "x"})
        self.assertNotIn("finish", h3.normalize("h3.t2va", {"prompt": "p", "seconds": 5}))


class SizeCapTest(Base):
    def params(self, w, h, s, kind="h3.ref2va"):
        return {"width": w, "height": h, "seconds": s}

    def test_cap_in_32gb_class_standard(self):
        std = make_cfg(self.root, cache="safetensors")
        h3.check_vram_budget("h3.ref2va", self.params(1344, 768, 15), T5090, std)           # 15.48M はちょうど収まる
        h3.check_vram_budget("h3.t2va", self.params(1344, 768, 15), 28 * GIB, std)
        with self.assertRaises(ValueError) as cm:
            h3.check_vram_budget("h3.ref2va", self.params(1344, 1344, 10), T5090, std)       # 18M
        self.assertIn("設定で最高画質に切り替えれば作れます", str(cm.exception))
        self.assertIn("1344×1344", str(cm.exception))
        with self.assertRaises(ValueError):
            h3.check_vram_budget("h3.t2va", self.params(1536, 1536, 8), T5090, std)

    def test_cap_does_not_apply_elsewhere(self):
        std = make_cfg(self.root, cache="safetensors")
        best = make_cfg(self.root, {"config": "best"}, cache="safetensors")
        h3.check_vram_budget("h3.ref2va", self.params(1344, 1344, 10), T5090, best)            # 最高画質は上限なし(いままでどおり)
        h3.check_vram_budget("h3.ref2va", self.params(1344, 1344, 15), 40 * GIB, std)         # 40GiB 以上は上限なし
        h3.check_vram_budget("h3.ref2va", self.params(1344, 1344, 15), 96 * GIB, std)
        with self.assertRaises(ValueError) as cm:      # 28GiB 未満は今までの上限で、最高画質の案内は付かない
            h3.check_vram_budget("h3.ref2va", self.params(1344, 768, 10), 12 * GIB, std)
        self.assertNotIn("最高画質", str(cm.exception))
        h3.check_vram_budget("h3.t2i", {"width": 2048, "height": 2048}, T5090, std)           # 静止画は見ない

    def test_boundary_values(self):
        self.assertIsNone(h3config.size_cap(make_cfg(self.root, cache="safetensors"), 40 * GIB))
        self.assertEqual(h3config.size_cap(make_cfg(self.root, cache="safetensors"), 40 * GIB - 1), 15.5e6)
        self.assertIsNone(h3config.size_cap(make_cfg(self.root, cache="safetensors"), 28 * GIB - 1))
        std = make_cfg(self.root, cache="safetensors")
        h3.check_vram_budget("h3.ref2va", self.params(1000, 1000, 15.5), T5090, std)              # 上限ちょうど(15.5M)は通る
        with self.assertRaises(ValueError):
            h3.check_vram_budget("h3.ref2va", self.params(1000, 1000, 15.51), T5090, std)         # 1 万画素秒でも超えれば断る

    def test_reference_without_size_is_estimated_with_the_default_canvas(self):
        # 寸法を省いた参照はエンジンが 16:9(短い辺 768)の画角を使うので、32GB 級の上限ではその最大(1344×768)で見積もる。秒数も省いた(音声に合わせる)なら音声の長さ
        std = make_cfg(self.root, cache="safetensors")
        h3.check_vram_budget("h3.ref2va", {"seconds": 15}, T5090, std)
        with self.assertRaises(ValueError) as cm:
            h3.check_vram_budget("h3.ref2va", {"seconds": 0, "ref_audio_s": 20.0}, T5090, std)
        self.assertIn("設定で最高画質に切り替えれば作れます", str(cm.exception))
        h3.check_vram_budget("h3.ref2va", {"seconds": 0}, T5090, std)                              # 長さが分からなければ見ない
        h3.check_vram_budget("h3.ref2va", {"seconds": 0, "ref_audio_s": 60.0}, T5090, make_cfg(self.root, {"config": "best"}, cache="safetensors"))   # 上限が無ければ今までどおり


class LookAppliesTest(Base):
    """画の傾向が効くか(look_applies)。エンジンは turbo LoRA を 32gb / 16gb / 8gb / w4a8 / lite の級でしか既定で巻かず、スタジオは最高画質に
    H3_TURBO_LORA を渡さないので、最高画質 × 占有 40GB(10 進)以上(48gb / 80gb / 96gb 級)は効かない(12-12 の監査)。"""
    T40 = 40 * 1000 ** 3 // 1024 ** 2          # エンジンの 48gb 級の下限(10 進 40GB)

    def test_standard_always_applies(self):
        std = make_cfg(self.root, cache="safetensors")
        for total in (T5090, 40 * GIB, 96 * GIB):
            self.assertTrue(h3config.look_applies(std, total), total)
            self.assertTrue(h3config.look_applies(std, total, "share"), total)

    def test_best_applies_only_on_turbo_tiers_in_exclusive_mode(self):
        best = make_cfg(self.root, {"config": "best"}, cache="safetensors")
        self.assertTrue(h3config.look_applies(best, T5090))                     # 32gb 級
        self.assertTrue(h3config.look_applies(best, self.T40 - 1))
        self.assertFalse(h3config.look_applies(best, self.T40))                 # 48gb 級から上は turbo なし(30 ステップ)
        self.assertFalse(h3config.look_applies(best, 96 * GIB))

    def test_best_fallback_without_4bit_is_the_same(self):
        # 4bit が無く最高画質に倒れたとき(設定は未設定)も、最高画質として級で決まる
        self.assertTrue(h3config.look_applies(make_cfg(self.root), T5090))
        self.assertFalse(h3config.look_applies(make_cfg(self.root), 96 * GIB))

    def test_best_in_share_mode_follows_the_budget(self):
        best = make_cfg(self.root, {"config": "best"}, cache="safetensors")
        self.assertTrue(h3config.look_applies(best, 97887, "share"))            # 既定の利用枠 47.8GiB = 32gb 級
        capped = Settings({"components": {"h3": {"dir": str(self.root / "h3"), "vram_budget_gb": 48}}, "h3": {"config": "best"}}, self.root)
        self.assertFalse(h3config.look_applies(capped, 97887, "share"))         # 利用枠 48GiB = 48gb 級
        self.assertTrue(h3config.look_applies(best, 48 * GIB, "share"))         # 24GiB の枠 = 16gb 級

    def test_manual_profile_decides(self):
        self.assertFalse(h3config.look_applies(make_cfg(self.root, env={"H3_PROFILE": "48gb"}, cache="safetensors"), T5090))
        self.assertTrue(h3config.look_applies(make_cfg(self.root, {"config": "best"}, env={"H3_PROFILE": "32gb"}, cache="safetensors"), 96 * GIB))
        self.assertTrue(h3config.look_applies(make_cfg(self.root, env={"H3_PROFILE": "w4a8"}), 96 * GIB))

    def test_not_available_means_false_and_view_carries_it(self):
        self.assertFalse(h3config.look_applies(make_cfg(self.root, cache="safetensors"), 24 * GIB))
        self.assertFalse(h3config.look_applies(make_cfg(self.root, lite=True, cache="safetensors"), T5090))
        best = make_cfg(self.root, {"config": "best"}, cache="safetensors")
        self.assertEqual((h3config.view(best, T5090)["look_applies"], h3config.view(best, 96 * GIB)["look_applies"]), (True, False))


class RecordTest(Base):
    def test_record_and_defaults(self):
        std = make_cfg(self.root, cache="safetensors")
        self.assertEqual(h3config.record(std, T5090, "fast"), {"h3_config": "standard", "h3_look": "crisp", "finish": "fast"})
        self.assertEqual(h3config.record(std, T24), {"h3_config": "best", "h3_look": "soft", "finish": "standard"})        # 28GiB 未満は今までの構成
        self.assertEqual(h3config.record(std, None)["h3_config"], "best")

    def test_mismatch_warning_treats_old_projects_as_best_soft(self):
        std = make_cfg(self.root, cache="safetensors")
        w = h3config.mismatch_warning({}, std, T5090)       # 記録が無い = 更新前
        self.assertIn("最高画質・やわらか", w)
        self.assertIn("標準の構成・くっきり", w)
        self.assertEqual(h3config.mismatch_warning({"h3_config": "standard", "h3_look": "crisp"}, std, T5090), "")
        self.assertEqual(h3config.mismatch_warning({}, std, T24), "")                         # 28GiB 未満は、いつも最高画質・やわらか
        best_soft = make_cfg(self.root, {"config": "best", "look": "soft"}, cache="safetensors")
        self.assertEqual(h3config.mismatch_warning({}, best_soft, T5090), "")


class DirectorTest(MvBase):
    """作品を作る時点の記録と大きさの確認、作り直し・再開の警告。"""

    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in ("H3_TRANSFORMER_PREQUANT_DIR", "H3_TE_PREQUANT_DIR", "H3_PROFILE"):
            os.environ.pop(k, None)

    def use(self, cfg, total):
        p = mock.patch.object(mv.app_config, "settings", cfg)
        p.start()
        self.addCleanup(p.stop)
        self.start()
        self.runner.ctx.sched.total_mib = total

    async def test_create_records_config_look_and_finish(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        proj = self.new_project(finish="fast")
        p = self.ledger.get_mv_project(proj["id"])["params"]
        self.assertEqual((p["h3_config"], p["h3_look"], p["finish"]), ("standard", "crisp", "fast"))
        self.assertEqual(proj["params"]["finish"], "fast")
        with self.assertRaises(ValueError):
            self.new_project(finish="draft")

    async def test_create_without_info_is_best_soft_standard(self):
        self.start()
        pid = self.new_project()["id"]
        p = self.ledger.get_mv_project(pid)["params"]
        self.assertEqual((p["h3_config"], p["h3_look"], p["finish"]), ("best", "soft", "standard"))

    async def test_create_refuses_too_big_scenes_up_front_in_32gb_standard(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        with self.assertRaises(ValueError) as cm:
            self.new_project(aspect="custom", width=1344, height=1344)         # 最長 10 秒 × 1344×1344 = 18M
        self.assertIn("設定で最高画質に切り替えれば作れます", str(cm.exception))
        self.assertEqual(self.ledger.list_mv_projects(limit=10, kind="mv"), [])
        self.new_project(aspect="16:9", quality="high")                        # 1344×768 × 10 秒 = 10.3M は通る

    async def test_create_does_not_refuse_in_best_or_big_gpu(self):
        self.use(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090)
        self.new_project(aspect="custom", width=1344, height=1344)
        self.use(make_cfg(self.root, cache="safetensors"), 48 * GIB)
        self.new_project(aspect="custom", width=1344, height=1344)

    async def test_retry_and_resume_warn_when_settings_differ_from_the_project(self):
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        pid = self.new_project()["id"]
        await self.until_state(pid, "completed")
        self.ledger.update_mv_project(pid, params_patch={"h3_config": None, "h3_look": None, "finish": None})      # 更新前の作品に戻す
        self.assertEqual(self.director.view(pid)["warnings"], [])            # 見るだけでは出さない(作り直し・再開のとき)
        view = self.director.retry_scene(pid, 1, render=False, finish="fast")
        self.assertEqual(len(view["warnings"]), 1)
        self.assertIn("最高画質・やわらか", view["warnings"][0])
        self.assertIn("標準の構成・くっきり", view["warnings"][0])
        self.assertEqual(self.ledger.get_mv_project(pid)["params"]["finish"], "fast")          # retry の finish は作品に残る
        self.ledger.update_mv_project(pid, params_patch={"h3_config": "standard", "h3_look": "crisp"})
        self.director.resume(pid)
        self.assertEqual(self.director.view(pid)["warnings"], [])            # 同じなら警告は消える

    async def test_fast_finish_where_it_has_no_effect_is_noted_on_the_project(self):
        self.use(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090)
        pid = self.new_project(finish="fast")["id"]
        self.assertIn(h3config.FAST_INEFFECTIVE, self.director.view(pid)["warnings"])
        self.assertEqual(self.ledger.get_mv_project(pid)["params"]["finish"], "fast")             # 選んだ値は残す(黙って変えない)
        self.use(make_cfg(self.root, cache="safetensors"), T5090)
        self.assertEqual(self.director.view(self.new_project(finish="fast")["id"])["warnings"], [])

    async def test_resume_refuses_a_project_too_big_for_the_standard_setup(self):
        self.use(make_cfg(self.root, {"config": "best"}, cache="safetensors"), T5090)
        pid = self.new_project(aspect="custom", width=1344, height=1344)["id"]        # 最高画質なら作れる(18M)
        await self.until_state(pid, "completed")
        self.director.retry_scene(pid, 1, render=False)                                  # 一時停止
        with mock.patch.object(mv.app_config, "settings", make_cfg(self.root, cache="safetensors")):
            with self.assertRaises(ValueError) as cm:
                self.director.resume(pid)                                                # 標準の構成(32GB 級)に切り替えてからの再開は断る
            self.assertIn("設定で最高画質に切り替えれば作れます", str(cm.exception))


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        self.cfg = make_cfg(self.root, cache="safetensors")
        p = mock.patch.object(main, "settings", self.cfg)
        p.start()
        self.addCleanup(p.stop)
        self.launched = []
        self.sched = types.SimpleNamespace(total_mib=T5090, _busy={}, comps={"h3": types.SimpleNamespace(state="ready", external=False)},
                                           is_busy=lambda: False, launch=lambda kind, name: self.launched.append((kind, name)))
        self.lanes = {"h3": {"running_jobs": [], "queued": 0}}
        main.app.state.sched = self.sched
        main.app.state.jobs = types.SimpleNamespace(lane_status=lambda: self.lanes)
        self.client = TestClient(main.app)

    def test_get(self):
        js = self.client.get("/api/h3/settings").json()
        self.assertTrue(js["available"])
        self.assertEqual((js["config"], js["look"], js["w4a8"], js["finish_choices"]), ("standard", "crisp", True, True))
        self.assertEqual(js["size_cap"], 15.5e6)
        self.sched.total_mib = T24
        js = self.client.get("/api/h3/settings").json()
        self.assertEqual((js["available"], js["finish_choices"]), (False, False))

    def test_put_saves_and_stops_only_h3_when_idle(self):
        r = self.client.put("/api/h3/settings", json={"config": "best", "look": "soft"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["restarting"])
        self.assertEqual(self.launched, [("stop", "h3")])
        self.assertEqual(self.cfg.h3, {"config": "best", "look": "soft"})
        self.assertEqual(r.json()["config"], "best")
        self.assertEqual(h3config.saved(load_settings(self.root)), {"config": "best", "look": "soft"})

    def test_put_is_refused_while_generating(self):
        self.lanes["h3"]["running_jobs"] = [{"id": "j"}]
        r = self.client.put("/api/h3/settings", json={"config": "best"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual((self.launched, self.cfg.h3), ([], {}))
        self.lanes["h3"] = {"running_jobs": [], "queued": 1}
        self.assertEqual(self.client.put("/api/h3/settings", json={"look": "soft"}).status_code, 409)

    def test_put_when_h3_is_not_loaded_only_saves(self):
        self.sched.comps["h3"].state = "stopped"
        r = self.client.put("/api/h3/settings", json={"look": "soft"})
        self.assertEqual((r.status_code, r.json()["restarting"], self.launched), (200, False, []))

    def test_put_stops_h3_only_when_the_effective_setup_changes(self):
        r = self.client.put("/api/h3/settings", json={"config": "standard"})           # 未設定(4bit があるので標準の構成)→ 標準の構成を明示: 実効は同じ
        self.assertEqual((r.status_code, r.json()["restarting"], self.launched), (200, False, []))
        self.assertEqual(self.cfg.h3, {"config": "standard"})
        r = self.client.put("/api/h3/settings", json={"look": "soft"})                 # 画の傾向だけ: 構成は書かない
        self.assertEqual((r.status_code, r.json()["restarting"], self.launched), (200, True, [("stop", "h3")]))
        self.assertEqual(self.cfg.h3, {"config": "standard", "look": "soft"})

    def test_put_is_refused_while_a_project_is_in_progress(self):
        main.app.state.mv = types.SimpleNamespace(list=lambda n: [{"state": "completed"}, {"state": "generating"}])
        main.app.state.short = None
        self.addCleanup(lambda: (delattr(main.app.state, "mv"), delattr(main.app.state, "short")))
        r = self.client.put("/api/h3/settings", json={"config": "best"})
        self.assertEqual(r.status_code, 409)
        self.assertIn("制作が進んでいる", r.json()["detail"])
        self.assertEqual((self.launched, self.cfg.h3), ([], {}))
        main.app.state.mv = types.SimpleNamespace(list=lambda n: [{"state": "paused"}, {"state": "failed"}])
        self.assertEqual(self.client.put("/api/h3/settings", json={"config": "best"}).status_code, 200)

    def test_put_rejects_bad_values_and_unsupported_pcs(self):
        self.assertEqual(self.client.put("/api/h3/settings", json={"config": "fast"}).status_code, 400)
        self.sched.total_mib = T24
        self.assertEqual(self.client.put("/api/h3/settings", json={"config": "best"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
