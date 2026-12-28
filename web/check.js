// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 「できあがりを確かめる」の結果の欄(生成物のすぐ上)。制作案の「この案で生成する」で作った画像・動画を、できたあとに LLM で見て、
// 横倒しや、希望と違うところ(画像だけ)を知らせる(POST /api/plan/check)。知らせるだけで、作り直すのは「もう一度作る」を押したときだけ。
// 横倒しなら、同じ文のまま別のシードで。中身が違うなら、かなえたいところを先に書いた文に直して(POST /api/plan/fix)から作る。

// tab: "image" か "video"。box: 結果を出す要素(タブごとに 1 つ)。start(params): 生成を始め、ジョブの id を返す(始められなければ null)。put(文): 直した文を入力欄に入れる。
// blocked(): いま始められない理由の文(始められるなら "")。epoch(): 「入力をクリア」の回数(文を直している間に変わったら、入れずにやめる)
function wireCheck({ tab, box, start, put, blocked, epoch = () => 0 }) {
  const video = tab === "video";
  let run = null;      // {job, out, want, params, again, state, wrong, looked, error, fixing, stop}。1 つだけ覚える(次の生成で置き換わる)

  // 生成を始めたあとに呼ぶ。want: 確かめる希望の文、again: 作り直した絵か
  function watch(job, params, want, again = false) {
    run = job ? { job, params, want, again, out: null, state: "", wrong: [], looked: [] } : null;
    render();
  }

  function onJob(job) {
    if (!run || run.job !== job.id || run.out || !["completed", "failed", "cancelled"].includes(job.status)) return;
    if (job.status !== "completed" || !job.outputs.length) { run = null; render(); return; }
    run.out = job.outputs[0];
    look(run);
  }

  // fetch: LLM が絵を見るためのファイルが無ければ、取得してから見る(ボタンを押したときだけ。黙って大きなファイルを取りに行かない)
  async function look(r, fetch = false) {
    r.state = "looking";
    render();
    const tick = setInterval(render, 1000);      // 取得や起動の進み具合
    try {
      const js = await apiJson("/api/plan/check", "POST", { id: r.out, wish: r.want, fetch });
      Object.assign(r, { looked: js.looked, wrong: js.wrong, gb: js.missing, state: js.missing ? "missing" : js.turned ? "turned" : js.wrong.length ? "wrong" : js.looked.length ? "ok" : "" });
    } catch (e) {
      Object.assign(r, { state: "error", error: e.message || e });
    } finally {
      clearInterval(tick);
    }
    render();
  }

  async function again(r) {
    if (r.fixing) return;
    r.stop = blocked();
    render();
    if (r.stop) return;
    let prompt = r.params.prompt;
    if (r.state === "wrong") {
      const e0 = epoch();
      r.fixing = true;
      render();
      try {
        prompt = (await apiJson("/api/plan/fix", "POST", { wish: r.want, prompt, points: r.wrong.map((w) => w.want) })).prompt;
      } catch (e) {
        r.stop = t("文を直せませんでした: {error}", { error: e.message || e });
      }
      r.fixing = false;
      if (!r.stop && r === run) r.stop = blocked();      // 直している間に、別の生成が始まった
      render();
      if (r.stop || r !== run || epoch() !== e0) return;
      put(prompt);
    }
    const params = { ...r.params, prompt, seed: null };
    watch(await start(params), params, r.want, true);
  }

  const TEXT = {
    looking: () => { const d = lastStatus && lastStatus.llm && lastStatus.llm.download; return d ? llmDownloadText(d) : t("できあがりを確かめています…"); },
    missing: (r) => t("できあがりを確かめるには、LLM が絵を見るための追加のファイル(約 {gb}GB)が要ります", { gb: r.gb }),
    ok: (r) => (r.looked.includes("content") ? t("希望と違うところは見つかりませんでした(見落とすこともあります)") : t("横倒しにはなっていないようです")),
    turned: () => (video ? t("動画が横倒しかもしれません") : t("絵が横倒しかもしれません")),
    wrong: () => t("希望と違うところがあるかもしれません"),
    error: (r) => t("できあがりを確かめられませんでした: {error}", { error: r.error }),
  };

  // その絵を見ているときだけ出す(ギャラリーで別の絵を選んだら隠し、戻れば、また出す)
  function render() {
    const item = studio.tab === tab ? currentItem() : null, r = run;
    box.hidden = !(r && r.state && item && item.id === r.out);
    if (box.hidden) return;
    const close = el("button", "mini x", "×"), head = el("div", "pcheck-head");
    close.type = "button";
    close.setAttribute("aria-label", t("閉じる"));
    close.onclick = () => { run = null; render(); };
    head.append(el(r.state === "turned" || r.state === "wrong" ? "b" : "span", "", TEXT[r.state](r)), close);
    const rows = [head];
    if (r.state === "wrong") {
      const list = el("ul");
      list.append(...r.wrong.map((w) => el("li", "", t("希望: {want} → 絵: {seen}", w))));
      rows.push(list);
    }
    const redo = r.state === "turned" || (r.state === "wrong" && !r.again);      // 中身の作り直しは 1 回まで(直しても合わない希望は、何度作っても合わないことが多い)
    if (r.state === "wrong" && r.again) rows.push(el("span", "note", t("文を直して作り直しても、合いませんでした。この画像のモデルが苦手な希望かもしれません。続けて試すときは「生成」を押してください")));
    if (redo) {
      const line = el("div", "pcheck-redo"), b = el("button", "", t("もう一度作る"));
      b.type = "button";
      b.disabled = !!r.fixing;
      b.onclick = () => again(r);
      line.append(b, el("span", "note", r.fixing ? t("文を直しています…") : r.stop || (r.state === "turned" ? (video ? t("同じ文のまま、もう 1 本作ります。この動画も残ります") : t("同じ文のまま、もう 1 枚作ります。この絵も残ります")) : t("希望に合いやすいように文を直して、もう 1 枚作ります。この絵も残ります"))));
      rows.push(line);
    }
    if (r.state === "missing") {
      const line = el("div", "pcheck-redo"), b = el("button", "", t("取得して確かめる"));
      b.type = "button";
      b.onclick = () => look(r, true);
      line.append(b, el("span", "note", t("取得は初回だけです。使わないときは、制作案の「できあがりを確かめる」のチェックを外してください")));
      rows.push(line);
    }
    box.replaceChildren(...rows);
  }

  studio.on.tab.push(render);
  studio.on.view.push(render);
  return { watch, onJob };
}
