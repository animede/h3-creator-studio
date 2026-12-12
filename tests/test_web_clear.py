# Copyright 2026 YUZUKI. Licensed under the Apache License, Version 2.0.
# SPDX-License-Identifier: Apache-2.0
"""「入力をクリア」(画像・動画・音楽・MV・ショート動画のタブ)と web/index.html の整合。

決まり: 各タブの clearInputs() は、そのタブの入力欄(input / select / textarea。ファイルを選ぶ隠し欄は除く)をすべて名前で戻す。
戻さない欄は、同じファイルの CLEAR_SKIP に理由つきで書く(好みの設定・選び直す欄など)。欄を足して戻し忘れると、ここで落ちる。"""
import re
import unittest

from studio.config import REPO_ROOT

WEB = REPO_ROOT / "web"
TABS = {"image": ("im", "image.js"), "video": ("vd", "video.js"), "music": ("mu", "music.js"), "mv": ("mv", "mv.js"), "short": ("sh", "short.js")}


def tab_section(html: str, name: str) -> str:
    starts = [(m.start(), m.group(1)) for m in re.finditer(r'<div class="tabpanel" id="tab-([\w-]+)"', html)]
    for i, (pos, tab) in enumerate(starts):
        if tab == name:
            return html[pos:starts[i + 1][0] if i + 1 < len(starts) else len(html)]
    raise AssertionError(f"tab-{name} がありません")


def fields_of(section: str, prefix: str) -> set:
    out = set()
    for tag in re.finditer(r'<(?:input|select|textarea)\b[^>]*>', section):
        m = re.search(r'\bid="([\w-]+)"', tag.group(0))
        if m and not re.search(r'\btype="file"', tag.group(0)):
            out.add(m.group(1)[len(prefix) + 1:] if m.group(1).startswith(prefix + "-") else m.group(1))
    return out


def clear_body(js: str) -> str:
    start = js.index("function clearInputs()")
    end = re.search(r'\(\s*"clear"\s*\)\.onclick = clearInputs', js[start:])
    if not end:
        raise AssertionError('("clear").onclick = clearInputs がありません')
    return js[start:start + end.start()]


def skip_keys(js: str) -> set:
    m = re.search(r"const CLEAR_SKIP = \{(.*?)\};", js, re.S)
    return set(k for k in re.findall(r'(?:^|[{,])\s*"?([\w-]+)"?\s*:', m.group(1))) if m else set()


class ClearInputsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (WEB / "index.html").read_text(encoding="utf-8")

    def test_every_tab_has_the_button_next_to_its_make_button(self):
        for name, (prefix, _) in TABS.items():
            with self.subTest(tab=name):
                actions = re.search(r'<div class="actions">(.*?)</div>', tab_section(self.html, name), re.S).group(1)
                self.assertIn(f'id="{prefix}-clear"', actions)
                self.assertIn(">入力をクリア</button>", actions)

    def test_clear_resets_every_field_or_says_why_not(self):
        for name, (prefix, file) in TABS.items():
            with self.subTest(tab=name):
                js = (WEB / file).read_text(encoding="utf-8")
                body = clear_body(js)
                literals = set(re.findall(r'"([\w-]+)"', body))
                literals |= {s[len(prefix) + 1:] for s in literals if s.startswith(prefix + "-")}
                fields, skip = fields_of(tab_section(self.html, name), prefix), skip_keys(js)
                self.assertEqual(fields - literals - skip, set(), "clearInputs で戻すか、CLEAR_SKIP に理由を書く")
                self.assertEqual(skip - fields, set(), "CLEAR_SKIP に、もう無い欄が残っている")
                self.assertIn('confirm(t("入力をすべて消して、最初の状態に戻しますか?', body)       # 何か入っているときは、消す前に確かめる
                self.assertIn('showMsg(t("入力をクリアしました"))' if "function showMsg" in js else "入力をクリアしました", js)


if __name__ == "__main__":
    unittest.main()
