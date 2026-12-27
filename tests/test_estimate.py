# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""動画の予想時間(studio/estimate.py)・時間の記録(台帳の timings)・POST /api/estimate・画面の 1 行(web/eta.js)。"""
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from studio import estimate as E
from studio import main
from studio.config import REPO_ROOT
from studio.jobs import Job
from studio.ledger import Ledger
from tests.test_h3config import Base, make_cfg

NODE = shutil.which("node")


def ask(name, mib, conf, mode="ref2va", size=(768, 448), seconds=5, **kw):
    return E.estimate(gpu_name=name, total_mib=mib, conf=conf, mode=mode, width=size[0], height=size[1], seconds=seconds, **kw)


def row(elapsed, mode="ref2va", size=(768, 448), seconds=5, conf="int8", finish=None, cold=0, gpu="RTX 3060"):
    return {"gpu": gpu, "config": conf, "mode": mode, "finish": finish, "width": size[0], "height": size[1], "seconds": seconds, "elapsed_s": elapsed, "cold": cold}


class TableTest(unittest.TestCase):
    def test_gpu_names(self):
        for name, mib, key in (("NVIDIA GeForce RTX 4060 Laptop GPU", 8188, "RTX 4060 LAPTOP"), ("NVIDIA GeForce RTX 4070 Ti SUPER", 16376, "RTX 4070 TI SUPER"),
                               ("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", 97887, "RTX PRO 6000"), ("NVIDIA RTX A4000", 16376, "RTX A4000"),
                               ("NVIDIA RTX 6000 Ada Generation", 49140, "RTX 6000 ADA"), ("NVIDIA GeForce RTX 3050", 6144, "RTX 3050 6GB"),
                               ("NVIDIA GeForce RTX 3050", 8192, "RTX 3050"), (None, None, "")):
            self.assertEqual(E.gpu_key(name, mib), key)
        # 電力が半分の Max-Q は、同じ名前の 600W のカードとして扱わない
        self.assertNotIn(E.gpu_key("NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition"), E.GPUS)

    def test_real_cards_fall_in_the_range(self):
        """実機で測った時間(2026-12-25〜26)が、予想の幅に入る。"""
        g = "NVIDIA GeForce RTX "
        for name, mib, conf, mode, size, seconds, real in (
                (g + "3050", 6144, "int8", "ref2va", (768, 448), 5, 301.1), (g + "3050", 6144, "int8", "t2va", (768, 768), 5, 501.6),
                (g + "3050", 6144, "int8", "ref2va", (288, 512), 5.4, 185), (g + "3050", 6144, "light", "ref2va", (288, 512), 5.4, 120),
                (g + "3060", 12288, "int8", "ref2va", (768, 448), 5, 171.8), (g + "3060", 12288, "int8", "t2va", (768, 768), 5, 293.2),
                (g + "4060 Ti", 16380, "int8", "ref2va", (768, 448), 5, 94.2), (g + "4060 Ti", 16380, "int8", "t2va", (768, 768), 5, 134.1),
                (g + "4060 Laptop GPU", 8188, "light", "ref2va", (768, 448), 5, 105.6), (g + "4060 Laptop GPU", 8188, "light", "t2va", (768, 768), 5, 179.8),
                ("NVIDIA RTX PRO 5000 Blackwell", 48935, "standard", "ref2va", (768, 448), 5, 44.0)):
            e = ask(name, mib, conf, mode, size, seconds)
            self.assertTrue(e["low"] <= real <= e["high"], (name, conf, mode, size, real, e))

    def test_similar_is_wider_than_measured(self):
        measured, similar = ask("NVIDIA GeForce RTX 3060", 12288, "int8"), ask("NVIDIA GeForce RTX 3070", 8192, "int8")
        laptop = ask("NVIDIA GeForce RTX 4070 Laptop GPU", 8188, "int8")
        self.assertEqual((measured["basis"], similar["basis"], laptop["basis"]), ("gpu", "similar", "similar"))
        width = lambda e: (e["high"] - e["low"]) / e["seconds"]
        self.assertLess(width(measured), width(similar))
        self.assertLess(width(similar), width(laptop))
        self.assertLess(similar["seconds"], measured["seconds"])          # 3070 は 3060 より速い

    def test_unknown_gpu_config_and_still_have_no_number(self):
        for e in (ask("NVIDIA GeForce RTX 2080 Ti", 11264, "int8"), ask("NVIDIA GB10", None, None), ask(None, None, None),
                  ask("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", 97887, "best30"), ask("NVIDIA GeForce RTX 3060", 12288, "int8", "t2i"),
                  ask("NVIDIA GeForce RTX 3060", 12288, "int8", seconds=0)):
            self.assertEqual((e["basis"], e["seconds"]), ("none", None))

    def test_bigger_longer_and_finish(self):
        s = lambda **kw: ask("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", 97887, "standard", **kw)["seconds"]
        self.assertLess(s(), s(size=(1344, 768)))
        self.assertGreater(s(seconds=10), 1.5 * s(seconds=5) - 17)
        self.assertLess(s(finish="fast"), s(finish="standard"))
        self.assertEqual(s(mode="t2va", finish="fast"), s(mode="t2va"))          # 仕上がりは参照モードだけ


class OwnRecordTest(unittest.TestCase):
    def e(self, rows, name="NVIDIA GeForce RTX 3060", mib=12288, **kw):
        return ask(name, mib, "int8", rows=rows, **kw)

    def test_same_setting_uses_the_middle_of_the_records(self):
        e = self.e([row(150), row(155), row(400)])
        self.assertEqual((e["basis"], e["seconds"], e["samples"]), ("own", 155, 3))

    def test_other_size_is_scaled_from_the_records(self):
        base = self.e([])["seconds"]
        slow = self.e([row(2 * base)], size=(768, 768), mode="t2va")
        self.assertEqual((slow["basis"], slow["samples"]), ("own_scaled", 1))
        self.assertAlmostEqual(slow["seconds"], 2 * self.e([], size=(768, 768), mode="t2va")["seconds"], delta=1)

    def test_records_right_after_loading_are_used_only_when_alone(self):
        self.assertEqual(self.e([row(300, cold=1), row(160), row(162)])["seconds"], 161)
        self.assertEqual(self.e([row(300, cold=1)])["basis"], "own_scaled")

    def test_unknown_gpu_works_after_one_clip(self):
        e = self.e([row(500, gpu="RTX 2080 TI")], name="NVIDIA GeForce RTX 2080 Ti", mib=11264)
        self.assertEqual(e["basis"], "own_scaled")
        self.assertAlmostEqual(e["seconds"], 500, delta=1)
        self.assertGreater((e["high"] - e["low"]) / e["seconds"], 0.5)

    def test_other_gpu_records_are_ignored(self):
        self.assertEqual(self.e([row(20, gpu="RTX 4090")])["basis"], "gpu")

    def test_fast_and_standard_finish_are_kept_apart(self):
        rows = [row(19, conf="standard", finish="fast", gpu="RTX PRO 6000")] * 3
        e = ask("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", 97887, "standard", finish="standard", rows=rows)
        self.assertEqual(e["basis"], "gpu")


class ConfigKeyTest(Base):
    def test_keys(self):
        gib = 1024
        self.assertEqual(E.config_key(make_cfg(self.root), 12 * gib), "int8")
        self.assertEqual(E.config_key(make_cfg(self.root, lite=True), 8 * gib), "light")
        self.assertEqual(E.config_key(make_cfg(self.root), 32607), "best")                       # 32GB 級の最高画質は turbo(4 ステップ)
        self.assertEqual(E.config_key(make_cfg(self.root), 97887, "exclusive"), "best30")
        self.assertIsNone(E.config_key(make_cfg(self.root), None))
        self.assertEqual(E.config_key(make_cfg(self.root, cache="safetensors"), 97887), "standard")
        self.assertEqual(E.config_key(make_cfg(self.root, {"config": "light"}, cache="safetensors"), 12 * gib), "light")


class RecordTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.ledger = Ledger(Path(t.name))
        self.addCleanup(self.ledger.close)

    def job(self, kind="h3.t2va", status="completed", result=None, steps=("準備完了",), **params):
        j = Job(id="j1", tab="video", kind=kind, params=params, status=status, steps=list(steps))
        j.result = {"generation_seconds": 42.5} if result is None else result
        return j

    def test_video_job(self):
        r = E.timing_of(self.job(width=768, height=448, seconds=5.0), self.ledger)
        self.assertEqual((r["mode"], r["width"], r["height"], r["seconds"], r["elapsed_s"], r["cold"]), ("t2va", 768, 448, 5.0, 42.5, False))
        self.assertTrue(E.timing_of(self.job(width=768, height=448, seconds=5.0, steps=("起動しています", "準備完了")), self.ledger)["cold"])
        self.assertEqual(E.timing_of(self.job("h3.ref2va", width=768, height=448, seconds=0, ref_audio_s=7.2), self.ledger)["seconds"], 7.2)

    def test_not_recorded(self):
        for j in (self.job(status="failed", width=768, height=448, seconds=5.0), self.job(result={}, width=768, height=448, seconds=5.0),
                  self.job("h3.t2i", width=768, height=448), self.job("h3.ref2va", width=None, height=None, seconds=5.0), self.job("ace.simple"),
                  self.job("mv.scene", project_id="消えた", result={"scene": 1, "generation_seconds": 9})):
            self.assertIsNone(E.timing_of(j, self.ledger))

    def test_scene_uses_the_project_size_and_at_least_five_seconds(self):
        proj = {"params": {"width": 512, "height": 288, "finish": "fast"}, "scenes": [{"index": 2, "duration": 3.4}, {"index": 3, "duration": 6.5}]}
        with mock.patch.object(self.ledger, "get_mv_project", return_value=proj):
            r = E.timing_of(self.job("mv.scene", project_id="p", result={"scene": 2, "generation_seconds": 30}), self.ledger)
            self.assertEqual((r["mode"], r["finish"], r["width"], r["seconds"]), ("ref2va", "fast", 512, 5))
            r = E.timing_of(self.job("short.scene", project_id="p", result={"scene": 3, "mode": "t2va", "generation_seconds": 30}), self.ledger)
            self.assertEqual((r["mode"], r["seconds"]), ("t2va", 6.5))

    def test_ledger_keeps_them_newest_first_per_gpu_and_config(self):
        for i, (gpu, conf) in enumerate((("A", "int8"), ("A", "light"), ("A", "int8"), ("B", "int8"), ("A", None))):
            self.ledger.add_timing(f"j{i}", gpu, conf, row(10 + i))
        self.assertEqual([r["elapsed_s"] for r in self.ledger.list_timings("A", "int8")], [12, 10])
        self.assertEqual([r["elapsed_s"] for r in self.ledger.list_timings("A", None)], [14])


class ApiTest(Base):
    def setUp(self):
        super().setUp()
        ledger = Ledger(self.root / "out")
        self.addCleanup(ledger.close)
        self.h3 = types.SimpleNamespace(state="ready", external=False)
        state = {"ledger": ledger, "sched": types.SimpleNamespace(total_mib=12288, mode="exclusive", comps={"h3": self.h3}),
                 "monitor": types.SimpleNamespace(snapshot=lambda: {"gpu": {"name": "NVIDIA GeForce RTX 3060", "total_mib": 12288}})}
        for k, v in state.items():
            old = getattr(main.app.state, k, None)
            setattr(main.app.state, k, v)
            self.addCleanup(setattr, main.app.state, k, old)
        p = mock.patch.object(main, "settings", make_cfg(self.root))
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def ask(self, **kw):
        return self.client.post("/api/estimate", json={"mode": "ref2va", "width": 768, "height": 448, "seconds": 5, **kw})

    def test_table_then_own_record(self):
        js = self.ask().json()
        self.assertEqual((js["basis"], js["loaded"]), ("gpu", True))
        for i in range(2):
            j = Job(id=f"j{i}", tab="video", kind="h3.ref2va", params={"width": 768, "height": 448, "seconds": 5.0}, status="completed", steps=["準備完了"])
            j.result = {"generation_seconds": 140 + i}
            main._record_timing(j)
        js = self.ask().json()
        self.assertEqual((js["basis"], js["seconds"], js["samples"]), ("own", 140.5, 2))

    def test_too_big_for_this_gpu_tells_why_instead_of_a_time(self):
        js = self.ask(width=1344, height=768, seconds=15).json()
        self.assertEqual((js["basis"], js["seconds"]), ("none", None))
        self.assertIn("メモリ不足", js["warning"])
        en = self.client.post("/api/estimate", json={"mode": "t2va", "width": 1344, "height": 768, "seconds": 15}, headers={"Accept-Language": "en"}).json()
        self.assertNotRegex(en["warning"], r"[぀-ヿ一-鿿]")
        en = self.client.post("/api/estimate", json={"mode": "t2va", "width": 768, "height": 768, "seconds": 15}, headers={"Accept-Language": "en"}).json()
        self.assertIn("up to 8 seconds at 768×768", en["warning"])
        self.assertNotIn("warning", self.ask().json())

    def test_loading_is_told_and_bad_input_is_refused(self):
        self.h3.state = "stopped"
        self.assertFalse(self.ask().json()["loaded"])
        self.assertEqual(self.ask(mode="t2i").json()["basis"], "none")
        for bad in ({"width": 0}, {"width": 99999}, {"seconds": -1}, {"seconds": 1e9}):
            self.assertEqual(self.ask(**bad).status_code, 422, bad)


SCREEN = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const dir = process.argv[process.argv.length - 1];
const ctx = { t: (s, v) => s.replace(/\{(\w+)\}/g, (m, k) => v[k]), langHeaders: (h) => h, setTimeout, clearTimeout, console };
vm.createContext(ctx);
let calls = [], reply = () => ({ basis: "gpu", low: 145.6, high: 205.6, loaded: true });
ctx.fetch = async (url, o) => { calls.push(JSON.parse(o.body)); const r = reply(); if (r instanceof Error) throw r; return { ok: true, json: async () => r }; };
vm.runInContext(fs.readFileSync(path.join(dir, "eta.js"), "utf8") + "\n;globalThis.X = { etaRange, etaLine, wireEta };", ctx);
const { etaRange, etaLine, wireEta } = ctx.X;
assert.strictEqual(etaRange(41, 58), "40 秒〜1 分");
assert.strictEqual(etaRange(145.6, 205.6), "2 分 20 秒〜3 分 30 秒");
assert.strictEqual(etaRange(2, 3), "5 秒");
assert.strictEqual(etaRange(1190, 1500), "19 分 30 秒〜25 分");
assert.strictEqual(etaLine({ basis: "gpu", low: 145.6, high: 205.6, loaded: true }), "予想時間: 約 2 分 20 秒〜3 分 30 秒(同じ GPU の実測から)");
assert(etaLine({ basis: "own", low: 60, high: 70, loaded: false }).endsWith("さらに 1 分ほど"));
assert(etaLine({ basis: "none", loaded: true }).includes("まだ分かりません"));
assert.strictEqual(etaLine({ basis: "none", warning: "大きすぎます", loaded: true }), "大きすぎます");
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const box = { hidden: true, textContent: "" };
  let p = { mode: "t2va", seconds: 5 };
  const eta = wireEta(box, () => p);
  eta(); p = { mode: "t2va", seconds: 6 }; eta(); eta();                      // 続けて変えたら、最後の 1 回だけ読む
  await wait(300);
  assert.deepStrictEqual(calls, [{ mode: "t2va", seconds: 6 }]);
  assert(!box.hidden && box.textContent.startsWith("予想時間"));
  eta(); await wait(250); assert.strictEqual(calls.length, 1);               // 同じ値なら読まない
  eta(true); await wait(250); assert.strictEqual(calls.length, 2);
  p = null; eta(); assert(box.hidden);                                        // 静止画など
  p = { mode: "t2va", seconds: 7 }; reply = () => new Error("x"); eta(); await wait(250); assert(box.hidden);
  reply = () => ({ basis: "none", loaded: true }); eta(); await wait(250); assert(!box.hidden);      // 失敗のあとは、同じ値でも読み直す
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""


class ScreenTest(unittest.TestCase):
    @unittest.skipUnless(NODE, "node が無い")
    def test_line(self):
        r = subprocess.run([NODE, "-e", SCREEN, str(REPO_ROOT / "web")], capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr[-1500:])


if __name__ == "__main__":
    unittest.main()
