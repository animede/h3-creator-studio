# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""拡大(AI アップスケール)の共通部分(web/upscale.js の UPSCALE)と、生成物ビューアの「拡大」(web/gallery.js・web/index.html)の整合:
ボタンと欄がページにある、gallery.js が使う要素がページにある、使う API が契約どおり(POST /api/gallery/{id}/upscale → GET /api/jobs/{id} で追う)、
upscale.js が gallery.js・edit.js より先に読まれる。node があれば、偽の環境で upscale.js を読み込み、選びの照らし合わせ・道具の読み・導入を確かめる。"""
import re
import shutil
import subprocess
import unittest

from studio.config import REPO_ROOT

WEB = REPO_ROOT / "web"

# 偽の環境で i18n.js と upscale.js を読み、UPSCALE を確かめる(assert が外れたら exit 1)。apiJson は呼ばれた URL・本文を覚えて、answer を返す
NODE_HARNESS = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert"), path = require("path");
const dir = process.argv[process.argv.length - 1];
const src = fs.readFileSync(path.join(dir, "i18n.js"), "utf8") + "\n" + fs.readFileSync(path.join(dir, "upscale.js"), "utf8");
const J = (x) => (x === undefined ? x : JSON.parse(JSON.stringify(x)));       // 別の realm のオブジェクトを素の形にする
function load(lang, saved) {
  const env = { calls: [], answer: null, confirmed: true, confirms: 0, timers: [] };
  const ctx = {
    localStorage: { getItem: (k) => (k === "yuzu.lang" ? lang : k === "edit-upscale" ? saved : null), setItem(k, v) { env.calls.push(["set", k, v]); } },
    navigator: { language: lang }, console,
    apiJson: async (url, method = "GET", body) => { env.calls.push([method, url, J(body)]); if (env.answer instanceof Error) throw env.answer; return env.answer; },
    confirm: () => { env.confirms++; return env.confirmed; },
    setTimeout: (fn, ms) => { env.timers.push(ms); return env.timers.length; }, clearTimeout() {},
  };
  vm.createContext(ctx);
  env.U = vm.runInContext(src + "\n;UPSCALE", ctx);
  return env;
}

(async () => {
  // 覚えた選び(編集タブと同じ localStorage の edit-upscale)。壊れていれば既定(おすすめ・元のまま)
  let env = load("ja", JSON.stringify({ method: "rtxvsr", scale: 3 }));
  const U = env.U;
  assert.deepStrictEqual(J(U.pref), { method: "rtxvsr", scale: 3 });
  assert.deepStrictEqual(J(load("ja", "{oops").U.pref), { method: "auto", scale: 1 });
  U.pref.scale = 4;
  U.remember();
  assert.deepStrictEqual(env.calls.pop(), ["set", "edit-upscale", JSON.stringify({ method: "rtxvsr", scale: 4 })]);

  // 選びの照らし合わせ: EDIT_LOGIC.upscalePlan と同じ答え(U.plan はいまの U.tools と照らす)。kind が画像でも同じ、曲は拡大しない
  const tools = { methods: [{ id: "rtxvsr", label: "RTX Video Super Resolution", scales: [2, 3, 4], installed: false, usable: false, hint: "入っていません", installable: true },
    { id: "realesrgan", label: "Real-ESRGAN(アニメ向け)", label_en: "Real-ESRGAN (anime)", scales: [2, 4], installed: true, usable: true, hint: null }],
    default: "auto", auto_method: "realesrgan", installing: null, max_edge: 3840 };
  U.tools = tools;
  for (const kind of [undefined, "video", "image"]) {
    const P = (...a) => J(U.plan(...a, kind));
    let up = P("auto", 2, 1024, 576);                                  // auto はおすすめの方式に解決する
    assert.deepStrictEqual([up.method, up.scale, up.scales, up.size, up.tooBig, up.usable, up.hint], ["realesrgan", 2, [2, 4], [2048, 1152], false, true, ""]);
    up = P("auto", 3, 1024, 576);                                      // その方式に無い倍率は、元のまま(1)に戻る
    assert.deepStrictEqual([up.scale, up.size, up.tooBig], [1, [1024, 576], false]);
    up = P("realesrgan", 4, 1344, 768);                                // 長辺 5376 > 3840: 拡大できない
    assert.deepStrictEqual([up.scale, up.size, up.tooBig], [4, [5376, 3072], true]);
    up = P("rtxvsr", 2, 1024, 576);                                    // 入っていない方式: 倍率は選べるが使えない(理由は hint)
    assert.deepStrictEqual([up.method, up.scale, up.usable, up.hint], ["rtxvsr", 2, false, "入っていません"]);
    up = J(U.planFor({ ...tools, auto_method: null }, "auto", 2, 1024, 576, kind));      // 使える方式が無い: 倍率 2〜4 は選べない
    assert.deepStrictEqual([up.method, up.scale, up.scales], [null, 1, []]);
    up = J(U.planFor(null, "auto", 2, 1024, 576, kind));               // 道具の答えが無い(古いサーバ・通信失敗): 拡大しない
    assert.deepStrictEqual([up.method, up.scale, up.scales, up.tooBig], [null, 1, [], false]);
    assert.strictEqual(U.plan("auto", 2, null, null, kind).size, null);     // 寸法が分からなければ size は無し
  }
  let up = J(U.plan("auto", 2, 1024, 576, "image"));
  assert.deepStrictEqual(up.size, [2048, 1152]);                       // 画像も同じ(拡大した PNG の寸法)
  up = J(U.plan("auto", 2, 1024, 576, "audio"));                       // 曲は拡大しない
  assert.deepStrictEqual([up.method, up.scale, up.scales, up.usable], [null, 1, [], false]);
  assert.deepStrictEqual(J(U.planFor(tools, "realesrgan", 2, 512, 512, "image")), J(U.plan("realesrgan", 2, 512, 512, "image")));

  // 方式の名前(画面の言語で。ID でもレコードでも。知らない ID はそのまま)
  assert.strictEqual(U.label("realesrgan"), "Real-ESRGAN(アニメ向け)");
  assert.strictEqual(U.label(tools.methods[0]), "RTX Video Super Resolution");
  assert.strictEqual(U.label("seedvr2"), "seedvr2");
  assert.strictEqual(U.label(null), "");
  const en = load("en", null).U;
  en.tools = tools;
  assert.strictEqual(en.label("realesrgan"), "Real-ESRGAN (anime)");
  assert.strictEqual(en.label("rtxvsr"), "RTX Video Super Resolution");      // label_en が無ければ label

  // 道具の様子を読む: 読んでいる最中に重ねて呼んでも 1 回だけ読み、知らせる。導入の間は 2 秒おきに読み直す
  env = load("ja", null);
  let seen = 0;
  const off = env.U.onChange(() => { seen++; });
  env.answer = { ...tools, installing: "realesrgan", progress_text: "12%" };
  await Promise.all([env.U.load(), env.U.load()]);
  assert.deepStrictEqual(env.calls, [["GET", "/api/upscale/tools", undefined]]);
  assert.strictEqual(seen, 1);
  assert.strictEqual(env.U.tools.installing, "realesrgan");
  assert.deepStrictEqual(env.timers, [2000]);
  env.answer = { detail: "x" };                                         // 形の違う答え: 道具は無し、理由を出す
  env.timers.length = 0;
  await env.U.load();
  assert.strictEqual(env.U.tools, null);
  assert.match(env.U.error, /拡大の方式を調べられませんでした/);
  assert.deepStrictEqual(env.timers, []);                               // 導入中でなければ読み直さない
  off();
  await env.U.load();
  assert.strictEqual(seen, 2);                                          // 外したものには知らせない

  // 導入: RTX Video Super Resolution は NVIDIA の利用条件への同意を先に聞き(断れば送らない)、accept_license: true で送る
  env = load("ja", null);
  env.U.tools = tools;
  env.confirmed = false;
  await env.U.install("rtxvsr");
  assert.deepStrictEqual([env.calls, env.confirms], [[], 1]);
  env.confirmed = true;
  env.answer = { ...tools, installing: "rtxvsr" };
  await env.U.install(tools.methods[0]);
  assert.deepStrictEqual(env.calls.pop(), ["POST", "/api/upscale/tools/install", { method: "rtxvsr", accept_license: true }]);
  assert.strictEqual(env.U.tools.installing, "rtxvsr");
  assert.deepStrictEqual(env.timers.slice(-1), [2000]);
  await env.U.install("realesrgan");                                    // Real-ESRGAN は同意を聞かない
  assert.deepStrictEqual(env.calls.pop(), ["POST", "/api/upscale/tools/install", { method: "realesrgan", accept_license: false }]);
  assert.strictEqual(env.confirms, 2);
  env.answer = new Error("別の導入が走っています");                       // 断られた理由は installErr に残す(次に入れるまで)
  await env.U.install("realesrgan");
  assert.strictEqual(env.U.installErr, "別の導入が走っています");

  // RelayVSR: 動画専用(kinds)・2 倍だけ・細部の強さ(strength)つき。画像では選べず、覚えた選びも「自動」になる
  env = load("ja", JSON.stringify({ method: "relayvsr", scale: 2 }));
  const V = env.U, relay = { id: "relayvsr", label: "RelayVSR(動画専用・高画質・2 倍)", scales: [2], kinds: ["video"], strength: 0.6, installed: true, usable: true, hint: null };
  V.tools = { ...tools, methods: [...tools.methods, relay] };
  up = J(V.plan("relayvsr", 2, 768, 768, "video"));
  assert.deepStrictEqual([up.method, up.scales, up.size, up.usable], ["relayvsr", [2], [1536, 1536], true]);
  assert.deepStrictEqual(J(V.plan("relayvsr", 2, 768, 768)), up);              // 種類なし(編集タブ)は動画と同じ
  up = J(V.plan("relayvsr", 2, 768, 768, "image"));
  assert.deepStrictEqual([up.method, up.scale, up.usable], [null, 1, false]);
  assert.deepStrictEqual([V.pickMethod("video"), V.pickMethod("image"), V.pickMethod()], ["relayvsr", "auto", "relayvsr"]);
  assert.deepStrictEqual([V.strengthOf("relayvsr"), V.strengthOf("realesrgan"), V.strengthOf("auto")], [0.6, null, null]);     // 選んでいなければサーバの既定
  V.pref.strength = 0.8;
  V.remember();
  assert.deepStrictEqual(env.calls.pop()[2], JSON.stringify({ method: "relayvsr", scale: 2, strength: 0.8 }));
  assert.strictEqual(V.strengthOf("relayvsr"), 0.8);
  assert.strictEqual(load("ja", JSON.stringify({ method: "relayvsr", scale: 2, strength: 0.4 })).U.pref.strength, 0.4);
  assert.strictEqual(V.tagText({ method: "relayvsr", scale: 2, strength: 0.8 }), "×2 RelayVSR(動画専用・高画質・2 倍)  強さ 0.8");
  assert.strictEqual(V.tagText({ method: "realesrgan", scale: 4 }), "×4 Real-ESRGAN(アニメ向け)");
  assert.match(V.slowText("relayvsr"), /動画専用/);
  assert.strictEqual(V.slowText("realesrgan"), "");
  assert.match(V.noAutoText(), /RelayVSR を選びません/);
  assert.strictEqual(V.noAutoText("image"), "拡大の方式が入っていません。下の「入れる」で入れてください");      // 画像では選べない方式を勧めない
  env.confirmed = false;                                                   // 約 13GB の取得は、先に大きさを確かめる
  await V.install("relayvsr");
  assert.deepStrictEqual([env.calls, env.confirms], [[], 1]);
  env.confirmed = true;
  env.answer = { ...V.tools, installing: "relayvsr" };
  await V.install("relayvsr");
  assert.deepStrictEqual(env.calls.pop(), ["POST", "/api/upscale/tools/install", { method: "relayvsr", accept_license: false }]);
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""

VIEWER_IDS = ("vup", "vup-from", "vup-from-text", "vup-back", "vup-panel", "vup-scale", "vup-method", "vup-strength-box", "vup-strength", "vup-note", "vup-tools", "vup-go", "vup-stop", "vup-prog")


class ViewerUpscaleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.ids = set(re.findall(r'id="([^"]+)"', cls.html))
        cls.gallery = (WEB / "gallery.js").read_text(encoding="utf-8")
        cls.shared = (WEB / "upscale.js").read_text(encoding="utf-8")
        cls.edit = (WEB / "edit.js").read_text(encoding="utf-8")

    def test_the_button_and_panel_are_in_the_viewer(self):
        for i in VIEWER_IDS:
            self.assertIn(i, self.ids)
        meta = self.html[self.html.index('id="vmeta"'):self.html.index('id="mv-project"')]
        for i in VIEWER_IDS:                        # 生成物ビューアの行(#vmeta)の中: MV・ショート動画・編集タブでは、#vmeta ごと隠れる
            self.assertIn(f'id="{i}"', meta)
        self.assertLess(meta.index('id="vdel"'), meta.index('id="vup"'))       # 「削除」の隣
        self.assertLess(meta.index('id="vup"'), meta.index('id="vacts"'))
        self.assertIn('title="この動画・画像を AI で拡大します(2〜4 倍)"', meta)
        scale_sel = meta[meta.index('id="vup-scale"'):meta.index('id="vup-method"')]
        self.assertEqual(re.findall(r'<option value="(\d)"', scale_sel), ["2", "3", "4"])      # 元のまま(1)は無い
        self.assertIn('<option value="auto"', meta[meta.index('id="vup-method"'):])

    def test_upscale_js_is_loaded_before_gallery_and_edit(self):
        order = re.findall(r'<script src="([\w.]+)"></script>', self.html)
        self.assertLess(max(order.index("i18n.js"), order.index("app.js")), order.index("upscale.js"))
        self.assertLess(order.index("upscale.js"), order.index("gallery.js"))
        self.assertLess(order.index("upscale.js"), order.index("edit.js"))

    def test_every_vup_id_gallery_js_uses_is_in_the_page_and_the_other_way_round(self):
        used = set(re.findall(r'\$\("([\w-]+)"\)', self.gallery))
        self.assertEqual(sorted(u for u in used if u not in self.ids), [])
        self.assertEqual(sorted(i for i in self.ids if i.startswith("vup") and i not in used), [], "使われていない vup の要素")

    def test_it_posts_the_upscale_and_follows_the_job(self):
        """POST /api/gallery/{id}/upscale {method, scale, tab} → 202 {id}。GET /api/jobs/{id} を 1 秒おきに読み、できたら一覧を読み直して、
        始めたタブのビューアで新しい生成物(outputs[0])を開く。中止は POST /api/jobs/{id}/cancel。"""
        g = self.gallery
        self.assertIn("fetch(`/api/gallery/${encodeURIComponent(item.id)}/upscale`, { method: \"POST\"", g)
        self.assertIn("JSON.stringify({ method: c.method, scale: c.scale, strength: c.strength ?? undefined, tab })", g)
        self.assertIn("fetch(`/api/jobs/${cur.id}`, { headers: langHeaders() })", g)
        self.assertIn("setTimeout(pollUpscale, 1000)", g)
        self.assertIn("fetch(`/api/jobs/${j.id}/cancel`, { method: \"POST\"", g)
        self.assertIn('["completed", "failed", "cancelled"].includes(job.status)', g)
        done = g[g.index("async function finishUpscale"):]
        done = done[:done.index("\n}\n")]
        for step in ("await loadGallery();", "studio.viewing[cur.tab] = job.outputs[0];", "renderHistory();", "renderViewer();", "vup.open = false;"):
            self.assertIn(step, done)
        self.assertLess(done.index("await loadGallery();"), done.index("studio.viewing[cur.tab]"))
        self.assertIn('const UP_KINDS = ["video", "image"];', g)       # 曲は拡大しない
        self.assertIn("renderUpscalePanel(item);", g)                  # 見ている生成物が変わるたびに欄を描き直す

    def test_a_finished_music_video_or_short_leads_to_the_upscale_panel(self):
        """完成した MV・ショート動画の「拡大」は、その動画を動画タブで開いて欄を出す(MV・ショートのタブはビューアを自前で描くので、共通の「拡大」が出ない)。"""
        project, g = (WEB / "project.js").read_text("utf-8"), self.gallery
        self.assertIn('ui.upscale = button(t("拡大"), () => { if (ui.output) openUpscale(ui.output, () => ui.final.scrollIntoView({ block: "nearest" })); }', project)
        self.assertIn("fbar.append(ui.save, ui.upscale,", project)      # 「保存」の隣
        self.assertIn(".mvfinal .btn[hidden]", (WEB / "style.css").read_text("utf-8"))      # 字幕の無い作品で、同じ並びの SRT が出たままにならない
        self.assertIn("ui.output = v.output || null;", project)          # 結合し直したら、新しい動画を拡大する
        f = g[g.index("function openUpscale(item, show"):]
        f = f[:f.index("\n}\n")]
        for step in ("studio.held = item;", "studio.viewing[item.kind] = item.id;", "vup.open = true;", "UPSCALE.load();", "setTab(item.kind);"):
            self.assertIn(step, f)
        self.assertLess(f.index("vup.open = true;"), f.index("setTab(item.kind);"))      # setTab が欄を描く
        # 一覧から外れた古い動画でも、別の動画を開かない
        self.assertIn("(id && (byId(id) || (held && held.id === id ? held : null))) || tabItems()[0] || null", g)

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_the_viewer_says_where_the_video_came_from_and_leads_back(self):
        """完成した MV・ショート動画の「拡大」で動画タブに移ったら、何を開いたかと「戻る」を出す。その動画と、それを拡大したものを見ている間だけ。"""
        g = self.gallery
        cut = lambda a, b: g[g.index(a):g.index(b, g.index(a))]
        code = "\n".join([cut("let upFrom = null;", "const canUpscale"), cut("function renderUpscaleFrom", "\n}\n") + "\n}",
                          cut("async function finishUpscale", "\n}\n") + "\n}", cut("function openUpscale", "\n}\n") + "\n}",
                          cut('$("vup-back").onclick', "\n")])
        js = """
const assert = require("assert");
const nodes = {}, $ = (id) => (nodes[id] ??= { hidden: true, textContent: "", scrollIntoView() {} });
const t = (s) => s, canUpscale = (i) => !!i && i.kind === "video", UPSCALE = { load() {} };
const studio = { tab: "short", viewing: {}, held: null }, vup = {}, tabs = [], shown = [];
const items = { s1: { id: "s1", kind: "video" }, up1: { id: "up1", kind: "video" }, other: { id: "other", kind: "video" } };
const loadGallery = async () => {}, renderHistory = () => {}, renderUpscaleProgress = () => {};
const renderViewer = () => renderUpscaleFrom(items[studio.viewing[studio.tab]]);
const setTab = (x) => { studio.tab = x; tabs.push(x); renderViewer(); };
""" + code + """
const look = (id) => { studio.viewing.video = id; renderViewer(); return $("vup-from").hidden ? null : [$("vup-from-text").textContent, $("vup-back").textContent]; };
(async () => {
  assert.strictEqual(look("s1"), null);                       // 自分で開いた動画には出さない
  openUpscale(items.s1, () => shown.push(studio.tab));
  assert.deepStrictEqual([studio.tab, vup.open, studio.held.id], ["video", true, "s1"]);
  assert.deepStrictEqual(look("s1"), ["ショート動画の完成版です。拡大した動画は、この動画タブに入ります", "ショート動画に戻る"]);
  assert.strictEqual(look("other"), null);                    // ほかの動画を選んだら隠す
  await finishUpscale({ tab: "video", name: "x", src: "other" }, { status: "completed", outputs: ["other"] });
  assert.strictEqual(look("other"), null);                    // ほかの動画を拡大したものは、完成版の続きではない
  await finishUpscale({ tab: "video", name: "x", src: "s1" }, { status: "completed", outputs: ["up1"] });
  assert.deepStrictEqual(look("up1"), ["ショート動画の完成版を拡大した動画です", "ショート動画に戻る"]);
  $("vup-back").onclick();
  assert.deepStrictEqual([studio.tab, shown], ["short", ["short"]]);      // 元のタブに戻ってから、完成した動画の所を見せる
  studio.tab = "mv";
  openUpscale(items.s1);
  assert.deepStrictEqual(look("s1"), ["MV の完成版です。拡大した動画は、この動画タブに入ります", "MV に戻る"]);
  assert.strictEqual(look("up1"), null);                      // 新しく来たら、前の分は忘れる
  studio.tab = "video";
  openUpscale(items.other);
  assert.strictEqual(look("other"), null);                    // 戻る先が無いときは出さない
  console.log("ok");
})().catch((e) => { console.error(e); process.exit(1); });
"""
        r = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)
        self.assertIn("  renderUpscaleFrom(item);", g[g.index("function renderUpscalePanel(item)"):])
        self.assertIn("name: item.filename || item.id, src: item.id };", g)            # 拡大した元を、終わるまで覚えておく
        self.assertIn("name: cur.name, src: cur.src };", g)

    def test_the_shared_module_owns_the_tools_api_and_the_preference(self):
        self.assertIn('api("/api/upscale/tools")', self.shared)
        self.assertIn('"edit-upscale"', self.shared)
        for src in (self.gallery, self.edit):           # 道具の API は、共通の upscale.js だけが呼ぶ
            self.assertEqual(re.findall(r'["`](/api/upscale[^"`]*)["`]', src), [])
        self.assertIn("const U = UPSCALE", self.gallery)
        self.assertIn("U.plan(sel.value, scale, item.width, item.height, item.kind)", self.gallery)      # 見ている生成物の寸法と種類で照らす
        self.assertIn('U.renderTools($("vup-tools"))', self.gallery)       # 道具の欄は編集タブと同じ描き方
        self.assertIn('"tag ext edtag"', self.gallery)                # 拡大したものの印は、編集タブの書き出しと同じ見た目

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_scripts_parse(self):
        for f in ("upscale.js", "gallery.js", "edit.js"):
            r = subprocess.run(["node", "--check", str(WEB / f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f + ": " + r.stderr)

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_shared_logic(self):
        r = subprocess.run(["node", "-e", NODE_HARNESS, str(WEB)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "ok")


if __name__ == "__main__":
    unittest.main()
