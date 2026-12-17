"""Claude による PR #13〜#15 の再実行（数字の再現）。検証用のブランチだけで使い、main には入れない。"""

import json
import traceback
from pathlib import Path

from . import event_study, exits, shocks
from .ensemble import cached


def main(root: Path, target: Path) -> None:
    out = {}

    def run(name, fn):
        try:
            out[name] = fn()
        except Exception:                                      # 途中で止まっても、分かったところまでを残す
            out[name] = {"error": traceback.format_exc()}

    def shock():
        book = root / "USMPD.xlsx"
        cached(book, shocks.SOURCE)
        return shocks.study(root, root / "archive", book)

    run("exits", lambda: exits.study(root))
    run("event_study", lambda: event_study.study(root))
    run("shocks", shock)
    target.write_text(json.dumps(out, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o)),
                      encoding="utf-8")
