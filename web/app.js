// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 管理役の画面: メモリ計・エンジンの状態表示(折りたたみ可)。タブ・生成物・ギャラリーは gallery.js / image.js。
const STATE_LABEL = { stopped: t("停止"), starting: t("起動中"), ready: t("準備完了"), unloaded: t("退避中"), stopping: t("停止中"), error: t("エラー") };
const LANE_LABEL = { h3: "H3", h3image: "H3-Image", ace: "ACE", cpu: "CPU" };      // レーン(エンジン)の短い名前
const rows = {};          // エンジン名 -> {el, parts}
const openLogs = new Set();
let timer = null;
let partsCollapsed = false;       // エンジンパネルの折りたたみ(利用者が触るまでは自動)
let partsTouched = false;
let lastStatus = null;
let doneCounter = null;           // 終わったジョブの数。変わったら、自分が追っていないジョブ(API や別のブラウザ)も含めて一覧を読み直す
let actError = null;              // 画面の操作(起動・停止・準備・LLM の停止)が POST の段階で断られたときの失敗 {error, at, opId}。/api/status の operation に
                                  // 新しい操作(別の id)が出るか ACT_ERROR_MS 経つまで、operation の行より優先して出す(2 秒おきの描き直しで消えないように)
const ACT_ERROR_MS = 10000;

const $ = (id) => document.getElementById(id);
const gib = (mib) => (mib / 1024).toFixed(1);

function setGauge(id, used, total, usedText) {
  const g = $(id);
  const pct = total ? Math.min(100, (used / total) * 100) : 0;
  const bar = g.querySelector(".bar i");
  bar.style.width = pct + "%";
  bar.classList.toggle("hi", pct >= 90);
  g.querySelector(".g-num").textContent = usedText;
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

async function post(url) {
  const r = await fetch(url, { method: "POST", headers: langHeaders() });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  return r.json();
}

// H3 の構成・画の傾向・仕上がり(/api/h3/settings。docs/SPEC.md「H3 の構成と仕上がり」)。info.available が false の PC(総 VRAM 28GiB 未満・ライト版)は
// どれも出さない。ただし 28GiB 未満のフル版で動画の重みが入っていれば select が true で、動画のモデル(int8 / 4bit)の選択だけを出す。
// finish_choices は、標準の構成で動くとき(= 高速・標準の仕上がりを選べる)
const H3SET = {
  info: null, subs: [],
  onChange(fn) { this.subs.push(fn); },
  set(info) { this.info = info; this.subs.forEach((fn) => { try { fn(info); } catch (e) { console.error(e); } }); },
  async load() {
    try {
      const r = await fetch("/api/h3/settings", { headers: langHeaders() });
      if (r.ok) this.set(await r.json());
    } catch (e) { /* 読めなければ、いまのまま */ }
  },
};

// 仕上がり(標準 / 高速)の欄を、標準の構成のときだけ出す。欄が出ていなければ標準を送る(最高画質のときはサーバが使わない)。送る値を返す関数を返す
function wireFinish(fld, select, extra) {
  // extra: 画面側の追加の条件(参照画像が無いショート動画では効かないので隠す)。戻り値の関数の .apply で出し入れを更新できる
  const apply = () => { fld.hidden = !(H3SET.info && H3SET.info.finish_choices && (!extra || extra())); };
  H3SET.onChange(apply);
  apply();
  const value = () => (fld.hidden ? "standard" : select.value);
  value.apply = apply;
  return value;
}

// 構成の名前と説明(エンジンの欄の箱に、選んでいる構成の説明を出す。サーバの choices の label / note は、サーバが言語に合わせて返す)
function h3ConfigLabel(key, small) {
  if (small && key === "best") return t("今までどおり(int8)");      // 28GiB 未満のフル版(select)での名前
  return { light: t("軽くて速い(4bit)"), standard: t("標準の構成"), high48: t("高画質(48GB)"), best_fast: t("最高画質(高速)"), best: t("最高画質") }[key] || key;
}

function h3ConfigDesc(key, small) {
  if (small && key === "best") return t("これまでのモデルです。");
  return {
    light: t("4bit の小さいモデルで動かします。1 場面の生成が短くなり、使う VRAM も減ります。画の細部は int8 と変わります。画像と音楽のエンジンは変わりません"),
    standard: t("標準の構成: 4bit のモデルを常駐させて速く動かします(32GB のカードでも動きます)"),
    high48: t("刈り込み版の 8bit の MV 用モデルを GPU に載せたままにします(VRAM 48GB 以上)。MV・ショート動画・参照からの動画で、顔が標準の構成より参照に近くなります。文章からの動画は標準の構成と同じです"),
    best_fast: t("最高画質と同じ重みを GPU に載せたままにします(VRAM 80GB 以上)。MV の 1 場面が約 45% 短くなります。画は最高画質と細部が少し変わります(顔の似かたは同じ)。文章からの動画はあまり速くなりません"),
    best: t("これまでの構成です。"),
  }[key] || "";
}

// 構成の選択肢を、サーバの choices([{key, label, available, note}])から作る(使えないものは disabled、title に理由。いま選んでいるものは、使えなくなっていても残す)
function fillH3Choices(b, info, current) {
  const choices = (info.choices && info.choices.length) ? info.choices
    : ["standard", "high48", "best_fast", "best"].map((key) => ({ key, label: h3ConfigLabel(key), available: key === "standard" || key === "best", note: "" }));
  const sig = JSON.stringify([choices, current]);
  if (b.cfgSig === sig) return;
  b.cfgSig = sig;
  b.cfg.replaceChildren(...choices.map((c) => {
    const o = new Option(c.label, c.key);
    o.disabled = !c.available && c.key !== current;
    o.title = c.note || "";
    return o;
  }));
}

// 作成の画面の 1 行: いまの H3 の構成・画の傾向と、変える場所(構成は作品ごとではなく、エンジンの欄で全体に選ぶ。仕上がりの欄は参照モード × 標準の構成のときだけ)
function wireH3Line(span) {
  const apply = () => {
    const i = H3SET.info;
    const two = !!(i && i.select && (i.choices || []).filter((c) => c.available).length > 1);      // 28GiB 未満のフル版: 両方入っていて切り替えられるときだけ
    span.hidden = !(i && (i.available || two));
    if (span.hidden) return;
    if (two) {
      span.textContent = t("動画のモデル: {config}(エンジンの欄の MiniMax-H3 の行で変えます)", { config: h3ConfigLabel(i.config, true) });
      return;
    }
    const config = h3ConfigLabel(i.config);
    const look = i.look_applies === false ? t("画の傾向は効きません") : i.look === "crisp" ? t("くっきり") : i.look === "soft" ? t("やわらか") : t("書いた LoRA");
    span.textContent = t("動画の H3: {config}・{look}(構成と画の傾向は、エンジンの欄の MiniMax-H3 の行で変えます)", { config, look });
  };
  H3SET.onChange(apply);
  apply();
}

// エンジンの欄の H3 の行の下: 構成(標準の構成 / 高画質(48GB)/ 最高画質(高速)/ 最高画質)と画の傾向(くっきり / やわらか)。変えると保存し、H3 が載っていれば止める(次の生成で読み直す)
function buildH3Box() {
  const b = { box: el("div", "h3box"), cfg: el("select"), look: el("select"), desc: el("span", "h3note"), note: el("span", "h3note"), missing: el("div", "h3note h3missing"), err: el("span", "storeerr") };
  b.box.hidden = true;
  for (const [v, ja] of [["crisp", t("くっきり")], ["soft", t("やわらか")]]) b.look.append(new Option(ja, v));
  b.look.title = t("画の傾向: 参照モード(MV・ショート・動画の参照)の turbo LoRA を替えます。どの仕上がりにも効きますが、文章から動画は常に 4step です");
  const lab = (text, sel) => { const l = el("label", "h3sel", text + " "); l.append(sel); return l; };
  b.cfgLab = lab(t("H3 の構成"), b.cfg);
  b.lookLab = lab(t("画の傾向"), b.look);
  b.box.append(b.cfgLab, b.lookLab, b.desc, b.note, b.missing, b.err);
  const save = async (which) => {
    // 触った欄だけ送る(両方送ると、未設定の構成が「いまの実効値」で書かれて固定され、あとで 4bit を入れても標準の構成に上がらない)
    b.cfg.disabled = b.look.disabled = true;
    b.err.textContent = "";
    try {
      const r = await fetch("/api/h3/settings", { method: "PUT", headers: langHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(which === "look" ? { look: b.look.value } : { config: b.cfg.value }) });
      const js = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(js.detail || r.statusText);
      b.saved = js.restarting ? t("保存しました。H3 を止めました(次の生成で、新しい設定で起動し直します)") : t("保存しました。次に H3 を起動するときから効きます");
      b.savedState = js.state;          // H3 の状態が変わったら(起動し直した)、この知らせは消す
      H3SET.set(js);
    } catch (e) {
      b.err.textContent = t("失敗: {error}", { error: e.message || e });
      b.saved = "";
      renderH3Box(b);      // 選択を、いまの設定に戻す
    }
    b.cfg.disabled = b.look.disabled = false;
  };
  b.cfg.onchange = () => save("config");
  b.look.onchange = () => save("look");
  H3SET.onChange(() => renderH3Box(b));
  return b;
}

function renderH3Box(b) {
  const i = H3SET.info;
  const small = !!(i && i.select);             // 28GiB 未満のフル版: 動画のモデルだけ(画の傾向は出さない)
  b.box.hidden = !(i && (i.available || small));
  if (b.box.hidden) return;
  b.lookLab.hidden = small;
  if (b.saved && b.savedState !== undefined && i.state !== b.savedState) b.saved = "";      // 起動し直したので「保存しました…」は役目を終えた
  const current = i.saved.config || i.config;
  fillH3Choices(b, i, current);
  b.cfg.value = current;
  b.desc.textContent = h3ConfigDesc(current, small);       // 選んでいる構成の説明
  b.look.value = i.saved.look;
  const manual = Object.keys(i.manual || {});
  const lines = [];
  if (manual.length && small) lines.push(t("studio.local.toml の [components.h3.env] に {keys} が書かれているので、その値が勝ちます(いまは {config} で動きます)",
    { keys: manual.join(" / "), config: h3ConfigLabel(i.config, true) }));
  else if (manual.length) lines.push(t("studio.local.toml の [components.h3.env] に {keys} が書かれているので、その値が勝ちます(いまは {config}・{look} で動きます)",
    { keys: manual.join(" / "), config: h3ConfigLabel(i.config), look: i.look === "crisp" ? t("くっきり") : i.look === "soft" ? t("やわらか") : t("書いた LoRA") }));
  if (i.warning) lines.push(i.warning);
  if (i.budget_warning) lines.push(i.budget_warning);
  if (i.look_applies === false && !small) lines.push(t("この最高画質の構成(占有モードで総 VRAM 40GB 以上、または共有の利用枠 48GiB 以上の級)は turbo LoRA を使わず 30 ステップで回るので、画の傾向は効きません"));
  if (i.size_cap) lines.push(t("標準の構成の動画の大きさは「画素 × 秒」{n} 万まで(1344×768 で 15 秒)。超える組は、設定で最高画質に切り替えれば作れます", { n: Math.round(i.size_cap / 1e4) }));
  if (b.saved) lines.push(b.saved);
  b.note.textContent = lines.join(" / ");
  // 重みが足りなくて選べない構成だけ、理由を 1 行ずつ(VRAM が足りない構成は出さない。disabled の選択肢の title では読みにくいため)
  b.missing.replaceChildren(...(i.choices || []).filter((c) => !c.available && c.reason === "weights").map((c) => el("div", "h3note h3missing", `${c.label}: ${c.note}`)));
  b.box.classList.toggle("warn", !!(i.warning || i.budget_warning));
}

function buildRow(name, c) {
  const row = el("div", "row");
  const parts = {
    label: el("span", "label", c.label), badge: el("span", "badge"), tag: el("span", "tag", "GPU"),
    ext: el("span", "tag ext", t("外部")), port: el("span", "meta"), rss: el("span", "meta"),
    btns: el("span", "btns"), log: el("pre", "log"), store: buildStoreBox(name), h3: name === "h3" ? buildH3Box() : null,
  };
  parts.log.hidden = true;
  const mk = (text, fn) => { const b = el("button", "", text); b.onclick = fn; parts.btns.append(b); return b; };
  parts.bStart = mk(t("起動"), () => act(name, "start"));
  parts.bStop = mk(LANG === "en" ? "Stop" : "停止", () => act(name, "stop"));      // i18n-skip 状態の「停止」(Stopped)と同じ鍵になるので、ボタンだけ別に
  parts.bEnsure = mk(t("準備"), () => act(name, "ensure"));
  mk(t("ログ"), async () => {
    if (openLogs.has(name)) { openLogs.delete(name); parts.log.hidden = true; }
    else { openLogs.add(name); parts.log.hidden = false; await refreshLog(name); }
  });
  row.append(parts.label, parts.badge, parts.tag, parts.ext, parts.port, parts.rss, parts.btns, parts.store.box, ...(parts.h3 ? [parts.h3.box] : []), parts.log);
  $("rows").append(row);
  rows[name] = parts;
}

// 重みの置き場所(外付け SSD。web/storage.js)の、エンジンの行の下の欄: 外付けがつながっていない・作業場へ写している・内蔵に入れ直している、の文と、
// 「もう一度確かめる」「ローカルに入れ直す」(つながっていないときだけ)。押されたのが断られたら、その理由も
function buildStoreBox(name) {
  const sb = { box: el("div", "storebox"), msg: el("span", "storemsg"), btns: el("span", "storebtns"), err: el("span", "storeerr") };
  sb.box.hidden = true;
  sb.bCheck = el("button", "mini", t("もう一度確かめる"));
  sb.bCheck.type = "button";
  sb.bCheck.title = t("外付けの SSD をつなぎ直したあとに押します");
  sb.bCheck.onclick = () => STORAGE.check(name);
  sb.bLocal = el("button", "mini", t("ローカルに入れ直す"));
  sb.bLocal.type = "button";
  sb.bLocal.title = t("このエンジンの重みを、内蔵の SSD に取り直します(確かめてから始めます)");
  sb.bLocal.onclick = () => STORAGE.relocalize(name, sb.label || name);
  sb.btns.append(sb.bCheck, sb.bLocal);
  sb.box.append(sb.msg, sb.btns, sb.err);
  return sb;
}

function renderStoreBox(sb, label, v) {
  sb.label = label;
  sb.box.hidden = !v;
  if (!v) return;
  sb.box.className = "storebox " + v.kind;
  sb.msg.textContent = v.text;
  sb.msg.hidden = !v.text;
  sb.btns.hidden = !v.buttons;
  const info = STORAGE.info;
  sb.bCheck.disabled = STORAGE.checking;
  sb.bLocal.disabled = STORAGE.checking || !!(info && info.relocalizing);
  sb.err.textContent = v.err ? t("失敗: {error}", { error: v.err }) : "";
  sb.err.hidden = !v.err;
}

// エンジンの欄の上の 1 行「重みの置き場所: 外付け …(作業場 …GB)」とつながりの札。外付けを使っていないときは出さない
function renderStorage(s) {
  const v = STORAGE.lineView();
  $("storage").hidden = !v;
  if (v) {
    $("storage-text").textContent = v.text;
    $("storage-text").title = v.title;
    $("storage-conn").hidden = !v.external;
    $("storage-conn").textContent = v.connected ? t("つながっています") : t("つながっていません");
    $("storage-conn").className = "badge " + (v.connected ? "ready" : "error");
    $("storage-err").textContent = v.error ? t("失敗: {error}", { error: v.error }) : "";
    $("storage-err").hidden = !v.error;
  }
  for (const [name, c] of Object.entries(s.components || {})) if (rows[name]) renderStoreBox(rows[name].store, c.label, STORAGE.rowView(name, c.storage));
  if (llmRow && s.llm) renderStoreBox(llmRow.store, t("同梱 LLM"), STORAGE.rowView("llm", s.llm.storage));
}

// POST が断られた(409 など)か通信に失敗した: 操作(operation)は作られていないので、いまの operation の id を覚えて、それが変わるまで失敗を出し続ける
function failAct(e) {
  const op = lastStatus ? lastStatus.operation : null;
  actError = { error: String(e.message || e), at: Date.now(), opId: op ? op.id : null };
  showOp(op);
}

async function act(name, action) {
  try { await post(`/api/components/${name}/${action}`); } catch (e) { failAct(e); }
  poll();
}

async function refreshLog(name) {
  const r = await fetch(`/api/components/${name}/log?lines=100`, { headers: langHeaders() }).then((x) => x.json());
  const pre = rows[name].log;
  const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 8;
  pre.textContent = r.log || t("(ログはまだありません)");
  if (atEnd) pre.scrollTop = pre.scrollHeight;
}

function showOp(op) {
  if (actError && (Date.now() - actError.at > ACT_ERROR_MS || (op ? op.id : null) !== actError.opId)) actError = null;   // 新しい操作が始まったか、時間が経った
  if (actError) op = { steps: [], error: actError.error };      // 画面の操作の失敗を、operation の行より優先して出す
  const line = $("opline");
  line.replaceChildren();
  line.classList.toggle("err", !!(op && op.error));
  if (!op) return;
  const last = op.steps.length ? op.steps[op.steps.length - 1].msg : "";
  line.append(document.createTextNode(op.error ? t("失敗: {error}", { error: op.error }) : last));
  if (op.error && op.log_tail) line.append(el("pre", "", op.log_tail));
}

// 状態バーの 2 行目: レーンごとの実行中のジョブ(種類と進み)と順番待ちの数。share のときは、GPU に載っているエンジンと利用枠も出す
function renderLanes(s) {
  const share = s.gpu_mode === "share";
  const items = [el("span", "lane", share ? t("GPU: 共有(複数のエンジンを同時に載せる)") : t("GPU: エンジン 1 つずつ"))];
  for (const [name, l] of Object.entries(s.lanes || {})) {
    const jobs = l.running_jobs || [];
    if (!jobs.length && !l.queued) continue;
    const parts = jobs.map((j) => j.kind.split(".").pop() + " " + (j.status === "running" ? Math.round((j.progress || 0) * 100) + "%" : t("準備中")));
    if (l.queued) parts.push(t("待ち {n}", { n: l.queued }));
    items.push(el("span", "lane run", `${LANE_LABEL[name] || name}: ${parts.join(" / ")}`));
  }
  if (share) for (const r of s.residents || []) items.push(el("span", "lane res" + (r.busy ? " busy" : ""), (r.busy ? t("{name} 利用枠 {gib} GiB(仕事中)", { name: LANE_LABEL[r.name] || r.name, gib: gib(r.budget_mib) }) : t("{name} 利用枠 {gib} GiB", { name: LANE_LABEL[r.name] || r.name, gib: gib(r.budget_mib) }))));
  $("lanes").replaceChildren(...items);
}

// MV・ショート動画の画質の既定を GPU の総 VRAM(MiB)から決める。6〜8GB の GPU で高速(768×448)を選ぶと共有メモリへ退避して遅くなる
// (RTX 4060 8GB の実機で 768×448 の参照モードが 1 シーン 4〜5 分、退避 1.6GB)ので、10GB 未満は低 VRAM(512×288 など)にする。
// 話者の試聴: /api/tts/preview の WAV(定型文、保存しない)を鳴らす。button を押している間は無効にし、結果の文を note に出す。
// 同じ WAV を続けて頼まないよう、直前の style_id と話速の分だけ覚える。
let previewVoiceCache = { key: null, url: null };
async function previewVoice(styleId, speed, button, note) {
  if (!styleId) { if (note) note.textContent = t("話者を選んでください"); return; }
  const key = `${styleId}:${speed}`;
  button.disabled = true;
  try {
    if (previewVoiceCache.key !== key) {
      if (note) note.textContent = t("試聴の声を作っています…");
      const r = await fetch("/api/tts/preview", { method: "POST", headers: langHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ style_id: +styleId, speed: +speed }) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
      if (previewVoiceCache.url) URL.revokeObjectURL(previewVoiceCache.url);
      previewVoiceCache = { key, url: URL.createObjectURL(await r.blob()) };
    }
    if (note) note.textContent = "";
    await new Audio(previewVoiceCache.url).play();
  } catch (e) {
    if (note) note.textContent = t("試聴できません: {err}", { err: e.message || e });
  } finally {
    button.disabled = false;
  }
}

// MV・ショート動画を始める。参照人物画像に顔が無いと管理役が 409 で断るので、確認して(人物の画像なら)face_check を外して送り直す。
async function createWithFaceGate(path, body) {
  try {
    return await apiJson(path, "POST", body);
  } catch (e) {
    if (e.status !== 409 || !/顔|face/i.test(String(e.message))) throw e;
    if (!window.confirm(t("参照人物画像に顔が検出できませんでした(アニメ調や後ろ姿では検出できないことがあります)。この画像を人物として使って続けますか?"))) {
      throw new Error(t("取りやめました"));
    }
    return apiJson(path, "POST", { ...body, face_check: false });
  }
}

function qualityForVram(totalMib) {
  if (!totalMib) return "fast";
  if (totalMib >= 16 * 1024) return "standard";
  return totalMib < 10 * 1024 ? "low" : "fast";
}

function render(s) {
  const gpu = s.gpu;
  if (gpu) setGauge("g-vram", gpu.used_mib, gpu.total_mib, `${gib(gpu.used_mib)} / ${gib(gpu.total_mib)} GiB`);
  else setGauge("g-vram", 0, 0, t("GPU なし"));
  // GPU が 2 枚以上ある PC: 管理役が数えている(エンジンを寄せている)GPU を小さく出す
  const multi = !!(gpu && gpu.count > 1);
  $("g-gpu").hidden = !multi;
  if (multi) $("g-gpu").textContent = t("使用 GPU: {index} {name}", { index: gpu.index, name: gpu.name });
  $("g-shared").hidden = s.shared_gpu_mib == null;
  if (s.shared_gpu_mib != null) {      // Windows の共有 GPU メモリ。上限はサーバが知っていればそれ(ふつう CPU メモリの半分)、無ければ 4GiB で目安にする
    const total = s.shared_gpu_total_mib || 4096;
    setGauge("g-shared", s.shared_gpu_mib, total, `${gib(s.shared_gpu_mib)} / ${gib(total)} GiB`);
  }
  if (s.ram) setGauge("g-ram", s.ram.used_mib, s.ram.total_mib, `${gib(s.ram.used_mib)} / ${gib(s.ram.total_mib)} GiB`);
  const w = $("warning");
  w.hidden = !s.warning;
  w.textContent = s.warning || "";
  renderLanes(s);

  for (const [name, c] of Object.entries(s.components)) {
    if (!rows[name]) buildRow(name, c);
    const r = rows[name];
    r.badge.textContent = STATE_LABEL[c.state] || c.state;
    r.badge.className = "badge " + c.state;
    if (name === "h3" && r.h3state !== c.state) { r.h3state = c.state; H3SET.load(); }      // 起動・停止のあと、4bit の有無や効いている値を読み直す
    r.tag.hidden = !c.gpu_resident;
    r.tag.textContent = c.budget_mib ? `GPU ${gib(c.budget_mib)} GiB` : "GPU";      // share のときは利用枠つき
    r.ext.hidden = !c.external;
    r.port.textContent = `:${c.port}`;
    r.rss.textContent = c.rss_mib != null ? `RSS ${gib(c.rss_mib)} GiB` : "";
    r.rss.title = c.error || "";
    const running = ["starting", "ready", "unloaded"].includes(c.state);
    r.bStart.disabled = s.busy || running;
    r.bStop.disabled = s.busy || c.state === "stopped" || c.external || c.busy;       // 仕事中のエンジンは止めない
    r.bEnsure.disabled = s.busy;
    if (openLogs.has(name)) refreshLog(name);
  }
  if (s.llm) renderLlm(s.llm);
  renderStorage(s);
  showOp(s.operation);
  updateParts(s);
}

// 同梱 LLM(llama-server)の行: 状態(停止 / 起動中 / GPU で準備完了 / CPU で準備完了)・RAM・停止ボタン。止めても、次に LLM を使うときに起動し直す
const LLM_STATE = { stopped: t("停止"), starting: t("起動中"), "ready-gpu": t("準備完了(GPU)"), "ready-cpu": t("準備完了(CPU)") };
// LLM の初回の取得(llama-server・モデル・投影ファイル)の進み具合。黙って数 GB 取得していて、止まったように見えた(2026-11-28)
const LLM_DOWNLOAD = { binary: t("LLM の実行ファイル(llama-server)"), model: t("LLM のモデル(Gemma 4 E4B、約 4.4GB)"),
  mmproj: t("画像・音声を読む投影ファイル(約 0.56GB)") };
function llmDownloadText(d) {
  const what = LLM_DOWNLOAD[d.what] || d.what;
  const gb = (b) => (b / 1e9).toFixed(2);
  return d.total ? t("{what}をダウンロードしています(初回だけ): {done} / {total} GB({pct}%)", { what, done: gb(d.done), total: gb(d.total), pct: Math.floor(d.done * 100 / d.total) })
    : t("{what}をダウンロードしています(初回だけ): {done} GB", { what, done: gb(d.done) });
}
let llmRow = null;
function renderLlm(l) {
  if (!llmRow) {
    const row = el("div", "row");
    llmRow = { label: el("span", "label", t("同梱 LLM")), badge: el("span", "badge"), ext: el("span", "tag ext", t("外部")),
      res: el("span", "tag", t("GPU に常駐")), port: el("span", "meta"), rss: el("span", "meta"), dl: el("span", "meta"), btns: el("span", "btns"), store: buildStoreBox("llm") };
    llmRow.res.title = t("起動時に GPU へ載せて置いたままにしています([llm] resident)。エンジンには残りの VRAM だけを渡します");
    llmRow.bStop = el("button", "", LANG === "en" ? "Stop" : "停止");      // i18n-skip エンジンの行と同じ(状態の「停止」と鍵を分ける)
    llmRow.bStop.title = t("止めても、次に LLM を使うときに自動で起動し直します");
    llmRow.bStop.onclick = async () => {
      try { await post("/api/llm/stop"); } catch (e) { failAct(e); }
      poll();
    };
    llmRow.btns.append(llmRow.bStop);
    llmRow.model = buildLlmModelBox();
    row.append(llmRow.label, llmRow.badge, llmRow.ext, llmRow.res, llmRow.port, llmRow.rss, llmRow.dl, llmRow.btns, llmRow.store.box, llmRow.model.box);
    $("rows").append(row);
  }
  renderLlmModelBox(llmRow.model, l);
  const state = l.state || "stopped";
  llmRow.badge.textContent = l.download ? t("ダウンロード中") : LLM_STATE[state] || state;
  llmRow.badge.className = "badge " + (l.download ? "starting" : state.startsWith("ready") ? "ready" : state);
  llmRow.dl.textContent = l.download ? llmDownloadText(l.download) : "";
  llmRow.ext.hidden = !l.external;
  llmRow.res.hidden = !l.resident;
  if (l.resident) llmRow.res.textContent = t("GPU に常駐") + (l.resident_mib ? ` ${gib(l.resident_mib)} GiB` : "");
  llmRow.port.textContent = l.port ? `:${l.port}` : "";
  llmRow.rss.textContent = l.rss_mib != null ? `RSS ${gib(l.rss_mib)} GiB` : "";
  llmRow.rss.title = l.error || "";
  llmRow.bStop.disabled = !l.can_stop || state === "stopped" || state === "starting" || l.in_use > 0;
}

// 同梱 LLM の行の下: モデル(E4B / 12B / 26B A4B)。スタジオ(プロンプト強化など)と制作エージェントが共有する 1 つ。
// 替えると [llm] model を書き、動いていれば止める(次に使うとき新しいモデルで起動する)。重みの無いモデルは選べない(理由を title に)
function buildLlmModelBox() {
  const m = { box: el("div", "h3box"), sel: el("select"), note: el("span", "h3note"), err: el("span", "storeerr"), data: null, loading: false, saving: false };
  m.box.hidden = true;
  m.sel.title = t("スタジオのプロンプト強化・作詞・読み取りと、制作エージェントが共有します。替えると読み込み直しに数十秒かかります");
  const lab = el("label", "h3sel", t("モデル") + " ");
  lab.append(m.sel);
  m.box.append(lab, m.note, m.err);
  m.sel.onchange = async () => {
    m.saving = m.sel.disabled = true;
    m.err.textContent = "";
    try {
      const r = await fetch("/api/llm/model", { method: "PUT", headers: langHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ key: m.sel.value }) });
      const js = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(js.detail || r.statusText);
      m.data = js;
    } catch (e) {
      m.err.textContent = t("失敗: {error}", { error: e.message || e });
    }
    fillLlmModels(m);       // 失敗したら、いまのモデルに戻す
    m.saving = m.sel.disabled = false;
    poll();
  };
  return m;
}

async function loadLlmModels(m) {
  if (m.loading) return;
  m.loading = true;
  try {
    const r = await fetch("/api/llm/models", { headers: langHeaders() });
    if (r.ok) { m.data = await r.json(); fillLlmModels(m); }
  } catch (e) { /* 読めなければ、いまのまま */ }
  m.loading = false;
}

function fillLlmModels(m) {
  const d = m.data;
  if (!d) return;
  m.sel.replaceChildren(...d.choices.map((c) => {
    const o = new Option(c.label, c.key);
    o.disabled = !c.available && c.key !== d.selected;
    o.title = c.note || "";
    return o;
  }));
  m.sel.value = d.selected;
  m.note.textContent = d.agent ? t("制作エージェントは登録した API「{name}」を使っています(エージェントの画面で替えます)", { name: d.agent }) : "";
}

function renderLlmModelBox(m, l) {
  m.box.hidden = !!l.external;       // 外部の llama-server はスタジオがモデルを替えられない
  if (m.box.hidden) return;
  if (!m.data || (l.model && l.model !== m.data.selected)) loadLlmModels(m);      // 初回と、エージェントの画面で替えられたとき
  const busy = l.state === "starting" || l.in_use > 0;
  if (!m.sel.matches(":focus")) m.sel.disabled = busy || m.saving;      // 切り替えの答えを待つ間は、定期の更新で選べるように戻さない
  m.sel.title = busy ? t("同梱 LLM が使用中か起動中なので、いまは替えられません")
    : t("スタジオのプロンプト強化・作詞・読み取りと、制作エージェントが共有します。替えると読み込み直しに数十秒かかります");
}

// エンジンパネル: 準備が整ったら自動で畳み、見出しに 1 行で状況を出す(利用者が開閉したら以後は自動にしない)
function summarize(s) {
  const comps = Object.values(s.components);
  const res = comps.filter((c) => c.gpu_resident);       // share では複数載っている
  const op = s.operation && !s.operation.done ? s.operation : null;
  let text = res.length ? `GPU: ${res.map((c) => `${c.label}(${STATE_LABEL[c.state] || c.state})`).join(t("、"))}` : t("GPU: 空き");
  const starting = comps.find((c) => c.state === "starting" || c.state === "stopping");
  if (op && op.steps.length) text += " - " + op.steps[op.steps.length - 1].msg;
  else if (starting) text += ` - ${starting.label}: ${STATE_LABEL[starting.state]}`;
  if (s.llm && s.llm.download) text += " - " + llmDownloadText(s.llm.download);      // 畳んでいても見えるように
  const store = STORAGE.summary(s);       // 外付けの SSD がつながっていない・内蔵に入れ直している(つながっていなくて使えないエンジンがあれば赤くして、欄を開く)
  if (store) text += " - " + store.text;
  return { text, error: !!(s.operation && s.operation.error) || comps.some((c) => c.state === "error") || !!(store && store.error) };
}

function updateParts(s) {
  lastStatus = s;
  if (s.version) $("app-version").textContent = "v" + s.version;      // 版(問題の報告のときに分かるように)
  const sum = summarize(s);
  $("parts-summary").textContent = sum.text;
  $("parts-summary").classList.toggle("err", sum.error);
  if (!partsTouched) partsCollapsed = !sum.error && Object.values(s.components).some((c) => c.state === "ready");
  $("parts-body").hidden = partsCollapsed;
  $("parts-head").setAttribute("aria-expanded", String(!partsCollapsed));
  $("parts-head").querySelector(".caret").textContent = partsCollapsed ? "▸" : "▾";
}

function toggleParts() {
  partsTouched = true;
  partsCollapsed = !partsCollapsed;
  if (lastStatus) { updateParts(lastStatus); STORAGE.tick(lastStatus, !partsCollapsed); }
}
$("parts-head").addEventListener("click", toggleParts);
$("parts-head").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleParts(); } });

async function poll() {
  clearTimeout(timer);
  let busy = false;
  try {
    const s = await fetch("/api/status", { headers: langHeaders() }).then((r) => r.json());
    render(s);
    if (s.edition && s.edition.app_name && document.title !== s.edition.app_name) {   // 版(ライト版なら「… Lite」)
      document.title = s.edition.app_name;
      $("brand-edition").textContent = s.edition.name === "lite" ? " Lite" : "";
    }
    if (s.edition && s.edition.engines && s.edition.engines.image === "sdcpp") {       // 画像が FLUX 3 のとき、強化の説明は H3-Image の公式ルールではない
      const enh = $("im-enh");
      const tip = t("FLUX 3 向けの詳しいキャプションに書き直します(管理役の LLM を使います。初回は公式のシステムプロンプトを取得します)");
      if (enh && enh.title !== tip) enh.title = tip;
    }
    {
      // 制作エージェント(components.agent)が動いていれば、右上に「制作エージェントを起動する」(新しいタブで 8710 を開く)
      const ag = (s.components || {}).agent;
      const btn = $("agent-btn");
      if (btn) {
        btn.hidden = !(ag && ["ready", "starting"].includes(ag.state));
        if (ag && ag.port) btn.href = `${location.protocol}//${location.hostname}:${ag.port}/`;
      }
    }
    STORAGE.tick(s, !partsCollapsed);       // 重みの置き場所(/api/storage)は、使っているときか欄を開いているときだけ 10 秒おき(入れ直しの間は 2 秒おき)
    busy = s.busy || Object.values(s.lanes || {}).some((l) => (l.running_jobs || []).length || l.queued);     // 仕事が走っている間は 1 秒おき
    if (s.jobs_done_counter != null) {
      if (doneCounter !== null && s.jobs_done_counter !== doneCounter) loadGallery();   // 履歴・ビューアも更新される
      doneCounter = s.jobs_done_counter;
    }
  } catch (e) {
    $("warning").hidden = false;
    $("warning").textContent = t("管理役に接続できません");
  }
  timer = setTimeout(poll, busy ? 1000 : 2000);
}

document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));   // setTab は gallery.js

// 置き場所の答えが変わった: 描き直す。確かめ終わった・入れ直しが終わったときは、エンジンの状態(/api/status)も読み直す
STORAGE.onChange((finished) => {
  if (finished) poll();
  else if (lastStatus) { renderStorage(lastStatus); updateParts(lastStatus); }
});

poll();
