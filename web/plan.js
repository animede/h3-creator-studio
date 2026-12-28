// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 制作案のポップアップ(動画・画像・音楽・MV・ショート動画のタブ。ひな形は index.html の <template id="plan-tpl">)。
// 一言の希望から、内容・向き・長さ・画風・大きさ・予想時間などの案を出し、直してから入力欄に入れる。
// 言葉は管理役の LLM(POST /api/plan・/api/plan/prompt)、大きさと時間は計算(POST /api/plan/sizes)。
// 「この案を欄に入れる」は入れるだけ。「この案で生成する」は、入れてから、そのタブの「生成」と同じ処理を動かす(確かめ方も断り方も同じ)。
// 閉じる(閉じる・×・Esc)と、欄は変わらず、生成も始まらない。考えている途中の案は捨てない(もう一度開くと続きが見える)。「入力をクリア」で最初に戻る(reset)。

const PLAN_SIZE = { low: () => t("小さめ"), fast: () => t("はやい"), standard: () => t("標準"), high: () => t("きれい") };
const PLAN_WISH_MAX = 200;      // 入力欄の文がこれより長ければ、もう作り込んだ文なので、希望の欄には写さない
const PLAN_CHECK_KEY = { image: "plan-check", video: "plan-check-video", mv: "plan-check-mv", short: "plan-check-short" };      // 「できあがりを確かめる」を外したら、次に開いたときも外しておく(タブごと)
const PLAN_ASPECT = { portrait: "9:16", landscape: "16:9", square: "1:1" };
const PLAN_KIND = {
  video: () => ({ head: t("動画の制作案"), ask: t("どんな動画を作りたいですか?"), example: t("例: 雨の街を歩く人を、縦長10秒で"), text: t("動画の場面") }),
  image: () => ({ head: t("画像の制作案"), ask: t("どんな画像を作りたいですか?"), example: t("例: 夕暮れの屋上に立つ女子高生を、アニメ風、縦長で"), text: t("画像の内容") }),
  music: () => ({ head: t("曲の制作案"), ask: t("どんな曲を作りたいですか?"), example: t("例: 卒業する友だちに贈るバラード、女性ボーカルで2分"), text: t("曲のテーマ") }),
  mv: () => ({ head: t("MV の制作案"), ask: t("どんな MV を作りたいですか?"), example: t("例: 雨の夜の街で歌う、切ない MV を縦長で"), text: t("曲の内容・世界観") }),
  short: () => ({ head: t("ショート動画の制作案"), ask: t("どんな話の動画を作りたいですか?"), example: t("例: ひとりぼっちのロボットが花を育てる話を、縦長1分で"), text: t("物語・映像のイメージ") }),
};
// 「この案で生成する」を、いまは始められないとき(そのタブで生成している最中など)
const planBusy = () => t("いま作っているものが終わるまで、生成は始められません。「この案を欄に入れる」で、先に入れておけます");
const planShapeOf = (w, h) => (w === h ? "square" : w > h ? "landscape" : "portrait");

// kind: タブの種類。btn: 開くボタン(.planbar の中)。styles: 画風の <select>(選択肢を写す)。options: ほかの選ぶ欄の選択肢 { 名前: () => [[値, 表示]…] }(開くたびに読む)。
// context(): タブのいまの値。どの種類も prompt(希望の欄に写す文)。大きさのある種類は shape と style。
//   画像の案には、確かめるか(check)と、確かめる希望の文(want。案の本文を書き直していれば、その文)も付ける。動画の案には check だけ(向きだけを見る)。
//   動画: mode, seconds, locked(長さは音声に合わせる), refs, images, videos, finish、firstFrames()(参照の動画の 1 コマ目を画像にする。戻り値を呼ぶと、参照がそれに替わる)。画像: steps。
//   音楽: lang, dur, inst, mood, vocal, model, steps, count。
//   MV・ショート: aspect(手動入力なら ""), quality, min_s, max_s, mode, images, finish, seconds(曲やセリフで決まる長さ。無ければ null), about(曲の情報)。MV: lipsync。ショート: length、narr_max(AI が書くナレーションの長さの上限)。
// apply(案, go): 入力欄への反映。{ note, undo } を返すと、ボタンの下に知らせと「元に戻す」を出す。go は、続けて生成するとき true(知らせの文を変える)
// start: 「この案で生成する」。blocked(): 始められない理由の文(始められるなら "")。run(案, alive): 欄に入れたあとの生成。
//   待つ仕事があるときは alive() が false なら始めない(元に戻した・入力をクリアした・別の案を入れた)。文を返すと、知らせを差し替える
function wirePlan({ kind = "video", btn, styles, options = {}, context, apply, start }) {
  const win = $("plan-tpl").content.firstElementChild.cloneNode(true), words = PLAN_KIND[kind]();
  win.querySelectorAll("[data-only]").forEach((e) => { if (!e.dataset.only.split(" ").includes(kind)) e.remove(); });
  applyI18n(win);
  document.body.append(win);
  const ui = (id) => win.querySelector(`[data-p="${id}"]`);
  const project = kind === "mv" || kind === "short", english = kind === "video" || kind === "image", sized = kind !== "music";
  let plan = null, wished = "", busy = false, seq = 0, take = 0, used = "", runs = 0, filling = false;
  let shape = "square", sizes = [], picked = "standard", sizeSeq = 0, timer = null;

  ui("head").textContent = words.head;
  ui("ask").textContent = words.ask;
  ui("wish").placeholder = words.example;
  ui("scene").setAttribute("aria-label", words.text);
  ui("size-head").textContent = sized ? t("大きさと予想時間") : t("予想時間");
  if (kind === "music") ui("scene").rows = 2;      // 曲のテーマは 1 文
  const done = el("span", "note"), undo = el("a", "", t("元に戻す"));
  undo.href = "#";
  btn.parentElement.append(done);

  // 参照に動画があるとき: 画像のつもりで入れる間違いに気づけるように知らせる(最初のコマが、写真のように見える)。
  // 希望に「1コマ目を使う」とあれば(plan.first_frame)、欄に入れるときに、その動画を 1 コマ目の画像に替える
  const firstFrame = () => !!(plan && plan.first_frame) && context().videos > 0;
  const refNote = () => (firstFrame() ? t("参照の動画は、1 コマ目を画像にして使います")
    : t("参照が動画です。その人・場面・音楽も引き継がれやすくなります。1 コマ目だけを使うなら、「1コマ目を使う」と書き足して、案を作り直してください"));

  // 「できあがりを確かめる」で何を見るか。中身まで見るのは 26B のときだけ(studio/llm.py の reads_details)
  const checkNote = () => (project ? t("できあがったあと、縦長のシーンが横倒しになっていないかを 1 つずつ見ます") : kind === "video" ? t("縦長の動画が、横倒しになっていないかを見ます") : lastStatus && lastStatus.llm && lastStatus.llm.model === "26b-a4b"
    ? t("絵が横倒しになっていないかと、希望した物・数・色などが合っているかを見ます") : t("縦長の絵が横倒しになっていないかを見ます(物や数などの中身は、LLM が Gemma 4 26B のときだけ見ます)"));

  function showMsg(text) { ui("msg").hidden = !text; ui("msg").textContent = text || ""; }

  function showDone(r) {
    done.replaceChildren(...(r && r.note ? [r.note, ...(r.undo ? [undo] : [])] : []));
    undo.onclick = (e) => { e.preventDefault(); runs++; r.undo(); showDone(null); };
  }

  function render() {
    ui("card").hidden = !plan;
    ui("go").disabled = ui("again").disabled = busy;
    ui("go").classList.toggle("primary", !plan);
    ui("quit").hidden = !!plan;      // 案が出たら、下の「閉じる」を使う
    ui("use").disabled = ui("make").disabled = busy || (sized && !sizes.length);
    ui("wait").hidden = !busy;
    if (kind === "video" || project) ui("check-fld").hidden = shape !== "portrait";      // 見るのは縦長の向きだけ
    if (kind === "video") {
      ui("ref-note").hidden = !context().videos;
      ui("ref-note").textContent = context().videos ? refNote() : "";
    }
    if (kind === "video") ui("secs-val").textContent = ui("secs").disabled ? t("音声の長さ") : t("{n} 秒", { n: ui("secs").value });
    if (kind === "music") {
      ui("free").hidden = ui("genre").value !== "";
      ui("vocal").disabled = ui("lang").disabled = ui("inst").checked;
    }
    if (sized) for (const b of ui("shape").querySelectorAll("button")) {
      b.classList.toggle("active", b.dataset.shape === shape);
      b.setAttribute("aria-pressed", String(b.dataset.shape === shape));
    }
  }

  // ---- 大きさと予想時間 ----

  // 画角: 向きがタブの画角と同じなら、その画角のまま(縦 4:5 を選んでいる人を 9:16 に変えない)
  function aspect() {
    const a = context().aspect;
    return a && planShapeOf(...a.split(":").map(Number)) === shape ? a : PLAN_ASPECT[shape];
  }

  const scene = (s) => Math.min(10, Math.max(5, s));      // シーンの長さの欄に範囲の外の数が書いてあっても、予想は出す
  function sizeBody() {
    const c = context();
    if (kind === "video") return { shape, seconds: ui("secs").disabled ? Math.min(60, c.seconds) : +ui("secs").value, mode: c.mode, images: c.images + (firstFrame() ? c.videos : 0), videos: firstFrame() ? 0 : c.videos, finish: c.finish };
    if (kind === "image") return { kind, shape, steps: c.steps };
    if (kind === "music") return { kind, seconds: +ui("dur").value > 0 ? +ui("dur").value : null, model: c.model, steps: c.steps, count: c.count };
    const seconds = Math.min(3600, c.seconds || 0) || (kind === "short" ? Math.min(3600, Math.max(30, +ui("length").value || 60)) : null);
    return { kind, aspect: aspect(), seconds, min_s: scene(c.min_s), max_s: scene(c.max_s), mode: c.mode, images: c.images, finish: c.finish };
  }

  const about = (e) => (e.basis === "none" ? t("時間はまだ分かりません") : t("約 {range}", { range: etaRange(e.low, e.high) }));

  function sizeRow(s) {
    const row = el("label", "plan-size"), radio = el("input");
    radio.type = "radio";
    radio.name = "plan-size-" + kind;
    radio.value = s.key;
    radio.checked = s.key === picked;
    radio.onchange = () => { picked = s.key; };
    row.append(radio, el("b", "", PLAN_SIZE[s.key]()), el("span", "", `${s.width}×${s.height}`), el("span", "plan-time", about(s.estimate)));
    return row;
  }

  function renderSizes(js) {
    if (sized && !sizes.some((s) => s.key === picked)) picked = (sizes.find((s) => s.key === "standard") || sizes[sizes.length - 1]).key;
    if (sized) ui("sizes").replaceChildren(...sizes.map(sizeRow));
    const e = sized ? sizes[0].estimate : js.estimate, lines = [js.note];
    if (kind === "music") lines.push(+ui("dur").value > 0 ? about(e) : t("曲長が「自動」のときは、予想時間を出せません"));
    if (e.basis === "none" && (kind === "image" || (kind === "music" && +ui("dur").value > 0))) lines.push(t("この PC で一度作ると、予想時間が出ます"));
    if (kind === "mv" && !js.scenes) lines.push(t("曲を入れると、予想時間が出ます"));
    if (js.scenes) lines.push(t("{n} 場面くらいに分けて作ります。時間は、準備や結合も含めた全体です", { n: js.scenes }));
    if (kind === "short" && ui("voice").checked && !ui("length").disabled && +ui("length").value > context().narr_max) lines.push(t("AI が書くナレーションは 2 分くらいまでです。そのまま生成すると、動画もそのくらいの長さになります"));
    if (ETA_BASIS[e.basis]) lines.push(t("時間は{basis}", { basis: ETA_BASIS[e.basis]() }) + (e.loaded ? "" : t("。いまは読み込みから始まるので、さらに 1 分ほど")));
    ui("size-note").textContent = lines.filter(Boolean).join("\n");
    render();
  }

  async function loadSizes(n) {
    try {
      const js = await apiJson("/api/plan/sizes", "POST", sizeBody());
      if (n !== sizeSeq) return;
      sizes = js.sizes;
      renderSizes(js);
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

  // 案の設定を、部品に入れる。希望に書かれていないものは、タブのいまの値。戻り値は、そうした項目の名前
  function fillSettings(js) {
    const c = context(), kept = [];
    const or = (value, now, label) => { if (value == null && label) kept.push(label); return value == null ? now : value; };
    if (sized) {
      shape = or(js.shape, c.shape, t("向き"));
      ui("style").value = js.style || c.style;
      picked = project ? c.quality : "standard";
    }
    if (kind === "video") {
      ui("secs").disabled = !!c.locked;
      ui("secs").value = or(js.seconds, Math.round(c.seconds), c.locked ? "" : t("長さ"));
    } else if (kind === "short") {
      ui("length").disabled = !!c.seconds;      // 曲やセリフが入っていれば、長さはそれで決まる
      ui("length").value = or(js.seconds, c.length, c.seconds ? "" : t("長さ"));
      ui("voice").checked = !!js.voice;
    } else if (kind === "mv") {
      ui("lipsync").value = String(or(js.lipsync, c.lipsync));
    } else if (kind === "music") {
      ui("genre").value = js.free ? "" : js.genre;
      ui("free").value = js.free ? js.genre : "";
      ui("mood").value = js.mood || c.mood;
      ui("inst").checked = or(js.instrumental, c.inst);
      ui("vocal").value = js.vocal || c.vocal;
      ui("dur").value = String(or(js.seconds, c.dur, t("曲長")));
      ui("lang").value = or(js.language, c.lang, ui("inst").checked ? "" : t("歌の言語"));
    }
    return kept;
  }

  function show(js, again) {
    plan = js;
    ui("name").textContent = kind === "music" ? words.text : js.title;
    ui("scene").value = js.scene || js.text;
    if (PLAN_CHECK_KEY[kind]) ui("check-note").textContent = checkNote();
    if (!again) {                    // 「別の案」では、ここで直した設定を残す
      const kept = fillSettings(js);
      ui("note").textContent = [js.note, kept.length ? t("{what}は希望に書かれていないので、いまの設定のままです。ここで変えられます", { what: kept.join(t("と")) }) : ""].filter(Boolean).join("\n");
    }
    refreshSizes();
  }

  async function ask(again) {
    const text = ui("wish").value.trim();
    if (busy) return;
    if (!text) { showMsg(t("作りたいものを一言書いてください")); ui("wish").focus(); return; }
    showMsg("");
    take = again ? take + 1 : 0;
    const n = ++seq, c = context(), waiting = t("案を考えています…(LLM を起こすときや、生成中は、時間がかかります)");
    busy = true;
    ui("wait").textContent = waiting;
    render();
    // 初回は LLM を数 GB 取得する。その間は進み具合を出す(プロンプト強化と同じ)
    const tick = setInterval(() => {
      const d = lastStatus && lastStatus.llm && lastStatus.llm.download;
      if (n === seq) ui("wait").textContent = d ? llmDownloadText(d) : waiting;
    }, 1000);
    try {
      const js = await apiJson("/api/plan", "POST", { kind, wish: text, refs: !!c.refs, video: c.videos > 0, take, about: c.about || "" });
      if (n === seq) { busy = false; wished = text; show(js, again && !!plan); }
    } catch (e) {
      if (n === seq) showMsg(t("案を作れませんでした: {error}", { error: e.message || e }));
    } finally {
      clearInterval(tick);
      if (n === seq) { busy = false; render(); }
    }
  }

  // 部品の値を、タブに渡す形にする
  function values(text) {
    const s = sizes.find((x) => x.key === picked) || {}, style = sized ? ui("style").value : "", check = shape === "portrait" && !!PLAN_CHECK_KEY[kind] && ui("check").checked;
    if (kind === "video") return { prompt: text, width: s.width, height: s.height, seconds: ui("secs").disabled ? null : +ui("secs").value, style, check };
    if (kind === "image") return { prompt: text, width: s.width, height: s.height, style, check: ui("check").checked, want: ui("scene").value.trim() === String(plan.scene || plan.text).trim() ? wished : ui("scene").value.trim() };
    if (kind === "mv") return { concept: text, aspect: aspect(), quality: picked, style, lipsync: ui("lipsync").value !== "false", check };
    if (kind === "short") return { story: text, aspect: aspect(), quality: picked, style, length: +ui("length").value || 60, voice: ui("voice").checked, check };
    const free = ui("genre").value === "";
    return { theme: text, free, genre: free ? ui("free").value.trim() : ui("genre").value, mood: ui("mood").value, vocal: ui("vocal").value, language: ui("lang").value,
      duration: +ui("dur").value, instrumental: ui("inst").checked };
  }

  function finish(text, go, swap) {
    used = text;
    const v = { ...values(text), ...(swap ? { swap } : {}) }, r = apply(v, go), n = ++runs;
    showDone(r);
    win.close();
    if (go) Promise.resolve(start.run(v, () => n === runs)).then((note) => { if (note && n === runs) showDone({ ...r, note }); });
  }

  // 欄に入れる。go: 続けて生成する。動画と画像の文は、エンジンに伝わりやすい英語にしてから入れる(H3 は、日本語のままだと、その文を字幕のように描くことが多い)。
  // 英語にできなければ、ここに理由を出して止まる(もう一度押せる)
  async function use(go) {
    const text = ui("scene").value.trim();
    if (busy || (sized && !sizes.some((x) => x.key === picked))) return;
    if (!text) { showMsg(t("{what}を書いてください", { what: words.text })); ui("scene").focus(); return; }
    if (kind === "music" && ui("genre").value === "" && !ui("free").value.trim()) { showMsg(t("ジャンルを自由に書く欄が空です。書くか、ジャンルを選んでください")); ui("free").focus(); return; }
    const stop = go ? start.blocked() : "";
    showMsg(stop);
    if (stop) return;
    if (!english) { finish(text, go); return; }
    const n = ++seq;
    busy = filling = true;
    ui("wait").textContent = t("エンジンに伝わりやすい英語の文にしています…");
    render();
    try {
      const js = await apiJson("/api/plan/prompt", "POST", { kind, scene: text, shape, refs: !!context().refs, style: ui("style").value });
      const swap = n === seq && win.open && firstFrame() ? await context().firstFrames() : null;      // 替えるのは欄に入れるとき。途中で閉じたら、参照は変わらない
      if (n === seq && win.open) finish(js.prompt, go && !start.blocked(), swap);
    } catch (e) {
      if (n === seq) showMsg(t("欄に入れられませんでした: {error}", { error: e.message || e }));
    } finally {
      if (n === seq) { busy = filling = false; render(); }
    }
  }

  // 選ぶ欄の選択肢を入れ直す(自作のジャンルが増えていることがある)。選んでいた値は残す
  function fillOptions() {
    const lists = { ...options, ...(styles ? { style: () => [...styles.options].map((o) => [o.value, o.textContent]) } : {}) };
    for (const [id, list] of Object.entries(lists)) {
      const sel = ui(id), keep = sel.value;
      sel.replaceChildren(...list().map(([value, label]) => { const o = el("option", "", label); o.value = value; return o; }));
      if (plan) sel.value = keep;
    }
  }

  // 開く。入力欄に短い文が書いてあれば、それを希望の欄に写す(いま入れた案・希望と同じ文なら、前の案をそのまま見せる)
  function open() {
    const text = context().prompt;
    if (!busy && text && text.length <= PLAN_WISH_MAX && text !== used && text !== ui("wish").value.trim()) { clearPlan(); ui("wish").value = text; }
    fillOptions();
    showMsg("");
    render();
    win.showModal();
    if (plan) refreshSizes(); else ui("wish").focus();      // 閉じている間に、エンジンの状態や記録が変わっている
  }

  function clearPlan() {
    seq++;
    sizeSeq++;
    plan = null;
    busy = filling = false;
    sizes = [];
    used = "";
    ui("wish").value = "";
    showMsg("");
    render();
  }

  if (PLAN_CHECK_KEY[kind]) {
    try { if (localStorage.getItem(PLAN_CHECK_KEY[kind]) === "0") ui("check").checked = false; } catch (e) { /* 保存できなくても動く */ }
    ui("check").onchange = () => { try { localStorage.setItem(PLAN_CHECK_KEY[kind], ui("check").checked ? "1" : "0"); } catch (e) { /* 保存できなくても動く */ } };
  }
  btn.onclick = open;
  // 英語の文にしている途中で閉じたら、やめる: あとから届いた文は、欄に入れない。
  // dialog の close イベントは、次の描画まで届かない(ほかのタブを見ている間は遅れる)ので使わない。Esc は cancel がその場で届く
  const giveUp = () => { if (filling) { seq++; busy = filling = false; render(); } };
  ui("close").onclick = ui("quit").onclick = ui("cancel").onclick = () => { giveUp(); win.close(); };
  win.addEventListener("cancel", giveUp);
  ui("go").onclick = () => ask(false);
  ui("again").onclick = () => ask(true);
  ui("use").onclick = () => use(false);
  ui("make").onclick = () => use(true);
  ui("wish").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) ask(false); });
  if (sized) for (const b of ui("shape").querySelectorAll("button")) b.onclick = () => { shape = b.dataset.shape; refreshSizes(); };
  if (kind === "video") ui("secs").oninput = () => refreshSizes(200);
  if (kind === "short") { ui("length").oninput = () => refreshSizes(300); ui("voice").onchange = () => refreshSizes(); }
  if (kind === "music") { ui("dur").onchange = () => refreshSizes(); ui("genre").onchange = ui("inst").onchange = render; }
  return { reset: () => { runs++; clearPlan(); showDone(null); } };
}
