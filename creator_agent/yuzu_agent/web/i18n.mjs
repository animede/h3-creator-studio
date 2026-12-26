// Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
// SPDX-License-Identifier: Apache-2.0
// 画面の言語(日本語 / English)。文字列は日本語のまま書き、表示の直前に t() で英語にする。
// サーバが出す札・エラー文も、ここの辞書と型(PATTERNS)で英語にする(サーバ側は日本語のまま)。
// LLM の返事は、送信のときに lang を渡してエージェントが英語で返す(agent.py の状態メッセージ)。

const KEY = 'yuzu-lang';

function initialLang() {
  try { const saved = localStorage.getItem(KEY); if (saved === 'ja' || saved === 'en') return saved; } catch (e) { /* 保存領域が使えない */ }
  return String(navigator.language || 'ja').toLowerCase().startsWith('ja') ? 'ja' : 'en';
}

export const lang = initialLang();

export function setLang(value) {
  try { localStorage.setItem(KEY, value); } catch (e) { /* 保存できなくても今回だけ切り替える */ }
  location.reload();
}

// 日本語と英語を並べて書く(JS の中で組み立てる文)
export function L(ja, en) { return lang === 'en' ? en : ja; }

const EN = {
  // 状態・見出し
  '待機中': 'Idle', '考えています…': 'Thinking…', 'MCPを実行中…': 'Running tools…', '承認をお待ちしています': 'Waiting for your approval',
  '何をつくりましょう？': 'What shall we make?', '新しい会話': 'New chat', '新しい会話で送る': 'Send in a new chat',
  '小さい LLM(縮退)では、終わった仕事が会話に残っていると、次の別の依頼を「もう済んだ」と取り違えることがあります。別の作業は新しい会話で頼むと確実です(入力欄の「新しい会話で送る」で、書いた文をそのまま持ち越せます)。': 'With a small LLM (degraded), finished work left in the chat can make it treat the next, different request as "already done". A different task is safest in a new chat ("Send in a new chat" next to the input box carries your text over).',
  '＋ 新しい会話': '＋ New chat', '会話一覧': 'Chats', '接続情報を取得中…': 'Checking the connection…', 'LLM 接続を確認': 'Check LLM connection',
  '使う LLM': 'LLM to use', '外部の llama-server を使っているので替えられません': 'Cannot switch: an external llama-server is in use',
  '返事を作っている会話か、承認を待っている会話があるので替えられません。終わるか止めてから替えてください。': 'A chat is making a reply or waiting for your approval, so the LLM cannot be switched. Switch after it finishes or is stopped.', 'この設定では画面から LLM を替えられません。': 'The LLM cannot be switched from this page with the current settings.',
  '同梱 LLM が使用中です。終わってから替えてください': 'The bundled LLM is in use. Switch after it is done.',
  '同梱 LLM はスタジオのプロンプト強化などと共有します。読み込み直しに数十秒かかります': 'The bundled LLM is shared with the Studio (prompt enhancement and so on). Reloading takes tens of seconds.',
  '設定(config.toml)の LLM を使っています': 'Using the LLM set in config.toml',
  'localhost専用 · APIキーはサーバー側のみで使用': 'localhost only · API keys stay on the server',
  '自動確認': 'Auto review', '標準': 'Standard', 'すべて': 'All', 'しない': 'Off', 'おまかせ': 'Auto-run',
  '完成後の自動の品質確認。標準: MV・ショートは確認し、単発の画像・動画は LLM の画像の判定が信じられるとき(12B・26B A4B など)だけ確認。すべて: 単発も確認。しない: 自動では確認しない(頼めば確認する)':
    'Automatic quality review after a generation. Standard: music videos and shorts are reviewed; single images / clips only when the LLM\'s eye can be trusted (12B, 26B A4B …). All: single ones too. Off: no automatic review (ask for one any time).',
  'ON の間は承認カードを出さずに実行します(削除・中止は聞く。生成の開始は 1 時間に 6 回まで)':
    'While on, operations run without approval cards (deletions and cancellations still ask; at most 6 generation starts per hour).',
  '完成品を見る ↓': 'See finished outputs ↓', '制作メモとシーン確認': 'Production memo & scene checks',
  '会話履歴': 'Conversation', '制作の進捗': 'Progress', '操作の承認': 'Approvals',
  '＋ 画像・音楽を添付': '＋ Attach image / music', 'ここにドロップ · 1ファイル100MBまで': 'Drop files here · up to 100 MB each',
  'ここにドロップ · 取込素材はStudioにも保存されます': 'Drop files here · imported files are also saved in the Studio',
  '送信する添付素材': 'Attachments to send', '制作の相談や指示': 'Your request',
  '作りたいものを相談する、素材を探す、制作の続きを頼む…': 'Describe what to make, look for materials, or continue a production…',
  'Enterで送信 · Shift＋Enterで改行': 'Enter to send · Shift+Enter for a new line', '会話を中断': 'Stop', '送信 ↑': 'Send ↑',
  '生成・変更・削除は承認後に実行します。画像認識の対応状況を確認しています。': 'Generating, changing and deleting run after your approval. Checking image-input support…',
  '生成完了後、画像・動画フレームを自動確認します。修正・再生成は承認後に実行。画像入力は直近4枚・長辺1024pxまで。連続動作・音声は直接確認できません。':
    'Finished images / video frames are reviewed automatically. Fixes and regenerations run after your approval. Image input: latest 4, up to 1024 px. Continuous motion and audio are not checked directly.',
  // 空の会話
  'アイデアから、制作の続きまで。': 'From an idea to the next step of your production.',
  'Studioの素材や進捗を確認しながら、一緒に制作を進めます。': 'We work through the production together, checking the Studio\'s materials and progress.',
  'Studioの状態と、実行中の生成を確認してください': 'Check the Studio status and any running generations',
  '最近の画像を5枚見せてください': 'Show me the 5 most recent images',
  '30秒の縦型動画を作りたい。まず企画を相談したい': 'I want to make a 30-second vertical video. Let\'s plan it first',
  '添付した素材を使いたいです。用途を相談させてください。': 'I want to use the attached materials. Let\'s discuss how.',
  // 添付
  '添付から外す': 'Remove', '一度に添付できる素材は12件までです。': 'You can attach up to 12 files at once.', '取込に失敗しました。': 'Import failed.',
  'この画像は既に添付しています。': 'This image is already attached.',
  // 会話の操作
  '名前を変える': 'Rename', '削除': 'Delete', '会話の名前': 'Chat name', '名前を変える・削除': 'Rename / delete', 'YUZU · 入力中': 'YUZU · typing',
  // 承認カード
  '永久削除の確認': 'Confirm permanent deletion', 'この操作を実行しますか？': 'Run this operation?', '詳しい設定': 'Details',
  '指定した素材は元に戻せません。IDを確認してください。': 'The selected material cannot be restored. Check the ID.',
  '生成・解析ではGPUやメモリを使用する場合があります。': 'Generating and analysing may use the GPU and memory.',
  '承認して実行': 'Approve and run', '実行しない': 'Don\'t run', '表示された内容で実行します。': 'Runs with the settings shown.',
  '画像を生成': 'Generate an image', '動画を生成': 'Generate a video', '音楽を生成': 'Generate music', '曲全体のMVを制作': 'Make a music video for the whole song',
  'ショート動画を制作': 'Make a short video', '本制作前の5秒試作': '5-second trial before the full production', '指定シーンだけを修正': 'Redo only the selected scene',
  '曲を解析して制作案に反映': 'Analyse the song for the plan', '制作プロンプトを整える': 'Polish the prompt', '人物の特徴をStudioで解析': 'Analyse the character in the Studio',
  '素材を編集用に並べる': 'Lay out materials for editing', '人物・曲をまとめて解析して制作案を準備': 'Analyse the character and the song for the plan',
  '編集した動画を書き出す': 'Export the edited video', '採用素材を拡大': 'Upscale the chosen material', '素材を永久削除': 'Delete the material permanently',
  '採用テイクを切り替える': 'Switch the chosen take', '失敗したシーンだけを復旧': 'Recover only the failed scenes', '字幕・縦横比を整えて書き出す': 'Export with subtitles and aspect ratio',
  '5秒・512pxの代表シーン。試作後に本制作へ進むか確認します。': 'A 5-second, 512 px key scene. You decide afterwards whether to go to the full production.',
  '指定の人物・キー画像を使用': 'Uses the selected character / key image', '指定の曲を使用': 'Uses the selected song',
  '今回は全体の制作です。試作の採用結果を確認してください。': 'This is the full production. Check whether the trial was adopted.',
  // 進捗
  '不明': 'unknown', '15秒ごとに確認中': 'checking every 15 s', '生成': 'Generation', '制作': 'Production',
  // テイク比較
  '修正前後・テイク比較': 'Before / after · take comparison', '保存されているテイクはまだ1つです。再生成後は元のテイクと並べて比較できます。':
    'Only one take is saved so far. After a retry you can compare it with the original.',
  '採用中': 'In use', 'このテイクの採用を依頼': 'Ask to use this take',
  // 完成品
  '完成品': 'Finished outputs', '前回までの完成品(新しい生成を待っています…)': 'Previous outputs (waiting for the new generation…)',
  '生成・結合が完了した原本です。品質検査の結果とは別に表示しています。': 'Original files of finished generations, shown separately from the quality review.',
  '完成動画': 'Finished video', '生成動画': 'Generated video', '生成音楽': 'Generated music', '生成画像': 'Generated image', '最新 · ': 'Latest · ',
  '原本を開く': 'Open original', 'ダウンロード': 'Download', 'もう 1 本': 'One more', 'もう 1 枚': 'One more', '参照に使う': 'Use as reference',
  '入力欄に言葉を入れます(送るのはあなた、作るのはエージェント)': 'Puts the words into the input box (you send; the agent makes it).',
  // 制作メモ
  '企画': 'Planning', '試作': 'Trial', '本制作': 'Production', '確認': 'Review', '部分修正': 'Partial fix', '完成': 'Finished',
  '本制作から': 'straight to production', '短い試作から': 'short trial first', '目的': 'Purpose', '世界観': 'World', '人物': 'Character', '次の作業': 'Next step',
  '未確認': 'unchecked', 'フレーム確認済み': 'frames checked', '要修正': 'needs fix', '判定保留': 'undecided', 'シーン': 'Scene',
  '要確認(LLM の目は参考)': 'check yourself (LLM eye is advisory)', '要修正?(LLM の目は参考)': 'needs fix? (LLM eye is advisory)',
  '制作案をまとめる': 'Draft a plan', '試作を提案': 'Propose a trial', '続き・復旧を確認': 'Check next steps / recovery',
  '試作を採用して本制作へ': 'Adopt the trial, go to production', '試作の修正を相談': 'Discuss fixing the trial',
  '制作メモと添付素材を確認し、決まったことは聞き直さず、足りない設定はおすすめで制作案をまとめてください。今回は新規生成せず提案だけお願いします。':
    'Check the production memo and the attachments, don\'t ask again about what is decided, fill missing settings with your recommendation and draft a plan. Only propose this time, no new generation.',
  '制作メモに沿って5秒の代表シーンの試作を提案してください。': 'Following the production memo, propose a 5-second trial of a key scene.',
  '制作メモとStudioの進捗を確認し、完了した部分を残して次の作業や復旧方法を提案してください。':
    'Check the production memo and the Studio\'s progress, keep what is finished, and propose the next step or how to recover.',
  '最新の試作を採用します。制作メモの素材と決定済み設定を引き継いで本制作を提案してください。':
    'I adopt the latest trial. Propose the full production with the memo\'s materials and decided settings.',
  '最新の試作の確認結果をもとに修正案をまとめてください。本制作はまだ始めないでください。':
    'Draft fixes based on the review of the latest trial. Don\'t start the full production yet.',
  '許可するシーン再生成回数': 'Allowed scene retries', '許可する復旧回数': 'Allowed recoveries', 'この範囲で許可・更新': 'Allow / update',
  '比較するシーン番号': 'Scene to compare', 'テイク比較を頼む': 'Ask for a take comparison', '品質確認を続ける': 'Continue the review',
  // 接続
  '画像入力も確認中…': 'Checking image input too…', '指定のモデルが見つかりません': 'The configured model was not found',
  '(起動待ち)': '(starting)', '接続済み': 'connected', '未接続': 'not connected', '(絞り込み)': ' (core)',
  '対応（画像入力を実測確認）': 'supported (image input verified)', '利用不可（画像入力テスト失敗）': 'unavailable (image input test failed)',
  '未確認（接続確認失敗）': 'unchecked (connection check failed)', '確認中': 'checking', '未確認（画像テストの回答を確認できません）': 'unchecked (image test answer not recognised)',
  // Studio の進捗の文(監視の行)
  '完了しました': 'done', 'エンジンを準備しています': 'preparing the engine', '失敗しました': 'failed', '生成中': 'generating',
  '中止しました': 'cancelled', '中止しています': 'cancelling',
  // 知らせ
  '✓ 完成': '✓ Done', '⚠ 停止': '⚠ Stopped', '● 承認待ち': '● Approval', 'ショート動画': 'short video',
  // サーバの札・エラー(固定の文)
  'このターンの文脈が大きすぎます。新しい会話に制作IDを渡して続けてください。': 'This turn\'s context is too large. Continue in a new chat with the production ID.',
  '許可されていないツールです。': 'That tool is not allowed.', '引数はJSONオブジェクトで指定してください。': 'Arguments must be a JSON object.',
  'この会話は処理中です。承認または中断してから送信してください。': 'This chat is busy. Approve or stop it before sending.',
  'Studio にこのツールがありません。': 'The Studio has no such tool.', 'この承認は期限切れ、または処理済みです。': 'This approval has expired or was already handled.',
  'ツール呼び出し数または形式が不正です。操作を実行せず停止しました。': 'Invalid number or form of tool calls. Stopped without running anything.',
  'LLMのツール形式が不正です。操作を実行せず停止しました。': 'The LLM\'s tool-call format was invalid. Stopped without running anything.',
  'LLMの発言形式が不正です。': 'The LLM\'s reply format was invalid.', 'テキスト以外のLLM発言には対応していません。': 'Non-text LLM replies are not supported.',
  'LLMの応答が空でした。もう一度送信してください。': 'The LLM returned an empty reply. Please send again.',
  'LLMへの問い合わせが重なって、扱える量を超えました。ほかの返事や生成が終わってから、もう一度送信してください。': 'Too many requests reached the LLM at once. Please send again after the other replies or generations finish.',
  'LLMが返事の途中でエラーを返しました。もう一度送信してください。': 'The LLM returned an error in the middle of the reply. Please send again.',
  '画像認識が利用できないため、見たことに基づくシーン判定は保存できません。': 'Image input is unavailable, so visual scene verdicts cannot be saved.',
  '未実行の残りの操作も中止しました。次の指示を入力できます。': 'The remaining operations were cancelled too. You can type the next request.',
  'ツールがエラーを返しました。再実行せず停止しました。状態を確認してください。': 'A tool returned an error. Stopped without retrying; please check the status.',
  '1ターンの操作上限に達しました。保存済みの判定は保持しています。制作メモの「品質確認を続ける」から未確認分だけ再開できます。':
    'Reached the per-turn operation limit. Saved verdicts are kept; resume the unchecked ones from "Continue the review" in the memo.',
  '会話処理を中断しました。Studioに送信済みの生成は停止しません。状態を確認してください。': 'Stopped the conversation. Generations already sent to the Studio keep running; please check the status.',
  '監視先がエラーを返しました。': 'The watched job returned an error.',
  '生成は完了しました。画像認識が利用できないため、自動品質確認は判定保留です。': 'Generation finished. Image input is unavailable, so the automatic review is undecided.',
  '生成結果を自動確認しています。必要な再生成は修正案を示して承認を求めます。': 'Reviewing the result automatically. Any regeneration will be proposed for your approval.',
  '自動品質確認に失敗しました。生成物は保存されています。状態確認を依頼して再確認してください。': 'The automatic review failed. The output is saved; ask for a status check to review again.',
  '会話がありません。': 'No such chat.', 'この会話の完成品が見つかりません。画面を更新してください。': 'That finished output is not in this chat. Reload the page.',
  'MCPが未接続です。設定を確認して再起動してください。': 'MCP is not connected. Check the settings and restart.',
  'この完成品は同じ設定での作り直しに対応していません(MV・ショートはシーンのやり直しで直します)。': 'This output cannot be remade with the same settings (fix music videos and shorts by redoing scenes).',
  '参照に使えるのは、Studio に登録された画像だけです。': 'Only images registered in the Studio can be used as references.',
  '名前が空です。': 'The name is empty.',
  'この会話は処理中か承認待ちです。終わってから削除してください。': 'This chat is busy or waiting for approval. Delete it when it is done.',
  'この会話で生成が進行中です。完了してから削除してください(Studio 側の生成は消えません)。': 'A generation is running in this chat. Delete it after it finishes (the Studio\'s outputs are kept).',
  'おまかせ(自動実行)を ON にしました。削除・中止は聞きます。生成の開始は 1 時間に 6 回まで。': 'Auto-run is on. Deletions and cancellations still ask; at most 6 generation starts per hour.',
  'おまかせ(自動実行)を OFF にしました。操作は承認カードで確認します。': 'Auto-run is off. Operations ask with approval cards.',
  'メッセージが空です。': 'The message is empty.', 'この会話の添付ファイルが見つかりません。': 'That attachment is not in this chat.',
  '会話処理が終わってから設定してください。': 'Set this after the conversation finishes.', 'この会話で使用している制作を選んでください。': 'Choose a production used in this chat.',
  'この会話のプロジェクトを選んでください。': 'Choose a project in this chat.', 'このシーンのテイクを取得できません。': 'Could not get the takes of that scene.',
  'PNG・JPEG・WebP、MP3・WAV・FLAC・OGG・M4Aに対応しています。': 'Supported: PNG, JPEG, WebP, MP3, WAV, FLAC, OGG, M4A.',
  '1ファイル100MB以内にしてください。': 'Each file must be 100 MB or less.', '空のファイルは添付できません。': 'Empty files cannot be attached.',
  'Studioでファイルを読み込めませんでした。形式やファイルの破損を確認してください。': 'The Studio could not read the file. Check the format or whether it is damaged.',
  'Studioに接続できません。取込結果は未確認のため、ギャラリーを確認してください。': 'Cannot reach the Studio. The import result is unknown; check the gallery.',
  '再起動で会話処理が中断しました。Studio側の生成は継続している可能性があります。操作は再実行していません。':
    'A restart interrupted the conversation. Studio generations may still be running; nothing was re-run.',
  'StudioがLLMの接続先を返しませんでした。': 'The Studio did not return an LLM endpoint.', '設定されたモデルIDがサーバーにありません。': 'The configured model id is not on the server.',
  'LLMがJSON以外の応答を返しました。': 'The LLM returned something other than JSON.', 'LLM応答の形式を解釈できません。': 'Could not parse the LLM response.',
  'MCPの起動がタイムアウトしました。': 'Starting MCP timed out.',
  'MCP応答が得られません。実行結果が不明なため再発注せず状態を確認してください。': 'No MCP response. The result is unknown; check the status instead of re-running.',
  'MCPに接続できません。Studio の仮想環境に MCP の部品(mcp)が無いか、[studio] root が違います。Studio のフォルダで setup --only agent(Windows は .\\setup.bat --only agent)を実行し、エージェントを再起動してください。':
    'Cannot connect to MCP. The Studio\'s venv lacks the mcp package, or [studio] root is wrong. Run setup --only agent in the Studio folder (Windows: .\\setup.bat --only agent) and restart the agent.',
};

const VERDICT_EN = {'未確認': 'unchecked', 'フレーム確認済み': 'frames checked', '要修正': 'needs fix', '判定保留': 'undecided',
  '要確認(LLM の目は参考)': 'check yourself (LLM eye is advisory)', '要修正?(LLM の目は参考)': 'needs fix? (LLM eye is advisory)'};
const DETAIL_EN = {'世界観': 'World', '画面比率': 'Aspect', '画質': 'Quality', '秒数': 'Seconds', '曲の長さ': 'Song length', '対象シーン': 'Scene',
  '目的': 'Purpose', '人物': 'Character', '次の作業': 'Next step'};
const REVIEW_EN = {'標準(MV・ショートは確認。単発は LLM の目が信じられるときだけ)': 'Standard (music videos and shorts; single ones only when the LLM\'s eye can be trusted)',
  'すべて確認': 'Review everything', '自動では確認しない': 'No automatic review'};

// 可変の部分を含む文(先頭から順に試す)
const PATTERNS = [
  [/^(音楽|画像) · Studio ID: (.+)$/, (m, k, id) => `${k === '音楽' ? 'Music' : 'Image'} · Studio ID: ${id}`],
  [/^(.*): 100MB以内にしてください。$/, '$1: must be 100 MB or less.'],
  [/^(.*) をStudioへ取り込み中…$/, 'Importing $1 into the Studio…'],
  [/^([↗↳]) (.+) · (実行|結果)$/, (m, a, n, k) => `${a} ${n === '進捗監視' ? 'progress' : n} · ${k === '実行' ? 'run' : 'result'}`],
  [/^指示: ([\s\S]*)$/, 'Prompt: $1'], [/^最新の依頼: ([\s\S]*)$/, 'Latest request: $1'],
  [/^依頼: ([\s\S]*)$/, 'Request: $1'], [/^決定: ([\s\S]*)$/, 'Decided: $1'], [/^避けること: ([\s\S]*)$/, 'Avoid: $1'], [/^前回の問題: ([\s\S]*)$/, 'Last problem: $1'], [/^修正案: ([\s\S]*)$/, 'Suggested fix: $1'],
  [/^(曲|画像): ([\s\S]*)$/, (m, k, v) => `${k === '曲' ? 'Song' : 'Image'}: ${v}`],
  [/^(世界観|画面比率|画質|秒数|曲の長さ|対象シーン|目的|人物|次の作業): ([\s\S]*)$/, (m, k, v) => `${DETAIL_EN[k]}: ${v}`],
  [/^(生成|制作) · (.*)$/, (m, k, v) => `${k === '生成' ? 'Generation' : 'Production'} · ${v === '不明' ? 'unknown' : v}`],
  [/^(\S+) \/ シーン(\d+): (.+)$/, (m, kind, i, v) => `${kind} / Scene ${i}: ${VERDICT_EN[v] || v}`],
  [/^シーン (\d+) \((.+)\)$/, 'Scene $1 ($2)'],
  [/^([AB]) · (.+?)(（現在採用中）)?$/, (m, ab, id, cur) => `${ab} · ${id}${cur ? ' (in use)' : ''}`],
  [/^(\S+) \/ (\S+) のおまかせ回数$/, '$1 / $2 · pre-approved retries'],
  [/^残り: 再生成(\d+)回・復旧(\d+)回（24時間以内）$/, 'Left: $1 retries · $2 recoveries (within 24 h)'],
  [/^再生成 (\d+)回$/, '$1 retries'], [/^復旧 (\d+)回$/, '$1 recoveries'],
  [/^「(.*)」を削除しますか\?\n会話の履歴・制作メモ・判定は元に戻せません。Studio のギャラリーにある画像・動画・曲は残ります。$/,
    'Delete "$1"?\nThe chat history, production memo and verdicts cannot be restored. Images, videos and songs in the Studio gallery are kept.'],
  [/^LLM接続OK · 画像認識: (.*)$/, (m, v) => `LLM connection OK · image input: ${translate(v, 'en')}`],
  [/^⚠ この会話で制作 (\S+) がまだ進行中です。承認すると、もう 1 本作ります\(GPU を 10〜20 分使います\)。$/,
    '⚠ Production $1 is still running in this chat. Approving makes another one (uses the GPU for 10–20 min).'],
  [/^(\S+): 実行を(承認|拒否)しました。$/, (m, n, k) => `${n}: ${k === '承認' ? 'approved' : 'declined'}.`],
  [/^生成中 (\d+)%$/, 'generating $1%'], [/^生成中 (\d+)\/(\d+)$/, 'generating $1/$2'],
  [/^会話が長くなったので、古いやりとり\((\d+) 件\)は LLM に渡していません[\s\S]*$/, 'The chat has grown long, so the oldest $1 turns are no longer sent to the LLM (decisions and materials stay in the production memo). Start the next production in a new chat to keep it light; to continue, give it the production ID.'],
  [/^おまかせで実行: (\S+) ([\s\S]*)$/, 'Auto-run: $1 $2'],
  [/^画面から実行\((.+?)\): (\S+) ([\s\S]*)$/, (m, note, n, a) => `Run from the page (${translate(note, 'en')}): ${n} ${a}`],
  [/^日本語の指示を MiniMax 公式の書き方\(英語\)に直しました: ([\s\S]*)$/, 'Rewrote the Japanese prompt into MiniMax\'s official form: $1'],
  [/^日本語の指示を英語に直せなかったので、そのまま生成します\((.+)\)。$/, 'Could not rewrite the Japanese prompt, generating it as is ($1).'],
  [/^小さい LLM の判定による (\S+) なので、おまかせでも承認カードで確認します。$/, '$1 comes from a small LLM\'s judgement, so it asks with an approval card even in auto-run.'],
  [/^おまかせで 1 時間に (\d+) 回の生成を始めたので、(\S+) は承認カードで確認します。$/, 'Auto-run already started $1 generations this hour, so $2 asks with an approval card.'],
  [/^この会話で制作 (\S+) がまだ進行中です。(\S+) を実行すると、もう 1 本作ることになるので、承認カードで確認します。$/,
    'Production $1 is still running in this chat. Running $2 would make another one, so it asks with an approval card.'],
  [/^(\S+) の引数の不正が (\d+) 回続いたので、このターンを止めました。保存済みの判定は残っています。$/, '$1 had invalid arguments $2 times in a row, so this turn stopped. Saved verdicts are kept.'],
  [/^進捗の自動取得を停止しました \((.+)\)。会話で状態を再確認すると監視を再開します。$/, 'Stopped watching $1. Ask for its status in the chat to resume.'],
  [/^この自動確認は (.+) の目によるもので、参考です。仕上がりはご自分の目で確かめてください\(人物の同一性は顔照合の数値で判定しています\)。$/,
    'This automatic review comes from $1\'s eye and is advisory. Please check the result yourself (person identity is judged by the face-check numbers).'],
  [/^(\S+) が完了しました。(自動確認は「しない」の設定です|単発の画像・動画は、LLM が小さい\(画像の判定は参考\)ので自動では確認していません)。確認するなら「この画像を確認して」と頼んでください。(?: 素材 ID: (.+))?$/,
    (m, id, why, media) => `${id} finished. ${why.startsWith('自動確認') ? 'Auto review is off' : 'Single images / clips are not reviewed automatically because the LLM is small (its eye is advisory)'}. Ask "check this image" to review it.${media ? ' Media id: ' + media : ''}`],
  [/^自動確認を「(.+)」にしました。$/, (m, v) => `Auto review: ${REVIEW_EN[v] || v}.`],
  [/^事前に許可された回数内で、(\S+) の(要修正シーンを再生成します。|失敗した制作の復旧を試みます。)$/,
    (m, id, what) => `Within the pre-approved count, ${what.startsWith('要修正') ? 'regenerating the scene that needs a fix in' : 'trying to recover the failed production'} ${id}.`],
  [/^(\S+): 24時間以内にシーン再生成を最大(\d+)回、失敗時の復旧を最大(\d+)回まで許可しました。$/, '$1: allowed up to $2 scene retries and $3 recoveries within 24 h.'],
  [/^ツール引数がスキーマに合いません。([\s\S]*)$/, 'Tool arguments do not match the schema. $1'],
  [/^引数がスキーマに合いません: ([\s\S]*)$/, 'Arguments do not match the schema: $1'],
  [/^Studio がエラーを返しました: ([\s\S]*)$/, 'The Studio returned an error: $1'],
  [/^重みがありません\(setup --llm-model (\S+) で入れる。約 ([\d.]+GB)\)$/, 'Weights not installed (run setup --llm-model $1; about $2)'],
  [/^RAM 32GB 以上 の PC 向けです\(この PC は (\d+)GB\)$/, 'For PCs with 32 GB of RAM or more (this PC has $1 GB)'],
  [/^LLMに接続できません \((.+)\)。$/, 'Cannot connect to the LLM ($1).'],
  [/^LLM HTTP (\d+)。接続先・キー・モデルIDを確認してください。$/, 'LLM HTTP $1. Check the endpoint, key and model id.'],
  [/^LLM HTTP (\d+)。鍵が無いか、違います。studio\.local\.toml の api_key_env \/ api_key_file を確認してください。$/, 'LLM HTTP $1. The API key is missing or wrong. Check api_key_env / api_key_file in studio.local.toml.'],
  [/^鍵の環境変数 (\S+) がありません。設定してから、スタジオを起動し直してください。$/, 'The key environment variable $1 is not set. Set it and restart the studio.'],
  [/^(.+) · 鍵: 環境変数 (\S+)$/, '$1 · key: environment variable $2'],
  [/^(.+) · 鍵: ファイル$/, '$1 · key: file'],
  [/^(.+) · 鍵なし$/, '$1 · no key'],
  [/^(.+) · 鍵の環境変数 (\S+) がありません$/, '$1 · key environment variable $2 is not set'],
  [/^(.+) · 鍵のファイルがありません: (.+)$/, '$1 · key file not found: $2'],
  [/^Studioに接続できません \((.+)\)。Studioを起動してください。$/, 'Cannot reach the Studio ($1). Start the Studio.'],
  [/^StudioのLLMを起動できません \(HTTP (\d+)\)。Studioの画面でLLMの状態を確認してください。$/, 'Could not start the Studio\'s LLM (HTTP $1). Check the LLM status on the Studio page.'],
  [/^LLMの応答が上限(\d+)トークンで途切れました。[\s\S]*$/, 'The LLM reply was cut at the $1-token limit. Nothing new from that reply was run; finished outputs and saved verdicts are kept. Check fewer scenes at a time.'],
  [/^空き容量が最低(.+)GiB未満のため開始しません。([\s\S]*)$/, 'Not starting: free space is below $1 GiB. $2'],
];

export function translate(text, to) {
  if (to !== 'en' || typeof text !== 'string' || !text) return text;
  if (Object.prototype.hasOwnProperty.call(EN, text)) return EN[text];
  const multiLine = text.includes('\n');
  // 複数行の文は、改行を含む型(削除の確認など)だけを全体に当て、それ以外は行ごとに訳す(承認カードの説明)
  for (const [re, rep] of PATTERNS) if ((!multiLine || re.source.includes('\\n')) && re.test(text)) return text.replace(re, rep);
  if (multiLine) {
    const lines = text.split('\n');
    const out = lines.map(line => translate(line, to));
    if (out.some((line, i) => line !== lines[i])) return out.join('\n');
  }
  return text;
}

export function t(text) { return translate(text, lang); }

// index.html の固定の文字(本文・placeholder・title・aria-label)を訳す。起動時に 1 回
export function translateStatic(root = document.body) {
  document.documentElement.lang = lang;
  if (lang !== 'en') return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const raw = node.nodeValue, text = raw.trim();
    if (!text) continue;
    const done = t(text);
    if (done !== text) node.nodeValue = raw.replace(text, done);
  }
  for (const n of root.querySelectorAll('[placeholder],[title],[aria-label]')) {
    for (const attr of ['placeholder', 'title', 'aria-label']) if (n.hasAttribute(attr)) n.setAttribute(attr, t(n.getAttribute(attr)));
  }
}
