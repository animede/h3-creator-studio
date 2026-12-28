// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 画像タブ: 入力フォーム・参照画像のドロップ欄・ジョブの投入と進捗表示。
(() => {   // 動画タブと名前がぶつからないよう、タブごとに閉じる
const MAX_REFS = 16;
const refs = [];                // 参照画像(生成物のレコード)。並び順が <Picture N> の N
let clears = 0;                 // 「入力をクリア」を押した回数(待っているプロンプト強化の答えが、消したあとの欄に入らないように)

const im = (id) => $("im-" + id);

function showMsg(text) {
  im("msg").hidden = !text;
  im("msg").textContent = text || "";
}

// ---- サイズ・シード ----

function syncSizeSelect() {
  const key = `${im("w").value}x${im("h").value}`;
  const opt = [...im("size").options].find((o) => o.value === key);
  im("size").value = opt ? key : "custom";
}

im("size").onchange = () => {
  if (im("size").value === "custom") return;
  const [w, h] = im("size").value.split("x");
  im("w").value = w;
  im("h").value = h;
};
for (const k of ["w", "h"]) {
  im(k).oninput = syncSizeSelect;
  im(k).onchange = () => {   // 32 の倍数に丸め、256〜4096 に収める(サーバも同じ処理をする)
    const v = Math.min(4096, Math.max(256, Math.round((parseInt(im(k).value, 10) || 1024) / 32) * 32));
    im(k).value = v;
    syncSizeSelect();
  };
}
im("random").onchange = () => { im("seed").disabled = im("random").checked; };

// ---- 参照画像 ----

function renderRefs() {
  const list = im("refs-list");
  list.replaceChildren();
  refs.forEach((r, i) => {
    const c = el("div", "ref");
    c.title = r.filename || "";
    const img = el("img");
    img.src = r.thumb_url || r.url;
    img.draggable = false;
    c.append(img, el("span", "num", String(i + 1)));
    const x = el("button", "rdel", "×");
    x.title = t("外す");
    x.onclick = () => { refs.splice(i, 1); renderRefs(); };
    c.append(x);
    makeDraggable(c, r.id);
    list.append(c);
  });
  im("refs-empty").hidden = refs.length > 0;
  im("mode").textContent = refs.length ? t("{n} 枚", { n: refs.length }) : "";
}

// ---- 作り方(H3-Image の略語): t2i = テキストから、edit = 参照画像で編集 ----
let mode = "t2i";
let renderAngleNote = null;      // アングルの注記の描き直し(下で wireAngleNote が入れる)
function setMode(m) {
  mode = m;
  document.querySelectorAll("#im-modes button").forEach((b) => b.classList.toggle("active", b.dataset.mode === m));
  im("refs-fld").hidden = m !== "edit";
  im("planbar").hidden = m === "edit";
  im("angle-fld").hidden = m !== "edit";      // アングルは edit だけ
  if (renderAngleNote) renderAngleNote();
  showMsg("");
}
document.querySelectorAll("#im-modes button").forEach((b) => { b.onclick = () => setMode(b.dataset.mode); });

function addRef(item) {
  if (item.kind !== "image") { showMsg(t("参照にできるのは画像だけです")); return false; }
  if (mode !== "edit") setMode("edit");      // 参照を入れたら編集モードへ
  if (refs.some((r) => r.id === item.id)) { showMsg(t("その画像はすでに参照に入っています")); return false; }
  if (refs.length >= MAX_REFS) { showMsg(t("参照画像は最大 {n} 枚です", { n: MAX_REFS })); return false; }
  refs.push(item);
  showMsg("");
  renderRefs();
  return true;
}

studio.actions.image = (item) => (item.kind === "image" ? [{ label: t("参照に使う"), run: () => { setTab("image"); setMode("edit"); addRef(item); } }] : []);
// 消された画像は参照から外す(消したとき(studio-deleted)と、一覧を読み直したらギャラリーに無かったとき)
function dropGone(gone) {
  const before = refs.length;
  for (let i = refs.length - 1; i >= 0; i--) if (gone(refs[i].id)) refs.splice(i, 1);
  if (refs.length !== before) renderRefs();
}
studio.on.items.push(() => dropGone(goneFromGallery));      // 一覧が全部のときだけ(web/gallery.js の goneFromGallery)
document.addEventListener("studio-deleted", (e) => dropGone((id) => e.detail.ids.includes(id)));

async function uploadAndAdd(files) {
  try {
    const skipped = [];
    for (const rec of await uploadFiles(files, im("refs"))) if (rec.kind === "image") addRef(rec); else skipped.push(rec.filename);
    if (skipped.length) showMsg(t("画像以外({names})はギャラリーに保存しました(参照には使えません)", { names: skipped.join(t("、")) }));
  } catch (e) {
    showMsg(t("取り込めませんでした: {err}", { err: e.message || e }));
  }
}

// ドロップは操作パネル全体で受け、参照欄を光らせる
wireDrop(im("refs"), { zone: $("ops"), active: () => studio.tab === "image", onItem: addRef, onFiles: uploadAndAdd, msg: showMsg });

// ---- 生成 ----

function setBusy(busy) {
  im("go").disabled = busy;
  im("stop").disabled = !busy;
  if (!busy) refreshCache();   // 生成が終われば、そのステップ数のキャッシュはできている
}

// ---- 本体のキャッシュ(ステップ数ごと)。無いステップ数の初回は、エンジンが 62GB を取得して作る(GET /api/image/cache) ----

let cacheInfo = null;

function renderStepsNote() {
  const note = im("steps-note");
  const c = cacheInfo;
  const steps = im("steps").value || (c && String(c.default_steps));
  const noTe = !!(c && c.installed && c.te_ready === false);    // テキストエンコーダが無い: 生成は失敗するので、こちらを先に出す
  note.hidden = !(noTe || (c && c.installed && steps && c.ready[steps] === false));
  note.textContent = note.hidden ? "" : noTe
    ? t("画像のエンジンのモデルの準備が終わっていません(テキストエンコーダがありません)。スタジオを止めてから setup.bat --only h3image(Linux は ./setup.sh --only h3image)を最後まで実行してください(約 67GB の取得があります)")
    : t("このステップ数は初回だけ本体のキャッシュを作ります(62GB のダウンロード、1 時間以上)。setup.bat --only h3image(Linux は ./setup.sh --only h3image)で先に作っておけます");
}

async function refreshCache() {
  try {   // project.js(apiJson)はこの後に読まれるので、fetch で直に聞く
    const r = await fetch("/api/image/cache");
    cacheInfo = r.ok ? await r.json() : null;
  } catch (e) { cacheInfo = null; }
  renderStepsNote();
}
im("steps").addEventListener("change", renderStepsNote);

// 始められたら {job, params} を返す(制作案の「できあがりを確かめる」が使う)
async function generate() {
  const prompt = im("prompt").value.trim();
  const angle = mode === "edit" ? im("angle").value : "none";
  if (!prompt && angle === "none") { showMsg(t("プロンプトを入力してください")); im("prompt").focus(); return; }      // edit でアングルがあれば空でよい
  showMsg("");
  const seed = im("random").checked || im("seed").value === "" ? null : parseInt(im("seed").value, 10);
  if (mode === "edit" && !refs.length) { showMsg(t("edit は参照画像が要ります。画像を参照欄に落としてください")); return; }
  const params = {
    prompt, width: +im("w").value, height: +im("h").value, seed, steps: im("steps").value ? +im("steps").value : null,
    references: mode === "edit" ? refs.map((r) => r.id) : [], style: im("style").value, angle,
  };
  return { job: await tracker.submit(mode === "edit" ? "h3image.edit" : "h3image.t2i", params), params };
}

const tracker = createTracker("image", { setBusy, showMsg, onJob: (job) => check.onJob(job) });
im("go").onclick = generate;
im("stop").onclick = () => { im("stop").disabled = true; tracker.stop(); };
im("prompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !im("go").disabled) generate(); });

const syncEnhance = wireEnhance({ tab: "image", ta: im("prompt"), btn: im("enh"), undo: im("enh-undo"), note: im("enh-note"), showMsg,
  body: () => ({ references: mode === "edit" ? refs.map((r) => r.id) : [], width: Math.round(+im("w").value) || null, height: Math.round(+im("h").value) || null }),       // edit なら参照付きの強化
  epoch: () => clears });                 // 待っている間に「入力をクリア」を押されたら、強化の答えは欄に入れない

// ---- 制作案(web/plan.js)。1 枚を新しく描く案なので、edit では出さない(setMode) ----

// 制作案から作った絵を、できたあとに確かめる(web/check.js)
const check = wireCheck({ tab: "image", box: $("pcheck"), epoch: () => clears,
  start: (params) => { showMsg(""); return tracker.submit("h3image.t2i", params); },
  put: (text) => { const before = im("prompt").value; presetSet(im("prompt"), text); syncEnhance.replaced(before, t("希望に合いやすいように、文を直しました")); },
  blocked: () => (im("go").disabled ? t("いま作っているものが終わるまで、作り直せません") : "") });

// 「この案で生成する」: 生成ボタンと同じように始め、チェックが入っていれば、できあがりを確かめる
async function runPlan(p) {
  const r = await generate();
  if (r && p.check) check.watch(r.job, r.params, p.want);
}

const planWin = wirePlan({ kind: "image", btn: im("plan"), styles: im("style"),
  context: () => ({ prompt: im("prompt").value.trim(), shape: planShapeOf(+im("w").value, +im("h").value), style: im("style").value, steps: im("steps").value ? +im("steps").value : null }),
  apply: (p, go) => {
    const before = im("prompt").value;
    presetSet(im("prompt"), p.prompt);
    presetSet(im("w"), p.width);
    presetSet(im("h"), p.height);
    presetSet(im("style"), p.style);
    showMsg("");
    syncEnhance.replaced(before, go ? t("制作案を英語の文にして入れました") : t("制作案を英語の文にして入れました。このまま「生成」で作れます。もっと細かく描かせたいときは、「プロンプト強化」を押してください"));
  },
  start: { blocked: () => (im("go").disabled ? planBusy() : ""), run: runPlan } });

// ---- 入力をクリア: プロンプト・参照画像を外し、ほかの欄も最初の値(index.html に書いた値)に戻す ----
// 右側のギャラリー・実行中の生成は触らない。resetField で戻さない欄は CLEAR_SKIP に理由つきで書く(tests/test_web_clear.py が、タブの欄の戻し忘れを見る)
const CLEAR_SKIP = {};

function resetField(f) {
  if (f.type === "checkbox") f.checked = f.defaultChecked;
  else if (f.tagName === "SELECT") { const o = [...f.options].find((x) => x.defaultSelected) || f.options[0]; if (o) f.value = o.value; }
  else f.value = f.defaultValue;
}

function clearInputs() {
  const typed = im("prompt").value.trim() || refs.length;
  if (typed && !confirm(t("入力をすべて消して、最初の状態に戻しますか?(作ったものはギャラリーにそのまま残ります)"))) return;
  clears++;
  refs.length = 0;
  for (const id of ["prompt", "style", "angle", "size", "w", "h", "steps", "seed", "random"]) resetField(im(id));
  im("seed").disabled = im("random").checked;
  im("enh-undo").hidden = true;                           // 強化の「元に戻す」と注記も消す
  im("enh-note").textContent = "";
  planWin.reset();                                        // 制作案のポップアップの中身も最初に戻す
  syncSizeSelect();
  im("style").dispatchEvent(new Event("change"));         // 画風・アングルの案内を合わせる
  im("angle").dispatchEvent(new Event("change"));
  setMode("t2i");                                         // 作り方も最初の T2I へ(アングル欄・参照欄・注記も合う)
  renderRefs();
  renderStepsNote();
  showMsg(t("入力をクリアしました"));
}
im("clear").onclick = clearInputs;

// ---- プリセット(入力欄の値だけ。参照画像は含めない) ----

function getPresetValues() {
  return { mode, prompt: im("prompt").value.trim(), width: +im("w").value, height: +im("h").value,
    steps: im("steps").value ? +im("steps").value : null, seed: presetGetSeed(im("seed"), im("random")),
    style: im("style").value, angle: im("angle").value };
}

// 書かれている項目だけ反映する(知らない項目は無視)。プロンプトは空でなければ置き換える(サイズだけのプリセットで、書きかけの文を消さない)
function applyPresetValues(v) {
  const skipped = [];
  if (v.mode === "t2i" || v.mode === "edit") setMode(v.mode);
  if (typeof v.prompt === "string" && v.prompt.trim()) presetSet(im("prompt"), v.prompt);
  for (const [key, id] of [["width", "w"], ["height", "h"]]) if (Number.isFinite(v[key])) presetSet(im(id), v[key]);      // change で 32 の倍数に丸め、サイズの選択も合う
  if ("steps" in v && !presetSet(im("steps"), v.steps == null ? "" : v.steps)) skipped.push(t("ステップ数"));
  if ("seed" in v) presetSetSeed(im("seed"), im("random"), v.seed);
  if ("style" in v && !presetSet(im("style"), v.style || "none")) skipped.push(t("画風"));
  if ("angle" in v && !presetSet(im("angle"), v.angle || "none")) skipped.push(t("アングル"));
  return skipped;
}
wireStyleNote(im("style"), im("style-note"));
renderAngleNote = wireAngleNote(im("angle"), im("angle-note"), () => mode === "edit");
wirePresets({ tab: "image", box: $("im-presets"), get: getPresetValues, apply: applyPresetValues });

tracker.resume();
refreshCache();
setMode("t2i");
renderRefs();
})();
