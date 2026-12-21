# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import asyncio
import base64
import io
import json

from PIL import Image
from test_agent import config, setup, call, pending, tool


def preview():
    out = io.BytesIO()
    Image.new('RGB',(100,100),'red').save(out,format='PNG')
    return {'type':'image','mimeType':'image/png','data':base64.b64encode(out.getvalue()).decode()}


async def test_mcp_preview_is_sent_to_vision_after_tool_response(config):
    agent,store,mcp,llm,chat = setup(config,call('get_job',{'job_id':'job-1'}))
    async def capabilities(): return {'vision':True}
    llm.ensure_capabilities = capabilities
    async def result(name,args):
        return {'content':[{'type':'text','text':'{"job_id":"job-1","status":"completed"}'},preview()]}
    mcp.call = result
    agent.submit(chat,'生成結果を確認して')
    await agent.tasks[chat]
    messages = llm.requests[1]
    assert messages[-3]['role'] == 'tool'
    assert messages[-2]['role'] == 'user'
    assert messages[-2]['content'][1]['type'] == 'image_url'
    assert messages[-1]['role'] == 'user' and '現在の状態' in messages[-1]['content']
    assert '_internal' not in str(messages)
    assert 'data:image' not in str(store.messages(chat))
    store.db.close()


async def test_completed_generation_review_once_then_regeneration_needs_approval(config):
    agent,store,mcp,llm,chat = setup(config,call('generate_image',{'prompt':'corrected image'}))
    async def capabilities(): return {'vision':True}
    llm.ensure_capabilities = capabilities
    store.message(chat,{'role':'user','content':'猫の画像を生成して'})
    normalized = agent.media.normalize({'content':[{'type':'text','text':'{"job_id":"job-1","status":"completed"}'},preview()]})
    watch = {'chat':chat,'type':'job','id':'job-1','kind':''}
    agent.queue_review(watch,normalized)
    agent.queue_review(watch,normalized)
    assert store.db.execute('SELECT count(*) FROM reviews').fetchone()[0] == 1
    agent.start_reviews()
    task = agent.tasks[chat]
    a = await pending(agent,store,chat)
    assert not mcp.calls
    assert '品質確認' in llm.requests[0][-2]['content'][0]['text']      # [-1] は現在の状態
    agent.decide(chat,a['id'],False)
    await task
    assert not mcp.calls
    assert store.chat(chat)['status'] == 'idle'
    agent.start_reviews()
    assert store.db.execute("SELECT count(*) FROM reviews WHERE state='queued'").fetchone()[0] == 0
    store.db.close()


async def test_review_queued_while_user_is_busy(config):
    agent,store,mcp,llm,chat = setup(config)
    store.status(chat,'approval')
    agent.queue_review({'chat':chat,'type':'project','id':'mv-1','kind':'mv'},
        {'objects':[{'project_id':'mv-1','state':'completed'}],'text':'completed','assets':[]})
    agent.start_reviews()
    assert chat not in agent.tasks
    assert store.db.execute('SELECT state FROM reviews').fetchone()[0] == 'queued'
    store.db.close()


async def test_failed_model_review_is_not_marked_done(config):
    agent,store,mcp,llm,chat=setup(config)
    async def capabilities():return {'vision':True}
    async def fail(*args):raise RuntimeError('LLM unavailable')
    llm.ensure_capabilities=capabilities
    llm.complete=fail
    normalized=agent.media.normalize({'content':[{'type':'text','text':'{"job_id":"job-1","status":"completed"}'},preview()]})
    agent.queue_review({'chat':chat,'type':'job','id':'job-1','kind':''},normalized)
    agent.start_reviews()
    await agent.tasks[chat]
    assert store.db.execute('SELECT state FROM reviews').fetchone()[0]=='failed'
    assert store.chat(chat)['status']=='idle'
    store.db.close()


def started_image_job(store, chat, request):
    store.message(chat, {'role': 'user', 'content': request})
    store.event(chat, 'user', {'text': request, 'attachments': []})
    store.event(chat, 'tool_start', {'name': 'generate_image', 'args': {'prompt': 'a woman with long black hair'}})
    store.event(chat, 'tool_result', {'name': 'generate_image', 'text': '{"job_id": "job-1", "status": "queued"}', 'assets': []})


def finished_image(agent):
    return agent.media.normalize({'content': [{'type': 'text', 'text': '{"job_id":"job-1","status":"completed","outputs":[{"id":"img-9"}]}'}, preview()]})


async def test_finished_image_continues_the_request_to_make_a_music_video(config):
    # 2026-12-21: 「画像を生成して、その画像と曲で MV を作って」が画像の完成で止まった
    agent, store, mcp, llm, chat = setup(config, call('create_music_video', {'image_id': 'img-9', 'song_id': 'song-1', 'aspect': '16:9'}))
    mcp.tools['create_music_video'] = tool('create_music_video', {'song_id': {'type': 'string'}, 'image_id': {'type': 'string'}, 'aspect': {'type': 'string'}}, ['song_id', 'image_id'])
    started_image_job(store, chat, '黒髪の女性の画像を生成して、その画像と曲 song-1 で MV を作ってください')
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-1', 'kind': ''}, finished_image(agent))
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-1', 'kind': ''}, finished_image(agent))
    assert store.db.execute('SELECT count(*) FROM reviews').fetchone()[0] == 1
    agent.start_reviews()
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a['name'] == 'create_music_video'                         # 続きは承認カードを通る
    sent = json.dumps(llm.requests[0], ensure_ascii=False)
    assert 'img-9' in sent and 'song-1' in sent
    agent.decide(chat, a['id'], False)
    await task
    assert store.chat(chat)['status'] == 'idle'
    assert any('依頼の続きを進めます' in (e.get('text') or '') for e in store.snapshot(chat)['events'] if e['kind'] == 'notice')
    store.db.close()


async def test_finished_image_does_not_continue_a_request_for_just_an_image(config):
    agent, store, mcp, llm, chat = setup(config)
    started_image_job(store, chat, '黒髪の女性の画像を生成して')
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-1', 'kind': ''}, finished_image(agent))
    assert all(json.loads(r[0]).get('type') != 'follow_up' for r in store.db.execute('SELECT data FROM reviews'))
    store.db.close()


async def test_finished_image_does_not_continue_after_a_newer_request(config):
    agent, store, mcp, llm, chat = setup(config)
    started_image_job(store, chat, '画像を生成して、その画像で MV を作って')
    store.event(chat, 'user', {'text': 'やっぱり MV はやめて、画像だけでいいです', 'attachments': []})
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-1', 'kind': ''}, finished_image(agent))
    assert all(json.loads(r[0]).get('type') != 'follow_up' for r in store.db.execute('SELECT data FROM reviews'))
    store.db.close()


def test_trial_style_is_limited_to_the_studio_styles():
    # 2026-12-21: E4B が generate_trial の style に 'photorealistic' を書き、studio が 400 で断った
    import ast, pathlib
    from yuzu_agent.production import SCHEMAS
    src = (pathlib.Path(__file__).resolve().parents[2] / 'studio' / 'styles.py').read_text(encoding='utf-8')
    styles = next(set(ast.literal_eval(n.value).keys()) for n in ast.parse(src).body
                  if isinstance(n, ast.Assign) and getattr(n.targets[0], 'id', '') == 'STYLES')
    assert set(SCHEMAS['generate_trial'][1]['properties']['style']['enum']) == styles


async def test_follow_up_waits_for_the_other_generation_and_passes_both_materials(config):
    """画像と音楽を両方頼んだ MV は、片方の完成では続けず、両方そろってから両方の素材 ID で続ける。"""
    agent, store, mcp, llm, chat = setup(config, call('create_music_video', {'image_id': 'img-9', 'song_id': 'aud-3'}))
    mcp.tools['create_music_video'] = tool('create_music_video', {'song_id': {'type': 'string'}, 'image_id': {'type': 'string'}}, ['song_id', 'image_id'])
    request = '画像と音楽を作って、それで MV を作ってください'
    store.message(chat, {'role': 'user', 'content': request})
    store.event(chat, 'user', {'text': request, 'attachments': []})
    for name, job in (('generate_music', 'job-m'), ('generate_image', 'job-i')):
        store.event(chat, 'tool_start', {'name': name, 'args': {}})
        store.event(chat, 'tool_result', {'name': name, 'text': json.dumps({'job_id': job, 'status': 'queued'}), 'assets': []})
    store.execute("INSERT INTO watches VALUES (?,?,?,?,?,?)", (chat, 'job', 'job-i', '', '{}', 1))      # 画像はまだ生成中
    music = agent.media.normalize({'content': [{'type': 'text', 'text': '{"job_id":"job-m","status":"completed","outputs":[{"id":"aud-3"}]}'}]})
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-m', 'kind': ''}, music)
    assert store.db.execute('SELECT count(*) FROM reviews').fetchone()[0] == 0                         # 画像を待つ
    store.execute("UPDATE watches SET active=0 WHERE id='job-i'")
    image = agent.media.normalize({'content': [{'type': 'text', 'text': '{"job_id":"job-i","status":"completed","outputs":[{"id":"img-9"}]}'}, preview()]})
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-i', 'kind': ''}, image)
    agent.start_reviews()
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a['name'] == 'create_music_video'
    sent = json.dumps(llm.requests[0], ensure_ascii=False)
    assert '曲 aud-3' in sent and '画像 img-9' in sent
    agent.decide(chat, a['id'], False)
    await task
    store.db.close()


async def test_trial_finished_on_a_small_llm_moves_on_to_the_music_video(config):
    """MV の依頼の試作が終わったら、小さい LLM でも止まらず本制作を承認カードで出す(2026-12-21: ラップトップで試作 1 本で終わった)。"""
    agent, store, mcp, llm, chat = setup(config, call('create_music_video', {'image_id': 'img-9', 'song_id': 'aud-3'}))
    mcp.tools['create_music_video'] = tool('create_music_video', {'song_id': {'type': 'string'}, 'image_id': {'type': 'string'}}, ['song_id', 'image_id'])
    agent.weak_eye = lambda: True
    request = '画像と音楽を作って、それで MV を作ってください'
    store.message(chat, {'role': 'user', 'content': request})
    store.event(chat, 'user', {'text': request, 'attachments': []})
    store.event(chat, 'tool_start', {'name': 'generate_trial', 'args': {}})
    store.event(chat, 'tool_result', {'name': 'generate_trial', 'text': json.dumps({'job_id': 'job-t', 'status': 'queued'}), 'assets': []})
    done = agent.media.normalize({'content': [{'type': 'text', 'text': '{"job_id":"job-t","status":"completed","outputs":[{"id":"vid-1"}]}'}, preview()]})
    agent.queue_review({'chat': chat, 'type': 'job', 'id': 'job-t', 'kind': ''}, done)
    agent.start_reviews()
    task = agent.tasks[chat]
    a = await pending(agent, store, chat)
    assert a['name'] == 'create_music_video'
    assert '試作ができました' in json.dumps(llm.requests[0], ensure_ascii=False)
    agent.decide(chat, a['id'], False)
    await task
    store.db.close()
