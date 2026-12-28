> **v2.5.0(2026-12-04)から、このエージェントは [YUZU Creator Studio](https://github.com/animede/h3-creator-studio) の `creator_agent/` に同梱されています。**
> 管理役の setup で「制作エージェントを使いますか?」に はい(または `setup --agent`)と答えると、管理役が起動のたびに設定を書いて別プロセスとして起動します。
> 設定の上書きは `studio.local.toml` の `[agent]`(docs/USAGE.md の「制作エージェント」)。別リポジトリ github.com/animede/yuzu-creator-agent は凍結(履歴はこちらに取り込み済み)。
>
> **Since v2.5.0 this agent ships inside [YUZU Creator Studio](https://github.com/animede/h3-creator-studio) as `creator_agent/`.** Answer "yes" to "Use the creator agent?" in the studio's setup (or `setup --agent`); the supervisor writes its config and starts it on every launch. Overrides go under `[agent]` in `studio.local.toml`. The separate repository is frozen (its history was imported here).

# YUZU Creator Agent

**日本語** | English below

[YUZU Creator Studio](https://github.com/animede/h3-creator-studio)(画像・動画・音楽・口パク MV・ショート動画をローカルの GPU で作るスタジオ)を、
**会話で動かす制作エージェント**。「この曲とこの画像で縦の MV を作って」「シーン 4 を窓際の引きに直して」と頼むと、スタジオの MCP ツールを使って
素材の解析 → 制作 → 完成後の品質確認 → やり直しまで進めます。生成・変更・削除は必ず**画面の承認カード**を通り、進み具合は画面が監視するので、
LLM を待たせません。ヘッダーの **「おまかせ」** を ON にすると、その会話では承認カードを出さずに実行します(削除・中止だけは聞く。生成の開始は 1 時間に 6 回まで、超えたら承認カードに戻る。実行した操作はタイムラインに「おまかせで実行」の札が残る。`[app] auto_approve = true` で新しい会話の既定を ON に)。

エージェントは「自然言語で頼めて、結果が見える」までに絞っています(Studio の画面と競合する操作は足しません)。画面にあるのは、完成品の欄、進捗、承認カード、おまかせ、自動確認(標準 / すべて / しない)、会話の名前変更と削除、日本語 / English、そして**言葉を入力欄に入れるボタン**(「もう 1 枚」「参照に使う」「テイク比較を頼む」など。送るのはあなた、作るのは LLM)です。返事は流れて表示され、生成の完了はタブを裏にしていても知らせます。

- 入口はブラウザ(http://127.0.0.1:8710)だけ。Discord や CLI はありません。
- LLM は OpenAI 互換の API(llama.cpp の llama-server を想定)。**画像入力**(品質確認で生成物のコマを見る)に対応したモデルが要ります。
  **基準の LLM は Gemma 4 26B A4B**(IQ3_S、思考 ON。VRAM 8GB 級でも RAM 30GB 以上なら動く。[docs/llm-validation-20261202.md](docs/llm-validation-20261202.md))。
  RAM 30GB 未満の PC では Gemma 4 E4B(または 12B)で**縮退して**動きます: ツールを 26 個に絞り、画像の判定は「参考」扱い、品質確認の記録は粗くなります([docs/llm-validation-20261203.md](docs/llm-validation-20261203.md))。
- 人物の同一性はスタジオの**顔照合**(insightface)の数値で判定します(LLM の目では当てにならないため。スタジオ側で `setup --only facecheck`)。

## 使い方

1. YUZU Creator Studio の setup で「制作エージェントを使いますか?」に はい(`setup --agent` でも)。追加のダウンロードはありません。
2. 管理役を起動すると、エージェントも一緒に起動します。画面右上の **制作エージェントを起動する**(http://127.0.0.1:8710)で開きます。
3. LLM は管理役の同梱 LLM を共有します(基準は Gemma 4 26B A4B。RAM 30GB 未満は E4B で縮退)。使う LLM は画面の **左下「使う LLM」** で替えられます(同梱のモデル Gemma 4 E4B / 12B / 26B A4B のうち重みがあるもの、または `studio.local.toml` に `[agent.llms.<名前>]`(`label` / `base_url` / `model` / `api_key_file`)で登録した OpenAI 互換の API。選んだものは保存され、同梱のモデルはスタジオと共有で読み込み直しに数十秒、返事を作っている間は替えられません)。古い `[agent] provider = "openai"` + 接続先は、名前 `custom` の登録として動きます。設定の一覧は `config.example.toml`(管理役が `outputs/agent/config.toml` に同じ形で書きます)。
4. 開発者向け: テストは管理役の仮想環境で `cd creator_agent && ../.venv/bin/python -m pytest -q tests`(`pytest` と `pytest-asyncio` は `pip install -e ".[dev]"` で入る)。画面の検査は `node --test tests/*.test.mjs`。

## 仕組みと知識を分けて持つ

- `yuzu_agent/`: エージェントの仕組み(承認、制作メモ、監視、ツール呼び出し、仕上げ)。**Apache-2.0**。
- `skills/`: 制作の段取り・演出の書き方・品質確認の規則・仕上げの手順という**知識**。system prompt の後半として読み込まれます。
  **CC BY-NC-SA 4.0 + 個人(個人事業主を含む)への営利利用の追加許諾**([skills/LICENSE.md](skills/LICENSE.md))。
  公開モデルの「コードは Apache、重みは別ライセンス」と同じ考え方です。

## ライセンス

コードは Apache License 2.0([LICENSE](LICENSE))、`skills/` は上記。© 2026 YUZUKI(ゆずき)。再配布のときは [NOTICE](NOTICE) を保ち、
このコードで新しいアプリを作るときは「Based on YUZU Creator Agent by YUZUKI」のクレジットを文書と(あれば)About 画面に出してください。
企業や個人事業者の方が営利目的で使われるときは、Issue か X([@uzuki425](https://x.com/uzuki425))で一言お知らせいただけると嬉しいです(お願いであって条件ではありません)。

---

# YUZU Creator Agent (English)

A **conversational production agent** for [YUZU Creator Studio](https://github.com/animede/h3-creator-studio): ask for a music video from a song and
an image, or for scene 4 to be redone as a wide shot at the window, and it drives the studio's MCP tools — material analysis, production,
automatic quality review of the result, retries — with every generating / modifying / deleting step going through an **approval card** in the
browser. Progress is watched by the page, so the LLM never blocks. Switch **"おまかせ" (auto)** on in the header and that conversation runs without approval cards (deletions and cancellations still ask; at most 6 generation starts per hour, then it falls back to cards; every auto-run leaves an "おまかせで実行" note in the timeline; `[app] auto_approve = true` makes it the default for new conversations).

The agent is deliberately limited to "ask in natural language, see the results" (no features that compete with the Studio's own page). The page has the finished outputs, progress, approval cards, auto-run, auto review (Standard / All / Off), chat rename / delete, 日本語 / English, and **buttons that put words into the input box** ("One more", "Use as reference", "Ask for a take comparison" …; you send, the LLM makes it). Replies stream in, and a finished job is announced even when the tab is in the background.

- Browser only (http://127.0.0.1:8710). OpenAI-compatible LLM endpoint (llama.cpp's llama-server); the model must accept **image input** for the review.
  **The baseline LLM is Gemma 4 26B A4B** (IQ3_S, thinking on; runs on an 8GB-class GPU with 30GB+ RAM — see [docs/llm-validation-20261202.md](docs/llm-validation-20261202.md)).
  With less than 30GB RAM the agent **degrades** to Gemma 4 E4B (or 12B): 26 tools, the LLM's visual verdicts are advisory, review records are coarser ([docs/llm-validation-20261203.md](docs/llm-validation-20261203.md)).
- Person identity is judged by the studio's deterministic **face check** (insightface), not by the LLM's eyes.

**Setup**: answer "yes" to "Use the creator agent?" in YUZU Creator Studio's setup (or `setup --agent`); nothing extra is downloaded. The agent starts with the supervisor and opens from the "Agent" button (http://127.0.0.1:8710). It shares the supervisor's bundled LLM (baseline Gemma 4 26B A4B; degraded to E4B below 30GB RAM); switch the LLM with **"LLM to use" at the bottom left** of the page (a bundled model whose weights are installed — Gemma 4 E4B / 12B / 26B A4B — or an OpenAI-compatible API registered in `studio.local.toml` as `[agent.llms.<name>]` with `label` / `base_url` / `model` / `api_key_file`; the choice is saved, a bundled model is shared with the studio and takes tens of seconds to reload, and you cannot switch while a reply is being made; an old `[agent] provider = "openai"` with an endpoint still works as a registration named `custom`) (`config.example.toml` lists every key; the supervisor writes `outputs/agent/config.toml` in the same shape). Developers: `cd creator_agent && ../.venv/bin/python -m pytest -q tests` and `node --test tests/*.test.mjs`.

**Code and knowledge are licensed separately**: `yuzu_agent/` is Apache-2.0; `skills/` (production workflow, direction writing, review rules,
finishing) is CC BY-NC-SA 4.0 with an additional permission for natural persons, including sole proprietors, to use it commercially
([skills/LICENSE.md](skills/LICENSE.md)) — the same idea as open-weight models. Keep [NOTICE](NOTICE) when redistributing and credit
"Based on YUZU Creator Agent by YUZUKI" in derived applications. Companies using it for profit: a short note (Issue or X @uzuki425) is appreciated.
