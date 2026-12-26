# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""編集タブの画面(web/edit.js)と web/index.html の整合: タブと入れ物がある、スクリプトが使う要素がページにある、使う API が契約どおり。
node があれば、state を組み立てる純粋な関数(分ける・区間の削除・挿入・時間軸の変換)を、偽の DOM で edit.js を読み込んで確かめる。"""
import re
import shutil
import subprocess
import unittest

from studio.config import REPO_ROOT

WEB = REPO_ROOT / "web"

# 偽の DOM(何を呼んでも落ちない要素)で edit.js を読み込み、EDIT_LOGIC を取り出す(L)。下の 2 つの検査の共通の頭
NODE_PRELUDE = r"""
const fs = require("fs"), vm = require("vm"), assert = require("assert");
const edPath = process.argv[process.argv.length - 1];
// 画面の文言の t() と、拡大の共通部分(UPSCALE)を先に読む(ページと同じ順)
const near = (f) => fs.readFileSync(require("path").join(require("path").dirname(edPath), f), "utf8");
const src = near("i18n.js") + "\n" + near("upscale.js") + "\n" + fs.readFileSync(edPath, "utf8");
const fake = () => {
  const base = { value: "mono", dataset: {}, style: {}, hidden: false, textContent: "", classList: { toggle() {}, add() {}, remove() {} } };
  const p = new Proxy(base, { get: (t, k) => (k in t ? t[k] : k === "then" ? undefined : () => p), set: (t, k, v) => { t[k] = v; return true; } });
  return p;
};
const ctx = {
  $: () => fake(), el: () => fake(), wireDrop() {}, dropHint: () => fake(), uploadFiles() {}, byId() {}, fmtSec: String, fmtDur: String, makeDraggable() {}, apiJson() {},
  pickable() {}, renderSelectBar() {}, loadGallery() {}, document: fake(), prompt() {}, confirm() {}, setTimeout, clearTimeout, console,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  studio: { tab: "image", items: [], own: {}, on: { tab: [], items: [] }, select: { on: false, ids: new Set() } },
};
vm.createContext(ctx);
const L0 = vm.runInContext(src + "\n;EDIT_LOGIC", ctx);
// 別の realm のオブジェクトは deepStrictEqual で比べられないので、答えを JSON で素の形にする
const L = Object.fromEntries(Object.entries(L0).map(([k, fn]) => [k, (...a) => { const r = fn(...a); return r === undefined ? r : JSON.parse(JSON.stringify(r)); }]));
"""

# EDIT_LOGIC の検査(assert が外れたら exit 1)
NODE_HARNESS = NODE_PRELUDE + r"""
assert(ctx.studio.own.edit && typeof ctx.studio.own.edit.history === "function", "studio.own.edit が登録される");
assert.strictEqual(ctx.studio.on.tab.length, 1);

const V = (id, i, o) => ({ id, kind: "video", in: i, out: o });
const base = () => ({
  clips: [V("a", 0, 10), V("b", 0, 10)],
  transitions: [{ after: 0, type: "crossfade", duration: 1 }],
  fade_in: 0, fade_out: 0, effects: [], audio: { mode: "original", song_id: null, song_db: -14 },
});
const ranges = (s) => s.clips.map((c) => [c.id, c.in, c.out]);

// 分ける: 同じ生成物の in/out だけ変えた 2 つ。後ろの境目の効果は 1 つずれ、分けたところは cut
let sp = L.splitAt(base(), 4);
assert.deepStrictEqual(ranges(sp.state), [["a", 0, 4], ["a", 4, 10], ["b", 0, 10]]);
assert.deepStrictEqual(sp.state.transitions, [{ after: 1, type: "crossfade", duration: 1 }]);
assert.strictEqual(sp.at, 1);       // t より前のクリップが 1 つ
sp = L.splitAt(base(), 10);        // クリップの境目では分けない
assert.strictEqual(sp.state.clips.length, 2);
assert.strictEqual(sp.at, 1);
const imgState = { ...base(), clips: [{ id: "i", kind: "image", in: 0, out: 5, duration: 5 }], transitions: [] };
const isp = L.splitAt(imgState, 2).state.clips;
assert.deepStrictEqual(isp.map((c) => [c.in, c.out, c.duration]), [[0, 2, 2], [0, 3, 3]]);

// 区間の削除: 1 つのクリップの中(2 つに分かれる)、境目をまたぐ、全体
let d = L.deleteRange(base(), 12, 15);
assert.deepStrictEqual(ranges(d), [["a", 0, 10], ["b", 0, 2], ["b", 5, 10]]);
assert.deepStrictEqual(d.transitions, [{ after: 0, type: "crossfade", duration: 1 }]);
assert.strictEqual(L.total(d.clips), 17);
d = L.deleteRange(base(), 8, 12);
assert.deepStrictEqual(ranges(d), [["a", 0, 8], ["b", 2, 10]]);
assert.deepStrictEqual(d.transitions, []);
d = L.deleteRange(base(), 0, 10);       // 先頭のクリップを丸ごと
assert.deepStrictEqual(ranges(d), [["b", 0, 10]]);
assert.deepStrictEqual(d.transitions, []);
d = L.deleteRange(base(), 0, 25);       // 終了が全体を超えても、全体まで
assert.strictEqual(d.clips.length, 0);
assert.throws(() => L.deleteRange(base(), 5, 5), /終了/);
// 3 つ並び、後ろの境目の効果は、前のクリップが丸ごと消えても残って付け替わる
const three = { ...base(), clips: [V("a", 0, 10), V("b", 0, 10), V("c", 0, 10)], transitions: [{ after: 0, type: "crossfade", duration: 1 }, { after: 1, type: "fadeblack", duration: 2 }] };
d = L.deleteRange(three, 0, 10);
assert.deepStrictEqual(d.transitions, [{ after: 0, type: "fadeblack", duration: 2 }]);
// 効果の区間は削った分だけ詰める。区間の中は消え、またぐものは縮む
const fx = (s, e) => ({ type: "mono", value: 1, start: s, end: e });
d = L.deleteRange({ ...base(), effects: [fx(18, 20), fx(13, 14), fx(10, 14), fx(null, null), fx(2, 3)] }, 12, 15);
assert.deepStrictEqual(d.effects.map((e) => [e.start, e.end]), [[15, 17], [10, 12], [null, null], [2, 3]]);

// 挿入: 分けた間に入れる。境目の効果は後ろへずれ、効果の区間は挿入した分だけ後ろへ
const img = L.newClip({ id: "i", kind: "image" }, 3);
assert.deepStrictEqual(img, { id: "i", kind: "image", in: 0, out: 3, duration: 3 });
let ins = L.insertAt({ ...base(), effects: [fx(8, 9), fx(4, 6), fx(1, 2)] }, 5, img);
assert.deepStrictEqual(ins.clips.map((c) => [c.id, c.in, c.out]), [["a", 0, 5], ["i", 0, 3], ["a", 5, 10], ["b", 0, 10]]);
assert.deepStrictEqual(ins.transitions, [{ after: 2, type: "crossfade", duration: 1 }]);
assert.deepStrictEqual(ins.effects.map((e) => [e.start, e.end]), [[11, 12], [4, 9], [1, 2]]);
ins = L.insertAt(base(), 10, img);        // 境目のところ: そこの効果は消える(cut)
assert.deepStrictEqual(ins.clips.map((c) => c.id), ["a", "i", "b"]);
assert.deepStrictEqual(ins.transitions, []);
ins = L.insertAt(base(), 0, img);
assert.deepStrictEqual(ins.clips.map((c) => c.id), ["i", "a", "b"]);
assert.deepStrictEqual(ins.transitions, [{ after: 1, type: "crossfade", duration: 1 }]);
ins = L.insertAt(base(), 999, img);       // 全体より後ろは、末尾
assert.deepStrictEqual(ins.clips.map((c) => c.id), ["a", "b", "i"]);
assert.strictEqual(L.newClip({ id: "v", kind: "video", length_s: 5.0006 }, 3).out, 5);

// クリップの in / out、並べ替え、境目の効果、整え
assert.throws(() => L.setClip(base(), 0, { in: 5, out: 5 }, 10), /out/);
assert.throws(() => L.setClip(base(), 0, { out: 11 }, 10), /元の長さ/);
assert.deepStrictEqual(ranges(L.setClip(base(), 0, { in: 2, out: 6 }, 10)), [["a", 2, 6], ["b", 0, 10]]);
assert.deepStrictEqual(L.moveClip(base(), 0, 1).clips.map((c) => c.id), ["b", "a"]);
assert.strictEqual(L.moveClip(base(), 0, -1).clips[0].id, "a");
assert.deepStrictEqual(L.setTransition(base(), 0, "fadeblack", 9).transitions, [{ after: 0, type: "fadeblack", duration: 5 }]);
assert.deepStrictEqual(L.setTransition(base(), 0, "cut", 1).transitions, []);
assert.throws(() => L.setTransition({ ...base(), clips: [V("a", 0, 0.8), V("b", 0, 10)] }, 0, "crossfade", 1), /短くて/);
let fixed = L.fixup({ ...base(), clips: [V("a", 0, 10), V("b", 0, 1.4)], effects: [fx(18, 30), fx(30, 40)], fade_in: 99 });
assert.deepStrictEqual(fixed.transitions, [{ after: 0, type: "crossfade", duration: 0.7 }]);      // 短いほうの半分に縮む
assert.deepStrictEqual(fixed.effects, []);          // 全体(11.4 秒)を超えた区間は、収まらない・空になるので外れる
assert.strictEqual(fixed.fade_in, 10.7);          // フェードは書き出しの長さ(11.4 − クロスフェード 0.7 = 10.7 秒)まで
fixed = L.fixup({ ...base(), clips: [V("a", 0, 10), V("b", 0, 0.8)] });
assert.deepStrictEqual(fixed.transitions, []);         // 半分(0.4 秒)が 0.5 秒に満たないので外れる

// 時間軸の変換: クロスフェード 1 秒で、後ろのクリップは 1 秒前に食い込む
const o = L.outStarts(base());
assert.deepStrictEqual(o.starts, [0, 9]);
assert.strictEqual(L.tlToOut(base(), 12), 11);
assert.strictEqual(L.outToTl(base(), 11), 12);
assert.strictEqual(L.tlToOut(base(), 10, true), 10);    // 区間の終わりが境目なら、前のクリップの終わり
assert.strictEqual(L.tlToOut(base(), 10), 9);           // 区間の始まりが境目なら、後ろのクリップの頭
assert.strictEqual(L.outToTl(base(), 4), 4);
assert.strictEqual(L.tlToOut({ ...base(), transitions: [] }, 12), 12);
for (const t of [0, 3.3, 10.5, 19.9]) assert.strictEqual(L.outToTl(base(), L.tlToOut(base(), t)), t);

// サーバ(studio/editclip.py)と同じ 0.1 秒の決まり: 切れ端を残さない・境目の近くの挿入は境目に寄せる(合わないと、サーバが「短すぎます」で断る)
const plain = (...clips) => ({ ...base(), clips, transitions: [] });
d = L.deleteRange(plain(V("a", 0, 10.042)), 5, 10.04);              // 10.042 秒のクリップの 5 秒〜末尾(欄の 2 桁の 10.04)
assert.deepStrictEqual(ranges(d), [["a", 0, 5]]);
d = L.deleteRange(plain(V("a", 0, 5.042), V("b", 0, 5)), 1, 5.04);  // 「ここまで」が境目 5.042 の 2 桁(5.04)
assert.deepStrictEqual(ranges(d), [["a", 0, 1], ["b", 0, 5]]);
d = L.deleteRange(plain(V("a", 0, 3), V("b", 0, 5)), 3.04, 6);      // 境目の 1 コマ後から
assert.deepStrictEqual(ranges(d), [["a", 0, 3], ["b", 3, 5]]);
ins = L.insertAt(plain(V("a", 0, 3), V("b", 0, 5)), 3.04, img);     // 境目の 1 コマ後への挿入は、境目に寄せる(分けない)
assert.deepStrictEqual(ranges(ins), [["a", 0, 3], ["i", 0, 3], ["b", 0, 5]]);
ins = L.insertAt(plain(V("a", 0, 3), V("b", 0, 5)), 7.95, img);     // 末尾の 0.1 秒以内は末尾へ
assert.deepStrictEqual(ranges(ins), [["a", 0, 3], ["b", 0, 5], ["i", 0, 3]]);
sp = L.splitAt(base(), 9.95);                                       // 境目の近くでは分けない(寄せた境目の添字を返す)
assert.strictEqual(sp.state.clips.length, 2);
assert.strictEqual(sp.at, 1);
// 末尾の切れ端を捨てたクリップの後ろの境目の効果は、つながりが変わるので消える(サーバの delete_range と同じ)
d = L.deleteRange({ ...three, transitions: [{ after: 1, type: "crossfade", duration: 1 }] }, 12, 19.96);
assert.deepStrictEqual(ranges(d), [["a", 0, 10], ["b", 0, 2], ["c", 0, 10]]);
assert.deepStrictEqual(d.transitions, []);
// 1 ミリ秒以下になった効果は外す(サーバは「終了は開始より後に」で断る)
d = L.deleteRange({ ...plain(V("a", 0, 10)), effects: [fx(4.999, 6)] }, 5, 6);
assert.deepStrictEqual(d.effects, []);
assert.throws(() => L.setClip(plain(V("a", 0, 10)), 0, { in: 1, out: 1.06 }, 10), /0\.1/);
// 先頭・末尾のフェードは、合わせて書き出しの長さまで(削除で短くなったとき・クロスフェードで縮むとき)
fixed = L.fixup(L.deleteRange({ ...plain(V("a", 0, 10)), fade_in: 3, fade_out: 3 }, 0, 5));
assert.deepStrictEqual([fixed.fade_in, fixed.fade_out], [3, 2]);
fixed = L.fixup({ ...base(), clips: [V("a", 0, 4), V("b", 0, 4)], transitions: [{ after: 0, type: "crossfade", duration: 2 }], fade_in: 8, fade_out: 1 });
assert.strictEqual(L.exportLength(fixed), 6);
assert.deepStrictEqual([fixed.fade_in, fixed.fade_out], [6, 0]);

// 拡大(AI アップスケール): 書き出しの本文(倍率 1 なら無し)と、道具の答え(GET /api/upscale/tools)との照らし合わせ
assert.strictEqual(L.upscaleBody("auto", 1), undefined);
assert.strictEqual(L.upscaleBody("auto", "1"), undefined);
assert.deepStrictEqual(L.upscaleBody("auto", "2"), { upscale: { method: "auto", scale: 2 } });
assert.deepStrictEqual(L.upscaleBody("rtxvsr", 4), { upscale: { method: "rtxvsr", scale: 4 } });
assert.deepStrictEqual(L.upscaleBody("rtxvsr", 4, null), { upscale: { method: "rtxvsr", scale: 4 } });
assert.deepStrictEqual(L.upscaleBody("relayvsr", 2, 0.8), { upscale: { method: "relayvsr", scale: 2, strength: 0.8 } });
const tools = { methods: [{ id: "rtxvsr", scales: [2, 3, 4], installed: false, usable: false, hint: "入っていません" },
  { id: "realesrgan", scales: [2, 4], installed: true, usable: true, hint: null }], default: "auto", auto_method: "realesrgan", installing: null, max_edge: 3840 };
let up = L.upscalePlan(tools, "auto", 2, 1024, 576);                 // auto はおすすめの方式に解決する
assert.deepStrictEqual([up.method, up.scale, up.scales, up.size, up.tooBig, up.usable, up.hint], ["realesrgan", 2, [2, 4], [2048, 1152], false, true, ""]);
up = L.upscalePlan(tools, "auto", 3, 1024, 576);                     // その方式に無い倍率は、元のまま(1)に戻る
assert.deepStrictEqual([up.scale, up.size, up.tooBig], [1, [1024, 576], false]);
up = L.upscalePlan(tools, "realesrgan", 4, 1344, 768);               // 長辺 5376 > 3840: 書き出しを止める
assert.deepStrictEqual([up.scale, up.size, up.tooBig], [4, [5376, 3072], true]);
up = L.upscalePlan(tools, "rtxvsr", 2, 1024, 576);                   // 入っていない方式: 倍率は選べるが使えない(理由は hint)
assert.deepStrictEqual([up.method, up.scale, up.usable, up.hint], ["rtxvsr", 2, false, "入っていません"]);
up = L.upscalePlan({ ...tools, auto_method: null }, "auto", 2, 1024, 576);      // 使える方式が無い: 倍率 2〜4 は選べない
assert.deepStrictEqual([up.method, up.scale, up.scales], [null, 1, []]);
up = L.upscalePlan(null, "auto", 2, 1024, 576);                      // 道具の答えが無い(古いサーバ・通信失敗): 拡大しない
assert.deepStrictEqual([up.method, up.scale, up.scales, up.tooBig], [null, 1, [], false]);
assert.strictEqual(L.upscalePlan(tools, "auto", 2, null, null).size, null);     // 寸法が分からなければ size は無し
"""

# 画面が組み立てた state(整えたあと)を JSON で出す。サーバの validate_state が受けるか、サーバの delete_range / insert_at と同じクリップになるかを Python 側で確かめる
PARITY_HARNESS = NODE_PRELUDE + r"""
const V = (id, i, o) => ({ id, kind: "video", in: i, out: o, duration: o - i });
const st = (clips, extra = {}) => ({ clips, transitions: [], fade_in: 0, fade_out: 0, effects: [], audio: { mode: "original", song_id: null, song_db: -14 }, ...extra });
const img = L.newClip({ id: "i", kind: "image" }, 3);
const cases = [
  ["delete_to_end_rounded", st([V("a", 0, 10.042)]), ["delete", 5, 10.04]],
  ["delete_to_boundary_rounded", st([V("a", 0, 5.042), V("b", 0, 5)]), ["delete", 1, 5.04]],
  ["delete_from_frame_after_boundary", st([V("a", 0, 3), V("b", 0, 5)]), ["delete", 3.04, 6]],
  ["delete_keeps_crossfade", st([V("a", 0, 10), V("b", 0, 10)], { transitions: [{ after: 0, type: "crossfade", duration: 1 }] }), ["delete", 12, 15]],
  ["delete_with_fades", st([V("a", 0, 10)], { fade_in: 3, fade_out: 3 }), ["delete", 0, 5]],
  ["delete_tiny_effect", st([V("a", 0, 10)], { effects: [{ type: "mono", value: 1, start: 4.999, end: 6 }] }), ["delete", 5, 6]],
  ["insert_near_boundary", st([V("a", 0, 3), V("b", 0, 5)]), ["insert", 3.04, img]],
  ["insert_inside", st([V("a", 0, 3), V("b", 0, 5)], { effects: [{ type: "mono", value: 1, start: 4, end: 6 }] }), ["insert", 5, img]],
  ["fades_over_crossfade", st([V("a", 0, 4), V("b", 0, 4)], { transitions: [{ after: 0, type: "crossfade", duration: 2 }], fade_in: 8, fade_out: 1 }), ["none"]],
  ["clear", st([V("a", 0, 4), V("b", 0, 4)], { transitions: [{ after: 0, type: "crossfade", duration: 1 }], fade_in: 1, fade_out: 1,
    effects: [{ type: "mono", value: 1, start: 1, end: 2 }], audio: { mode: "music", song_id: "s", song_db: -9 }, width: 1280, height: 720, fps: 30 }), ["clear"]],
];
// 「編集をクリア」: 外すものが無い state だけ空とみなす(ボタンを押せなくする)
assert(L.isEmpty(st([])));
assert(!L.isEmpty(st([V("a", 0, 4)])));
assert(!L.isEmpty(st([], { audio: { mode: "original", song_id: "s", song_db: -14 } })));
assert(!L.isEmpty(st([], { fade_out: 1 })));
assert(L.isEmpty(L.cleared(cases[cases.length - 1][1])));
const out = cases.map(([name, s, op]) => {
  const built = op[0] === "delete" ? L.deleteRange(s, op[1], op[2]) : op[0] === "insert" ? L.insertAt(s, op[1], op[2]) : op[0] === "clear" ? L.cleared(s) : s;
  return { name, input: s, op, state: L.fixup(built) };
});
console.log(JSON.stringify(out));
"""

TAB_BUTTON = '<button class="tab" data-tab="edit" role="tab" aria-selected="false" aria-controls="tab-edit" data-i18n>編集</button>'
# 契約(編集タブの API)にある入り口。edit.js はこれ以外の /api/edit を使わない
API_PATHS = {"/api/edit", "/api/edit/probe", "/api/edit/${id}", "/api/edit/${id}/state", "/api/edit/${id}/undo", "/api/edit/${id}/redo",
             "/api/edit/${id}/preview", "/api/edit/${id}/export", "/api/edit/${view.id}", "/api/edit/${view.id}/frame"}


class EditPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")
        cls.ids = set(re.findall(r'id="([^"]+)"', cls.html))
        cls.js = (WEB / "edit.js").read_text(encoding="utf-8")
        cls.css = (WEB / "style.css").read_text(encoding="utf-8")

    def test_the_tab_and_its_panels_exist(self):
        self.assertIn(TAB_BUTTON, self.html)
        self.assertEqual(len(re.findall(r'<button class="tab[ "][^>]*data-tab="', self.html)), 6)
        for i in ("tab-edit", "edit-project", "ed-body", "ed-video", "ed-ruler", "ed-clips-drop", "ed-song", "ed-ins-drop", "ed-export", "ed-undo", "ed-redo"):
            self.assertIn(i, self.ids)
        self.assertIn('data-tab="edit"', self.css)      # 右上の既定の生成物ビューアを、編集タブでは隠す

    def test_upscale_uses_the_tools_api_and_sends_the_body_at_export(self):
        """拡大(AI アップスケール): 道具の様子は GET /api/upscale/tools、導入は POST /api/upscale/tools/install(RTX VSR は accept_license: true)、
        書き出しは POST /api/edit/{id}/export の本文 {upscale: {method, scale}}(倍率 1 なら本文なし = 今までと同じ)。選びは localStorage の edit-upscale に覚える。"""
        for i in ("ed-upscale", "ed-up-scale", "ed-up-method", "ed-up-strength-box", "ed-up-strength", "ed-up-note", "ed-up-tools"):
            self.assertIn(i, self.ids)
        scale_sel = self.html[self.html.index('id="ed-up-scale"'):self.html.index('id="ed-up-method"')]
        for v in ("1", "2", "3", "4"):
            self.assertIn(f'<option value="{v}"', scale_sel)
        self.assertIn('<option value="auto"', self.html[self.html.index('id="ed-up-method"'):])
        # 道具の様子・導入・選びを覚えるのは、生成物ビューアの「拡大」と共通の web/upscale.js(UPSCALE)
        shared = (WEB / "upscale.js").read_text(encoding="utf-8")
        self.assertIn('api("/api/upscale/tools")', shared)
        self.assertIn('api("/api/upscale/tools/install", "POST", { method: m.id, accept_license: m.id === "rtxvsr" })', shared)
        self.assertIn('"edit-upscale"', shared)
        self.assertIn('m.id === "rtxvsr" && !confirm(', shared)
        self.assertIn("const UP = UPSCALE;", self.js)
        for call in ("UP.load()", 'UP.renderTools(ed("up-tools"))', 'UP.fillMethods(sel)', "UP.remember()", "UP.onChange("):
            self.assertIn(call, self.js)
        self.assertEqual(re.findall(r'["`](/api/upscale[^"`]*)["`]', self.js), [])          # 編集タブは道具の API を直に呼ばない
        self.assertIn('api(`/api/edit/${id}/export`, "POST", L.upscaleBody(ed("up-method").value, ed("up-scale").value, UP.strengthOf(ed("up-method").value)))', self.js)

    def test_edit_js_is_loaded_after_the_shared_scripts(self):
        order = re.findall(r'<script src="([\w.]+)"></script>', self.html)
        self.assertIn("edit.js", order)
        self.assertLess(max(order.index(f) for f in ("app.js", "upscale.js", "gallery.js", "dnd.js", "project.js")), order.index("edit.js"))

    def test_every_ed_id_edit_js_uses_is_in_the_page_and_the_other_way_round(self):
        used = {"ed-" + m for m in re.findall(r'\bed\("([\w-]+)"\)', self.js)}
        used |= set(re.findall(r'\$\("([\w-]+)"\)', self.js))
        self.assertEqual(sorted(u for u in used if u not in self.ids), [])
        page = {i for i in self.ids if i.startswith("ed-")}
        self.assertEqual(sorted(page - used), [], "使われていない ed- の要素")

    def test_api_paths_are_the_contracts(self):
        found = set(re.findall(r'["`](/api/edit[^"`]*)["`]', self.js))
        self.assertEqual(sorted(found - API_PATHS), [])
        for needed in ("/api/edit", "/api/edit/probe", "/api/edit/${id}/state", "/api/edit/${id}/preview", "/api/edit/${id}/undo",
                       "/api/edit/${id}/redo", "/api/edit/${id}/export"):
            self.assertIn(needed, found)
        for method in ('"PUT"', '"PATCH"', '"DELETE"'):
            self.assertIn(method, self.js)

    def test_it_registers_as_an_own_tab_with_polling_only_while_a_job_runs(self):
        self.assertIn("studio.own.edit = {", self.js)
        self.assertIn("if (!view || !view.job || studio.tab !== \"edit\") return;", self.js)

    def test_clear_edit_asks_first_and_is_next_to_export(self):
        """「編集をクリア」は書き出しの横にあり、必ず confirm で確かめてから空にする(state の PUT なので「元に戻す」で戻せる)。"""
        html = (WEB / "index.html").read_text(encoding="utf-8")
        foot = re.search(r'<div class="edfoot">.*?</div>\s*</div>', html, re.S).group(0)
        self.assertIn('id="ed-wipe"', foot)
        body = self.js[self.js.index('ed("wipe").onclick'):]
        body = body[:body.index("};") + 2]
        self.assertLess(body.index("confirm("), body.index("mutate("))
        self.assertIn("L.cleared(", body)

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_edit_js_parses(self):
        r = subprocess.run(["node", "--check", str(WEB / "edit.js")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_states_built_by_the_page_are_accepted_by_the_server(self):
        """画面の分ける・削除・挿入・整え(EDIT_LOGIC)が、サーバ(editclip)と同じ決まりで state を作る: validate_state が断らず、
        削除・挿入のクリップの並びはサーバの delete_range / insert_at と同じ(2026-11-25: 2 桁に丸めた区間の端で 0.002 秒の切れ端が残り、断られていた)。"""
        import json
        from studio import editclip
        r = subprocess.run(["node", "-e", PARITY_HARNESS, str(WEB / "edit.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        sources = {"a": {"kind": "video", "length_s": 10.042, "width": 1024, "height": 576}, "b": {"kind": "video", "length_s": 10.0, "width": 1024, "height": 576},
                   "i": {"kind": "image", "length_s": None, "width": 512, "height": 512}}
        clips = lambda s: [(c["id"], round(float(c["in"]), 3), round(float(c["out"]), 3)) for c in s["clips"]]
        for case in json.loads(r.stdout):
            with self.subTest(case["name"]):
                checked = editclip.validate_state(case["state"], sources)        # 断られれば ValueError
                op = case["op"]
                if op[0] == "delete":
                    self.assertEqual(clips(checked), clips(editclip.delete_range(case["input"], op[1], op[2])))
                elif op[0] == "insert":
                    server = editclip.insert_at(case["input"], op[1], op[2])
                    self.assertEqual(clips(checked), clips(server))
                    self.assertEqual(checked["effects"], editclip.validate_state(server, sources)["effects"])
                elif op[0] == "clear":         # サーバの空の state と同じ中身(大きさ・fps はサーバがクリップから決め直すので既定に戻る)。曲の音量は残す
                    empty = editclip.empty_state()
                    for k in ("clips", "transitions", "fade_in", "fade_out", "effects", "width", "height", "fps"):
                        self.assertEqual(checked[k], empty[k], k)
                    self.assertEqual((checked["audio"]["mode"], checked["audio"]["song_id"], checked["audio"]["song_db"]), ("original", None, -9))

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_state_building_logic(self):
        r = subprocess.run(["node", "-e", NODE_HARNESS, str(WEB / "edit.js")], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
