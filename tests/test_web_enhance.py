# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""「プロンプト強化」のボタン(web/jobs.js の wireEnhance)。答えが届くまで押せないままであること。
2026-12-27: 動画タブの render が btn.disabled を直に書いていて、強化で H3 のエンジンが起きた合図の描き直しで、待っている途中に押せるようになった。
node があれば、偽の DOM で wireEnhance だけを動かす。"""
import re
import shutil
import subprocess
import unittest

from studio.config import REPO_ROOT

WEB = REPO_ROOT / "web"
NODE = shutil.which("node")

HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const src = fs.readFileSync(path.join(process.argv[process.argv.length - 1], "jobs.js"), "utf8");
const a = src.indexOf("function wireEnhance(");
assert(a > 0, "wireEnhance が見つからない");
const code = src.slice(a, src.indexOf("\n}\n", a) + 3);
function setup(opts = {}) {
  let answer;
  const posts = [];
  const ctx = { t: (s, v = {}) => s.replace(/\{(\w+)\}/g, (_, k) => v[k]), langHeaders: (h) => h, lastStatus: null, setInterval: () => 1, clearInterval() {},
    fetch: (url, o) => { posts.push(JSON.parse(o.body)); return new Promise((ok) => { answer = (status, body) => ok({ ok: status === 200, json: async () => body }); }); } };
  vm.createContext(ctx);
  vm.runInContext(code + "\n;globalThis.wire = wireEnhance;", ctx);
  const ui = { ta: { value: "元の文", focus() {} }, btn: { disabled: false }, undo: { hidden: true }, note: { textContent: "" }, msgs: [] };
  const sync = ctx.wire({ tab: "video", ...ui, showMsg: (m) => ui.msgs.push(m), ...opts });
  return { ...ui, sync, posts, reply: (s, b) => answer(s, b) };
}
(async () => {
  // 答えが届くまで、途中で描き直されても押せない
  let x = setup();
  let done = x.btn.onclick();
  assert.strictEqual(x.btn.disabled, true);
  x.sync(); x.sync();
  assert.strictEqual(x.btn.disabled, true);
  x.reply(200, { text: "強化された文" });
  await done;
  assert.strictEqual(x.ta.value, "強化された文");
  assert.strictEqual(x.btn.disabled, false);
  assert.strictEqual(x.posts.length, 1);
  x.undo.onclick({ preventDefault() {} });
  assert.strictEqual(x.ta.value, "元の文");

  // 失敗しても、押せる状態に戻る
  x = setup();
  done = x.btn.onclick();
  x.sync();
  assert.strictEqual(x.btn.disabled, true);
  x.reply(500, { detail: "だめ" });
  await done;
  assert.strictEqual(x.btn.disabled, false);
  assert.ok(x.msgs.at(-1).includes("だめ"));

  // 使わない場面(動画タブの静止画)では、強化していなくても、終わったあとも押せない
  let still = false;
  x = setup({ off: () => still });
  done = x.btn.onclick();
  still = true; x.sync();
  x.reply(200, { text: "b" });
  await done;
  assert.strictEqual(x.btn.disabled, true);
  still = false; x.sync();
  assert.strictEqual(x.btn.disabled, false);

  // 空の欄では始めない
  x = setup();
  x.ta.value = " ";
  await x.btn.onclick();
  assert.strictEqual(x.btn.disabled, false);
  assert.strictEqual(x.posts.length, 0);
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""

HARNESS_OTHERS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const dir = process.argv[process.argv.length - 1], read = (n) => fs.readFileSync(path.join(dir, n), "utf8");
class FakeEl {
  constructor(tag, cls, text) { this.tag = tag; this.className = cls || ""; this.textContent = text || ""; this.children = []; this.hidden = false; this.disabled = false; this.title = ""; this.value = "";
    this.classList = { toggle() {} }; }
  append(...c) { this.children.push(...c); }
  replaceChildren(...c) { this.children = c; }
  setAttribute() {}
  matches() { return false; }
}
const all = (e) => [e, ...(e.children || []).flatMap((c) => (c instanceof FakeEl ? all(c) : []))];
const settle = () => new Promise((r) => setTimeout(r, 0));
function context(code, names) {
  const waits = {}, tabs = [];
  const ctx = { t: (s) => s, LANG: "ja", console, el: (...a) => new FakeEl(...a), Option: class { constructor(text, value) { this.text = text; this.value = value; } }, langHeaders: (h) => h, poll() {}, loadGallery() {},
    studio: { on: { tab: tabs } }, waits, tabs, replies: {},
    fetch: (url, o = {}) => { const reply = (b) => ({ ok: true, json: async () => b });
      return (o.method || "GET") === "GET" ? Promise.resolve(reply(ctx.replies[url])) : new Promise((ok) => { waits[url] = (b) => ok(reply(b)); }); } };
  vm.createContext(ctx);
  vm.runInContext(code + `\n;globalThis.X = { ${names} };`, ctx);
  return ctx;
}
(async () => {
  // LLM のモデル選び
  const app = read("app.js"), a = app.indexOf("function buildLlmModelBox("), b0 = app.indexOf("function renderLlmModelBox(");
  assert(a > 0 && b0 > a, "app.js の範囲が見つからない");
  let c = context(app.slice(a, app.indexOf("\n}\n", b0) + 3), "buildLlmModelBox, renderLlmModelBox");
  const data = { choices: [{ key: "a", label: "a", available: true }, { key: "b", label: "b", available: true }], selected: "a" };
  const m = c.X.buildLlmModelBox(), idle = { state: "ready", in_use: 0, model: "a" };
  m.data = data;
  c.X.renderLlmModelBox(m, idle);
  assert.strictEqual(m.sel.disabled, false);
  m.sel.value = "b";
  const done = m.sel.onchange();
  c.X.renderLlmModelBox(m, idle);
  assert.strictEqual(m.sel.disabled, true, "切り替え中に選べる");
  c.waits["/api/llm/model"]({ ...data, selected: "b" });
  await done;
  c.X.renderLlmModelBox(m, { ...idle, model: "b" });
  assert.strictEqual(m.sel.disabled, false);

  // サンプルの「読み込む」
  c = context(read("samples.js"), "wireSamples");
  c.replies["/api/samples?tab=mv"] = [{ id: "s1", title: "見本", assets: [] }];
  const box = new FakeEl("div");
  c.X.wireSamples({ tab: "mv", box, apply() {} });
  await settle();
  const go = () => all(box).find((e) => e.textContent === "読み込む");
  assert.strictEqual(go().disabled, false);
  go().onclick();
  const first = go();
  c.tabs.forEach((f) => f("mv"));
  await settle();
  assert.notStrictEqual(go(), first);                 // 作り直されている
  assert.strictEqual(go().disabled, true, "読み込み中に押せる");
  c.waits["/api/samples/s1/load"]({ values: {}, assets: [] });
  await settle();
  assert.strictEqual(go().disabled, false);
})().catch((e) => { console.error(e); process.exit(1); });
"""


class EnhanceButtonTest(unittest.TestCase):
    @unittest.skipUnless(NODE, "node が無い")
    def test_button_stays_off_until_the_answer_arrives(self):
        r = subprocess.run([NODE, "-e", HARNESS, "--", str(WEB)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(NODE, "node が無い")
    def test_other_controls_stay_off_while_waiting(self):
        """同じ戻り方をしていた 2 か所: エンジン欄の LLM のモデル選び(定期の更新)と、サンプルの「読み込む」(タブを移って戻ったときの作り直し)。"""
        r = subprocess.run([NODE, "-e", HARNESS_OTHERS, "--", str(WEB)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_tabs_do_not_write_the_button_state_themselves(self):
        """押せるかどうかを決めるのは wireEnhance だけ(タブの中で直に書くと、強化中かどうかを見落とす)。"""
        for name in ("image.js", "video.js"):
            src = (WEB / name).read_text(encoding="utf-8")
            self.assertIn("wireEnhance(", src)
            self.assertIsNone(re.search(r'\(\s*"enh"\s*\)\.disabled', src), name)


if __name__ == "__main__":
    unittest.main()
