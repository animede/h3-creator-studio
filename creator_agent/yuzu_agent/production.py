# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""Durable production decisions and bounded, named Studio operations."""
import json
from pathlib import Path

from .finishing import Finishing
from .inspection import inspect_media
from .resources import capacity
from .estimates import estimate
from .character_review import preview as preview_character
from .story_review import record as record_story
from .review_report import report as review_report
from .review_report import export as export_review


# 制作メモのうち「記録」(コードが事実から書く)の鍵。LLM の update_production はこれらを書けない(2026-12-04: 要約と記録を分ける)。
# stage は操作の結果から導く。requests はユーザーの依頼の原文(submit が残す)。operations/analyses/scene_versions/last_error/edit_id は結果から。
RECORD_KEYS = {'stage','operations','analyses','materials','requests','used','scene_versions','last_error','edit_id'}
def is_record_key(key):
    return key in RECORD_KEYS or key.endswith('_analysis')


def obj(properties, required=()):
    return {'type':'object','properties':properties,'required':list(required),'additionalProperties':False}


S = {'type':'string','maxLength':3000}
ID = {'type':'string','minLength':1,'maxLength':128,'pattern':'^[a-zA-Z0-9_-]+$'}
UPSCALERS = {'rtxvsr':'RTX Video Super Resolution','realesrgan':'Real-ESRGAN','seedvr2':'SeedVR2(時間がかかります)','relayvsr':'RelayVSR(時間がかかります)'}     # studio/upscale.py の METHODS
STYLE = {'enum':['none','real','cinema','drama','anime','anime_flat','illust','sketch','watercolor','oil','cg3d']}   # studio の画風(studio/styles.py)
BRIEF = obj({
    'title':S, 'purpose':S, 'concept':S, 'character':S,
    'image_id':ID, 'song_id':ID,
    'aspect':{'enum':['16:9','9:16','1:1','4:5','5:4']},
    'quality':{'enum':['low','fast','standard','high']}, 'lipsync':{'type':'boolean'},
    'style':STYLE,
    'workflow':{'enum':['trial_first','full']},
    'decisions':{'type':'array','items':S,'maxItems':30},
    'avoid':{'type':'array','items':S,'maxItems':20},
    'next_action':S,
})

SCHEMAS = {
 'export_review_report': ('検査結果と未確認箇所の再開計画をJSONで書き出してダウンロード可能にする。元作品は変更しない。会話全文・APIキー・生成プロンプトは含めない。',obj({'project_id':ID,'kind':{'enum':['mv','short']}},['project_id'])),
 'get_review_report': ('最新の制作状態と保存済み検査を集計し、修正候補・保留・未確認をまとめる。変更されたシーンの旧判定は無効化。同じ会話の記録のみ。新たな視覚判定や総合合否ではない。',obj({'project_id':ID,'kind':{'enum':['mv','short']}},['project_id'])),
 'record_story_check': ('ユーザーの依頼要件を1項目ずつ実際のフレームと照合して保存。confirmed=確認、not_observed=全シーンの抽出フレームで未確認、uncertain=保留。台本の記述だけで実現済みとしない。',obj({'project_id':ID,'kind':{'enum':['mv','short']},'requirement':{'type':'string','minLength':1,'maxLength':500,'pattern':'\\S'},'verdict':{'enum':['confirmed','not_observed','uncertain']},'scene_indices':{'type':'array','maxItems':100,'uniqueItems':True,'items':{'type':'integer','minimum':1}},'reason':S},['project_id','requirement','verdict','scene_indices','reason'])),
 'preview_continuity': ('隣接シーンを最大4シーン並べて人物・衣装・背景・色調・構図を比較する。indexから始まる区間。全体検査では末尾1シーンを次区間と重複させる。静止フレームのみ。',obj({'project_id':ID,'kind':{'enum':['mv','short']},'index':{'type':'integer','minimum':1},'count':{'type':'integer','minimum':2,'maximum':4}},['project_id','index'])),
 'record_continuity_check': ('実際に確認済みの隣接2シーンのつながり判定を保存。indexとindex+1の最新フレームが必要。人物・衣装・背景・色調・構図を根拠にし、意図的な場面転換は不良と決めつけない。',obj({'project_id':ID,'kind':{'enum':['mv','short']},'index':{'type':'integer','minimum':1},'verdict':{'enum':['pass','revise','uncertain']},'issues':{'type':'array','maxItems':12,'items':S},'fix':S},['project_id','index','verdict','issues'])),
 'compare_character': ('MVに実際に設定された参照人物画像と、指定シーンの4フレームを一緒に提示する。画像認識で顔・髪・衣装を比較するための読み取り専用ツール。参照画像なしでは比較しない。合否はまだ付かない。',obj({'project_id':ID,'index':{'type':'integer','minimum':1}},['project_id','index'])),
 'estimate_production': ('実在する参照MV/ショートの実績から、指定尺のシーン生成時間と完成MP4サイズを推定。画質・画角・リップシンクが異なれば数値を出さない。総必要容量・完了時刻は不明。',obj({'reference_project_id':ID,'kind':{'enum':['mv','short']},'duration_s':{'type':'number','exclusiveMinimum':0,'maximum':3600},'quality':{'enum':['low','fast','standard','high']},'aspect':{'enum':['16:9','9:16','1:1','4:5','5:4']},'lipsync':{'type':'boolean'}},['reference_project_id','duration_s','quality','aspect','lipsync'])),
 'check_resources': ('Studio出力先とエージェント作業先の空き容量を実測。最低空き容量未満なら重い処理を開始しない。必要量の見積もりではない。モデルダウンロード量は不明。',obj({})),
 'inspect_video': ('登録済み動画をCPUで技術検査。音声の有無、黒画面0.5秒、静止2秒、無音0.7秒以上の区間を測定。10分以内。演出の可能性があり自動不合格にしない。動きの自然さ・リップシンクは未判定。',obj({'media_id':ID},['media_id'])),
 'update_production': ('制作メモの要約(目的・世界観・人物・設定・決定・避けること・次の作業)を部分更新し永続保存する。既定案とユーザー決定をdecisionsで区別。不明項目を創作しない。段階(stage)や依頼の原文はコードが記録するので書かない。', obj({'changes':BRIEF},['changes'])),
 'record_scene_check': ('実際に見た最新のシーンフレームの判定を保存する。preview_scenesを先に呼ぶ。takeの変更・再生成後は再確認が必要。verdictは pass(合格)/revise(要修正)/uncertain(判定保留)の英語で。issuesは問題点の配列(無ければ[])。', obj({'project_id':ID,'kind':{'enum':['mv','short']},'index':{'type':'integer','minimum':1},'verdict':{'enum':['pass','revise','uncertain']},'issues':{'type':'array','items':S,'maxItems':12},'fix':S},['project_id','index','verdict','issues'])),
 'generate_trial': ('本制作前の5秒・512pxの代表シーンを生成する。曲全体のMVではない。承認が必要。人物参照画像と具体的な英語promptを指定。', obj({'prompt':S,'image_id':ID,'aspect':{'enum':['16:9','9:16','1:1','4:5','5:4']},'style':STYLE,'seed':{'type':'integer','minimum':0}},['prompt','image_id'])),
 'describe_character': ('Studioの画像解析で人物特徴を取得。source=vision/prompt/defaultを区別して扱う。会話LLMで十分見えるなら不要。',obj({'image_id':ID},['image_id'])),
 'analyze_materials': ('人物と曲の事前解析を一度の承認でまとめて行う。画像はStudio画像認識、曲は登録情報または音声解析。両方とも省略は禁止。',
    {**obj({'image_id':ID,'song_id':ID}), 'anyOf':[{'required':['image_id']},{'required':['song_id']}]}),
 'prepare_edit': ('既存画像・動画を並べてトリム・BGM音量を設定した新しい編集を作る。元素材は維持。書き出しは別操作。',obj({'name':S,'clips':{'type':'array','minItems':1,'maxItems':60,'items':obj({'id':ID,'kind':{'enum':['image','video']},'in':{'type':'number','minimum':0},'out':{'type':'number','exclusiveMinimum':0},'duration':{'type':'number','minimum':0.1}},['id','kind'])},'audio_mode':{'enum':['original','music','mix','none']},'song_id':ID,'song_db':{'type':'number','minimum':-60,'maximum':12}},['name','clips'])),
 'get_edit': ('編集状態・プレビューと書出しジョブIDを取得する。',obj({'edit_id':ID},['edit_id'])),
 'export_edit': ('編集を新しい動画に書き出す。get_editで状態を確認してから承認付きで実行。',obj({'edit_id':ID},['edit_id'])),
 'upscale_media': ('採用済みの画像・動画を拡大する。重い処理なので仕上げ時だけ使う。methodは省略(自動)が基本。ユーザーが方式の名前を挙げたときだけ指定し、入っていないと断られたら、その理由を伝える(導入はユーザーが画面の「拡大」の欄で行う)。relayvsrは動画だけ・2倍だけ。',
    obj({'media_id':ID,'scale':{'enum':[2,3,4]},'method':{'enum':['auto',*UPSCALERS]}},['media_id','scale'])),
 'recover_project': ('失敗が確認されたMV/ショートの失敗シーンを1つだけ元の条件で再実行。完了したシーンは維持。処理中・停止中・結果不明には実行しない。',obj({'project_id':ID,'kind':{'enum':['mv','short']}},['project_id'])),
 'finish_video': ('既存動画に字幕を焼き込み、縦横比を変更して別ファイルに書き出す。元動画を維持。pad=全体を残して黒帯、crop=中央で切り抜く。字幕時刻は秒。非同期のlocal_ジョブを返す。',obj({'media_id':ID,'aspect':{'enum':['16:9','9:16','1:1','4:5','5:4']},'fit':{'enum':['pad','crop']},'subtitles':{'type':'array','maxItems':100,'items':obj({'start':{'type':'number','minimum':0},'end':{'type':'number','exclusiveMinimum':0},'text':{'type':'string','minLength':1,'maxLength':500}},['start','end','text'])}},['media_id'])),
 'get_export_job': ('字幕・画角変更のlocal_書き出しジョブを確認する。',obj({'job_id':ID},['job_id'])),
}
LOCAL_READ = {'update_production','record_scene_check','get_edit','get_export_job','inspect_video','check_resources','estimate_production','compare_character','preview_continuity','record_continuity_check','record_story_check','get_review_report','export_review_report'}


def openai_tools():
    return [{'type':'function','function':{'name':name,'description':description,'parameters':schema}}
            for name,(description,schema) in SCHEMAS.items()]


def tool_summary(name, args, brief):
    labels = {'generate_image':'画像を生成','generate_video':'動画を生成','generate_music':'音楽を生成',
        'create_music_video':'曲全体のMVを制作','create_short_video':'ショート動画を制作',
        'generate_trial':'本制作前の5秒試作','retry_scene':'指定シーンだけを修正',
        'listen_song':'曲を解析して制作案に反映','enhance_prompt':'制作プロンプトを整える',
        'describe_character':'人物の特徴をStudioで解析','prepare_edit':'素材を編集用に並べる',
        'analyze_materials':'人物・曲をまとめて解析して制作案を準備',
        'export_edit':'編集した動画を書き出す','upscale_media':'採用素材を拡大','join_videos':'動画を順につないで 1 本に',
        'delete_media':'素材を永久削除','select_scene_take':'採用テイクを切り替える'}
    labels['recover_project']='失敗したシーンだけを復旧'
    labels['finish_video']='字幕・縦横比を整えて書き出す'
    details = []
    for key,label in [('concept','世界観'),('aspect','画面比率'),('quality','画質'),('seconds','秒数'),('duration','曲の長さ'),('index','対象シーン')]:
        value = args.get(key)
        if value is not None: details.append(f'{label}: {value}')
    if name == 'upscale_media':
        if args.get('scale'): details.append(f"大きさ: {args['scale']} 倍")
        if args.get('method') in UPSCALERS: details.append(f"方式: {UPSCALERS[args['method']]}")
    if name == 'generate_trial': details.append('5秒・512pxの代表シーン。試作後に本制作へ進むか確認します。')
    if args.get('image_id') or args.get('first_image_id'): details.append('指定の人物・キー画像を使用')
    if args.get('song_id'): details.append('指定の曲を使用')
    if name in ('create_music_video','create_short_video') and brief.get('workflow') == 'trial_first':
        details.append('今回は全体の制作です。試作の採用結果を確認してください。')
    return {'title':labels.get(name,name),'text':'\n'.join(details) or '表示された内容で実行します。'}


class Production:
    def __init__(self, config, store, mcp):
        self.config,self.store,self.mcp = config,store,mcp
        self.finishing=Finishing(config,store,self)

    # ---- Studio へは MCP だけで行く(2026-12-04: 内蔵エージェントだけが使える HTTP の抜け道を無くす。残るのは LLM の口 /api/llm/ensure だけ)
    async def mcp_json(self, name, args):
        """MCP のツールを呼び、結果の JSON を返す。isError なら RuntimeError。
        FastMCP はツールがリストを返すと、項目 1 件ごとに text ブロックに分けて返す(2026-12-05: list_media で実測。先頭 1 件だけ読んで
        media_file が落ちていた)。JSON として読めた text が 2 つ以上ならリストで、1 つならその値を返す。"""
        raw = await self.mcp.call(name, args)
        texts = [c.get('text', '') for c in raw.get('content', []) if c.get('type') == 'text']
        if raw.get('isError'):
            raise RuntimeError('Studio がエラーを返しました: ' + (texts[0][:200] if texts else name))
        values = []
        for text in texts:
            try:
                values.append(json.loads(text))
            except ValueError:
                continue
        if not values:
            raise RuntimeError('Studioの応答形式を確認できません。操作済みの可能性があるため、再実行せず状態を確認してください。')
        return values[0] if len(values) == 1 else values

    async def mcp_list(self, name, args):
        """リストを返すツール(list_media など)用。1 件だけでも、1 件の JSON がリストでも、必ずリストにする。"""
        value = await self.mcp_json(name, args)
        return value if isinstance(value, list) else [value]

    async def project(self, project_id, kind='mv'):
        """制作の状態(MCP の get_project の形: project_id / state / params / scenes[index, status, start, end, clip_file, elapsed_s] / output)。"""
        return await self.mcp_json('get_project', {'project_id': project_id, 'kind': kind, 'include_prompts': True})

    async def media_file(self, media_id, kind='all'):
        """ギャラリーの 1 件の、この PC のファイルの場所(MCP の list_media の file)。無ければ None。"""
        for rec in await self.mcp_list('list_media', {'kind': kind, 'limit': 2000}):
            if isinstance(rec, dict) and rec.get('id') == media_id:
                path = rec.get('file')
                if not path:
                    raise ValueError('ファイルの場所を確認できません。')
                outputs = (self.config.studio_root / 'outputs').resolve()
                resolved = Path(path).resolve()
                if not resolved.is_relative_to(outputs) or not resolved.is_file():
                    raise ValueError('ファイルが見つかりません。')
                return resolved
        return None

    async def call(self, chat, name, args):
        if name=='export_review_report':return await export_review(self,chat,args)
        if name=='get_review_report':return await review_report(self,chat,args)
        if name=='record_story_check':return await record_story(self,chat,args)
        if name=='preview_continuity':
            kind=args.get('kind','mv')
            project=await self.project(args['project_id'],kind)
            indices=[s['index'] for s in project.get('scenes',[]) if args['index']<=s['index']<args['index']+args.get('count',4)]
            if len(indices)<2:raise ValueError('比較対象の隣接シーンが2つ以上必要です。')
            return await self.mcp.call('preview_scenes',{'project_id':args['project_id'],'kind':kind,'scenes':indices,'frames':4})
        if name=='record_continuity_check':
            kind=args.get('kind','mv')
            for index in (args['index'],args['index']+1):
                row=self.store.db.execute('SELECT evidence FROM scene_checks WHERE chat=? AND project=? AND kind=? AND idx=?',
                    (chat,args['project_id'],kind,index)).fetchone()
                if not row or not row['evidence']:raise ValueError('隣接する両シーンの最新フレームを先に確認してください。')
            self.store.execute('INSERT OR REPLACE INTO continuity_checks VALUES (?,?,?,?,?,?)',
                (chat,args['project_id'],kind,args['index'],args['verdict'],json.dumps(args,ensure_ascii=False)))
            return {'saved':True,**args,'scope':'隣接シーンの抜き出しフレーム比較。動作・音声の連続性と全体の物語展開は未判定。'}
        if name=='compare_character':return await preview_character(self,args)
        if name=='estimate_production':
            project=await self.project(args['reference_project_id'],args.get('kind','mv'))
            return estimate(self.config,project,args)
        if name=='check_resources':return capacity(self.config)
        if name=='inspect_video':return await inspect_media(self,args['media_id'])
        if name=='finish_video':return await self.finishing.start(chat,args)
        if name=='get_export_job':return self.finishing.status(args['job_id'],chat)
        if name == 'update_production':
            data = self.store.production(chat)
            changes = {k:v for k,v in args['changes'].items() if not is_record_key(k)}
            data.update(changes)
            self.store.save_production(chat,data)
            return data
        if name == 'record_scene_check':
            kind = args.get('kind','mv')
            row = self.store.db.execute('SELECT * FROM scene_checks WHERE chat=? AND project=? AND kind=? AND idx=?',
                (chat,args['project_id'],kind,args['index'])).fetchone()
            if not row or not row['evidence']:
                raise ValueError('このシーンの最新フレームはまだ確認できません。preview_scenesで対象番号を取得してください。')
            self.store.execute('UPDATE scene_checks SET verdict=?,data=? WHERE chat=? AND project=? AND kind=? AND idx=?',
                (args['verdict'],json.dumps(args,ensure_ascii=False),chat,args['project_id'],kind,args['index']))
            return {'saved':True,**args,'scope':'抜き出しフレームのみ。連続動作・音声は未確認。'}
        if name == 'generate_trial':
            dimensions = {'16:9':'896x512','9:16':'512x896','1:1':'512x512','4:5':'512x640','5:4':'640x512'}
            return await self.mcp.call('generate_video',{'prompt':args['prompt'],'mode':'ref2va',
                'reference_ids':[args['image_id']],'seconds':5,'resolution':dimensions[args.get('aspect','16:9')],
                'style':args.get('style','none'),'wait':False, **({'seed':args['seed']} if 'seed' in args else {})})
        if name == 'describe_character':
            return await self.mcp_json('describe_image',{'image_id':args['image_id']})
        if name == 'analyze_materials':
            data = {}
            if args.get('image_id'):
                data['character'] = await self.mcp_json('describe_image',{'image_id':args['image_id']})
            if args.get('song_id'):
                data['song'] = await self.mcp_json('listen_song',{'song_id':args['song_id'],'listen':False})
            return data
        if name == 'prepare_edit':
            state = {'clips':args['clips'],'audio':{'mode':args.get('audio_mode','original'),
                'song_id':args.get('song_id'),'song_db':args.get('song_db',-12)}}
            return await self.mcp_json('create_edit',{'name':args['name'],'state':state})
        if name == 'get_edit':
            return await self.mcp_json('get_edit',{'edit_id':args['edit_id']})
        if name == 'export_edit':
            return await self.mcp_json('export_edit',{'edit_id':args['edit_id']})
        if name == 'upscale_media':
            return await self.mcp_json('upscale_media',{'media_id':args['media_id'],'scale':args['scale'],'method':args.get('method') or 'auto'})
        if name == 'recover_project':
            kind=args.get('kind','mv')
            data=await self.project(args['project_id'],kind)
            if data.get('state')!='failed':
                raise ValueError('失敗状態ではありません。再実行せず現在の状態を維持します。')
            failed=[s for s in data.get('scenes',[]) if s.get('status')=='failed']
            if not failed:
                raise ValueError('再実行できる失敗シーンがありません。原因を確認してください。')
            return await self.mcp.call('retry_scene',{'project_id':args['project_id'],'kind':kind,'index':failed[0]['index'],'render':True})
        raise ValueError('未対応の制作操作です。')
