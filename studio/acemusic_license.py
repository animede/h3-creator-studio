# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""ACE Music v1 Flash の重みの利用条件(ACE Music v1 Flash Community License Agreement、TimeDomain, Inc.)。

コード(acemusic.cpp は MIT、公式の実装は Apache-2.0)とは別のライセンス。この重みを使う製品を他の人に渡すときは、
音楽を作る画面・紹介の画面・README に「ACE Music」の名前と https://acemusic.ai へのリンクを出し、利用者に条件を守ってもらう必要がある。
ここは画面と setup が出す文の唯一の出どころ(条件の全文は LICENSE_URL)。
"""
NAME = "ACE Music"
HOME_URL = "https://acemusic.ai"
LICENSE_URL = "https://huggingface.co/ACE-Music/ACE-Music-V1-Flash/blob/main/LICENSE"
ACCEPT_FILE = "LICENSE_ACCEPTED.txt"        # components/acemusic/ に setup が置く(同意した日付)

# setup が重みを取得する前に見せる要点(全文の代わりではない)
SUMMARY = (
    "ACE Music v1 Flash の重みは ACE Music v1 Flash Community License です(コードとは別のライセンス。配布元が別でも同じ)。\n"
    f"  全文: {LICENSE_URL}\n"
    "  要点: 作った曲に ACE Music 側は権利を主張しません。次のことは禁止・要許諾です。\n"
    "    - 作った曲を、ほかの AI の学習に使うこと\n"
    "    - 実在の歌手や声を、本人の同意なくまねること\n"
    "    - 音楽生成そのものを主な目的とするサービスとして他の人に提供すること(別の許諾が要ります)\n"
    "    - 年間の売上が 50 万米ドルを超える事業での利用(別の許諾が要ります)\n"
    f"  この重みを使う製品を他の人に渡すときは、「{NAME}」の名前と {HOME_URL} へのリンクを出す必要があります(このスタジオは音楽タブに出します)。"
)
