// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 拡大(AI アップスケール)の共通部分: 道具の様子(GET /api/upscale/tools)・方式の導入(POST /api/upscale/tools/install)・選び(方式と倍率)の照らし合わせ・道具の欄。
// 編集タブの書き出し(edit.js)と、生成物ビューアの「拡大」(gallery.js)が使う。方式の名前・使えない理由は、サーバの答えのまま出す。
// 選んだ方式・倍率(と RelayVSR の細部の強さ)は、両方で同じ localStorage の edit-upscale({method, scale, strength})に覚える(使えなくても動く)。
const UPSCALE = (() => {
  const KEY = "edit-upscale";
  const STRENGTHS = [[0.4, t("控えめ")], [0.6, t("標準")], [0.8, t("強め")], [1, t("最大")]];      // 描き足す細部の強さの選択肢
  const POLL_MS = 2000;                 // 導入の間は、この間隔で道具の様子を読み直す
  const subs = [];                      // 道具の様子が変わったときに呼ぶもの(onChange)
  let timer = null, inflight = null;
  const api = (...a) => apiJson(...a);  // JSON の API(web/project.js。呼ぶのは読み込みが済んだあと)
  const errText = (e) => String((e && e.message) || e);

  const U = {
    tools: null,                        // GET /api/upscale/tools の答え(読めていなければ null)
    error: "",                          // 読めなかった理由
    installErr: "",                     // 導入を断られた理由(400 / 409 など。次に入れるまで出す)
    pref: { method: "auto", scale: 1 },  // 選んでいる方式・倍率(編集タブの 1 は元のまま。ビューアは 2 未満なら 2)。strength は細部の強さ(選び直したときだけ入る)
  };
  try { const s = JSON.parse(localStorage.getItem(KEY) || "null"); if (s && typeof s === "object") U.pref = { method: String(s.method || "auto"), scale: Number(s.scale) || 1, ...(typeof s.strength === "number" ? { strength: s.strength } : {}) }; } catch (e) { /* 保存できなくても動く */ }
  U.remember = () => { try { localStorage.setItem(KEY, JSON.stringify(U.pref)); } catch (e) { /* 保存できなくても動く */ } };

  U.method = (id) => ((U.tools && U.tools.methods) || []).find((m) => m.id === id) || null;
  const forKind = (m, kind) => !Array.isArray(m.kinds) || m.kinds.includes(kind || "video");      // その種類(動画・画像)に使える方式か
  // 覚えている方式。無くなった方式・その種類には使えない方式(動画専用の方式で画像を拡大するとき)なら "auto"
  U.pickMethod = (kind) => { const m = U.method(U.pref.method); return m && forKind(m, kind) ? m.id : "auto"; };
  // 描き足す細部の強さ(0〜1)。強さを選べない方式なら null。選んでいなければサーバの既定
  U.strengthOf = (id) => { const m = U.method(id); return m && typeof m.strength === "number" ? (typeof U.pref.strength === "number" ? U.pref.strength : m.strength) : null; };
  // 方式の名前(画面の言語で)。方式のレコードでも ID でもよい(道具の様子が読めていなければ ID のまま)
  U.label = (x) => {
    const m = x && typeof x === "object" ? x : U.method(x);
    return m ? (LANG === "en" && m.label_en) || m.label || m.id : String(x || "");
  };
  U.onChange = (fn) => { subs.push(fn); return () => { const i = subs.indexOf(fn); if (i >= 0) subs.splice(i, 1); }; };
  const notify = () => subs.slice().forEach((fn) => { try { fn(U); } catch (e) { console.error(e); } });

  // 選び(方式 method・倍率 scale)を、道具の答え tools と照らす(DOM に触れない)。kind は拡大するものの種類(動画・画像だけ。省けば動画と同じ)。
  // auto は tools.auto_method に解決する(使える方式が無ければ null)。その方式で選べない倍率は 1(元のまま)に戻す。
  // 戻り: { method: 使う方式の ID か null、scale、scales: その方式で選べる倍率、size: 拡大後の [幅, 高さ](元の寸法が無ければ null)、
  //        tooBig: 長辺が max_edge を超える、usable: いま使えるか、hint: 使えない理由(サーバの文) }
  U.planFor = (tools, method, scale, w, h, kind) => {
    const methods = tools && Array.isArray(tools.methods) && (!kind || kind === "video" || kind === "image") ? tools.methods.filter((m) => forKind(m, kind)) : [];      // 曲などは拡大しない
    const id = method === "auto" ? (tools && tools.auto_method) || null : method;
    const m = methods.find((x) => x.id === id) || null;
    const scales = m ? (m.scales || []).map(Number).filter((x) => x > 1) : [];
    const s = scales.includes(Number(scale)) ? Number(scale) : 1;
    const size = w > 0 && h > 0 ? [Math.round(w * s), Math.round(h * s)] : null;
    const maxEdge = Number((tools && tools.max_edge) || 0);
    return { method: m ? m.id : null, scale: s, scales, size, tooBig: !!(size && maxEdge && s > 1 && Math.max(size[0], size[1]) > maxEdge),
      usable: !!(m && m.usable), hint: (m && m.hint) || "" };
  };
  U.plan = (method, scale, w, h, kind) => U.planFor(U.tools, method, scale, w, h, kind);

  // 道具の様子を読む。読んでいる最中に呼ばれたら、その読みを待つ(重ねて読まない)。導入の間は 2 秒おきに読み直す
  U.load = () => {
    if (inflight) return inflight;
    clearTimeout(timer);
    inflight = (async () => {
      let tools = null, err = "";
      try { tools = await api("/api/upscale/tools"); } catch (e) { err = errText(e); }
      inflight = null;
      U.tools = tools && Array.isArray(tools.methods) ? tools : null;
      U.error = U.tools ? "" : t("拡大の方式を調べられませんでした: {err}", { err: err || t("答えの形が違います") });
      notify();
      if (U.tools && U.tools.installing) timer = setTimeout(U.load, POLL_MS);
    })();
    return inflight;
  };

  // 方式を入れる(setup と同じ導入を裏で始める)。RTX Video Super Resolution は NVIDIA の利用条件への同意を先に聞く(accept_license)。
  // SeedVR2 と RelayVSR は数 GB 以上を取得するので、大きさを先に確かめる
  U.install = async (x) => {
    const m = x && typeof x === "object" ? x : U.method(x) || { id: String(x || "") };
    if (!m.id) return;
    if (m.id === "rtxvsr" && !confirm(t("RTX Video Super Resolution は NVIDIA の独自ライセンスのソフトウェアです。入れると NVIDIA の利用条件に同意したことになります。\n{license_url}\n\n続けますか?", { license_url: m.license_url || "" }))) return;
    if (m.id === "seedvr2" && !confirm(t("SeedVR2 を入れます。モデル(約 3.7GB)と CUDA 版の torch などを合わせて約 7GB をダウンロードし、ディスクを約 11GB 使います。回線次第で数十分かかります。\n\n続けますか?"))) return;
    if (m.id === "relayvsr" && !confirm(t("RelayVSR を入れます。重み(約 10.2GB)と CUDA 版の torch などを合わせて約 13GB をダウンロードします。ディスクは途中で最大 約 24GB、終わると約 12GB 使います。回線次第で数十分かかります。\n\n続けますか?"))) return;
    U.installErr = "";
    clearTimeout(timer);
    try {
      const r = await api("/api/upscale/tools/install", "POST", { method: m.id, accept_license: m.id === "rtxvsr" });
      if (r && Array.isArray(r.methods)) U.tools = r;
    } catch (e) { U.installErr = errText(e); }        // 400 / 409(別の導入が走っているなど)の理由は、道具の欄に出す
    notify();
    timer = setTimeout(U.load, U.tools && U.tools.installing ? POLL_MS : 0);
  };

  // 方式の選択肢(おすすめ(自動) + その種類に使える方式)。道具の一覧が変わったときだけ作り直す(開いている選択肢を閉じない)。選んでいる値は呼ぶ側が入れる
  U.fillMethods = (sel, kind) => {
    const methods = (U.tools ? U.tools.methods : []).filter((m) => forKind(m, kind));
    const sig = JSON.stringify(methods.map((m) => [m.id, m.label, m.label_en]));
    if (sel.dataset.upSig === sig) return;
    sel.dataset.upSig = sig;
    sel.replaceChildren();
    for (const [v, label] of [["auto", t("おすすめ(自動)")], ...methods.map((m) => [m.id, U.label(m)])]) { const o = el("option", "", label); o.value = v; sel.append(o); }
  };

  // 細部の強さの欄(label の中の select)。強さを選べる方式で拡大するときだけ出す。設定の既定が選択肢に無い値なら、その値も選べるようにする
  U.renderStrength = (label, sel, plan) => {
    const v = plan.scale > 1 ? U.strengthOf(plan.method) : null;
    label.hidden = v === null;
    if (v === null) return;
    const list = STRENGTHS.some(([x]) => x === v) ? STRENGTHS : [...STRENGTHS, [v, ""]].sort((a, b) => a[0] - b[0]);
    const sig = list.map(([x]) => x).join();
    if (sel.dataset.upSig !== sig) {
      sel.dataset.upSig = sig;
      sel.replaceChildren();
      for (const [x, name] of list) { const o = el("option", "", name ? `${name} (${x})` : String(x)); o.value = String(x); sel.append(o); }
    }
    sel.value = String(v);
  };

  // 「おすすめ(自動)」で使う方式が無い理由。時間のかかる方式だけが入っているなら、それを自分で選ぶ案内(kind で選べない方式は勧めない)
  U.noAutoText = (kind) => ((U.method("seedvr2") || {}).usable ? t("「自動」は時間のかかる SeedVR2 を選びません。方式で SeedVR2 を選ぶか、Real-ESRGAN か RTX Video Super Resolution を入れてください")
    : kind !== "image" && (U.method("relayvsr") || {}).usable ? t("「自動」は時間のかかる RelayVSR を選びません。方式で RelayVSR を選ぶか、Real-ESRGAN か RTX Video Super Resolution を入れてください")
      : t("拡大の方式が入っていません。下の「入れる」で入れてください"));

  // 選んだ方式の注意書き(時間のかかる方式だけ。ほかは空)
  U.slowText = (id) => (id === "seedvr2" ? t("細部を描き足す高画質の方式です。時間がかかり(GPU によっては数十分〜数時間)、拡大の間は GPU を使うほかの生成が待ちになります")
    : id === "relayvsr" ? t("細部を描き足す、動画専用の高画質の方式です。時間がかかり(5 秒の動画で約 1〜5 分が目安)、拡大の間は GPU を使うほかの生成が待ちになります") : "");

  // 拡大したものの印の文: 「×2 Real-ESRGAN(アニメ向け)」。細部の強さがあれば添える
  U.tagText = (up) => `×${up.scale} ${U.label(up.method)}` + (typeof up.strength === "number" ? `  ${t("強さ {n}", { n: up.strength })}` : "");

  // 道具の欄(box。.msg): 入っていない方式ごとに「{名前}: {理由}」と「入れる」(入れられるものだけ)。導入中はその進み、導入の失敗の理由も。戻りは行の数
  U.renderTools = (box) => {
    const tools = U.tools, busy = tools && tools.installing;
    let rows = 0;
    box.replaceChildren();
    for (const m of (tools ? tools.methods : []).filter((x) => !x.installed)) {
      const row = el("div", "uptoolrow"), inst = busy === m.id;
      row.append(el("span", "", `${U.label(m)}: ${inst ? t("入れています…") + (tools.progress_text ? " " + tools.progress_text : "") : m.hint || t("入っていません")}`));
      if (!inst && m.installable !== false) {
        const b = el("button", "mini", t("入れる"));
        b.type = "button";
        b.disabled = !!busy;
        b.onclick = () => U.install(m);
        row.append(b);
      }
      box.append(row);
      rows++;
    }
    const err = U.installErr || (tools && tools.error) || "";
    if (err) { box.append(el("div", "uptoolrow", err)); rows++; }
    box.hidden = !rows;
    return rows;
  };

  return U;
})();
