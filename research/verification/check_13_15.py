"""Claude による PR #16 の再実行（数字の再現）。検証用のブランチだけで使い、main には入れない。"""

import json
import traceback
from pathlib import Path

from . import announcement, cycles, shocks
from .ensemble import cached


def main(root: Path, target: Path) -> None:
    out = {}

    def run(name, fn):
        try:
            out[name] = fn()
        except Exception:                                      # 途中で止まっても、分かったところまでを残す
            out[name] = {"error": traceback.format_exc()}

    def fomc():
        book = root / "USMPD.xlsx"
        cached(book, shocks.SOURCE)
        return announcement.study(Path("hist/cycles"), root, book)

    run("cycles", lambda: cycles.study(root, Path("hist/cycles")))
    run("announcement", fomc)
    target.write_text(json.dumps(out, ensure_ascii=False, default=lambda o: o.item() if hasattr(o, "item") else str(o)),
                      encoding="utf-8")
