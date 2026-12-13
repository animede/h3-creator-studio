import test from 'node:test';
import assert from 'node:assert/strict';
import {translate} from '../yuzu_agent/web/i18n.mjs';

const en = (s) => translate(s, 'en');

test('Japanese stays as is', () => {
  assert.equal(translate('待機中', 'ja'), '待機中');
});

test('fixed UI and server strings', () => {
  assert.equal(en('待機中'), 'Idle');
  assert.equal(en('承認して実行'), 'Approve and run');
  assert.equal(en('MCPが未接続です。設定を確認して再起動してください。'), 'MCP is not connected. Check the settings and restart.');
  assert.equal(en('利用者が書いた任意の文'), '利用者が書いた任意の文');            // 辞書に無い文はそのまま
});

test('server notices with variable parts', () => {
  assert.equal(en('おまかせで実行: generate_image {"prompt": "apple"}'), 'Auto-run: generate_image {"prompt": "apple"}');
  assert.equal(en('画面から実行(もう 1 枚): generate_image {"seed": 1}'), 'Run from the page (One more): generate_image {"seed": 1}');
  assert.match(en('5d120998b000 が完了しました。単発の画像・動画は、LLM が小さい(画像の判定は参考)ので自動では確認していません。確認するなら「この画像を確認して」と頼んでください。'),
    /^5d120998b000 finished\. Single images/);
  assert.equal(en('LLMに接続できません (ConnectError)。'), 'Cannot connect to the LLM (ConnectError).');
  assert.equal(en('自動確認を「すべて確認」にしました。'), 'Auto review: Review everything.');
  assert.equal(en('mv / シーン4: 要確認(LLM の目は参考)'), 'mv / Scene 4: check yourself (LLM eye is advisory)');
});

test('multi-line approval text is translated line by line', () => {
  assert.equal(en('世界観: 雨の街\n指定の曲を使用'), 'World: 雨の街\nUses the selected song');
  assert.equal(en('⚠ この会話で制作 mv-1 がまだ進行中です。承認すると、もう 1 本作ります(GPU を 10〜20 分使います)。\n指定の曲を使用'),
    '⚠ Production mv-1 is still running in this chat. Approving makes another one (uses the GPU for 10–20 min).\nUses the selected song');
});

test('multi-line patterns that include the newline still match as a whole', () => {
  assert.match(en('「林檎」を削除しますか?\n会話の履歴・制作メモ・判定は元に戻せません。Studio のギャラリーにある画像・動画・曲は残ります。'), /^Delete "林檎"\?\nThe chat history/);
});

test('approval notices and Studio progress lines', () => {
  assert.equal(en('generate_image: 実行を承認しました。'), 'generate_image: approved.');
  assert.equal(en('retry_scene: 実行を拒否しました。'), 'retry_scene: declined.');
  assert.equal(en('完了しました'), 'done');
  assert.equal(en('生成中 40%'), 'generating 40%');
});

test('LLM picker texts', () => {
  assert.equal(en('使う LLM'), 'LLM to use');
  assert.equal(en('返事を作っている会話か、承認を待っている会話があるので替えられません。終わるか止めてから替えてください。'), 'A chat is making a reply or waiting for your approval, so the LLM cannot be switched. Switch after it finishes or is stopped.');
  assert.equal(en('重みがありません(setup --llm-model 12b で入れる。約 7.2GB)'), 'Weights not installed (run setup --llm-model 12b; about 7.2GB)');
  assert.equal(en('127.0.0.1:8080 · 鍵: 環境変数 QWEN_API_KEY'), '127.0.0.1:8080 · key: environment variable QWEN_API_KEY');
  assert.equal(en('127.0.0.1:8080 · 鍵なし'), '127.0.0.1:8080 · no key');
  assert.equal(en('127.0.0.1:8080 · 鍵の環境変数 QWEN_API_KEY がありません'), '127.0.0.1:8080 · key environment variable QWEN_API_KEY is not set');
  assert.equal(en('LLM HTTP 401。鍵が無いか、違います。studio.local.toml の api_key_env / api_key_file を確認してください。'), 'LLM HTTP 401. The API key is missing or wrong. Check api_key_env / api_key_file in studio.local.toml.');
  assert.equal(en('RAM 32GB 以上 の PC 向けです(この PC は 16GB)'), 'For PCs with 32 GB of RAM or more (this PC has 16 GB)');
});
