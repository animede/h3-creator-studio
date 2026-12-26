'use strict';
import {chatTitles} from './chat-heading.mjs';
import {t, L, lang, setLang, translateStatic} from './i18n.mjs';
translateStatic();
const $ = (s) => document.querySelector(s);
const state = {chat: null, lastSeq: 0, busy: false, approvalKey: '', watchKey: '', chatsKey: '', fetching: false, finished: []};
const drafts = new Map();
let uploading = false;
function draft(chat = state.chat) { if (!drafts.has(chat)) drafts.set(chat, []); return drafts.get(chat); }
function attachmentCard(a, removable = false) {
  const card = el('div', 'attachment-card');
  if (a.asset) {
    const preview = el(a.kind === 'audio' ? 'audio' : 'img');
    preview.src = a.asset.url;
    if (a.kind === 'audio') { preview.controls = true; preview.preload = 'none'; }
    else preview.alt = a.name;
    card.append(preview);
  }
  card.append(raw('div', '', a.name), el('div', 'small', `${a.kind === 'audio' ? '音楽' : '画像'} · Studio ID: ${a.media_id}`));
  if (removable) {
    const remove = el('button', '', '添付から外す');
    remove.type = 'button';
    remove.onclick = () => { const items = draft(); const i = items.indexOf(a); if (i >= 0) items.splice(i, 1); renderAttachments(); };
    card.append(remove);
  }
  return card;
}
function renderAttachments() {
  $('#attachments').replaceChildren(...draft().map(a => attachmentCard(a, true)));
}
async function uploadFiles(files) {
  if (uploading || !state.chat) return;
  const chat = state.chat;
  if (draft(chat).length + files.length > 12) throw new Error('一度に添付できる素材は12件までです。');
  uploading = true; $('#attach').disabled = true; $('#send').disabled = true;
  try {
    for (const file of files) {
      if (file.size > 100 * 1024 * 1024) throw new Error(file.name + ': 100MB以内にしてください。');
      $('#upload-status').textContent = t(file.name + ' をStudioへ取り込み中…');
      const body = new FormData(); body.append('file', file);
      const r = await fetch(`/api/chats/${chat}/attachments`, {method: 'POST', headers: {'X-Yuzu-Request': '1'}, body});
      const data = await r.json();
      if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '取込に失敗しました。');
      draft(chat).push(data);
      if (state.chat === chat) renderAttachments();
    }
  } finally {
    uploading = false; $('#attach').disabled = false; $('#send').disabled = state.busy;
    $('#upload-status').textContent = t('ここにドロップ · 取込素材はStudioにも保存されます');
    $('#files').value = '';
  }
}
const labels = {idle: '待機中', thinking: '考えています…', running: 'MCPを実行中…', approval: '承認をお待ちしています'};
function el(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = t(text); return n; }
// 利用者の文・LLM の返事・ファイル名など、訳さない文字
function raw(tag, cls, text) { const n = document.createElement(tag); if (cls) n.className = cls; if (text !== undefined) n.textContent = text; return n; }
// A deliberately small Markdown subset, built with DOM text nodes, never HTML.
function inline(parent, text) {
  const parts = text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g);
  for (const part of parts) {
    if (part.startsWith('**') && part.endsWith('**')) parent.append(raw('strong', '', part.slice(2, -2)));
    else if (part.startsWith('`') && part.endsWith('`')) parent.append(raw('code', '', part.slice(1, -1)));
    else parent.append(document.createTextNode(part));
  }
}
function prose(text) {
  const root = el('div', 'prose markdown'), lines = text.split('\n');
  const cells = line => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(s => s.trim());
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) continue;
    if (line.startsWith('```')) {
      const code = [];
      while (++i < lines.length && !lines[i].startsWith('```')) code.push(lines[i]);
      root.append(raw('pre', '', code.join('\n'))); continue;
    }
    if (line.includes('|') && i + 1 < lines.length && cells(lines[i + 1]).every(s => /^:?-{3,}:?$/.test(s))) {
      const wrap = el('div', 'table-wrap'), table = el('table'), head = el('tr');
      for (const cell of cells(line)) { const th = el('th'); inline(th, cell); head.append(th); }
      const thead = el('thead'); thead.append(head); table.append(thead); i++;
      const body = el('tbody');
      while (i + 1 < lines.length && lines[i + 1].includes('|') && lines[i + 1].trim()) {
        const row = el('tr');
        for (const cell of cells(lines[++i])) { const td = el('td'); inline(td, cell); row.append(td); }
        body.append(row);
      }
      table.append(body); wrap.append(table); root.append(wrap); continue;
    }
    const heading = line.match(/^(#{1,4})\s+(.+)$/);
    if (heading) { const h = el('h3'); inline(h, heading[2]); root.append(h); continue; }
    const list = line.match(/^\s*(?:[-*]|\d+\.)\s+(.+)$/);
    if (list) { const p = el('div', 'list-line'); p.append(document.createTextNode('• ')); inline(p, list[1]); root.append(p); continue; }
    const p = el('p'); inline(p, line); root.append(p);
  }
  return root;
}
// ボタンから入力欄に言葉を入れる(送るのはあなた)。末尾が「、」や「, 」なら続きを書いてもらう
function suggest(text) { const box = $('#message'); box.value = text; box.focus(); box.setSelectionRange(text.length, text.length); $('#composer').scrollIntoView({behavior:'smooth', block:'end'}); }
function showError(message) { $('#alert').textContent = t(message); $('#alert').hidden = !message; }
async function api(path, options = {}) {
  const r = await fetch('/api' + path, {...options, headers: {'X-Yuzu-Request': '1', 'Content-Type': 'application/json'}});
  const d = await r.json();
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'リクエストに失敗しました。');
  return d;
}
async function post(path, body = {}) { return api(path, {method: 'POST', body: JSON.stringify(body)}); }
function act(fn) { return async (...args) => { try { showError(''); await fn(...args); } catch (e) { showError(e.message); } }; }
function renderEvent(e) {
  const article = el('article', 'event ' + e.kind);
  if (e.kind === 'user' || e.kind === 'assistant') {
    article.append(raw('div', 'speaker', e.kind === 'user' ? 'YOU' : 'YUZU'), e.kind === 'user' ? raw('div', 'prose', e.text) : prose(e.text));
    if (e.attachments?.length) { const assets = el('div', 'attached-history'); for (const a of e.attachments) assets.append(attachmentCard(a)); article.append(assets); }
  } else if (e.kind === 'tool_start' || e.kind === 'tool_result') {
    const details = el('details', 'tool-details');
    details.append(el('summary', '', (e.kind === 'tool_start' ? '↗ ' : '↳ ') + e.name + (e.kind === 'tool_start' ? ' · 実行' : ' · 結果')));
    details.append(raw('pre', '', e.text || JSON.stringify(e.args, null, 2)));
    article.append(details);
    const grid = el('div', 'assets');
    for (const a of e.assets || []) {
      const card = el('div', 'asset');
      let media;
      if (a.mime.startsWith('image/')) { media = el('img'); media.alt = a.name; media.loading = 'lazy'; }
      else if (a.mime.startsWith('video/')) { media = el('video'); media.controls = true; media.preload = 'metadata'; }   // metadata で最初のコマが出る(none だと再生まで黒いまま。2026-12-05)
      else if (a.mime.startsWith('audio/')) { media = el('audio'); media.controls = true; media.preload = 'none'; }
      if (!a.url.startsWith('/media/')) continue;
      if (media) { media.src = a.url + (a.mime.startsWith('video/') ? '#t=0.1' : ''); card.append(media); }   // #t=0.1 で先頭のコマを確実に描く
      const link = raw('a', '', a.name); link.href = a.url; link.target = '_blank'; link.rel = 'noopener'; card.append(link); grid.append(card);
    }
    // 進捗監視(自動)と preview_scenes・get_project(コマのシート)は畳んだ結果の中に。get_job は LLM が「最新の動画を見せて」で呼ぶので表に出す(2026-12-05)
    if (['get_project','preview_scenes','進捗監視'].includes(e.name)) details.append(grid);
    else article.append(grid);
    if (e.kind === 'tool_result' && e.name === '進捗監視') for (const a of finishedFor(e)) article.append(finishedCard(a));   // 完成品は流れの中に
  } else article.append(el('div', 'prose', e.text));
  const finished = $('#finished');
  if (finished) $('#timeline').insertBefore(article,$('#take-comparisons') || finished);
  else $('#timeline').append(article);
}
function emptyState() {
  const box = el('div', 'empty'); box.id = 'empty';
  box.append(el('div', 'empty-symbol', '✳'), el('h2', '', 'アイデアから、制作の続きまで。'), el('p', '', 'Studioの素材や進捗を確認しながら、一緒に制作を進めます。'));
  const choices = ['Studioの状態と、実行中の生成を確認してください', '最近の画像を5枚見せてください', '30秒の縦型動画を作りたい。まず企画を相談したい'];
  for (const text of choices) { const b = raw('button', 'suggestion', t(text) + ' →'); b.onclick = () => { $('#message').value = t(text); $('#message').focus(); }; box.append(b); }
  $('#timeline').append(box);
}
async function selectChat(id) {
  state.chat = id; state.lastSeq = 0; state.approvalKey = ''; state.watchKey = ''; state.chatsKey = '';
  localStorage.setItem('yuzu-chat', id); $('#timeline').replaceChildren(); $('#approvals').replaceChildren(); $('#watches').replaceChildren();
  for (const b of document.querySelectorAll('.chat-link')) b.classList.toggle('selected', b.dataset.chat === id);     // 強調は押した瞬間に移す
  await refresh();
  renderAttachments();
}
// 会話の「…」: 名前を変える / 削除(元に戻せない。Studio のギャラリーの素材は残る)
function closeChatMenus() { for (const m of document.querySelectorAll('.chat-popup')) m.remove(); }
document.addEventListener('click', closeChatMenus);
async function chatMenu(c, anchor) {
  closeChatMenus();
  const pop = el('div', 'chat-popup'); pop.setAttribute('role', 'menu');
  const rename = el('button', '', '名前を変える'); rename.type = 'button';
  const remove = el('button', 'danger-text', '削除'); remove.type = 'button';
  rename.onclick = act(async (e) => {
    e.stopPropagation(); closeChatMenus();
    const title = window.prompt(t('会話の名前'), c.title);
    if (title === null || !title.trim()) return;
    await post(`/chats/${c.id}/rename`, {title: title.trim()}); state.chatsKey = ''; await renderChats(); if (state.chat === c.id) await refresh();
  });
  remove.onclick = act(async (e) => {
    e.stopPropagation(); closeChatMenus();
    if (!window.confirm(t(`「${c.title}」を削除しますか?\n会話の履歴・制作メモ・判定は元に戻せません。Studio のギャラリーにある画像・動画・曲は残ります。`))) return;
    await api('/chats/' + c.id, {method: 'DELETE'}); drafts.delete(c.id);
    state.chatsKey = '';
    const chats = await renderChats();
    if (state.chat === c.id) await selectChat(chats[0]?.id || (await post('/chats')).id);
    await renderChats();
  });
  pop.append(rename, remove); anchor.parentElement.append(pop);
}
async function renderChats() {
  const chats = await api('/chats');
  const key = JSON.stringify(chats) + state.chat;
  if (key !== state.chatsKey) {
    state.chatsKey = key; $('#chats').replaceChildren();
    for (const c of chats) {
      const row = el('div', 'chat-row');
      const b = raw('button', 'chat-link' + (c.id === state.chat ? ' selected' : ''), c.title === '新しい会話' ? t(c.title) : c.title); b.dataset.chat = c.id; b.onclick = act(() => selectChat(c.id));
      const menu = el('button', 'chat-menu', '…'); menu.type = 'button'; menu.title = t('名前を変える・削除'); menu.setAttribute('aria-label', L(c.title + ' の操作', 'Actions for ' + c.title));
      menu.onclick = act(async (e) => { e.stopPropagation(); await chatMenu(c, menu); });
      row.append(b, menu); $('#chats').append(row);
    }
  }
  return chats;
}
// 状態の経過秒(思考 ON の小さい LLM は返事まで 5〜30 秒、生成中は CPU で動くのでさらに遅い。無反応に見えないように)
const activity = {chat: null, status: 'idle', since: Date.now(), waiting: false, reasoning: 0, queue: 0, busy: false};
const QUEUE_NOTE_S = 5;      // 順番待ちの案内を出すまで(すぐ順番が来るときに、ちらつかせない)
// 待たせている理由(返事が出る場所 = 会話の最後に出す。右上の札に続けると、題名が押しつぶされて画面が横にはみ出す)
function waitReason(secs) {
  if (activity.status !== 'thinking' || activity.chat !== state.chat) return '';      // 会話を替えた直後は、まだ前の会話の状態
  if (activity.ensuring >= 10 && activity.waiting) return L('Studio の生成が終わるまで、LLM を待っています。', 'Waiting for the studio to finish generating before the LLM runs.');
  if (activity.busy) return L('LLM が混み合っています。少し待って、自動で送り直します。', 'The LLM is busy. Retrying automatically in a moment.');
  if (secs >= QUEUE_NOTE_S && activity.queue) return L(`LLM が混み合っています。先に ${activity.queue} 件の依頼があるので、順番が来たら答えます。`,
    `The LLM is busy: ${activity.queue} ${activity.queue === 1 ? 'request is' : 'requests are'} ahead. The reply starts when your turn comes.`);
  if (secs >= 45 && activity.waiting) return L('生成中は LLM が CPU で動くので、返事が遅くなります。', 'The LLM runs on the CPU while generating, so replies are slower.');
  return '';
}
function renderWaitReason(text) {
  let note = $('#wait-note');
  if (!text) { note?.remove(); return; }
  const timeline = $('#timeline'), finished = $('#finished');
  const nearBottom = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 180;
  const added = !note;
  if (added) { note = el('div', 'wait-note'); note.id = 'wait-note'; note.append(el('span', 'spinner'), el('span')); }
  const before = finished ? ($('#take-comparisons') || finished) : null;
  if (added || note.nextElementSibling !== before) timeline.insertBefore(note, before);      // あとから増えた発言や下書きの下へ
  if (note.lastChild.textContent !== text) note.lastChild.textContent = text;
  if (added && nearBottom) timeline.scrollTop = timeline.scrollHeight;
}
function renderState() {
  const label = t(labels[activity.status] || activity.status);
  const secs = Math.floor((Date.now() - activity.since) / 1000);
  let text = label;
  if (activity.status === 'thinking' || activity.status === 'running') {
    text += L(` ${secs}秒`, ` ${secs}s`);
    if (activity.status === 'thinking' && activity.reasoning) text += L(` · 思考 ${activity.reasoning}字`, ` · thought ${activity.reasoning} chars`);
  }
  // Studio 側で生成が走っている間(会話は待機中でも監視が動いている)は、小さな回る印で知らせる(2026-12-04)
  const generating = activity.status === 'idle' && activity.waiting;
  if (generating) text = L('Studio で生成中', 'Studio is generating');
  $('#state').textContent = text;
  $('#state').classList.toggle('busy', generating || activity.status === 'thinking' || activity.status === 'running');
  if (generating) $('#state').prepend(el('span', 'spinner'));
  renderWaitReason(waitReason(secs));
}
setInterval(renderState, 1000);

// 返事の下書き(stream で届いた分)を、処理中だけ短い間隔で読んで流す。本文が来たら「YUZU(入力中)」として表示し、確定した返事が届いたら消す
function removeDraft() { $('#draft')?.remove(); activity.reasoning = 0; activity.queue = 0; activity.busy = false; }
function renderDraft(d) {
  activity.reasoning = d.reasoning || 0; activity.queue = d.queue || 0; activity.busy = !!d.busy;
  if (!d.text) { $('#draft')?.remove(); return; }
  let article = $('#draft');
  if (!article) {
    article = el('article', 'event assistant draft'); article.id = 'draft';
    article.append(el('div', 'speaker', 'YUZU · 入力中'), el('div', 'prose'));
    const finished = $('#finished');
    if (finished) $('#timeline').insertBefore(article, $('#take-comparisons') || finished); else $('#timeline').append(article);
  }
  const nearBottom = $('#timeline').scrollHeight - $('#timeline').scrollTop - $('#timeline').clientHeight < 180;
  article.querySelector('.prose').textContent = d.text;
  if (nearBottom) $('#timeline').scrollTop = $('#timeline').scrollHeight;
}
let drafting = false;
setInterval(async () => {
  if (drafting || !state.chat || activity.status !== 'thinking') return;
  drafting = true;
  const chat = state.chat;
  try { const d = await api(`/chats/${chat}/draft`); if (state.chat === chat && activity.status === 'thinking') renderDraft(d); } catch (e) { /* 次の回で */ }
  finally { drafting = false; }
}, 400);

// 完了・失敗・承認待ちの知らせ: 画面を見ていないとき(別のタブ・最小化)はブラウザの通知と、タブの題の印
const notice = {chat: null, watches: null, approvals: null, baseTitle: document.title, mark: ''};
function setMark(mark) { notice.mark = mark; document.title = mark ? `${mark} · ${notice.baseTitle}` : notice.baseTitle; }
document.addEventListener('visibilitychange', () => { if (!document.hidden) setMark(''); });
window.addEventListener('focus', () => setMark(''));
function tell(mark, body) {
  if (!document.hidden && document.hasFocus()) return;     // 見ている間は画面の表示で足りる
  setMark(mark);
  try { if ('Notification' in window && Notification.permission === 'granted') new Notification('YUZU Creator Agent', {body, tag: 'yuzu-' + mark}); } catch (e) { /* 通知が使えない環境 */ }
}
function askNotifyPermission() {      // 送信のときに一度だけ聞く(ブラウザはユーザーの操作の中でしか聞かせてくれない)
  try { if ('Notification' in window && Notification.permission === 'default') Notification.requestPermission(); } catch (e) { /* 無視 */ }
}
function notifyChanges(chat) {
  const watches = new Map((chat.watches || []).map(w => [w.type + ':' + w.id, w]));
  if (notice.chat === chat.id && notice.watches) {
    for (const [key, w] of watches) {
      const before = notice.watches.get(key);
      if (before && before.active && !w.active) {
        const status = w.data?.status || w.data?.state;
        const what = w.type === 'project' ? (w.kind === 'short' ? L('ショート動画', 'Short video') : 'MV') : L('生成', 'Generation');
        if (status === 'completed') tell(t('✓ 完成'), L(`${what}が完成しました(${w.id})`, `${what} finished (${w.id})`));
        else tell(t('⚠ 停止'), L(`${what}が止まりました: ${status || '不明'}(${w.id})`, `${what} stopped: ${status || 'unknown'} (${w.id})`));
      }
    }
    if ((chat.approvals || []).length && !notice.approvals) tell(t('● 承認待ち'), L('承認をお待ちしています: ', 'Waiting for your approval: ') + chat.approvals[0].name);
  }
  notice.chat = chat.id; notice.watches = watches; notice.approvals = (chat.approvals || []).length;
}

async function refresh() {
  const id = state.chat; if (!id) return;
  const chat = await api('/chats/' + id); if (state.chat !== id) return;
  renderProduction(chat);
  const {title, latest} = chatTitles(chat);
  const clip = (text, n) => { const chars = Array.from(text.replace(/\s+/g, ' ')); return chars.length > n ? chars.slice(0, n).join('') + '…' : chars.join(''); };
  $('#title').textContent = clip(t(title), 80); $('#title').title = t(title);
  $('#latest').hidden = !latest; $('#latest').textContent = latest ? L('最新の依頼: ', 'Latest request: ') + clip(latest, 100) : ''; $('#latest').title = latest || '';
  if (activity.chat !== chat.id || activity.status !== chat.status) {
    if (activity.chat !== chat.id || chat.status !== 'thinking') removeDraft();
    activity.chat = chat.id; activity.status = chat.status; activity.since = Date.now();
  }
  activity.waiting = (chat.watches || []).some(w => w.active);
  activity.ensuring = chat.llm_ensuring_s || 0;
  renderState();
  notifyChanges(chat);
  if (document.activeElement !== $('#auto')) $('#auto').checked = !!chat.auto;
  if (document.activeElement !== $('#review-mode')) $('#review-mode').value = chat.review || 'auto';
  state.busy = chat.status !== 'idle'; $('#send').disabled = state.busy || uploading; $('#stop').hidden = !state.busy;
  if (chat.events.length && $('#empty')) $('#empty').remove();
  state.finished = chat.finished || [];
  let added = false;
  const nearBottom = $('#timeline').scrollHeight - $('#timeline').scrollTop - $('#timeline').clientHeight < 180;
  for (const e of chat.events) if (e.seq > state.lastSeq) { if (e.kind === 'assistant') removeDraft(); renderEvent(e); state.lastSeq = e.seq; added = true; }
  if (!chat.events.length && !$('#empty')) emptyState();
  renderFinished(chat);
  renderComparisons(chat);
  if (added && nearBottom) $('#timeline').scrollTop = $('#timeline').scrollHeight;
  const approvalKey = JSON.stringify(chat.approvals);
  if (approvalKey !== state.approvalKey) {
    state.approvalKey = approvalKey; $('#approvals').replaceChildren();
    for (const a of chat.approvals) {
      const card = el('div', 'approval');
      card.append(el('h3', '', a.name === 'delete_media' ? '永久削除の確認' : (a.summary?.title || 'この操作を実行しますか？')));
      card.append(el('p', 'prose', a.summary?.text || a.name));
      const params = el('details'); params.append(el('summary','','詳しい設定'), raw('pre', '', JSON.stringify(a.args, null, 2))); card.append(params);
      card.append(el('p', 'small', a.name === 'delete_media' ? '指定した素材は元に戻せません。IDを確認してください。' : '生成・解析ではGPUやメモリを使用する場合があります。'));
      const yes = el('button', a.name === 'delete_media' ? 'danger' : 'primary', '承認して実行');
      const no = el('button', '', '実行しない');
      const decide = (v) => act(async () => { yes.disabled = no.disabled = true; try { await post(`/chats/${id}/approvals/${a.id}`, {approved: v}); await refresh(); } finally { yes.disabled = no.disabled = false; } });
      yes.onclick = decide(true); no.onclick = decide(false); card.append(yes, no); $('#approvals').append(card);
    }
  }
  const watchKey = JSON.stringify(chat.watches);
  if (watchKey !== state.watchKey) {
    state.watchKey = watchKey; $('#watches').replaceChildren();
    for (const w of chat.watches) {
      const status = w.data.status || w.data.state || '不明';
      const box = el('div', 'watch'); box.append(el('strong', '', (w.type === 'job' ? '生成' : '制作') + ' · ' + status), raw('span', '', w.id), el('span', '', w.data.message || ''));
      if (w.active) { const s = el('span', 'small busy'); s.append(el('span', 'spinner'), document.createTextNode(t('15秒ごとに確認中'))); box.append(s); }
      $('#watches').append(box);
    }
  }
}
let finishedKey = '';
let comparisonKey = '';
function renderComparisons(chat) {
  const key=JSON.stringify([chat.id,chat.status,chat.comparisons]);
  if($('#take-comparisons')&&comparisonKey===key)return;
  comparisonKey=key;
  let section=$('#take-comparisons');
  if(!section){section=el('section','take-comparisons');section.id='take-comparisons';$('#timeline').insertBefore(section,$('#finished'));}
  section.replaceChildren();section.hidden=!(chat.comparisons||[]).length;
  if(section.hidden)return;
  section.append(el('h2','','修正前後・テイク比較'));
  for(const comparison of chat.comparisons){
    section.append(el('h3','',`シーン ${comparison.index} (${comparison.project})`));
    if(comparison.takes.length<2)section.append(el('p','small','保存されているテイクはまだ1つです。再生成後は元のテイクと並べて比較できます。'));
    const grid=el('div','comparison-grid');
    for(const [index,take] of comparison.takes.entries()){
      if(!take.url.startsWith('/media/'))continue;
      const card=el('article','finished-card');
      card.append(el('strong','',`${index===0?'A':'B'} · ${take.take_id}${take.active?'（現在採用中）':''}`));
      const player=el('video');player.src=take.url+'#t=0.1';player.controls=true;player.preload='metadata';card.append(player);
      const choose=el('button','',take.active?'採用中':'このテイクの採用を依頼');choose.disabled=take.active||chat.status!=='idle';choose.type='button';
      choose.onclick=act(async()=>{await post(`/chats/${chat.id}/messages`,{lang,text:L(`${comparison.kind}プロジェクト ${comparison.project} のシーン${comparison.index}は、テイク ${take.take_id} を採用してください。`,`For ${comparison.kind} project ${comparison.project}, scene ${comparison.index}, please use take ${take.take_id}.`)});await refresh();});
      card.append(choose);grid.append(card);
    }
    section.append(grid);
  }
}
// 完成品のカード(会話の流れの中、完了の知らせの位置に出す。2026-12-05: 画面の下に固定していたが、会話がその上に積み上がって戸惑う、
// Claude Code や Codex のように流れの中に出してスクロールさせる、という指摘で変更)
function finishedCard(a) {
    const card = el('article','finished-card');
    const type = a.mime.startsWith('video/') ? 'video' : a.mime.startsWith('audio/') ? 'audio' : 'img';
    const player = el(type);
    player.src = a.url + (type === 'video' ? '#t=0.1' : '');     // 先頭のコマを描く(metadata だけだと黒いことがある)
    if (type === 'img') { player.alt = a.title; player.loading='lazy'; }
    else { player.controls=true; player.preload='metadata'; }
    card.append(raw('h3','', t(a.assembled ? '完成動画' : type==='video' ? '生成動画' : type==='audio' ? '生成音楽' : '生成画像')),player);
    const links = el('div','finished-links');
    const open = el('a','','原本を開く'); open.href=a.url; open.target='_blank'; open.rel='noopener';
    const download = el('a','','ダウンロード'); download.href=a.url; download.download=a.name;
    links.append(open,download);
    // 画面は Studio の操作を直接は実行しない(エージェントは「言葉で頼めて、結果が見える」まで)。ボタンは言葉を入力欄に入れるだけ。送るのはあなた、作るのは LLM
    if (!a.assembled && a.media_id && type !== 'audio') {
      const more = el('button','', type === 'video' ? 'もう 1 本' : 'もう 1 枚'); more.type = 'button'; more.title = t('入力欄に言葉を入れます(送るのはあなた、作るのはエージェント)');
      more.onclick = () => suggest(type === 'video'
        ? L(`完成品 ${a.name}(ID ${a.media_id})を、同じ指示・同じ設定で seed だけ変えてもう 1 本作って`, `Make one more of ${a.name} (ID ${a.media_id}) with the same prompt and settings, only a new seed`)
        : L(`完成品 ${a.name}(ID ${a.media_id})を、同じ指示・同じ設定で seed だけ変えてもう 1 枚作って`, `Make one more of ${a.name} (ID ${a.media_id}) with the same prompt and settings, only a new seed`));
      links.append(more);
    }
    if (type === 'img' && a.media_id) {
      const ref = el('button','','参照に使う'); ref.type = 'button'; ref.title = t('入力欄に言葉を入れます(送るのはあなた、作るのはエージェント)');
      ref.onclick = () => suggest(L(`画像 ${a.media_id}(${a.name})を参照にして、`, `Using image ${a.media_id} (${a.name}) as the reference, `));
      links.append(ref);
    }
    card.append(links,raw('div','small',a.title));
    if (a.prompt) card.append(raw('div','small finished-prompt',L('指示: ', 'Prompt: ') + (a.prompt.length > 160 ? a.prompt.slice(0,160) + '…' : a.prompt)));
    return card;
}
// 進捗監視の結果(完了)に対応する完成品。url で突き合わせる
function finishedFor(e) {
  const urls = new Set((e.assets || []).map(a => a.url));
  return (state.finished || []).filter(a => urls.has(a.url));
}
function renderFinished(chat) {
  $('#jump-finished').hidden = true;
  $('#finished')?.remove();
}
let productionKey = '';
$('#jump-finished').onclick = () => $('#finished')?.scrollIntoView({behavior:'smooth',block:'start'});
function renderProduction(chat) {
  const key = JSON.stringify([chat.id,chat.status,chat.production,chat.scene_checks,chat.budgets,chat.watches]);
  if (productionKey === key) return;
  productionKey = key;
  const root = $('#production-content'); root.replaceChildren();
  const p = chat.production || {};
  const stage = {planning:'企画',trial:'試作',production:'本制作',review:'確認',revision:'部分修正',finished:'完成'};
  // 記録(コードが事実から書く): 段階・依頼の原文・素材・前回の問題。要約(LLM が書く): 目的・世界観・人物・決定・次の作業。
  root.append(el('h4','memo-heading',L('記録','Record')));
  root.append(raw('div','',`${t(stage[p.stage] || '企画')} · ${p.aspect || '16:9'} · ${p.quality || 'fast'} · ${t(p.workflow === 'full' ? '本制作から' : '短い試作から')}`));
  for (const item of p.requests || []) root.append(raw('div','small', L('依頼: ','Request: ') + item));
  for (const a of p.materials || []) root.append(raw('div','small',`${a.kind === 'audio' ? L('曲','Song') : L('画像','Image')}: ${a.name}`));
  if (p.last_error) root.append(raw('p','error',L('前回の問題: ','Last problem: ')+p.last_error));
  root.append(el('h4','memo-heading',L('要約(LLM)','Summary (LLM)')));
  for (const [k,label] of [['purpose','目的'],['concept','世界観'],['character','人物'],['next_action','次の作業']]) if (p[k]) root.append(raw('p','',`${t(label)}: ${p[k]}`));
  for (const item of p.decisions || []) root.append(raw('div','', L('決定: ','Decided: ') + item));
  for (const item of p.avoid || []) root.append(raw('div','', L('避けること: ','Avoid: ') + item));
  const verdicts = {unchecked:'未確認',pass:'フレーム確認済み',revise:'要修正',uncertain:'判定保留'};
  for (const s of chat.scene_checks || []) {
    const card = el('div','scene-check');
    const verdict = s.data?.weak && s.verdict === 'pass' ? '要確認(LLM の目は参考)'
      : s.data?.weak && s.verdict === 'revise' ? '要修正?(LLM の目は参考)' : (verdicts[s.verdict] || s.verdict);
    card.append(raw('strong','',`${s.kind} / ${L('シーン','Scene ')}${s.idx}: ${t(verdict)}`));
    for (const issue of s.data.issues || []) card.append(raw('div','',issue));
    if (s.data.fix) card.append(raw('div','',L('修正案: ','Suggested fix: ')+s.data.fix));
    root.append(card);
  }
  const buttons = el('div','production-actions');
  const actions = [['制作案をまとめる','制作メモと添付素材を確認し、決まったことは聞き直さず、足りない設定はおすすめで制作案をまとめてください。今回は新規生成せず提案だけお願いします。'],['試作を提案','制作メモに沿って5秒の代表シーンの試作を提案してください。'],['続き・復旧を確認','制作メモとStudioの進捗を確認し、完了した部分を残して次の作業や復旧方法を提案してください。']];
  if (p.stage === 'trial') actions.push(['試作を採用して本制作へ','最新の試作を採用します。制作メモの素材と決定済み設定を引き継いで本制作を提案してください。'],['試作の修正を相談','最新の試作の確認結果をもとに修正案をまとめてください。本制作はまだ始めないでください。']);
  for (const [label,text] of actions) {
    const b = el('button','',label); b.type='button'; b.onclick=()=>{ $('#message').value=t(text); $('#message').focus(); }; buttons.append(b);
  }
  root.append(buttons);
  for (const w of chat.watches || []) if (w.type==='project') {
    const box=el('div','automation-budget');
    box.append(el('strong','',`${w.kind} / ${w.id} のおまかせ回数`));
    const existing=(chat.budgets || []).find(b=>b.project===w.id&&b.kind===w.kind);
    if(existing) box.append(el('p','small',`残り: 再生成${existing.retries}回・復旧${existing.recoveries}回（24時間以内）`));
    const retries=el('select'), recovery=el('select');
    retries.setAttribute('aria-label',t('許可するシーン再生成回数')); recovery.setAttribute('aria-label',t('許可する復旧回数'));
    for(let n=0;n<=3;n++){const o=el('option','',`再生成 ${n}回`);o.value=String(n);retries.append(o);}
    for(let n=0;n<=2;n++){const o=el('option','',`復旧 ${n}回`);o.value=String(n);recovery.append(o);}
    const save=el('button','','この範囲で許可・更新');save.type='button';save.disabled=chat.status!=='idle';
    save.onclick=act(async()=>{await post(`/chats/${chat.id}/budget`,{project_id:w.id,kind:w.kind,retries:Number(retries.value),recoveries:Number(recovery.value)});await refresh();});
    box.append(retries,recovery,save);root.append(box);
    const compareBox=el('div','automation-budget'), scene=el('input');scene.type='number';scene.min='1';scene.max='1000';scene.value='1';scene.setAttribute('aria-label',t('比較するシーン番号'));
    const compare=el('button','','テイク比較を頼む');compare.type='button';compare.title=t('入力欄に言葉を入れます(送るのはあなた、作るのはエージェント)');
    compare.onclick=()=>suggest(L(`${w.kind} プロジェクト ${w.id} のシーン ${Number(scene.value)} のテイクを並べて見せて(list_scene_takes)`,`Show the takes of scene ${Number(scene.value)} of ${w.kind} project ${w.id} side by side (list_scene_takes)`));
    compareBox.append(el('span','','シーン'),scene,compare);root.append(compareBox);
    const review=el('button','','品質確認を続ける');review.type='button';review.disabled=chat.status!=='idle';
    review.onclick=act(async()=>{await post(`/chats/${chat.id}/messages`,{lang,text:L(`${w.kind}プロジェクト ${w.id} の品質確認を続けてください。保存済みの判定を維持し、未確認シーンだけフレームを確認してrecord_scene_checkへ短く保存してください。今回は検査と記録だけ行い、生成・再生成・テイク変更は行わないでください。`,`Continue the quality review of ${w.kind} project ${w.id}. Keep saved verdicts, check frames only for unchecked scenes and save them briefly with record_scene_check. Only inspect and record this time; no generation, regeneration or take changes.`)});await refresh();});
    root.append(review);
  }
}
$('#new-chat').onclick = act(async () => { const c = await post('/chats'); await selectChat(c.id); await renderChats(); $('#message').focus(); });
// 書いた文を持ったまま新しい会話へ(縮退で、終わった仕事に引きずられるのを避ける。送るのはユーザー)
$('#new-chat-send').onclick = act(async () => { const text = $('#message').value; const c = await post('/chats'); await selectChat(c.id); await renderChats(); $('#message').value = text; $('#message').focus(); });
$('#composer').onsubmit = act(async (e) => { e.preventDefault(); askNotifyPermission(); const chat = state.chat; const attachments = [...draft(chat)]; const text = $('#message').value.trim() || (attachments.length ? t('添付した素材を使いたいです。用途を相談させてください。') : ''); if (!text || state.busy || uploading) return; $('#send').disabled = true; await post(`/chats/${chat}/messages`, {text, lang, attachment_ids: attachments.map(a => a.attachment_id)}); drafts.set(chat, []); if (state.chat === chat) { $('#message').value = ''; renderAttachments(); } await refresh(); await renderChats(); });
$('#attach').onclick = () => $('#files').click();
$('#files').onchange = act(() => uploadFiles([...$('#files').files]));
let dragDepth = 0;
document.addEventListener('dragenter', e => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); dragDepth++; $('#drop-zone').classList.add('dragover'); } });
document.addEventListener('dragover', e => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; } });
document.addEventListener('dragleave', () => { if (--dragDepth <= 0) { dragDepth = 0; $('#drop-zone').classList.remove('dragover'); } });
document.addEventListener('drop', act(async e => { e.preventDefault(); dragDepth = 0; $('#drop-zone').classList.remove('dragover'); await uploadFiles([...e.dataTransfer.files]); }));
$('#message').addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!state.busy) $('#composer').requestSubmit(); } });
$('#stop').onclick = act(async () => { await post(`/chats/${state.chat}/stop`); await refresh(); });
$('#review-mode').onchange = act(async () => { if (!state.chat) return; await post(`/chats/${state.chat}/review`, {mode: $('#review-mode').value}); await refresh(); });
$('#auto').onchange = act(async () => { if (!state.chat) return; await post(`/chats/${state.chat}/auto`, {enabled: $('#auto').checked}); await refresh(); });
$('#test-connection').onclick = act(async () => { const b = $('#test-connection'); b.disabled = true; b.textContent = t('画像入力も確認中…'); try { const r = await post('/connection-test'); showError(r.ok ? 'LLM接続OK · 画像認識: ' + (r.vision_status || '未確認') : '指定のモデルが見つかりません'); await connectionStatus(); } finally { b.disabled = false; b.textContent = t('LLM 接続を確認'); } });
// 使う LLM の選択。選択肢は管理役が持つ(GET /api/llms)。status の llm_choice が変わったときだけ読み直す(1.5 秒ごとの status では聞かない)
const llmPick = {shown: null, loading: false, options: []};
function llmLabel(c) { return (c.kind === 'api' ? L('API: ', 'API: ') : L('同梱: ', 'Bundled: ')) + c.label; }
function renderLlmSelect(data) {
  const sel = $('#llm-select');
  sel.replaceChildren(...data.choices.map(c => {
    const o = el('option', '', llmLabel(c)); o.value = c.id; o.disabled = !c.available;
    o.title = c.note ? t(c.note) : ''; return o;
  }));
  sel.value = data.selected; llmPick.options = data.choices; llmPick.shown = data.selected; llmPick.fixed = !!data.fixed;
  const picked = data.choices.find(c => c.id === data.selected);
  sel.title = llmPick.lastTitle = data.fixed ? t('設定(config.toml)の LLM を使っています') : (picked?.kind === 'bundled' || !picked ? t('同梱 LLM はスタジオのプロンプト強化などと共有します。読み込み直しに数十秒かかります') : (picked.note || ''));
}
async function loadLlms() {
  if (llmPick.loading) return; llmPick.loading = true;
  try { renderLlmSelect(await api('/llms')); } catch (e) { /* 管理役がまだ起きていない。次の status で再試行 */ llmPick.shown = null; } finally { llmPick.loading = false; }
}
$('#llm-select').onchange = async () => {
  const sel = $('#llm-select'), want = sel.value;
  sel.disabled = true;
  try { showError(''); renderLlmSelect(await api('/llm', {method: 'PUT', body: JSON.stringify({id: want})})); await connectionStatus(); }
  catch (e) { showError(e.message); sel.value = llmPick.shown || ''; }
};
async function connectionStatus() {
  const status = await api('/status');
  if (llmPick.shown === null || (status.llm_choice && status.llm_choice !== llmPick.shown)) await loadLlms();
  const llmBusy = status.busy_chats > 0 || state.busy;       // 返事を作っている間・承認を待っている間は替えられない
  $('#llm-select').disabled = !!llmPick.fixed || llmBusy;
  if (llmBusy && !llmPick.fixed) $('#llm-select').title = t('返事を作っている会話か、承認を待っている会話があるので替えられません。終わるか止めてから替えてください。');
  else if (llmPick.lastTitle !== undefined) $('#llm-select').title = llmPick.lastTitle;
  const llmLine = status.provider === 'studio'
    ? (status.kind === 'api' ? L('API: ', 'API: ') : L('同梱 LLM: ', 'Bundled LLM: ')) + (status.model_label || t('(起動待ち)')) + (status.context_tokens ? L(` · 文脈 ${status.context_tokens}`, ` · context ${status.context_tokens}`) : '') + (status.thinking ? L(' · 思考 ON', ' · thinking on') : '')
    : `${status.model_label || status.model}\n${status.base_url}` + (status.thinking ? L(' · 思考 ON', ' · thinking on') : '');
  $('#connection').textContent = `${llmLine}\nMCP ${t(status.mcp_connected ? '接続済み' : '未接続')} · ${status.tools} tools${status.tools_mode === 'core' ? t('(絞り込み)') : ''}\n${L('画像認識', 'Image input')}: ${t(status.vision_status || '未確認')}${status.vision_weak ? L(' · 判定は参考', ' · verdicts advisory') : ''}`;
  $('#vision-note').textContent = status.vision ? t('生成完了後、画像・動画フレームを自動確認します。修正・再生成は承認後に実行。画像入力は直近4枚・長辺1024pxまで。連続動作・音声は直接確認できません。') : L('生成・変更・削除は承認後に実行。画像認識: ' + (status.vision_status || '未確認') + '。自動品質確認は判定保留になります。', 'Generating, changing and deleting run after your approval. Image input: ' + t(status.vision_status || '未確認') + '. The automatic review will stay undecided.');
  return status;
}
for (const b of document.querySelectorAll('[data-lang]')) { b.classList.toggle('active', b.dataset.lang === lang); b.onclick = () => { if (b.dataset.lang !== lang) setLang(b.dataset.lang); }; }
async function init() {
  const status = await connectionStatus();
  if (status.mcp_error) showError(status.mcp_error);
  const chats = await renderChats(); const saved = localStorage.getItem('yuzu-chat');
  await selectChat(chats.find(c => c.id === saved)?.id || chats[0]?.id || (await post('/chats')).id);
  await renderChats();
}
act(init)();
setInterval(async () => { if (state.fetching) return; state.fetching = true; try { await refresh(); await renderChats(); await connectionStatus(); } catch (e) { showError(e.message); } finally { state.fetching = false; } }, 1500);
