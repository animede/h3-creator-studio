# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
import json
import re
from pathlib import Path
import pytest
from test_agent import config, setup, call, pending, tool
from test_review import preview
from yuzu_agent.store import Store
from yuzu_agent.production import UPSCALERS, tool_summary


async def test_production_memo_is_saved_and_injected_after_restart(config):
    agent,store,mcp,llm,chat = setup(config,call('update_production',{'changes':{
        'concept':'休日の午後','aspect':'9:16','decisions':['縦型はユーザー指定'],'avoid':['衣装変更']}}))
    agent.submit(chat,'休日の午後の縦型MV')
    await agent.tasks[chat]
    assert not mcp.calls
    assert store.production(chat)['concept'] == '休日の午後'
    assert '休日の午後' not in llm.requests[1][0]['content']      # system prompt は固定
    assert '休日の午後' in llm.requests[1][-1]['content']      # 制作メモは末尾の状態メッセージに
    store.db.close()
    store = Store(config.data_dir)
    assert store.production(chat)['aspect'] == '9:16'
    assert store.production(chat)['avoid'] == ['衣装変更']
    store.db.close()


async def test_memo_records_are_written_by_code_not_llm(config):
    agent,store,mcp,llm,chat = setup(config,call('update_production',{'changes':{
        'stage':'finished','requests':['でっちあげ'],'operations':['x'],'song_analysis':'y','concept':'夕暮れ'}}))
    agent.submit(chat,'夕暮れの MV を作りたい')
    await agent.tasks[chat]
    memo = store.production(chat)
    assert memo['concept'] == '夕暮れ'
    assert memo['stage'] == 'planning' and memo['requests'] == ['夕暮れの MV を作りたい']
    assert 'operations' not in memo and 'song_analysis' not in memo
    agent.submit(chat,'縦型にして')
    await agent.tasks[chat]
    assert store.production(chat)['requests'] == ['夕暮れの MV を作りたい','縦型にして']
    memo = store.production(chat); memo['last_error'] = '参照画像が見つかりません'; store.save_production(chat, memo)
    agent.submit(chat,'もう一度')
    await agent.tasks[chat]
    assert 'last_error' not in store.production(chat)
    store.db.close()


async def test_trial_is_short_and_requires_approval(config):
    agent,store,mcp,llm,chat = setup(config,call('generate_trial',{'prompt':'A person walking','image_id':'image-1','aspect':'9:16'}))
    agent.submit(chat,'短い試作')
    task = agent.tasks[chat]
    a = await pending(agent,store,chat)
    assert not mcp.calls
    agent.decide(chat,a['id'],True)
    await task
    assert mcp.calls[0][0] == 'generate_video'
    assert mcp.calls[0][1]['seconds'] == 5
    assert mcp.calls[0][1]['resolution'] == '512x896'
    assert store.production(chat)['stage'] == 'trial'
    store.db.close()


async def test_cannot_record_scene_without_actual_frame_evidence(config):
    agent,store,*_,chat = setup(config)
    store.scene_evidence(chat,'mv-1','mv',1)
    args={'project_id':'mv-1','index':1,'verdict':'pass','issues':[]}
    with pytest.raises(ValueError): await agent.production.call(chat,'record_scene_check',args)
    store.scene_evidence(chat,'mv-1','mv',1,True)
    await agent.production.call(chat,'record_scene_check',args)
    assert store.snapshot(chat)['scene_checks'][0]['verdict'] == 'pass'
    store.invalidate_scene(chat,'mv-1','mv',1)
    assert store.snapshot(chat)['scene_checks'][0]['verdict'] == 'unchecked'
    with pytest.raises(ValueError): await agent.production.call(chat,'record_scene_check',args)
    store.db.close()


async def test_old_preview_cannot_restore_evidence_after_scene_retry(config):
    agent,store,mcp,llm,chat = setup(config)
    async def cap(): return {'vision':True}
    llm.ensure_capabilities=cap
    result=agent.media.normalize({'content':[{'type':'text','text':'rows top to bottom are scenes [1].'},preview()]})
    args={'project_id':'mv-1','kind':'mv','scenes':[1]}
    targets=agent.remember_result(chat,'preview_scenes',args,result)
    agent.visual_message(chat,'Scene 1 preview',result['assets'],targets)
    store.invalidate_scene(chat,'mv-1','mv',1)
    store.status(chat,'thinking')
    await agent.run(chat)
    assert store.snapshot(chat)['scene_checks'][0]['evidence'] == 0
    assert '_scene_targets' not in str(llm.requests)
    store.db.close()


async def test_scene_verdict_can_follow_delivered_preview(config):
    agent,store,mcp,llm,chat = setup(config,
        call('preview_scenes',{'project_id':'mv-1','scenes':[1]}),
        call('record_scene_check',{'project_id':'mv-1','index':1,'verdict':'revise','issues':['手が崩れている'],'fix':'手をフレーム外へ'}))
    mcp.tools['preview_scenes']=tool('preview_scenes',{'project_id':{'type':'string'},'scenes':{'type':'array','items':{'type':'integer'}}},['project_id'])
    async def cap(): return {'vision':True}
    llm.ensure_capabilities=cap
    async def response(name,args):
        return {'content':[{'type':'text','text':'rows top to bottom are scenes [1].'},preview()]}
    mcp.call=response
    agent.submit(chat,'シーン1を確認')
    await agent.tasks[chat]
    check=store.snapshot(chat)['scene_checks'][0]
    assert check['verdict']=='revise' and check['evidence']==1
    assert check['data']['fix']=='手をフレーム外へ'
    store.db.close()


async def test_finishing_calls_are_scoped_to_studio_ids(config):
    agent,store,mcp,llm,chat=setup(config)
    async def call(name,args):
        mcp.calls.append((name,args))
        return {'content':[{'type':'text','text':json.dumps({'id':'edit-1','edit_id':'edit-1'})}]}
    mcp.call=call
    await agent.production.call(chat,'prepare_edit',{'name':'仕上げ','clips':[{'id':'video-1','kind':'video','in':1,'out':4}],'audio_mode':'mix','song_id':'song-1','song_db':-9})
    assert mcp.calls[0][0]=='create_edit'
    assert mcp.calls[0][1]['state']['audio']['song_db']==-9
    await agent.production.call(chat,'export_edit',{'edit_id':'edit-1'})
    assert mcp.calls[1]==('export_edit',{'edit_id':'edit-1'})
    with pytest.raises(ValueError): agent.validated('get_edit',{'edit_id':'../secret'})
    store.db.close()


async def test_upscale_uses_a_method_only_when_the_user_names_one(config):
    agent,store,mcp,llm,chat=setup(config)
    async def call(name,args):
        mcp.calls.append((name,args))
        return {'content':[{'type':'text','text':json.dumps({'job_id':'u1','status':'queued'})}]}
    mcp.call=call
    await agent.production.call(chat,'upscale_media',agent.validated('upscale_media',{'media_id':'video-1','scale':2}))
    await agent.production.call(chat,'upscale_media',agent.validated('upscale_media',{'media_id':'video-1','scale':2,'method':'relayvsr'}))
    assert [c[1]['method'] for c in mcp.calls]==['auto','relayvsr']
    with pytest.raises(ValueError): agent.validated('upscale_media',{'media_id':'video-1','scale':2,'method':'waifu2x'})
    assert 'RelayVSR' in tool_summary('upscale_media',{'media_id':'video-1','scale':2,'method':'relayvsr'},{})['text']
    assert '方式' not in tool_summary('upscale_media',{'media_id':'video-1','scale':2},{})['text']
    source=(Path(__file__).resolve().parents[2]/'studio'/'upscale.py').read_text('utf-8')
    assert set(UPSCALERS)==set(re.findall(r'^    \("(\w+)", \{"ja":',source,re.M))      # Studio の方式と同じ
    store.db.close()


async def test_a_small_llm_is_told_where_the_upscale_button_is_only_when_asked(config):
    """小さい LLM には拡大の道具を出さない。頼まれると「進行中です」と書いてしまうので、拡大の話のときだけ、発言のすぐ後ろに注意とボタンの場所を添える。"""
    agent,store,mcp,llm,chat=setup(config)
    llm.tools_mode='core'
    assert 'upscale_media' not in {t['function']['name'] for t in agent.schemas()}
    for text,hinted in (('この動画を2倍に拡大して',True),('Can you UPSCALE my video?',True),('30秒の縦型動画を作りたい',False)):
        chat=store.new_chat()
        agent.submit(chat,text)
        await agent.tasks[chat]
        assert ('『拡大』ボタン' in llm.requests[-1][-1]['content'])==hinted, text
        assert '『拡大』ボタン' not in llm.requests[-1][0]['content']      # system prompt は固定
    llm.tools_mode='full'                                                # 道具を持つ LLM は、自分で拡大する
    chat=store.new_chat()
    agent.submit(chat,'この動画を2倍に拡大して')
    await agent.tasks[chat]
    assert '『拡大』ボタン' not in llm.requests[-1][-1]['content']
    store.db.close()


def test_approval_summary_explains_full_production_vs_trial():
    summary=tool_summary('create_music_video',{'image_id':'a','song_id':'b','aspect':'9:16'},{'workflow':'trial_first'})
    assert '全体の制作' in summary['text'] and '9:16' in summary['text']


def test_external_scene_replacement_invalidates_old_verdict(config):
    agent,store,*_,chat=setup(config)
    args={'project_id':'mv-1','kind':'mv'}
    def result(file): return {'objects':[{'scenes':[{'index':1,'status':'done','clip_file':file}]}]}
    agent.remember_result(chat,'get_project',args,result('take-1.mp4'))
    store.scene_evidence(chat,'mv-1','mv',1,True)
    store.execute("UPDATE scene_checks SET verdict='pass' WHERE chat=?",(chat,))
    agent.remember_result(chat,'get_project',args,result('take-2.mp4'))
    scene=store.snapshot(chat)['scene_checks'][0]
    assert scene['verdict']=='unchecked' and scene['evidence']==0
    store.db.close()


def test_analysis_results_are_bound_to_material_ids(config):
    agent,store,*_,chat=setup(config)
    agent.remember_result(chat,'listen_song',{'song_id':'song-one'},{'text':'明るい曲','objects':[]})
    agent.remember_result(chat,'listen_song',{'song_id':'song-two'},{'text':'静かな曲','objects':[]})
    memo=store.production(chat)
    assert memo['analyses']['song:song-one']=='明るい曲'
    assert memo['analyses']['song:song-two']=='静かな曲'
    store.db.close()


async def test_music_video_concept_and_character_fall_back_to_the_memo(config):
    """LLM が concept / character を空で呼んでも、制作メモの要約から埋める(2026-12-05: 「クリスマス」の依頼が「青い水の中」の MV になった)。"""
    from test_agent import tool
    agent,store,mcp,llm,chat = setup(config,call('create_music_video',{'song_id':'s1','image_id':'i1','concept':''}))
    mcp.tools['create_music_video'] = tool('create_music_video',{'song_id':{'type':'string'},'image_id':{'type':'string'},'concept':{'type':'string'},'character':{'type':'string'}},['song_id','image_id'])
    memo = store.production(chat); memo['concept'] = '雪が降る夜の街、クリスマス'; memo['character'] = '赤いコートの少女'; store.save_production(chat, memo)
    store.set_auto(chat, True)
    agent.submit(chat,'この曲と画像でクリスマスの MV を')
    await agent.tasks[chat]
    name, args = mcp.calls[0]
    assert name == 'create_music_video' and args['concept'] == '雪が降る夜の街、クリスマス' and args['character'] == '赤いコートの少女'
    store.db.close()


async def test_pending_revisions_are_carried_after_the_first_retry_starts(config):
    """シーン 1 と 2 を要修正にして retry_scene を 1 件しか出さなかったとき、2 は「要修正のまま直していない」として残り、定型文と確認の続きで拾う。"""
    agent,store,*_,chat = setup(config)
    for i in (1,2):
        store.scene_evidence(chat,'mv-1','mv',i,True)
        await agent.production.call(chat,'record_scene_check',{'project_id':'mv-1','index':i,'verdict':'revise','issues':['水中になっている']})
    store.scene_evidence(chat,'mv-1','mv',3,True)
    await agent.production.call(chat,'record_scene_check',{'project_id':'mv-1','index':3,'verdict':'pass','issues':[]})
    assert agent.pending_revisions(chat,'mv-1','mv') == [1,2]
    store.invalidate_scene(chat,'mv-1','mv',1)                       # シーン 1 のやり直しが始まった
    assert agent.pending_revisions(chat,'mv-1','mv') == [2]
    text = agent.started_message(chat,[('retry_scene',{'project_id':'mv-1','index':1,'direction':'snow'},'mv-1')])
    assert 'シーン [2] も要修正のまま' in text
    store.db.close()


async def test_mcp_json_joins_fastmcp_list_blocks(config):
    """FastMCP はリストを項目ごとの text ブロックに分けて返す。mcp_json は 2 つ以上ならリスト、1 つならその値(2026-12-05 の実例)。"""
    agent,store,mcp,llm,chat = setup(config)
    async def call(name,args):
        if name=='one': return {'content':[{'type':'text','text':'{"id":"a"}'}]}
        return {'content':[{'type':'text','text':json.dumps({'id':i,'file':str(config.studio_root/'outputs'/f'{i}.png')})} for i in ('a','b','c')]}
    mcp.call = call
    assert await agent.production.mcp_json('one',{}) == {'id':'a'}
    assert [r['id'] for r in await agent.production.mcp_json('many',{})] == ['a','b','c']
    assert await agent.production.mcp_list('one',{}) == [{'id':'a'}]
    (config.studio_root/'outputs').mkdir(parents=True,exist_ok=True); (config.studio_root/'outputs'/'c.png').write_bytes(b'x')
    assert (await agent.production.media_file('c')).name == 'c.png'
    assert await agent.production.media_file('zzz') is None
    store.db.close()


async def test_pasted_media_link_is_resolved_to_the_studio_media_id(config):
    """画面の素材カードのリンク(/media/<id>)を本文に貼ると、Studio の素材 ID に読み替えて LLM に渡す(2026-12-05)。"""
    agent,store,mcp,llm,chat = setup(config)
    path = str(config.studio_root/'outputs'/'image'/'abc.png')
    store.execute("INSERT INTO assets VALUES (?,?,?)", ('a'*32, path, 'image/png'))
    async def call(name,args):
        assert name == 'list_media'
        return {'content':[{'type':'text','text':json.dumps(r)} for r in ({'id':'m0','kind':'audio','file':'/x/song.mp3'},{'id':'m1','kind':'image','file':path})]}
    mcp.call = call
    agent.submit(chat, 'http://127.0.0.1:8710/media/' + 'a'*32 + ' この画像で縦の動画を作って')
    await agent.tasks[chat]
    joined = '\n'.join(m['content'] for m in llm.requests[0] if isinstance(m.get('content'), str))
    assert '素材 ID m1(abc.png、image)' in joined
    assert any(e['kind']=='notice' and 'm1' in e['data']['text'] for e in [{'kind':x['kind'],'data':x.get('data',x)} for x in store.snapshot(chat)['events']])
    store.db.close()


async def test_video_link_note_names_the_tools_without_acting(config):
    """動画のリンクを貼ったら、使える道具(extract_frame → first_image_id)を示すだけで、先回りして抜き出さない(2026-12-05 の方針)。"""
    agent,store,mcp,llm,chat = setup(config)
    path = str(config.studio_root/'outputs'/'video'/'walk.mp4')
    store.execute("INSERT INTO assets VALUES (?,?,?)", ('b'*32, path, 'video/mp4'))
    calls=[]
    async def call(name,args):
        calls.append(name)
        return {'content':[{'type':'text','text':json.dumps({'id':'v1','kind':'video','file':path,'prompt':'A person walks'})}]}
    mcp.call = call
    agent.submit(chat, 'http://127.0.0.1:8710/media/' + 'b'*32 + ' この動画の続きを作って')
    await agent.tasks[chat]
    assert calls == ['list_media']
    joined = '\n'.join(m['content'] for m in llm.requests[0] if isinstance(m.get('content'), str))
    assert 'extract_frame(media_id=v1)' in joined and 'first_image_id' in joined
    store.db.close()


async def test_pasted_asset_id_inside_tool_args_is_translated(config):
    """LLM が画面のリンクの ID(/media/<id>)をそのままツールの引数に書いても、Studio の素材 ID に置き換えて渡す(2026-12-08)。"""
    aid = 'c'*32
    path = str(config.studio_root/'outputs'/'image'/'town.png')
    agent,store,mcp,llm,chat = setup(config, call('generate_video', {'prompt':'walk on','mode':'fl2va','first_image_id':aid}))
    mcp.tools['generate_video'] = __import__('test_agent').tool('generate_video', {'prompt':{'type':'string'},'mode':{'type':'string'},'first_image_id':{'type':'string'}}, ['prompt'])
    store.execute("INSERT INTO assets VALUES (?,?,?)", (aid, path, 'image/png'))
    async def call_(name,args):
        mcp.calls.append((name,args))
        if name == 'list_media':
            return {'content':[{'type':'text','text':json.dumps({'id':'img9','kind':'image','file':path})}]}
        return {'content':[{'type':'text','text':json.dumps({'job_id':'j1','status':'queued'})}]}
    mcp.call = call_
    store.set_auto(chat, True)
    agent.submit(chat, 'http://127.0.0.1:8710/media/' + aid + ' この画像から動画を')
    await agent.tasks[chat]
    assert any(n == 'generate_video' and a['first_image_id'] == 'img9' for n, a in mcp.calls)
    store.db.close()


async def test_review_shows_the_unchecked_scenes_two_at_a_time(config):
    """小さい LLM がシーン 1 だけ見て終えても、未確認のシーンのフレームを 2 シーンずつ添えて全シーンを判定させる
    (2026-12-22: ラップトップの E4B が 10 シーン中 1 シーンだけで品質確認を終えた)。"""
    text = lambda t: {'role': 'assistant', 'content': t}
    agent,store,mcp,llm,chat = setup(config,
        call('preview_scenes',{'project_id':'mv-1','scenes':[1]}),
        call('record_scene_check',{'project_id':'mv-1','index':1,'verdict':'pass','issues':[]}),
        text('シーン 1 は合格。シーン 2〜5 はフレームが提供されていないので未確認です。'),
        call('record_scene_check',{'project_id':'mv-1','index':2,'verdict':'pass','issues':[]}),
        call('record_scene_check',{'project_id':'mv-1','index':3,'verdict':'revise','issues':['手が崩れている']}),
        text('2 と 3 を保存しました。'),
        call('record_scene_check',{'project_id':'mv-1','index':4,'verdict':'pass','issues':[]}),
        call('record_scene_check',{'project_id':'mv-1','index':5,'verdict':'pass','issues':[]}),
        text('4 と 5 を保存しました。'))
    mcp.tools['preview_scenes']=tool('preview_scenes',{'project_id':{'type':'string'},'scenes':{'type':'array','items':{'type':'integer'}}},['project_id'])
    async def cap(): return {'vision':True}
    llm.ensure_capabilities=cap
    shown = []
    async def response(name,args):
        shown.append(list(args.get('scenes') or []))
        return {'content':[{'type':'text','text':f'rows top to bottom are scenes {json.dumps(args.get("scenes"))}.'},preview()]}
    mcp.call=response
    store.message(chat,{'role':'user','content':'MV を作って'})
    store.execute("INSERT INTO reviews VALUES (?,?,?,?)",('r1',chat,'{}','queued'))
    data={'type':'project','id':'mv-1','kind':'mv','text':'{}','assets':[],'recovery':False,'scene_indices':[1,2,3,4,5]}
    await agent.review(chat,'r1',data)
    assert shown == [[1],[2,3],[4,5]]                      # 2 回目以降はエージェントが未確認のシーンを取る
    checks = {c['index'] if 'index' in c else c['idx']: c['verdict'] for c in store.snapshot(chat)['scene_checks']}
    assert checks == {1:'pass',2:'pass',3:'revise',4:'pass',5:'pass'}
    assert any('シーン [2, 3] のフレーム' in json.dumps(r, ensure_ascii=False) for r in llm.requests)
    assert store.db.execute("SELECT state FROM reviews WHERE id='r1'").fetchone()[0] == 'done'
    store.db.close()
