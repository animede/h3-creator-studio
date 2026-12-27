// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 制作案のポップアップ(index.html の <dialog id="plan-win">)。一言の希望から、場面・向き・長さ・画風・大きさ・予想時間の案を出し、直してから入力欄に入れる。
// 言葉は管理役の LLM(POST /api/plan・/api/plan/prompt)、大きさと時間は計算(POST /api/plan/sizes)。ここから生成は始めない。
// 閉じても、考えている途中の案は捨てない(もう一度開くと続きが見える)。「入力をクリア」で最初に戻る(reset)。

const PLAN_SIZE = { fast: () => t("はやい"), standard: () => t("標準"), high: () => t("きれい") };
const PLAN_WISH_MAX = 200;      // 入力欄の文がこれより長ければ、もう作り込んだ文なので、希望の欄には写さない

// btn: 開くボタン。context(): タブのいまの値 {prompt, mode, shape, seconds, locked(長さは音声に合わせる), style, refs, images, videos, finish}。
// apply({prompt, width, height, seconds, style}): 入力欄への反映。styles: 画風の <select>(選択肢を写す)
function wirePlan({ btn, styles, context, apply }) {
  const ui = (id) => $("plan-" + id), win = ui("win");
  let plan = null, busy = false, seq = 0, take = 0, used = "";
  let shape = "square", sizes = [], picked = "standard", sizeSeq = 0, timer = null;

  function showMsg(text) { ui("msg").hidden = !text; ui("msg").textContent = text || ""; }

  function render() {
    ui("card").hidden = !plan;
    ui("go").disabled = ui("again").disabled = busy;
    ui("go").classList.toggle("primary", !plan);
    ui("use").disabled = busy || !sizes.length;
    ui("wait").hidden = !busy;
    ui("secs-val").textContent = ui("secs").disabled ? t("音声の長さ") : t("{n} 秒", { n: ui("secs").value });
    for (const b of ui("shape").querySelectorAll("button")) {
      b.classList.toggle("active", b.dataset.shape === shape);
      b.setAttribute("aria-pressed", String(b.dataset.shape === shape));
    }
  }

  // ---- 大きさと予想時間 ----

  function sizeRow(s) {
    const row = el("label", "plan-size"), radio = el("input"), e = s.estimate;
    radio.type = "radio";
    radio.name = "plan-size";
    radio.value = s.key;
    radio.checked = s.key === picked;
    radio.onchange = () => { picked = s.key; };
    row.append(radio, el("b", "", PLAN_SIZE[s.key]()), el("span", "", `${s.width}×${s.height}`),
      el("span", "plan-time", e.basis === "none" ? t("時間はまだ分かりません") : t("約 {range}", { range: etaRange(e.low, e.high) })));
    return row;
  }

  function renderSizes(note) {
    if (!sizes.some((s) => s.key === picked)) picked = "standard";
    ui("sizes").replaceChildren(...sizes.map(sizeRow));
    const e = sizes.length ? sizes[0].estimate : null;
    const basis = e && ETA_BASIS[e.basis] ? t("時間は{basis}", { basis: ETA_BASIS[e.basis]() }) + (e.loaded ? "" : t("。いまは読み込みから始まるので、さらに 1 分ほど")) : "";
    ui("size-note").textContent = [note, basis].filter(Boolean).join("\n");
    render();
  }

  async function loadSizes(n) {
    const c = context();
    try {
      const js = await apiJson("/api/plan/sizes", "POST", { shape, seconds: ui("secs").disabled ? Math.min(60, c.seconds) : +ui("secs").value, mode: c.mode, images: c.images, videos: c.videos, finish: c.finish });
      if (n !== sizeSeq) return;
      sizes = js.sizes;
      renderSizes(js.note);
    } catch (e) {
      if (n === sizeSeq) showMsg(t("大きさと予想時間を読めませんでした: {error}", { error: e.message || e }));
    }
  }
  function refreshSizes(wait = 0) {
    sizes = [];                      // 古い大きさのまま欄に入れさせない(読み終わるまで「欄に入れる」は押せない)
    render();
    clearTimeout(timer);
    const n = ++sizeSeq;
    timer = setTimeout(() => loadSizes(n), wait);
  }

  // ---- 案を作る ----

  function show(js, again) {
    plan = js;
    ui("name").textContent = js.title;
    ui("scene").value = js.scene;
    if (!again) {                    // 「別の案」では、ここで直した向き・長さ・画風・大きさを残す
      const c = context(), kept = [];
      shape = js.shape || c.shape;
      ui("secs").disabled = !!c.locked;
      ui("secs").value = js.seconds || Math.round(c.seconds);
      ui("style").value = js.style || c.style;
      picked = "standard";
      if (!js.shape) kept.push(t("向き"));
      if (!js.seconds && !c.locked) kept.push(t("長さ"));
      ui("note").textContent = [js.note, kept.length ? t("{what}は希望に書かれていないので、いまの設定のままです。ここで変えられます", { what: kept.join(t("と")) }) : ""].filter(Boolean).join("\n");
    }
    refreshSizes();
  }

  async function ask(again) {
    const text = ui("wish").value.trim();
    if (busy) return;
    if (!text) { showMsg(t("どんな動画にしたいかを書いてください")); ui("wish").focus(); return; }
    showMsg("");
    take = again ? take + 1 : 0;
    const n = ++seq, waiting = t("案を考えています…(LLM を起こすときや、生成中は、時間がかかります)");
    busy = true;
    ui("wait").textContent = waiting;
    render();
    // 初回は LLM を数 GB 取得する。その間は進み具合を出す(プロンプト強化と同じ)
    const tick = setInterval(() => {
      const d = lastStatus && lastStatus.llm && lastStatus.llm.download;
      if (n === seq) ui("wait").textContent = d ? llmDownloadText(d) : waiting;
    }, 1000);
    try {
      const js = await apiJson("/api/plan", "POST", { wish: text, refs: !!context().refs, take });
      if (n === seq) { busy = false; show(js, again && !!plan); }
    } catch (e) {
      if (n === seq) showMsg(t("案を作れませんでした: {error}", { error: e.message || e }));
    } finally {
      clearInterval(tick);
      if (n === seq) { busy = false; render(); }
    }
  }

  // 欄に入れる。場面の文は、H3 に伝わりやすい英語にしてから入れる(日本語のままだと、その文を字幕のように描くことが多い)。
  // 英語にできなければ、ここに理由を出して止まる(もう一度押せる)
  async function use() {
    const s = sizes.find((x) => x.key === picked), scene = ui("scene").value.trim();
    if (!s || busy) return;
    if (!scene) { showMsg(t("場面を書いてください")); ui("scene").focus(); return; }
    showMsg("");
    const n = ++seq, values = { width: s.width, height: s.height, seconds: ui("secs").disabled ? null : +ui("secs").value, style: ui("style").value };
    busy = true;
    ui("wait").textContent = t("動画のエンジンに伝わりやすい英語の文にしています…");
    render();
    try {
      const js = await apiJson("/api/plan/prompt", "POST", { scene, shape, refs: !!context().refs });
      if (n !== seq) return;
      used = js.prompt;
      apply({ prompt: js.prompt, ...values });
      win.close();
    } catch (e) {
      if (n === seq) showMsg(t("欄に入れられませんでした: {error}", { error: e.message || e }));
    } finally {
      if (n === seq) { busy = false; render(); }
    }
  }

  // 開く。入力欄に短い文が書いてあれば、それを希望の欄に写す(いま入れた案・希望と同じ文なら、前の案をそのまま見せる)
  function open() {
    const text = context().prompt;
    if (!busy && text && text.length <= PLAN_WISH_MAX && text !== used && text !== ui("wish").value.trim()) { reset(); ui("wish").value = text; }
    if (!ui("style").options.length) ui("style").append(...[...styles.options].map((o) => { const c = el("option", "", o.textContent); c.value = o.value; return c; }));
    showMsg("");
    render();
    win.showModal();
    if (plan) refreshSizes(); else ui("wish").focus();      // 閉じている間に、エンジンの状態や記録が変わっている
  }

  function reset() {
    seq++;
    sizeSeq++;
    plan = null;
    busy = false;
    sizes = [];
    used = "";
    ui("wish").value = "";
    showMsg("");
    render();
  }

  btn.onclick = open;
  ui("close").onclick = () => win.close();
  ui("go").onclick = () => ask(false);
  ui("again").onclick = () => ask(true);
  ui("use").onclick = use;
  ui("wish").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) ask(false); });
  ui("secs").oninput = () => refreshSizes(200);
  for (const b of ui("shape").querySelectorAll("button")) b.onclick = () => { shape = b.dataset.shape; refreshSizes(); };
  return { reset };
}
