#!/usr/bin/env bash
# YUZU Creator Studio の更新(Linux)。スタジオ本体と、入っているエンジンを、まとめて新しくする(スタジオは止めてから実行する)。
#   ./update.sh              # スタジオ本体と入っているエンジンを更新する(git の早送りだけ。手元の変更は消さない)
#   ./update.sh --check      # 更新があるかを確かめるだけ(何も変えない)
#   ./update.sh --only h3    # 対象を絞る(studio,h3,h3image,ace)
# 中身は scripts/update.py。exec で置き換えるので、更新がこのファイル自身を書き換えても、bash が途中から読み直すことはない。
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo ".venv がありません。先に ./setup.sh を実行してください。" >&2
  exit 1
fi
exec .venv/bin/python scripts/update.py "$@"
