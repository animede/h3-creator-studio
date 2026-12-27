// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 予想時間の 1 行(生成ボタンの上)。数字と根拠は /api/estimate(studio/estimate.py)が決め、ここは言葉にするだけ。

// 秒 → 「1 分 20 秒」。切りのよい刻み(1 分未満は 5 秒、5 分未満は 10 秒、20 分未満は 30 秒、それ以上は 1 分)に丸める
function etaStep(s) { return s < 60 ? 5 : s < 300 ? 10 : s < 1200 ? 30 : 60; }
function etaText(s) {
  const m = Math.floor(s / 60), r = s % 60;
  return !m ? t("{s} 秒", { s: r }) : r ? t("{m} 分 {s} 秒", { m, s: r }) : t("{m} 分", { m });
}
// 幅を外側に丸める(短く言いすぎない)。同じ値になったら 1 つだけ
function etaRange(low, high) {
  const a = Math.max(etaStep(low), Math.floor(low / etaStep(low)) * etaStep(low));
  const b = Math.max(a, Math.ceil(high / etaStep(high)) * etaStep(high));
  return a === b ? etaText(a) : t("{a}〜{b}", { a: etaText(a), b: etaText(b) });
}

const ETA_BASIS = { own: () => t("この PC の記録から"), own_scaled: () => t("この PC の記録から"), gpu: () => t("同じ GPU の実測から"), similar: () => t("近い GPU の実測から") };

function etaLine(e) {
  if (e && e.warning) return e.warning;      // この GPU では大きすぎる(生成しても断られる)。文はサーバが画面の言語で返す
  if (!e || e.basis === "none" || !ETA_BASIS[e.basis]) return t("予想時間: まだ分かりません。1 本作ると、次から予想できます");
  const line = t("予想時間: 約 {range}({basis})", { range: etaRange(e.low, e.high), basis: ETA_BASIS[e.basis]() });
  return e.loaded ? line : line + t("。いまは読み込みから始まるので、さらに 1 分ほど");
}

// box に 1 行を出し続ける。params() は /api/estimate に送る値か null(出さない)。戻り値の関数を、欄が変わるたびに呼ぶ(同じ値なら読みに行かない)。
// force = true は、値が同じでも読み直す(1 本できて記録が増えた・エンジンの状態が変わった)
function wireEta(box, params) {
  let sent = "", seq = 0, timer = null;
  async function load(body, n) {
    try {
      const r = await fetch("/api/estimate", { method: "POST", headers: langHeaders({ "Content-Type": "application/json" }), body });
      if (!r.ok) throw new Error(r.statusText);
      const e = await r.json();
      if (n !== seq) return;           // 待っている間に欄が変わった
      box.textContent = etaLine(e);
      box.hidden = false;
    } catch (e) {
      if (n === seq) { box.hidden = true; sent = ""; }      // 読めないときは出さない(生成はできる)。次に呼ばれたら読み直す
    }
  }
  return (force = false) => {
    const p = params(), body = p ? JSON.stringify(p) : "";
    if (body === sent && !force) return;
    sent = body;
    seq++;
    clearTimeout(timer);
    if (!body) { box.hidden = true; return; }
    const n = seq;
    timer = setTimeout(() => load(body, n), 200);
  };
}
