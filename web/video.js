// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 動画タブ: 作り方(T2VA / FL2VA / Ref2VA / 静止画)・ドロップ欄・音声合成(TTS)・ジョブの投入。
(() => {   // 画像タブと名前がぶつからないよう、タブごとに閉じる
  const MAX = { image: 9, video: 3, audio: 3 };
  const KIND = { image: t("画像"), video: t("動画"), audio: t("音声") };
  const ICON = { video: "▶", audio: "🔊" };
  const TAG = { t2va: t("T2VA: テキストから動画"), fl2va: t("FL2VA: 最初・最後のフレームから動画"), ref2va: t("Ref2VA: 参照から動画") };
  const refs = [];                  // 参照(生成物のレコード)。順番が意味を持つ
  const frames = { first: null, last: null };
  let mode = "t2va";
  let clears = 0;                   // 「入力をクリア」を押した回数(待っている答えが、消したあとの欄に入らないように)

  const vd = (id) => $("vd-" + id);
  const hasRefs = () => mode === "ref2va" || mode === "still";
  const count = (kind) => refs.filter((r) => r.kind === kind).length;

  function showMsg(text) {
    vd("msg").hidden = !text;
    vd("msg").textContent = text || "";
  }

  // ---- 作り方・長さ・シード ----

  function setMode(m) {
    mode = m;
    document.querySelectorAll("#vd-modes button").forEach((b) => b.classList.toggle("active", b.dataset.mode === m));
    showMsg("");
    render();
  }
  document.querySelectorAll("#vd-modes button").forEach((b) => { b.onclick = () => setMode(b.dataset.mode); });

  vd("secs").oninput = render;
  vd("match").onchange = render;
  vd("random").onchange = () => { vd("seed").disabled = vd("random").checked; };

  // ---- 参照モード(Ref2VA / Ref2I)に要る H3 のキャッシュ ----
  // この PC で要るのに無ければ、作り方の下に案内を出す(/api/mv/tools の ref_cache.hint)。MV・ショート動画タブの道具の案内(onOpen: loadTools)と同じく、
  // タブを開くたびに読み直す(キャッシュを作り終えたら、ページを読み直さなくても案内が消えるように)。読めなければ、いまの案内のまま。
  // T2VA / FL2VA / T2I はキャッシュが要らないので出さない。参照モードの生成はサーバも断る
  let refHint = "";
  async function loadRefHint() {
    try {
      const r = await fetch("/api/mv/tools", { headers: langHeaders() });
      if (!r.ok) throw new Error(r.statusText);
      refHint = ((await r.json()).ref_cache || {}).hint || "";
    } catch (e) {
      return;      // 分からなければ、いまのまま
    }
    render();
  }
  studio.on.tab.push((tab) => { if (tab === "video") loadRefHint(); });
  H3SET.onChange(() => { render(); eta(true); });      // 構成が変わったら、仕上がりの欄を出し入れする(エンジンの起動・停止でも呼ばれる)

  // ---- 予想時間(web/eta.js) ----
  const eta = wireEta(vd("eta"), () => {
    if (studio.tab !== "video" || mode === "still") return null;      // 静止画は実測が無いので出さない
    const [width, height] = vd("res").value.split("x").map(Number);
    const p = { mode, width, height, seconds: +vd("secs").value };
    if (mode === "ref2va") {
      const audio = refs.find((r) => r.kind === "audio");
      if (audio && vd("secs").disabled) p.seconds = audio.duration_s || 0;      // 音声の長さに合わせる
      Object.assign(p, { images: count("image"), videos: count("video"), finish: vd("finish-fld").hidden ? null : vd("finish").value });
    }
    return p.seconds > 0 ? p : null;
  });
  studio.on.tab.push(() => eta());
  studio.on.items.push(() => eta(true));                   // 1 本できたら、その記録を使って出し直す
  for (const id of ["res", "finish"]) vd(id).addEventListener("change", () => eta());
  wireH3Line(vd("h3line"));

  function render() {
    const refMode = mode === "ref2va" || (mode === "still" && refs.length > 0);      // still は参照があれば Ref2I
    vd("finish-fld").hidden = !(refMode && H3SET.info && H3SET.info.finish_choices);      // 仕上がり(標準 / 高速)は、参照モードで、標準の構成のときだけ
    vd("refcache").hidden = !(refHint && refMode);
    vd("refcache").textContent = refHint;
    vd("frames").hidden = mode !== "fl2va";
    vd("refs-fld").hidden = !hasRefs();
    vd("refs-label").textContent = mode === "still" ? t("参照(任意。あれば参照から静止画、なければテキストから)") : t("参照(画像・動画・音声、順番に意味があります)");
    vd("mode-tag").textContent = mode === "still" ? (refs.length ? t("Ref2I: 参照から静止画") : t("T2I: テキストから静止画")) : TAG[mode];
    vd("secs-fld").hidden = mode === "still";
    vd("planbar").hidden = mode === "still";             // 動画 1 本の案なので、静止画では出さない
    syncEnhance();
    vd("enh").title = mode === "still" ? t("静止画のプロンプトは、画像タブの「プロンプト強化」で書き直せます") : t("MiniMax 公式のプロンプトの書き方に沿って書き直します(管理役の LLM を使います)");
    const matchable = mode === "ref2va" && count("audio") === 1;      // 音声が 1 つだけなら、その長さに合わせられる
    vd("match-fld").hidden = !matchable;
    const match = matchable && vd("match").checked;
    vd("secs").disabled = match;
    vd("secs-val").textContent = match ? t("音声の長さ") : t("{n} 秒", { n: vd("secs").value });
    vd("vocal-fld").hidden = !(mode === "ref2va" && count("audio") > 0);
    renderRefs();
    renderFrame("first");
    renderFrame("last");
    eta();
  }

  // ---- 先頭・最後のフレーム(画像 1 枚ずつ) ----

  function renderFrame(which) {
    const box = vd(which), item = frames[which];
    const body = box.querySelector(".frame-body");
    body.replaceChildren();
    if (!item) { body.append(dropHint(t("ここに画像をドロップ"))); return; }
    const c = el("div", "frame-item");
    const img = el("img");
    img.src = item.thumb_url || item.url;
    img.title = item.filename || "";
    img.draggable = false;
    const x = el("button", "rdel", "×");
    x.title = t("外す");
    x.onclick = () => { frames[which] = null; renderFrame(which); };
    c.append(img, x);
    makeDraggable(c, item.id);
    body.append(c);
  }

  function setFrame(which, item) {
    if (item.kind !== "image") { showMsg(t("フレームにできるのは画像だけです")); return false; }
    frames[which] = item;
    showMsg("");
    renderFrame(which);
    return true;
  }

  async function uploadFrame(which, files) {
    try {
      const recs = await uploadFiles(files, vd(which));
      const img = recs.find((r) => r.kind === "image");
      if (img) setFrame(which, img); else showMsg(t("画像ではないファイルはフレームにできません(ギャラリーには保存しました)"));
    } catch (e) { showMsg(t("取り込めませんでした: {err}", { err: e.message || e })); }
  }

  for (const which of ["first", "last"]) {
    wireDrop(vd(which), { active: () => studio.tab === "video" && mode === "fl2va", msg: showMsg,
      onItem: (it) => setFrame(which, it), onFiles: (files) => uploadFrame(which, files) });
  }

  // ---- 参照(画像・動画・音声の順序つきリスト) ----

  function refNode(r, i) {
    const c = el("div", "ref " + r.kind);
    c.title = `${KIND[r.kind]}: ${r.filename || ""}`;
    if (r.thumb_url || r.kind === "image") {
      const img = el("img");
      img.src = r.thumb_url || r.url;
      img.draggable = false;
      c.append(img);
    } else {
      c.append(el("div", "nothumb " + r.kind, ICON[r.kind]));
    }
    c.append(el("span", "num", String(i + 1)), el("span", "kbadge", KIND[r.kind]));
    const x = el("button", "rdel", "×");
    x.title = t("外す");
    x.onclick = () => { refs.splice(i, 1); render(); };
    c.append(x);
    for (const [d, label, text] of [[-1, t("順番を前へ"), "‹"], [1, t("順番を後ろへ"), "›"]]) {     // 順番を入れ替える
      if (i + d < 0 || i + d >= refs.length) continue;
      const m = el("button", "mv " + (d < 0 ? "l" : "r"), text);
      m.title = label;
      m.onclick = () => { [refs[i], refs[i + d]] = [refs[i + d], refs[i]]; render(); };
      c.append(m);
    }
    makeDraggable(c, r.id);
    return c;
  }

  function renderRefs() {
    const list = vd("refs-list");
    list.replaceChildren(...refs.map(refNode));
    vd("refs-empty").hidden = refs.length > 0;
    const note = vd("refs-count");
    note.replaceChildren();
    for (const k of ["image", "video", "audio"]) {
      const n = count(k);
      note.append(el("span", n >= MAX[k] ? "cnt full" : "cnt", `${KIND[k]} ${n}/${MAX[k]}`));
    }
  }

  function addRef(item) {
    if (!MAX[item.kind]) { showMsg(t("参照にできるのは画像・動画・音声です")); return false; }
    if (refs.some((r) => r.id === item.id)) { showMsg(t("それはすでに参照に入っています")); return false; }
    if (count(item.kind) >= MAX[item.kind]) { showMsg(t("参照の{kind}は最大 {n} 個です", { kind: KIND[item.kind], n: MAX[item.kind] })); return false; }
    const firstAudio = item.kind === "audio" && refs.length === 0;     // 音声だけから始めるときは、音声の長さに合わせるのが普通
    refs.push(item);
    if (firstAudio) vd("match").checked = true;
    showMsg("");
    render();
    return true;
  }

  async function uploadRefs(files) {
    try {
      for (const rec of await uploadFiles(files, vd("refs"))) addRef(rec);
    } catch (e) { showMsg(t("取り込めませんでした: {err}", { err: e.message || e })); }
  }

  wireDrop(vd("refs"), { zone: vd("refs-fld"), active: () => studio.tab === "video" && hasRefs(), msg: showMsg, onItem: addRef, onFiles: uploadRefs });

  // 消されたものは入力欄から外す(消したとき(studio-deleted)と、一覧を読み直したらギャラリーに無かったとき)
  function dropGone(gone) {
    let changed = false;
    for (let i = refs.length - 1; i >= 0; i--) if (gone(refs[i].id)) { refs.splice(i, 1); changed = true; }
    for (const w of ["first", "last"]) if (frames[w] && gone(frames[w].id)) { frames[w] = null; changed = true; }
    if (changed) render();
  }
  studio.on.items.push(() => dropGone(goneFromGallery));      // 一覧が全部のときだけ(web/gallery.js の goneFromGallery)
  document.addEventListener("studio-deleted", (e) => dropGone((id) => e.detail.ids.includes(id)));

  // 生成物ビューアのボタン
  studio.actions.video = (item) => [
    ...(item.kind === "image" ? [{ label: t("最初のフレームに使う"), run: () => { setTab("video"); setMode("fl2va"); setFrame("first", item); } }] : []),
    { label: t("参照に使う"), run: () => { setTab("video"); if (!hasRefs()) setMode("ref2va"); addRef(item); } },
  ];

  // 音楽タブの曲は、動画の参照(Ref2VA / Vocal Lock の音声)に使える
  studio.actions.music = (item) => (item.kind === "audio"
    ? [{ label: t("動画の参照に使う"), run: () => { setTab("video"); if (!hasRefs()) setMode("ref2va"); addRef(item); } }] : []);

  // ---- 音声を作る(TTS) ----

  let speakersLoaded = false, speakersLoading = false;

  // 話者の一覧を読む。読めなかったら、話者の欄を押す(フォーカスする)か「音声を作る」で読み直す
  async function loadSpeakers() {
    if (speakersLoading) return;
    speakersLoading = true;
    const sel = vd("tts-speaker");
    vd("tts-note").textContent = t("話者を読み込んでいます(AivisSpeech が止まっていれば起動します)…");
    try {
      const r = await fetch("/api/tts/speakers", { headers: langHeaders() });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      const list = await r.json();
      sel.replaceChildren(...list.map((s) => { const o = el("option", "", s.label); o.value = s.style_id; return o; }));
      let saved = null;
      try { saved = localStorage.getItem("tts-style"); } catch (e) { /* 保存できなくても動く */ }
      if (saved && list.some((s) => String(s.style_id) === saved)) sel.value = saved;
      speakersLoaded = list.length > 0;
      if (!speakersLoaded) sel.replaceChildren(new Option(t("話者が見つかりません(押すと読み直します)"), ""));
      vd("tts-note").textContent = speakersLoaded ? "" : t("話者が見つかりません");
    } catch (e) {
      sel.replaceChildren(new Option(t("話者を読み込めません(押すと読み直します)"), ""));
      vd("tts-note").textContent = t("話者を取得できません: {err}(話者の欄を押すと読み直します)", { err: e.message || e });
    } finally {
      speakersLoading = false;
    }
  }

  vd("tts").addEventListener("toggle", () => { if (vd("tts").open && !speakersLoaded) loadSpeakers(); });
  vd("tts-speaker").addEventListener("focus", () => { if (!speakersLoaded) loadSpeakers(); });
  vd("tts-listen").onclick = () => previewVoice(vd("tts-speaker").value, vd("tts-speed").value, vd("tts-listen"), vd("tts-note"));
  vd("tts-speaker").onchange = () => { try { localStorage.setItem("tts-style", vd("tts-speaker").value); } catch (e) { /* 保存できなくても動く */ } };
  vd("tts-speed").oninput = () => { vd("tts-speed-val").textContent = (+vd("tts-speed").value).toFixed(1); };

  vd("tts-go").onclick = async () => {
    const text = vd("tts-text").value.trim();
    const note = vd("tts-note");
    if (!text) { note.textContent = t("読み上げる文を入れてください"); return; }
    if (!speakersLoaded) { loadSpeakers(); return; }      // 話者を読めていない: 読み直す(結果は下の案内に出る)
    if (!vd("tts-speaker").value) { note.textContent = t("話者を選んでください"); return; }
    const gen = clears;                      // 待っている間に「入力をクリア」を押されたら、欄には反映しない(音声はギャラリーに残る)
    vd("tts-go").disabled = true;
    note.textContent = t("音声を作っています…");
    try {
      const r = await fetch("/api/tts", { method: "POST", headers: langHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ text, style_id: +vd("tts-speaker").value, speed: +vd("tts-speed").value }) });
      const js = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof js.detail === "string" ? js.detail : t("入力を確認してください"));
      await loadGallery();                       // 先に台帳へ載せる(載っていない参照は外される)
      if (gen !== clears) return;
      vd("tts-audio").src = js.url;
      vd("tts-audio").hidden = false;
      note.textContent = mode === "ref2va" && addRef(js) ? t("音声を作って、参照に加えました") : t("音声を作りました(ギャラリーにあります)");
    } catch (e) {
      note.textContent = t("作れませんでした: {err}", { err: e.message || e });
    } finally {
      vd("tts-go").disabled = false;
    }
  };

  vd("tts-text").addEventListener("input", () => {
    if (vd("tts-text").value.length > 1900) vd("tts-note").textContent = t("{n} / 2000 文字", { n: vd("tts-text").value.length });
  });

  // ---- 生成 ----

  function setBusy(busy) {
    vd("go").disabled = busy;
    vd("stop").disabled = !busy;
  }

  // 作り方に要る素材が足りないときの案内(足りていれば "")
  function lack() {
    if (mode === "fl2va" && !frames.first && !frames.last) return t("最初のフレームか最後のフレームの画像を入れてください");
    if (mode === "ref2va" && !refs.length) return t("参照を 1 つ以上入れてください(画像・動画・音声)");
    return "";
  }

  // 戻り値は {job, kind, params}(始められなければ null)
  async function generate() {
    const prompt = vd("prompt").value.trim();
    if (!prompt) { showMsg(t("プロンプトを入力してください")); vd("prompt").focus(); return null; }
    const missing = lack();
    if (missing) { showMsg(missing); return null; }
    const params = { prompt, resolution: vd("res").value, style: vd("style").value,
      seed: vd("random").checked || vd("seed").value === "" ? null : parseInt(vd("seed").value, 10) };
    let kind;
    if (mode === "still") {
      kind = refs.length ? "h3.ref2i" : "h3.t2i";
      if (refs.length) params.references = refs.map((r) => r.id);
      if (refs.length && !vd("finish-fld").hidden) params.finish = vd("finish").value;
    } else {
      params.seconds = +vd("secs").value;
      if (mode === "t2va") kind = "h3.t2va";
      else if (mode === "fl2va") {
        kind = "h3.fl2va";
        params.first_image = frames.first ? frames.first.id : null;
        params.last_image = frames.last ? frames.last.id : null;
      } else {
        kind = "h3.ref2va";
        params.references = refs.map((r) => r.id);
        if (!vd("match-fld").hidden && vd("match").checked) params.seconds = 0;
        params.vocal_lock = !vd("vocal-fld").hidden && vd("vocal").checked;
        if (!vd("finish-fld").hidden) params.finish = vd("finish").value;
      }
    }
    showMsg("");
    const job = await tracker.submit(kind, params);
    return job && { job, kind, params };
  }

  const tracker = createTracker("video", { setBusy, showMsg, onJob: (job) => check.onJob(job) });
  vd("go").onclick = generate;
  vd("stop").onclick = () => { vd("stop").disabled = true; tracker.stop(); };
  vd("prompt").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !vd("go").disabled) generate(); });

  const syncEnhance = wireEnhance({ tab: "video", ta: vd("prompt"), btn: vd("enh"), undo: vd("enh-undo"), note: vd("enh-note"), showMsg,
    body: () => ({ task: mode === "still" ? "t2va" : mode, seconds: +vd("secs").value }),
    epoch: () => clears,                  // 待っている間に「入力をクリア」を押されたら、強化の答えは欄に入れない
    off: () => mode === "still" });       // 動画向けの強化なので、静止画では使わない(画像タブの強化を使う)

  // ---- 制作案(web/plan.js) ----

  // 一覧に無い大きさ(制作案がこの GPU に合わせて計算したもの)は、選択肢を 1 つ足して選ぶ(前に足したものは外す)
  function pickRes(value) {
    if (![...vd("res").options].some((o) => o.value === value)) {
      vd("res").querySelector("option[data-fit]")?.remove();
      const o = el("option", "", value.replace("x", "×"));
      o.value = value;
      o.dataset.fit = "1";
      vd("res").append(o);
    }
    return presetSet(vd("res"), value);
  }

  // 制作案から作った縦長の動画が横倒しになっていないかを、できたあとに確かめる(web/check.js)。中身は見ないので、文は直さない(put は使われない)
  let planKind = "";                      // 確かめている動画の作り方(作り直すときも同じ)
  const check = wireCheck({ tab: "video", box: $("pcheck-video"), put: () => {},
    start: (params) => { showMsg(""); return tracker.submit(planKind, params); },
    blocked: () => (vd("go").disabled ? t("いま作っているものが終わるまで、作り直せません") : "") });

  // 「この案で生成する」: 生成ボタンと同じように始め、チェックが入っていれば、できあがりを確かめる
  async function runPlan(p) {
    const r = await generate();
    if (r && p.check) { planKind = r.kind; check.watch(r.job, r.params, ""); }
  }

  // 参照の動画の 1 コマ目を画像にする(ギャラリーにも載る)。戻り値を呼ぶと、参照の中の動画が、その画像に替わる
  async function firstFrames() {
    if (count("image") + count("video") > MAX.image) throw new Error(t("参照の{kind}は最大 {n} 個です", { kind: KIND.image, n: MAX.image }));
    const made = [];
    for (const r of refs.filter((x) => x.kind === "video")) made.push([r.id, await apiJson(`/api/gallery/${encodeURIComponent(r.id)}/frame`, "POST", { t: 0 })]);
    return () => {
      for (const [id, rec] of made) { const i = refs.findIndex((r) => r.id === id); if (i >= 0) refs[i] = rec; }
      render();
      loadGallery();
    };
  }

  const planWin = wirePlan({ kind: "video", btn: vd("plan"), styles: vd("style"),
    context: () => {
      const [w, h] = vd("res").value.split("x").map(Number), ref = mode === "ref2va";
      const audio = ref && vd("secs").disabled ? refs.find((r) => r.kind === "audio") : null;
      return { prompt: vd("prompt").value.trim(), mode, shape: planShapeOf(w, h), locked: !!audio,
        seconds: (audio && audio.duration_s) || +vd("secs").value, style: vd("style").value, images: ref ? count("image") : 0, videos: ref ? count("video") : 0, firstFrames,
        refs: ref ? count("image") + count("video") > 0 : mode === "fl2va" && !!(frames.first || frames.last), finish: vd("finish-fld").hidden ? null : vd("finish").value };
    },
    apply: (p, go) => {
      const before = vd("prompt").value;
      presetSet(vd("prompt"), p.prompt);
      pickRes(`${p.width}x${p.height}`);
      if (p.seconds) presetSet(vd("secs"), p.seconds);
      presetSet(vd("style"), p.style);
      showMsg("");
      if (p.swap) p.swap();
      syncEnhance.replaced(before, (go ? t("制作案を英語の文にして入れました") : t("制作案を英語の文にして入れました。このまま「生成」で作れます。セリフや音をもっと詳しくするなら、入力欄の下の「プロンプト強化」を押してください"))
        + (p.swap ? t("。参照の動画は、1 コマ目の画像に替えました") : ""));
    },
    start: { blocked: () => (vd("go").disabled ? planBusy() : lack()), run: runPlan } });

  // ---- 入力をクリア: プロンプト・フレーム・参照・読み上げの文を外し、ほかの欄も最初の値(index.html に書いた値)に戻す ----
  // 作ったもの(ギャラリー・生成中のジョブ)は触らない。resetField で戻さない欄は CLEAR_SKIP に理由つきで書く(tests/test_web_clear.py が、タブの欄の戻し忘れを見る)
  const CLEAR_SKIP = { "tts-speaker": "画像・音楽タブ等と共通の好み(localStorage の tts-style)" };   // i18n-skip

  function resetField(f) {
    if (f.type === "checkbox") f.checked = f.defaultChecked;
    else if (f.tagName === "SELECT") { const o = [...f.options].find((x) => x.defaultSelected) || f.options[0]; if (o) f.value = o.value; }
    else f.value = f.defaultValue;
  }

  function clearInputs() {
    const typed = vd("prompt").value.trim() || vd("tts-text").value.trim() || frames.first || frames.last || refs.length;
    if (typed && !confirm(t("入力をすべて消して、最初の状態に戻しますか?(作ったものはギャラリーにそのまま残ります)"))) return;
    clears++;
    refs.length = 0;
    frames.first = frames.last = null;
    for (const id of ["prompt", "style", "res", "finish", "secs", "match", "vocal", "seed", "random", "tts-text", "tts-speed"]) resetField(vd(id));
    vd("seed").disabled = vd("random").checked;
    vd("style").dispatchEvent(new Event("change"));          // 画風の案内を合わせる
    vd("tts-speed").dispatchEvent(new Event("input"));       // 話速の表示を合わせる
    vd("tts-note").textContent = "";
    vd("tts-audio").hidden = true;                           // 作った音声はギャラリーに残る。ここの再生欄だけ閉じる
    vd("tts-audio").removeAttribute("src");
    vd("enh-undo").hidden = true;                            // 強化の「元に戻す」と注記も消す(通信中なら、答えは wireEnhance が捨てる)
    vd("enh-note").textContent = "";
    planWin.reset();                                         // 制作案のポップアップの中身も最初に戻す
    setMode("t2va");                                         // 作り方を最初に戻す(showMsg("") と render も走る)
    showMsg(t("入力をクリアしました"));
  }
  vd("clear").onclick = clearInputs;

  // ---- プリセット(入力欄の値だけ。参照・フレーム・読み上げ(TTS)は含めない) ----

  function getPresetValues() {
    return { mode, prompt: vd("prompt").value.trim(), resolution: vd("res").value, seconds: +vd("secs").value,
      match_audio: vd("match").checked, vocal_lock: vd("vocal").checked, seed: presetGetSeed(vd("seed"), vd("random")),
      style: vd("style").value };
  }

  // 書かれている項目だけ反映する(知らない項目は無視)。プロンプトは空でなければ置き換える。作り方を先に合わせ、欄の出し入れは render が追従する
  function applyPresetValues(v) {
    const skipped = [];
    if ([...document.querySelectorAll("#vd-modes button")].some((b) => b.dataset.mode === v.mode)) setMode(v.mode);
    if (typeof v.prompt === "string" && v.prompt.trim()) presetSet(vd("prompt"), v.prompt);
    const fits = /^\d{3,4}x\d{3,4}$/.test(v.resolution || "");      // 制作案の大きさ(一覧に無い)で保存したプリセットも戻せるように
    if ("resolution" in v && !(fits && pickRes(v.resolution))) skipped.push(t("解像度"));
    if (Number.isFinite(v.seconds)) presetSet(vd("secs"), v.seconds);
    if ("match_audio" in v) presetSet(vd("match"), v.match_audio);
    if ("vocal_lock" in v) presetSet(vd("vocal"), v.vocal_lock);
    if ("seed" in v) presetSetSeed(vd("seed"), vd("random"), v.seed);
    if ("style" in v && !presetSet(vd("style"), v.style || "none")) skipped.push(t("画風"));
    return skipped;
  }
  wireStyleNote(vd("style"), vd("style-note"));
  wirePresets({ tab: "video", box: $("vd-presets"), get: getPresetValues, apply: applyPresetValues });

  tracker.resume();
  render();
})();
