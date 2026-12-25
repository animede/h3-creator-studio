# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""H3 の構成の 4 つ(標準の構成 / 高画質(48GB)/ 最高画質(高速)/ 最高画質)のうち、あとから足した 2 つ(high48 / best_fast)。
studio/h3config.py(resolve・env・使える条件・倒し方・利用枠・仕上がり・記録・API)と studio/h3cache.py(high48_ready・参照モードのキャッシュの確認)。
GPU もネットワークも使わない(偽の重みのファイルを tmp に置く)。"""
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio import components, h3cache, h3config, i18n, main
from studio.config import Settings, load_settings
from tests.test_h3config import CRISP, SOFT, Base, make_cfg

GIB = 1024
T96 = 96 * GIB
T80 = 80 * GIB
T48 = 48 * GIB


def touch(path: Path, data: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class Weights:
    """エンジンのフォルダ(root/h3)に、偽の重みを置く道具。"""

    def __init__(self, root: Path):
        self.pq = root / "h3" / "models" / "prequant"

    def high48(self):
        d = self.pq / h3cache.HIGH48_CACHE
        for name in h3cache.HIGH48_FILES:
            touch(d / name)

    def int8(self):
        for name in (h3cache.BASE_CACHE, h3cache.REF_CACHE):
            touch(self.pq / name / "config.json")
            touch(self.pq / name / "meta.json")

    def te(self):
        touch(self.pq / h3cache.SHARED_TE_NAME / "config.json")


class TierBase(Base):
    def setUp(self):
        super().setUp()
        self.n = 0
        self.w = Weights(self.root)

    def cfg(self, conf=None, look=None, four_bit=True, high48=True, int8=True, te=True, env=None, budget=None, lite=False):
        """呼ぶたびに新しいフォルダに、指定した重みだけを置いた設定を作る(self.w は最後に作ったもののフォルダ)。"""
        self.n += 1
        root = self.root / f"pc{self.n}"
        self.w = Weights(root)
        h3sec = {k: v for k, v in (("config", conf), ("look", look)) if v}
        cfg = make_cfg(root, h3sec, env=env, lite=lite, cache="safetensors" if four_bit else None)
        if high48:
            self.w.high48()
        if int8:
            self.w.int8()
        if te:
            self.w.te()
        if budget is not None:
            cfg.components["h3"]["vram_budget_gb"] = budget
        return cfg


class High48ResolveTest(TierBase):
    def test_env_is_exactly_the_specified_set(self):
        r = h3config.resolve(self.cfg("high48"), T96)
        self.assertEqual((r["config"], r["warning"]), ("high48", None))
        self.assertEqual(r["env"], {"H3_TURBO_LORA_FILE": CRISP, "H3_PROFILE": "w4a8", "H3_PRUNED_QUANT": "int8dyn-convrot", "H3_PRUNED_COMPILE": "3",
                                    "H3_BLOCK_COMPILE": "1", "H3_REF_LATENT_CACHE": "1", "H3_LEAN_BLOCK": "0", "H3_FF_CHUNK": "0"})      # 96GiB の占有: 56GiB 以上なので外す
        self.assertEqual(h3config.resolve(self.cfg("high48", "soft"), T96)["env"]["H3_TURBO_LORA_FILE"], SOFT)

    def test_lean_block_and_ff_chunk_follow_the_usable_vram_at_56gib(self):
        self.assertEqual(h3config.HIGH48_LEAN_OFF_MIB, 56 * GIB)
        self.assertEqual(h3config.high48_lean(56 * GIB), {"H3_LEAN_BLOCK": "0", "H3_FF_CHUNK": "0"})
        self.assertEqual(h3config.high48_lean(56 * GIB - 1), {"H3_LEAN_BLOCK": "8192", "H3_FF_CHUNK": "8192"})
        self.assertEqual(h3config.high48_lean(None), {"H3_LEAN_BLOCK": "8192", "H3_FF_CHUNK": "8192"})
        for total, want in ((44 * GIB, "8192"), (48 * GIB, "8192"), (56 * GIB - 1, "8192"), (56 * GIB, "0"), (T96, "0")):
            env = h3config.resolve(self.cfg("high48"), total)["env"]          # 占有 = 総 VRAM
            self.assertEqual((env["H3_LEAN_BLOCK"], env["H3_FF_CHUNK"]), (want, want), total)

    def test_boundary_is_44gib(self):
        self.assertEqual(h3config.HIGH48_MIN_MIB, 44 * GIB)
        self.assertEqual(h3config.resolve(self.cfg("high48"), 44 * GIB)["config"], "high48")
        r = h3config.resolve(self.cfg("high48"), 44 * GIB - 1)           # 40GB のカードは外す
        self.assertEqual(r["config"], "standard")                       # 4bit があれば標準の構成へ
        self.assertIn("44GiB", r["warning"])
        self.assertIn("標準の構成で起動します", r["warning"])

    def test_without_the_8bit_weights_falls_back_to_standard_and_says_how(self):
        r = h3config.resolve(self.cfg("high48", high48=False), T96)
        self.assertEqual(r["config"], "standard")
        self.assertEqual(r["env"]["H3_PROFILE"], "w4a8")
        self.assertNotIn("H3_PRUNED_QUANT", r["env"])
        self.assertIn(h3cache.HIGH48_COMMAND, r["warning"])
        self.assertIn("38GB", r["warning"])

    def test_without_the_4bit_falls_back_to_best(self):
        r = h3config.resolve(self.cfg("high48", four_bit=False), T96)
        self.assertEqual(r["config"], "best")
        self.assertIn("4bit", r["warning"])
        self.assertIn("--h3-4bit", r["warning"])
        self.assertIn("最高画質で起動します", r["warning"])
        self.assertNotIn("H3_PROFILE", r["env"])

    def test_the_default_never_picks_high48_or_best_fast(self):
        self.assertEqual(h3config.resolve(self.cfg(), T96)["config"], "standard")
        self.assertEqual(h3config.resolve(self.cfg(four_bit=False), T96)["config"], "best")


class BestFastResolveTest(TierBase):
    def test_env_is_exactly_the_specified_set(self):
        r = h3config.resolve(self.cfg("best_fast"), T96)
        self.assertEqual((r["config"], r["warning"]), ("best_fast", None))
        self.assertEqual(r["env"], {"H3_TURBO_LORA_FILE": CRISP, "H3_PROFILE": "32gb", "H3_LOWVRAM": "1", "H3_KEEP_REF2VA": "1", "H3_TE_DIET": "1",
                                    "H3_TE_STREAM": "1", "H3_REF_PREFIX_CACHE_SINGLE": "1", "H3_REF_PREFIX_PARK": "1", "H3_VAE_SPLIT": "1",
                                    "H3_VAE_PINNED": "1", "H3_FL2VA_KEEP_TE": "1", "H3_REF_LATENT_CACHE": "1", "H3_TURBO_STEPS_DEFAULT": "4",
                                    "H3_BLOCK_COMPILE": "1"})
        self.assertEqual(h3config.resolve(self.cfg("best_fast", "soft"), T96)["env"]["H3_TURBO_LORA_FILE"], SOFT)

    def test_boundary_is_70gb_decimal(self):
        self.assertEqual(h3config.BEST_FAST_MIN_MIB, 70 * 1000 ** 3 // 1024 ** 2)
        self.assertEqual(h3config.resolve(self.cfg("best_fast"), T80)["config"], "best_fast")
        self.assertEqual(h3config.resolve(self.cfg("best_fast"), h3config.BEST_FAST_MIN_MIB)["config"], "best_fast")
        r = h3config.resolve(self.cfg("best_fast"), h3config.BEST_FAST_MIN_MIB - 1)
        self.assertEqual(r["config"], "best")
        self.assertIn("70GB", r["warning"])
        self.assertEqual(h3config.resolve(self.cfg("best_fast"), T48)["config"], "best")

    def test_each_missing_piece_falls_back_to_best_with_a_reason(self):
        for kw, word in ((dict(int8=False), "int8"), (dict(te=False), "te_bnb-4bit_prune1")):
            r = h3config.resolve(self.cfg("best_fast", **kw), T96)
            self.assertEqual(r["config"], "best", kw)
            self.assertIn(word, r["warning"], kw)
            self.assertTrue(r["warning"].endswith("最高画質で起動します"), kw)
            self.assertNotIn("H3_BLOCK_COMPILE", r["env"], kw)

    def test_int8_pair_needs_both_and_ref_alone_is_not_enough(self):
        cfg = self.cfg("best_fast")
        self.assertEqual(h3config.resolve(cfg, T96)["config"], "best_fast")
        os.remove(self.w.pq / h3cache.BASE_CACHE / "meta.json")          # 本体が作りかけ
        self.assertFalse(h3cache.int8_ready(cfg.component_dir("h3"), {}))
        self.assertEqual(h3config.resolve(cfg, T96)["config"], "best")


class ManualEnvTest(TierBase):
    def test_a_written_profile_still_wins_and_clears_the_warning(self):
        for conf in ("high48", "best_fast"):
            r = h3config.resolve(self.cfg(conf, env={"H3_PROFILE": "w4a8"}), T96)
            self.assertEqual((r["config"], r["warning"]), ("standard", None), conf)
            r = h3config.resolve(self.cfg(conf, env={"H3_PROFILE": "48gb"}), T96)
            self.assertEqual((r["config"], r["warning"]), ("best", None), conf)

    def test_a_written_lora_wins_the_look(self):
        r = h3config.resolve(self.cfg("high48", env={"H3_TURBO_LORA_FILE": SOFT}), T96)
        self.assertEqual((r["config"], r["look"]), ("high48", "soft"))


class SpecEnvTest(TierBase):
    def env(self, cfg, total):
        sp = components.get_spec("h3", cfg)
        with mock.patch("studio.components.smi_mib", return_value=total):
            return sp.env(sp.dir, sp.port)

    def test_exclusive_env_reaches_the_engine(self):
        e = self.env(self.cfg("high48"), T96)
        self.assertEqual((e["H3_PROFILE"], e["H3_PRUNED_QUANT"], e["H3_LEAN_BLOCK"], e["H3_TURBO_LORA_FILE"]), ("w4a8", "int8dyn-convrot", "0", CRISP))
        e = self.env(self.cfg("best_fast"), T96)
        self.assertEqual((e["H3_PROFILE"], e["H3_LOWVRAM"], e["H3_BLOCK_COMPILE"]), ("32gb", "1", "1"))
        self.assertNotIn("H3_LEAN_BLOCK", e)

    def test_share_budget_env_overrides_the_tier(self):
        sp = components.get_spec("h3", self.cfg("best_fast"))
        with mock.patch("studio.components.smi_mib", return_value=T96):
            e = sp.budget_env(64 * GIB)
        self.assertEqual(components.h3_budget_env(64 * GIB)["H3_PROFILE"], "48gb")      # いままでの計算は 48gb 級(これを 32gb に置き換える)
        self.assertEqual(e["H3_PROFILE"], "32gb")
        self.assertEqual(e["H3_VRAM_LIMIT_GB"], components.h3_budget_env(64 * GIB)["H3_VRAM_LIMIT_GB"])
        sp = components.get_spec("h3", self.cfg("high48"))
        for budget, want in ((24, "8192"), (44, "8192"), (56 * GIB - 1, "8192"), (56, "0"), (64, "0")):      # 利用枠で決める(56GiB の境)
            mib = budget * GIB if budget < GIB else budget
            budget = mib // GIB if mib % GIB == 0 else mib / GIB
            with mock.patch("studio.components.smi_mib", return_value=T96):
                e = sp.budget_env(mib)
            self.assertEqual((e["H3_PROFILE"], e["H3_LEAN_BLOCK"], e["H3_FF_CHUNK"]), ("w4a8", want, want), budget)
            self.assertNotIn("H3_PRUNED_QUANT", e)
            self.assertEqual(e["H3_VRAM_LIMIT_GB"], components.h3_budget_env(mib)["H3_VRAM_LIMIT_GB"])

    def test_standard_and_best_budget_env_are_unchanged(self):
        with mock.patch("studio.components.smi_mib", return_value=T96):
            std = components.get_spec("h3", self.cfg()).budget_env(48 * GIB)
            best = components.get_spec("h3", self.cfg("best")).budget_env(48 * GIB)
        self.assertEqual((std["H3_PROFILE"], std["H3_LEAN_BLOCK"]), ("w4a8", "0"))
        self.assertEqual(best, components.h3_budget_env(48 * GIB))

    def test_share_default_budget_has_a_floor_per_config(self):
        with mock.patch("studio.components.smi_mib", return_value=T96):
            fast = components.get_spec("h3", self.cfg("best_fast")).budget_default(T96)
            high = components.get_spec("h3", self.cfg("high48")).budget_default(T96)
            std = components.get_spec("h3", self.cfg("standard")).budget_default(T96)
            best = components.get_spec("h3", self.cfg("best")).budget_default(T96)
        self.assertEqual((fast, high, std, best), (h3config.BEST_FAST_BUDGET_GIB, 48, 48, 48))      # 96GiB の半分 = 48: 64 に上げる。48 ≥ 44 はそのまま
        self.assertEqual(h3config.default_budget_gib(self.cfg("high48"), T48, 24), h3config.HIGH48_BUDGET_GIB)
        self.assertEqual(h3config.default_budget_gib(self.cfg("high48"), T48, 44), 44)
        self.assertEqual(h3config.default_budget_gib(self.cfg("best_fast"), T96, 70), 70)
        self.assertIsNone(h3config.default_budget_gib(self.cfg("best_fast"), T96, None))
        self.assertEqual(h3config.BEST_FAST_BUDGET_GIB, 64)
        self.assertEqual(h3config.HIGH48_BUDGET_GIB, 44)
        self.assertEqual(h3config.default_budget_gib(self.cfg("high48"), T48, 46), 46)

    def test_start_note_carries_the_fallback_warning(self):
        sp = components.get_spec("h3", self.cfg("best_fast", te=False))
        with mock.patch("studio.components.smi_mib", return_value=T96):
            self.assertIn("te_bnb-4bit_prune1", sp.start_note())
        sp = components.get_spec("h3", self.cfg("best_fast"))
        with mock.patch("studio.components.smi_mib", return_value=T96):
            self.assertIsNone(sp.start_note())


class BudgetWarningTest(TierBase):
    def test_written_budget_below_the_minimum_warns_without_failing(self):
        self.assertEqual((h3config.HIGH48_MIN_BUDGET_GIB, h3config.BEST_FAST_MIN_BUDGET_GIB), (42, 60))
        w = h3config.budget_warning(self.cfg("best_fast", budget=40), T96, "share")
        self.assertIn("40 GiB", w)
        self.assertIn("60GiB", w)
        self.assertIn("最高画質(高速)", w)
        self.assertIsNone(h3config.budget_warning(self.cfg("best_fast", budget=60), T96, "share"))
        self.assertIn("60GiB", h3config.budget_warning(self.cfg("best_fast", budget=59), T96, "share"))
        self.assertIsNone(h3config.budget_warning(self.cfg("best_fast", budget=80), T96, "share"))
        w = h3config.budget_warning(self.cfg("high48", budget=41), T96, "share")
        self.assertIn("42GiB", w)
        self.assertIn("高画質(48GB)", w)
        self.assertIsNone(h3config.budget_warning(self.cfg("high48", budget=42), T96, "share"))

    def test_no_warning_without_a_written_budget_in_exclusive_mode_or_for_other_configs(self):
        self.assertIsNone(h3config.budget_warning(self.cfg("best_fast"), T96, "share"))          # 既定の枠は下限以上
        self.assertIsNone(h3config.budget_warning(self.cfg("best_fast", budget=10), T96, None))
        self.assertIsNone(h3config.budget_warning(self.cfg("best_fast", budget=10), T96, "exclusive"))
        self.assertIsNone(h3config.budget_warning(self.cfg("best", budget=10), T96, "share"))
        self.assertIsNone(h3config.budget_warning(self.cfg("standard", budget=10), T96, "share"))
        self.assertIsNone(h3config.budget_warning(self.cfg("best_fast", te=False, budget=10), T96, "share"))      # 最高画質に倒れるので、要る量は最高画質のもの

    def test_the_warning_reaches_the_view_and_the_start_hook(self):
        cfg = self.cfg("best_fast", budget=40)
        self.assertIn("60GiB", h3config.view(cfg, T96, "share")["budget_warning"])
        self.assertIsNone(h3config.view(cfg, T96, "exclusive")["budget_warning"])
        sp = components.get_spec("h3", cfg)
        with mock.patch("studio.components.smi_mib", return_value=T96):
            self.assertIn("60GiB", sp.budget_note(40 * GIB))
            self.assertIsNone(sp.budget_note(64 * GIB))

    def test_the_english_text_is_translated(self):
        w = h3config.budget_warning(self.cfg("best_fast", budget=40), T96, "share")
        en = i18n.tr(w, "en")
        self.assertNotRegex(en, r"[぀-ヿ一-鿿]")


class LookFinishTest(TierBase):
    def test_look_always_applies_to_the_new_configs(self):
        for conf in ("high48", "best_fast"):
            for mode in (None, "share"):
                self.assertTrue(h3config.look_applies(self.cfg(conf), T96, mode), (conf, mode))
        self.assertFalse(h3config.look_applies(self.cfg("best"), T96))                          # 96GB の最高画質は turbo を巻かない(いままでどおり)
        self.assertTrue(h3config.look_applies(self.cfg("standard"), T96))

    def test_manual_profile_still_decides(self):
        self.assertFalse(h3config.look_applies(self.cfg("high48", env={"H3_PROFILE": "96gb"}), T96))

    def test_reference_edge_is_always_2048_for_the_new_configs(self):
        for conf in ("high48", "best_fast"):
            cfg = self.cfg(conf)
            for finish in (None, "standard", "fast"):
                self.assertEqual(h3config.reference_edge(cfg, T96, finish), 2048, (conf, finish))
            with self.assertRaises(ValueError):
                h3config.reference_edge(cfg, T96, "draft")
        self.assertIsNone(h3config.reference_edge(self.cfg("best"), T96, "fast"))
        self.assertEqual(h3config.reference_edge(self.cfg("standard"), T96, "fast"), 1024)
        self.assertIsNone(h3config.reference_edge(self.cfg("high48"), 24 * GIB, "fast"))         # 28GiB 未満は出さない

    def test_finish_choices_and_size_cap_stay_with_standard(self):
        for conf in ("high48", "best_fast", "best"):
            v = h3config.view(self.cfg(conf), T96)
            self.assertFalse(v["finish_choices"], conf)
            self.assertIsNone(v["size_cap"], conf)
        self.assertTrue(h3config.view(self.cfg("standard"), T96)["finish_choices"])
        self.assertIsNone(h3config.size_cap(self.cfg("high48"), 44 * GIB, None))                # 44GiB 以上(高画質(48GB)が動く)では上限なし
        self.assertEqual(h3config.size_cap(self.cfg("standard"), 32 * GIB, None), h3config.CAP_PIXEL_SECONDS)      # 32GB 級の上限は標準の構成だけ

    def test_fast_note_names_the_new_configs(self):
        for conf in ("high48", "best_fast", "best"):
            self.assertEqual(h3config.fast_note(self.cfg(conf), T96, "fast"), h3config.FAST_INEFFECTIVE, conf)
            self.assertEqual(h3config.fast_note(self.cfg(conf), T96, "standard"), "", conf)
        self.assertEqual(h3config.fast_note(self.cfg("standard"), T96, "fast"), "")
        self.assertIn("高画質(48GB)", h3config.FAST_INEFFECTIVE)
        self.assertIn("最高画質(高速)", h3config.FAST_INEFFECTIVE)
        self.assertNotRegex(i18n.tr(h3config.FAST_INEFFECTIVE, "en"), r"[぀-ヿ一-鿿]")


class RecordTest(TierBase):
    def test_the_four_keys_are_recorded_as_they_are(self):
        for conf in h3config.CONFIGS:
            rec = h3config.record(self.cfg(conf), T96, "fast")
            self.assertEqual((rec["h3_config"], rec["h3_look"], rec["finish"]), (conf, "crisp", "fast"), conf)

    def test_saved_accepts_the_new_keys_and_save_writes_them(self):
        for conf in ("high48", "best_fast"):
            cfg = make_cfg(self.root, {"config": conf})
            self.assertEqual(h3config.saved(cfg)["config"], conf)
            h3config.save(cfg, "best")
            h3config.save(cfg, conf)
            self.assertEqual(h3config.saved(load_settings(self.root))["config"], conf)
        with self.assertRaises(ValueError):
            h3config.save(make_cfg(self.root), "fast")

    def test_describe_and_mismatch(self):
        self.assertEqual(h3config.describe("high48", "crisp"), "高画質(48GB)・くっきり")
        self.assertEqual(h3config.describe("best_fast", "soft"), "最高画質(高速)・やわらか")
        cfg = self.cfg("best_fast", "soft")
        self.assertEqual(h3config.mismatch_warning({"h3_config": "best_fast", "h3_look": "soft"}, cfg, T96), "")
        w = h3config.mismatch_warning({"h3_config": "high48", "h3_look": "soft"}, cfg, T96)
        self.assertIn("高画質(48GB)・やわらか", w)
        self.assertIn("最高画質(高速)・やわらか", w)
        self.assertNotRegex(i18n.tr(w, "en"), r"[぀-ヿ一-鿿]")
        w = h3config.mismatch_warning({}, cfg, T96)          # 更新前の作品 = 最高画質・やわらか
        self.assertIn("最高画質・やわらか", w)


class ChoicesTest(TierBase):
    def keys(self, choices):
        return [c["key"] for c in choices]

    def test_four_choices_in_order_with_label_availability_and_note(self):
        ch = h3config.choices(self.cfg(), T96)
        self.assertEqual(self.keys(ch), ["standard", "high48", "best_fast", "best"])
        self.assertEqual([c["label"] for c in ch], ["標準の構成", "高画質(48GB)", "最高画質(高速)", "最高画質"])
        self.assertEqual([c["available"] for c in ch], [True] * 4)
        self.assertTrue(all(set(c) == {"key", "label", "available", "note", "reason"} and c["note"] and c["reason"] is None for c in ch))
        self.assertEqual(ch[3]["note"], "これまでの構成です")

    def test_unavailable_choices_give_the_reason(self):
        ch = {c["key"]: c for c in h3config.choices(self.cfg(high48=False, te=False), T48)}
        self.assertFalse(ch["high48"]["available"])
        self.assertIn(h3cache.HIGH48_COMMAND, ch["high48"]["note"])
        self.assertIn("約 38GB を取得して変換、残るのは約 20GB", ch["high48"]["note"])
        self.assertFalse(ch["best_fast"]["available"])
        self.assertIn("70GB", ch["best_fast"]["note"])
        ch = {c["key"]: c for c in h3config.choices(self.cfg(four_bit=False), T96)}
        self.assertIn("--h3-4bit", ch["high48"]["note"])
        self.assertFalse(ch["high48"]["available"])
        self.assertTrue(ch["standard"]["available"])             # 保存はできる(起動のとき最高画質に倒して警告する)
        self.assertIn("最高画質で起動します", ch["standard"]["note"])
        self.assertTrue(ch["best"]["available"])
        small = {c["key"]: c for c in h3config.choices(self.cfg(), 32 * GIB)}
        self.assertIn("44GiB", small["high48"]["note"])

    def test_reason_tells_vram_from_missing_weights(self):
        ch = {c["key"]: c["reason"] for c in h3config.choices(self.cfg(high48=False, te=False), T48)}
        self.assertEqual(ch, {"standard": None, "high48": "weights", "best_fast": "vram", "best": None})
        ch = {c["key"]: c["reason"] for c in h3config.choices(self.cfg(four_bit=False, high48=False, int8=False), T96)}
        self.assertEqual(ch, {"standard": None, "high48": "weights", "best_fast": "weights", "best": None})
        ch = {c["key"]: c["reason"] for c in h3config.choices(self.cfg(), 40 * GIB)}
        self.assertEqual((ch["high48"], ch["best_fast"]), ("vram", "vram"))

    def test_view_carries_choices_only_where_the_boxes_are_shown(self):
        self.assertEqual(self.keys(h3config.view(self.cfg(), T96)["choices"]), ["standard", "high48", "best_fast", "best"])
        self.assertEqual(self.keys(h3config.view(self.cfg(), 24 * GIB)["choices"]), ["best", "light"])       # 28GiB 未満のフル版は動画のモデルだけ(tests/test_h3_light.py)
        self.assertEqual(h3config.view(self.cfg(four_bit=False, int8=False), 24 * GIB)["choices"], [])

    def test_english_labels_and_notes(self):
        for c in h3config.choices(self.cfg(high48=False, te=False), T48):
            for k in ("label", "note"):
                self.assertNotRegex(i18n.tr(c[k], "en"), r"[぀-ヿ一-鿿]", c)
        self.assertEqual(i18n.tr("高画質(48GB)", "en"), "High quality (48GB)")
        self.assertEqual(i18n.tr("最高画質(高速)", "en"), "Best quality (fast)")


class ApiTest(TierBase):
    def setUp(self):
        super().setUp()
        self.cfg_ = self.cfg()
        p = mock.patch.object(main, "settings", self.cfg_)
        p.start()
        self.addCleanup(p.stop)
        self.launched = []
        self.sched = types.SimpleNamespace(total_mib=T96, _busy={}, comps={"h3": types.SimpleNamespace(state="stopped", external=False)},
                                           is_busy=lambda: False, launch=lambda kind, name: self.launched.append((kind, name)))
        main.app.state.sched = self.sched
        main.app.state.jobs = types.SimpleNamespace(lane_status=lambda: {"h3": {"running_jobs": [], "queued": 0}})
        self.client = TestClient(main.app)

    def test_get_has_choices_and_the_budget_warning_slot(self):
        js = self.client.get("/api/h3/settings").json()
        self.assertEqual([c["key"] for c in js["choices"]], ["standard", "high48", "best_fast", "best"])
        self.assertTrue(all(c["available"] for c in js["choices"]))
        self.assertIn("budget_warning", js)

    def test_get_in_english_translates_labels_and_notes(self):
        js = self.client.get("/api/h3/settings", headers={"Accept-Language": "en"}).json()
        self.assertEqual([c["label"] for c in js["choices"]], ["Standard setup", "High quality (48GB)", "Best quality (fast)", "Best quality"])

    def test_put_accepts_the_four_keys_when_usable(self):
        for conf in ("high48", "best_fast", "best", "standard"):
            r = self.client.put("/api/h3/settings", json={"config": conf})
            self.assertEqual(r.status_code, 200, (conf, r.text))
            self.assertEqual(r.json()["saved"]["config"], conf)
            self.assertEqual(r.json()["config"], conf)
        self.assertEqual(h3config.saved(load_settings(Path(self.cfg_.root)))["config"], "standard")

    def test_put_refuses_unusable_new_configs_with_the_reason(self):
        self.sched.total_mib = T48
        r = self.client.put("/api/h3/settings", json={"config": "best_fast"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("70GB", r.json()["detail"])
        self.assertEqual(self.cfg_.h3, {})
        self.sched.total_mib = T96
        os.remove(self.w.pq / h3cache.HIGH48_CACHE / "meta.json")
        r = self.client.put("/api/h3/settings", json={"config": "high48"})
        self.assertEqual(r.status_code, 400)
        self.assertIn(h3cache.HIGH48_COMMAND, r.json()["detail"])
        self.assertEqual(self.cfg_.h3, {})
        r = self.client.put("/api/h3/settings", json={"config": "high48"}, headers={"Accept-Language": "en"})
        self.assertNotRegex(r.json()["detail"], r"[぀-ヿ一-鿿]")

    def test_standard_without_4bit_still_saves_with_a_warning(self):
        with tempfile.TemporaryDirectory() as t:
            cfg = make_cfg(Path(t))
            with mock.patch.object(main, "settings", cfg):
                r = self.client.put("/api/h3/settings", json={"config": "standard"})
            self.assertEqual((r.status_code, r.json()["config"]), (200, "best"))
            self.assertIn("4bit", r.json()["warning"])

    def test_put_stops_h3_when_the_effective_config_changes(self):
        self.sched.comps["h3"].state = "ready"
        r = self.client.put("/api/h3/settings", json={"config": "high48"})
        self.assertEqual((r.status_code, r.json()["restarting"], self.launched), (200, True, [("stop", "h3")]))


class High48CacheTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.h3 = self.root / "minimax-h3"
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in [k for k in os.environ if k.startswith("H3_")]:
            del os.environ[k]
        self.pq = self.h3 / "models" / "prequant"

    def test_the_names_match_the_engine(self):
        self.assertEqual(h3cache.HIGH48_CACHE, "transformer_ref_pruned_int8convrot")
        self.assertEqual(h3cache.HIGH48_STATE, "pruned_int8convrot_state.pt")
        engine = Path.home() / "minimax-h3" / "core" / "pruned.py"
        if engine.is_file():                         # この PC にエンジンがあれば、名前を突き合わせる(読むだけ)
            src = engine.read_text(encoding="utf-8")
            self.assertIn(f'cache_name="{h3cache.HIGH48_CACHE}"', src)
            self.assertIn(f'state_filename="{h3cache.HIGH48_STATE}"', src)

    def test_high48_ready_needs_state_config_and_meta(self):
        self.assertFalse(h3cache.high48_ready(self.h3, {}))
        d = self.pq / h3cache.HIGH48_CACHE
        for name in h3cache.HIGH48_FILES:
            self.assertFalse(h3cache.high48_ready(self.h3, {}), name)
            touch(d / name)
        self.assertTrue(h3cache.high48_ready(self.h3, {}))
        os.remove(d / "meta.json")                   # meta.json が無いと、エンジンは読まずに作り直す
        self.assertFalse(h3cache.high48_ready(self.h3, {}))

    def test_the_location_follows_the_env(self):
        moved = self.root / "elsewhere"
        for name in h3cache.HIGH48_FILES:
            touch(moved / h3cache.HIGH48_CACHE / name)
        self.assertFalse(h3cache.high48_ready(self.h3, {}))
        self.assertTrue(h3cache.high48_ready(self.h3, {"H3_TRANSFORMER_PREQUANT_DIR": str(moved)}))
        self.assertTrue(h3cache.high48_ready(self.h3, {"H3_TE_PREQUANT_DIR": str(moved)}))

    def test_te_and_int8_checks(self):
        self.assertFalse(h3cache.te_prune1_ready(self.h3, {}))
        touch(self.pq / h3cache.SHARED_TE_NAME / "config.json")
        self.assertTrue(h3cache.te_prune1_ready(self.h3, {}))
        self.assertFalse(h3cache.int8_ready(self.h3, {}))


class RefCacheStateTest(unittest.TestCase):
    """参照モードのキャッシュの確認: 高画質(48GB)は「4bit の 2 つ + 刈り込み版の 8bit」で、最高画質の int8 が無くても断らない。最高画質(高速)は最高画質と同じ。"""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.h3 = self.root / "minimax-h3"
        touch(self.h3 / "venv" / "Scripts" / "python.exe")
        touch(self.h3 / "scripts" / "prepare_lowvram.py")
        p = mock.patch.dict(os.environ)
        p.start()
        self.addCleanup(p.stop)
        for k in [k for k in os.environ if k.startswith("H3_")]:
            del os.environ[k]
        self.pq = self.h3 / "models" / "prequant"

    def cfg(self, conf=None) -> Settings:
        return Settings({"components": {"h3": {"dir": str(self.h3)}, "ace": {}}, "h3": {"config": conf} if conf else {}}, self.root)

    def w4a8(self):
        for name in h3cache.W4A8_CACHES:
            touch(self.pq / name / "pruned_ck_w4a8_state.safetensors")

    def high48(self):
        for name in h3cache.HIGH48_FILES:
            touch(self.pq / h3cache.HIGH48_CACHE / name)

    def test_high48_needs_the_4bit_pair_and_the_8bit_cache_but_not_int8(self):
        self.w4a8()
        self.high48()
        st = h3cache.ref_cache_state(self.cfg("high48"), plat="win32", total_mib=T96)
        self.assertEqual((st["needed"], st["ready"], st.get("high48"), st.get("standard")), (True, True, True, None))
        self.assertEqual(st["cache_dir"], str(self.pq / h3cache.HIGH48_CACHE))
        self.assertIsNone(h3cache.ref_cache_hint(st))
        h3cache.check_ref_cache(self.cfg("high48"), total_mib=T96)           # int8 が無くても通る(いままでは Windows で「無い」と断った)
        self.assertIsNone(h3cache.ref_cache_error(self.cfg("high48"), T96))

    def test_high48_without_the_8bit_cache_resolves_to_standard_so_the_check_looks_at_the_4bit(self):
        self.w4a8()
        st = h3cache.ref_cache_state(self.cfg("high48"), plat="win32", total_mib=T96)
        self.assertEqual((st["ready"], st.get("standard"), st.get("high48")), (True, True, None))      # h3config.resolve が標準の構成で起動する

    def test_a_race_where_high48_is_active_but_the_cache_vanished_points_to_setup(self):
        self.w4a8()
        self.high48()
        cfg = self.cfg("high48")
        real = h3cache.high48_ready
        with mock.patch.object(h3cache, "high48_ready", side_effect=[True, False]):          # resolve のあと、確認の前に消えた
            st = h3cache.ref_cache_state(cfg, plat="win32", total_mib=T96)
        self.assertEqual((st["needed"], st["ready"], st["high48"]), (True, False, True))
        self.assertEqual(st["command"], h3cache.HIGH48_COMMAND)
        hint = str(h3cache.ref_cache_hint(st))
        self.assertIn("setup.bat --only h3 --h3-high48(Linux は ./setup.sh --only h3 --h3-high48)", hint)      # 案内は setup.bat / ./setup.sh の形
        self.assertIn("transformer_ref_pruned_int8convrot", hint)
        self.assertNotIn("transformer_ref_int8", hint)
        self.assertNotRegex(i18n.tr(h3cache.missing_message(st["command"], high48=True), "en"), r"[぀-ヿ一-鿿]")
        self.assertIs(h3cache.high48_ready, real)

    def test_best_fast_is_checked_like_best(self):
        self.w4a8()
        for name in (h3cache.BASE_CACHE, h3cache.REF_CACHE):
            touch(self.pq / name / "config.json")
            touch(self.pq / name / "meta.json")
        touch(self.pq / h3cache.SHARED_TE_NAME / "config.json")
        st = h3cache.ref_cache_state(self.cfg("best_fast"), plat="win32", total_mib=T96)
        self.assertEqual((st["needed"], st["ready"]), (True, True))
        self.assertFalse(st.get("standard") or st.get("high48"))
        self.assertEqual(st["cache_dir"], str(self.pq / h3cache.REF_CACHE))
        os.remove(self.pq / h3cache.REF_CACHE / "meta.json")                   # int8 の参照用が欠けると best_fast は使えず最高画質に倒れ、同じ int8 の確認で断る
        st = h3cache.ref_cache_state(self.cfg("best_fast"), plat="win32", total_mib=T96)
        self.assertEqual((st["needed"], st["ready"]), (True, False))
        self.assertIn("transformer_ref_int8", str(h3cache.missing_message(st["command"])))

    def test_standard_and_best_are_unchanged(self):
        self.w4a8()
        st = h3cache.ref_cache_state(self.cfg("standard"), plat="win32", total_mib=T96)
        self.assertEqual((st["ready"], st["standard"], st["command"]), (True, True, "setup --h3-4bit"))
        st = h3cache.ref_cache_state(self.cfg("best"), plat="win32", total_mib=T96)
        self.assertEqual((st["needed"], st["ready"]), (True, False))

    def test_four_bit_config_names(self):
        self.w4a8()
        self.high48()
        env = h3cache.engine_env(self.cfg())
        self.assertEqual(h3cache.four_bit_config(self.cfg("high48"), env, T96), "high48")
        self.assertEqual(h3cache.four_bit_config(self.cfg("standard"), env, T96), "standard")
        self.assertIsNone(h3cache.four_bit_config(self.cfg("best"), env, T96))
        self.assertTrue(h3cache.standard_active(self.cfg("standard"), env, T96))
        self.assertFalse(h3cache.standard_active(self.cfg("high48"), env, T96))


if __name__ == "__main__":
    unittest.main()
