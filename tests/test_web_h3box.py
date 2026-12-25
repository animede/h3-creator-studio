# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""エンジンの欄の H3 の構成の箱(web/app.js の buildH3Box / renderH3Box / wireH3Line)。選択肢を GET /api/h3/settings の choices から作る・
使えないものは disabled で title に理由・選んでいる構成の説明・4 つの名前(決め打ちの「標準でなければ最高画質」が無い)・保存の本文。
node があれば、偽の DOM で app.js のその部分だけを動かす。"""
import re
import shutil
import subprocess
import unittest

from studio.config import REPO_ROOT

WEB = REPO_ROOT / "web"
NODE = shutil.which("node")

HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const dir = process.argv[process.argv.length - 1];
const app = fs.readFileSync(path.join(dir, "app.js"), "utf8");
const a = app.indexOf("// H3 の構成・画の傾向・仕上がり");
const b = app.indexOf("function buildRow(");
assert(a > 0 && b > a, "app.js の範囲が見つからない");
const el0 = app.indexOf("function el(tag, cls, text) {");
const elSrc = app.slice(el0, app.indexOf("\n}\n", el0) + 3);
class FakeEl {
  constructor(tag) { this.tag = tag; this.children = []; this.className = ""; this.textContent = ""; this.hidden = false; this.disabled = false; this.title = ""; this.value = ""; this.cls = {};
    this.classList = { toggle: (c, on) => { this.cls[c] = !!on; } }; }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
}
class Option { constructor(text, value) { this.text = text; this.value = value; this.disabled = false; this.title = ""; } }
function load(lang) {
  const calls = [];
  const ctx = { localStorage: { getItem: () => lang, setItem() {} }, navigator: { language: lang }, console, Option,
    document: { createElement: (t) => new FakeEl(t) }, calls, response: { ok: true, status: 200, body: {} },
    fetch: async (url, opt) => { calls.push([opt.method, url, opt.body ? JSON.parse(opt.body) : undefined]); const r = ctx.response;
      return { ok: r.ok, statusText: "x", json: async () => r.body }; } };
  vm.createContext(ctx);
  vm.runInContext(fs.readFileSync(path.join(dir, "i18n.js"), "utf8") + "\n" + elSrc + "\n" + app.slice(a, b) + "\n;globalThis.__X = { H3SET, buildH3Box, renderH3Box, wireH3Line, h3ConfigLabel, h3ConfigDesc };", ctx);
  return Object.assign(ctx, ctx.__X);
}
const J = (x) => JSON.parse(JSON.stringify(x));
const CH = (over = {}) => ["standard", "high48", "best_fast", "best"].map((key) => ({ key, label: { standard: "標準の構成", high48: "高画質(48GB)", best_fast: "最高画質(高速)", best: "最高画質" }[key],
  available: true, note: key + " note", reason: null, ...(over[key] || {}) }));
const INFO = (over = {}) => ({ available: true, config: "standard", look: "crisp", saved: { config: null, look: "crisp" }, manual: {}, warning: null,
  look_applies: true, size_cap: null, choices: CH(), budget_warning: null, state: "stopped", ...over });

(async () => {
  // --- 日本語 ---
  let X = load("ja");
  assert.strictEqual(X.h3ConfigLabel("high48"), "高画質(48GB)");
  assert.strictEqual(X.h3ConfigLabel("best_fast"), "最高画質(高速)");
  assert.strictEqual(X.h3ConfigLabel("best"), "最高画質");
  assert.strictEqual(X.h3ConfigLabel("standard"), "標準の構成");
  let b = X.buildH3Box();
  X.H3SET.set(INFO({ choices: CH({ high48: { available: false, note: "刈り込み版の 8bit の重みがありません", reason: "weights" }, best_fast: { available: false, note: "総 VRAM が足りません", reason: "vram" } }) }));
  assert.strictEqual(b.box.hidden, false);
  assert.deepStrictEqual(J(b.cfg.children.map((o) => o.value)), ["standard", "high48", "best_fast", "best"]);      // この順
  assert.deepStrictEqual(J(b.cfg.children.map((o) => o.text)), ["標準の構成", "高画質(48GB)", "最高画質(高速)", "最高画質"]);
  assert.deepStrictEqual(J(b.cfg.children.map((o) => o.disabled)), [false, true, true, false]);                 // 使えないものは disabled
  assert.strictEqual(b.cfg.children[1].title, "刈り込み版の 8bit の重みがありません");                              // title に理由
  // 重みが足りない構成だけ箱の中に 1 行(VRAM 不足の最高画質(高速)は出さない)
  assert.deepStrictEqual(J(b.missing.children.map((e) => e.textContent)), ["高画質(48GB): 刈り込み版の 8bit の重みがありません"]);
  assert.strictEqual(b.missing.children[0].className, "h3note h3missing");
  assert.strictEqual(b.cfg.value, "standard");
  assert.ok(b.desc.textContent.startsWith("標準の構成: 4bit のモデルを常駐させて速く動かします"), b.desc.textContent);
  // 選んでいる構成の説明(仕様の文)
  const DESC = {
    high48: "刈り込み版の 8bit の MV 用モデルを GPU に載せたままにします(VRAM 48GB 以上)。MV・ショート動画・参照からの動画で、顔が標準の構成より参照に近くなります。文章からの動画は標準の構成と同じです",
    best_fast: "最高画質と同じ重みを GPU に載せたままにします(VRAM 80GB 以上)。MV の 1 場面が約 45% 短くなります。画は最高画質と細部が少し変わります(顔の似かたは同じ)。文章からの動画はあまり速くなりません",
    best: "これまでの構成です。",
  };
  for (const [key, text] of Object.entries(DESC)) {
    X.H3SET.set(INFO({ config: key, saved: { config: key, look: "crisp" } }));
    assert.strictEqual(b.cfg.value, key);
    assert.strictEqual(b.desc.textContent, text, key);
    assert.deepStrictEqual(J(b.cfg.children.map((o) => o.disabled)), [false, false, false, false]);
  }
  // 選んでいるのに使えなくなった構成は、disabled にしない(選択が消えないように)
  X.H3SET.set(INFO({ config: "standard", saved: { config: "best_fast", look: "crisp" }, choices: CH({ best_fast: { available: false, note: "なし" } }) }));
  assert.strictEqual(b.cfg.value, "best_fast");
  assert.strictEqual(b.cfg.children[2].disabled, false);
  // 実効と選んだものが違うとき(倒した)は、選んだ構成の説明と、サーバの警告
  X.H3SET.set(INFO({ config: "best", saved: { config: "best_fast", look: "crisp" }, warning: "最高画質(高速)は…。最高画質で起動します" }));
  assert.ok(b.note.textContent.includes("最高画質で起動します"));
  assert.strictEqual(b.box.cls.warn, true);
  // 利用枠の警告
  X.H3SET.set(INFO({ budget_warning: "H3 の利用枠(40 GiB)が…" }));
  assert.ok(b.note.textContent.includes("H3 の利用枠(40 GiB)が"));
  assert.strictEqual(b.box.cls.warn, true);
  X.H3SET.set(INFO());
  assert.strictEqual(b.box.cls.warn, false);
  assert.strictEqual(b.missing.children.length, 0);               // 全部使えるなら出さない
  // 書いた env が勝つときの文に、4 つの名前
  X.H3SET.set(INFO({ config: "best_fast", manual: { H3_PROFILE: "32gb" } }));
  assert.ok(b.note.textContent.includes("最高画質(高速)"), b.note.textContent);
  // 古いサーバ(choices が無い)でも 4 つ出る
  X.H3SET.set(INFO({ choices: undefined }));
  assert.strictEqual(b.cfg.children.length, 4);
  // 出さない PC
  X.H3SET.set(INFO({ available: false }));
  assert.strictEqual(b.box.hidden, true);

  // 28GiB 未満のフル版(select): 動画のモデルの 2 つだけ。画の傾向は出さない
  const SMALL = (over = {}) => INFO({ available: false, small: true, select: true, config: "best", saved: { config: null, look: "crisp" }, look_applies: false,
    choices: [{ key: "best", label: "今までどおり(int8)", available: true, note: "", reason: null }, { key: "light", label: "軽くて速い(4bit)", available: true, note: "", reason: null }], ...over });
  X.H3SET.set(SMALL());
  assert.strictEqual(b.box.hidden, false);
  assert.strictEqual(b.lookLab.hidden, true);
  assert.deepStrictEqual(J(b.cfg.children.map((o) => [o.value, o.text, o.disabled])), [["best", "今までどおり(int8)", false], ["light", "軽くて速い(4bit)", false]]);
  assert.strictEqual(b.cfg.value, "best");
  assert.strictEqual(b.desc.textContent, "これまでのモデルです。");
  assert.strictEqual(b.note.textContent, "");                    // 28GiB 以上の PC 向けの「画の傾向は効きません」は出さない
  X.H3SET.set(SMALL({ config: "light", saved: { config: "light", look: "crisp" } }));
  assert.strictEqual(b.cfg.value, "light");
  assert.ok(b.desc.textContent.startsWith("4bit の小さいモデルで動かします"), b.desc.textContent);
  const one = SMALL({ choices: [{ key: "best", label: "今までどおり(int8)", available: true, note: "", reason: null }, { key: "light", label: "軽くて速い(4bit)", available: false, note: "足し方", reason: "weights" }] });
  X.H3SET.set(one);
  assert.strictEqual(b.cfg.children[1].disabled, true);          // 片方だけ: 選べず、足し方を 1 行
  assert.deepStrictEqual(J(b.missing.children.map((e) => e.textContent)), ["軽くて速い(4bit): 足し方"]);
  const line = new (class { constructor() { this.hidden = false; this.textContent = ""; } })();
  X.wireH3Line(line);
  assert.strictEqual(line.hidden, true);                         // 作成の画面の 1 行は、切り替えられるときだけ
  X.H3SET.set(SMALL({ config: "light" }));
  assert.strictEqual(line.hidden, false);
  assert.strictEqual(line.textContent, "動画のモデル: 軽くて速い(4bit)(エンジンの欄の MiniMax-H3 の行で変えます)");
  X.H3SET.set(INFO());
  assert.strictEqual(b.lookLab.hidden, false);

  // 作成の画面の 1 行
  const span = new (class { constructor() { this.hidden = false; this.textContent = ""; } })();
  X.wireH3Line(span);
  for (const [key, name] of [["standard", "標準の構成"], ["high48", "高画質(48GB)"], ["best_fast", "最高画質(高速)"], ["best", "最高画質"]]) {
    X.H3SET.set(INFO({ config: key }));
    assert.ok(span.textContent.startsWith(`動画の H3: ${name}・くっきり`), span.textContent);
    assert.ok(!span.textContent.includes("最高画質 / 標準の構成"));
  }
  X.H3SET.set(INFO({ config: "high48", look_applies: false }));
  assert.ok(span.textContent.includes("画の傾向は効きません"));

  // 保存: 触った構成だけを送る。400 は理由を出して、選択を戻す
  b = X.buildH3Box();
  X.H3SET.set(INFO({ saved: { config: "standard", look: "crisp" } }));
  X.calls.length = 0;
  b.cfg.value = "high48";
  X.response = { ok: true, status: 200, body: INFO({ config: "high48", saved: { config: "high48", look: "crisp" }, restarting: false, state: "stopped" }) };
  await b.cfg.onchange();
  assert.deepStrictEqual(J(X.calls[0]), ["PUT", "/api/h3/settings", { config: "high48" }]);
  assert.strictEqual(b.cfg.value, "high48");
  b.cfg.value = "best_fast";
  X.response = { ok: false, status: 400, body: { detail: "総 VRAM が足りません" } };
  await b.cfg.onchange();
  assert.deepStrictEqual(J(X.calls[1]), ["PUT", "/api/h3/settings", { config: "best_fast" }]);
  assert.ok(b.err.textContent.includes("総 VRAM が足りません"));
  assert.strictEqual(b.cfg.value, "high48");              // いまの設定に戻る

  // --- English ---
  X = load("en");
  assert.strictEqual(X.h3ConfigLabel("high48"), "High quality (48GB)");
  assert.strictEqual(X.h3ConfigLabel("best_fast"), "Best quality (fast)");
  assert.strictEqual(X.h3ConfigLabel("best"), "Best quality");
  b = X.buildH3Box();
  X.H3SET.set(INFO({ config: "best_fast", saved: { config: "best_fast", look: "crisp" } }));
  assert.ok(b.desc.textContent.startsWith("Keeps the same weights as Best quality resident on the GPU"), b.desc.textContent);
  assert.ok(!/[぀-ヿ一-鿿]/.test(b.desc.textContent));
  X.H3SET.set(INFO({ config: "high48", saved: { config: "high48", look: "crisp" } }));
  assert.ok(b.desc.textContent.startsWith("Keeps the pruned 8-bit model"));
  X.H3SET.set(INFO({ config: "best", saved: { config: "best", look: "crisp" } }));
  assert.strictEqual(b.desc.textContent, "The setup used until now.");
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "node が無い")
class H3BoxTest(unittest.TestCase):
    def test_box_with_a_fake_dom(self):
        r = subprocess.run([NODE, "-e", HARNESS, str(WEB)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ok", r.stdout)


class H3BoxStaticTest(unittest.TestCase):
    def setUp(self):
        self.src = (WEB / "app.js").read_text(encoding="utf-8")

    def test_hidden_parts_of_the_box_are_really_hidden(self):
        """箱の中の .h3sel は display を書いているので、hidden だけでは消えない(28GiB 未満で「画の傾向」が出たままだった。2026-12-25)。"""
        css = (WEB / "style.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.h3box \[hidden\][^{]*\{\s*display:\s*none")

    def test_no_two_name_hardcoding_is_left(self):
        self.assertNotIn('i.config === "standard" ? t("標準の構成") : t("最高画質")', self.src)
        self.assertNotRegex(self.src, r'\[\["standard", t\("標準の構成"\)\], \["best", t\("最高画質"\)\]\]')
        self.assertIn("h3ConfigLabel(i.config)", self.src)

    def test_the_options_come_from_choices(self):
        self.assertIn("info.choices", self.src)
        self.assertIn("o.disabled = !c.available", self.src)
        self.assertIn("o.title = c.note", self.src)


if __name__ == "__main__":
    unittest.main()
