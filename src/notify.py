"""Notifications shown on the main page: what changed since you last looked.

Written by the Gmail check, by "Find jobs" and by Claude (through the MCP
server). Kept in workspace/.cache/notifications.json.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

LIMIT = 200


class Notifications:
    def __init__(self, cache_dir: str | Path):
        self.path = Path(cache_dir) / "notifications.json"
        self.data = {"items": [], "seen": [], "next": 1}
        if self.path.is_file():
            try:
                self.data.update(json.loads(self.path.read_text(encoding="utf-8")))
            except Exception:
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data["items"] = self.data["items"][-LIMIT:]
        self.data["seen"] = self.data["seen"][-2000:]
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")

    def add(self, kind: str, text: str, company: str = "", suggest_stage: str = "", key: str = "",
            source: str = "app") -> bool:
        """kind: reply | sent | bounce | rejection | interview | case | offer | jobs | info.
        `key` makes a notification one-time (the same email is never reported twice)."""
        if key:
            if key in self.data["seen"]:
                return False
            self.data["seen"].append(key)
        self.data["items"].append({"id": self.data["next"], "time": time.strftime("%Y-%m-%d %H:%M"), "kind": kind,
                                   "text": text, "company": company, "suggest_stage": suggest_stage,
                                   "source": source, "done": False})
        self.data["next"] += 1
        self.save()
        return True

    def open(self) -> list[dict]:
        return [n for n in reversed(self.data["items"]) if not n.get("done")]

    def dismiss(self, ident=None) -> None:
        for n in self.data["items"]:
            if ident is None or n["id"] == ident:
                n["done"] = True
        self.save()
