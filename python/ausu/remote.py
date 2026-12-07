"""Taken uit AudioShare halen en de status terugmelden (AudioShare 1.9.0).

Elke minuut (tijdens een opname of upload elke 15 s):
  GET  /api/v1/me/uploader/tasks?since=<revisie>   → taken en opdrachten (Nu uploaden)
  POST /api/v1/me/uploader/report                  → versie, ingangen, mappen, status per taak, logboek
Kent AudioShare dit nog niet (404), dan blijft de Uploader zijn lokale taken
gebruiken, zoals versie 1.0, en probeert hij het elk uur opnieuw.
"""

import os
import threading
import time
from datetime import datetime

from . import rules
from .api import ApiError
from .store import VERSION, data_dir, read_json, write_json


def remote_to_local(t: dict, inrichting) -> dict:
    """Een taak uit AudioShare → het formaat waar de engine mee werkt."""
    s = t.get("settings") or {}
    kind = t.get("kind")
    out = {
        "id": str(t["id"]),
        "name": t.get("name") or t.get("program_name") or f"Taak {t['id']}",
        "enabled": bool(t.get("enabled")),
        "allowed": bool(t.get("allowed", True)),
        "program_id": t.get("program_id"),
        "program_name": t.get("program_name") or "",
        "slug": t.get("program_slug") or "",
        "trigger": kind,
        "days": s.get("days") or [],
        "time": s.get("time") or "",
        "settle_secs": int(s.get("settle_secs") or 60),
        "date_rule": s.get("date_rule") or "today",
        "air_days": s.get("air_days") or [],
        "title_template": s.get("title_template") or "{programma} {datum}",
        "description": s.get("description") or "",
        "description_from_previous": bool(s.get("description_from_previous")),
        "source_kind": "folder",
        "source": "",
        "_error": "",
    }
    if not out["allowed"]:
        out["_error"] = "Programma niet (meer) aangevinkt bij deze studio in AudioShare"
    if kind in ("watch", "schedule"):
        folder = s.get("folder") or ""
        path = inrichting.folder_path(folder)
        out["folder"] = folder
        if path is None:
            out["_error"] = out["_error"] or f"Map \"{folder}\" is niet ingericht op deze pc (tabblad Inrichten)"
        elif s.get("file"):
            out["source_kind"], out["source"] = "file", os.path.join(path, s["file"])
        else:
            out["source"] = path
    if kind == "udp":
        out.update(
            input=s.get("input") or "",
            window_days=s.get("window_days") or [],
            window_from=s.get("window_from") or "",
            window_to=s.get("window_to") or "",
            max_minutes=int(s.get("max_minutes") or 60),
            after_stop=s.get("after_stop") or "upload",
            save_folder_name=s.get("save_folder") or "",
            save_folder=inrichting.folder_path(s.get("save_folder") or "") if s.get("save_folder") else None,
            save_name=s.get("save_name") or "",
            save_format=s.get("save_format") or "flac",
        )
        if not inrichting.input(out["input"]):
            out["_error"] = out["_error"] or f"Ingang \"{out['input']}\" is niet ingericht op deze pc (tabblad Inrichten)"
        elif out["after_stop"] != "upload" and not out["save_folder"]:
            out["_error"] = out["_error"] or f"Map \"{out['save_folder_name']}\" is niet ingericht op deze pc (tabblad Inrichten)"
    return out


def local_to_import(t: dict, inrichting) -> dict:
    """Overstap: een lokale taak van 1.0 → een taak voor AudioShare. Het bronpad wordt een benoemde map."""
    src = t.get("source") or ""
    if t.get("source_kind") == "file":
        folder, file = os.path.dirname(src), os.path.basename(src)
    else:
        folder, file = src, ""
    name = inrichting.ensure_folder(folder) if folder else ""
    return {
        "local_id": t["id"],
        "name": t.get("name") or "",
        "kind": t.get("trigger") or "watch",
        "program_id": t.get("program_id"),
        "enabled": bool(t.get("enabled", True)),
        "settings": {
            "folder": name, "file": file, "settle_secs": int(t.get("settle_secs") or 60),
            "days": t.get("days") or [], "time": t.get("time") or "",
            "date_rule": t.get("date_rule") or "today", "air_days": t.get("air_days") or [],
            "title_template": t.get("title_template") or "{programma} {datum}", "description": t.get("description") or "",
        },
    }


class Remote:
    def __init__(self, engine):
        self.e = engine
        d = read_json(self._path(), {})
        self.revision = d.get("revision")
        self.tasks = d.get("tasks") or []
        self.supported = d.get("supported")  # None = nog niet bekend
        self.migrated = bool(d.get("migrated"))
        self.last_ok = 0.0
        self.last_error = ""
        self.done_commands = []  # [{id, ok, message}] nog te melden
        self.seen_commands = set(d.get("seen_commands") or [])
        self._log_sent = len(self.e.uploads.log_entries)
        self._next_try = 0.0
        self._wake = threading.Event()
        self.interval_idle, self.interval_busy = 60, 15

    @staticmethod
    def _path():
        return data_dir() / "remote.json"

    def save(self):
        write_json(self._path(), {"revision": self.revision, "tasks": self.tasks, "supported": self.supported, "migrated": self.migrated,
                                  "seen_commands": sorted(self.seen_commands)[-200:]})

    def wake(self):
        self._wake.set()

    @property
    def active(self) -> bool:
        """Komen de taken uit AudioShare?"""
        return bool(self.supported)

    def run(self):
        while not self.e.stop.is_set():
            busy = self.e.is_busy()
            try:
                self.sync()
            except Exception as ex:  # nooit stoppen
                self.last_error = f"Interne fout: {ex!r}"
            self._wake.wait(self.interval_busy if busy else self.interval_idle)
            self._wake.clear()

    def sync(self):
        c = self.e.client()
        if not c or time.time() < self._next_try:
            return
        try:
            d = c.uploader_tasks(self.revision if self.supported else None)
        except ApiError as ex:
            if ex.status == 404:
                if self.supported is not False:
                    self.e.log("AudioShare", "Info", "Deze AudioShare kent nog geen taken op afstand; de taken op deze pc blijven gelden")
                self.supported = False
                self.save()
                self._next_try = time.time() + 3600
            else:
                self.last_error = ex.user_message()
                if ex.code == "INVALID_TOKEN":
                    self.e.uploads.unlinked = True
            return
        if self.supported is not True:
            self.supported = True
            self.e.log("AudioShare", "Ok", "Taken worden voortaan in AudioShare ingesteld (Recorders → Studio's)")
            self.save()
        if d is not None:
            if not self.migrated:
                self.migrate(c, d)
            self.tasks = d.get("tasks") or []
            changed = d.get("revision") != self.revision
            self.revision = d.get("revision")
            if changed:
                self.e.log("AudioShare", "Info", f"Taken bijgewerkt ({len(self.tasks)} taken)")
            for cmd in d.get("commands") or []:
                if cmd["id"] in self.seen_commands:
                    continue
                self.seen_commands.add(cmd["id"])
                ok, msg = self.e.run_command(cmd)
                self.done_commands.append({"id": cmd["id"], "ok": ok, "message": msg})
            self.save()
        self.report(c)

    def migrate(self, c, d):
        """Overstap van 1.0: lokale taken één keer naar AudioShare, als daar nog niets staat."""
        local = self.e.store.all_tasks()
        if d.get("tasks") or not local:
            self.migrated = True
            self.save()
            return
        items = [local_to_import(t, self.e.inrichting) for t in local]
        try:
            r = c.uploader_import(items)
        except ApiError as ex:
            if ex.code == "HAS_TASKS":
                self.migrated = True
                self.save()
            else:
                self.e.log("AudioShare", "Warn", f"Lokale taken overzetten lukte nog niet: {ex.user_message()}")
            return
        for item in r.get("created") or []:
            self.e.store.move_state(item.get("local_id"), str(item["id"]))
        for item in r.get("skipped") or []:
            self.e.log("AudioShare", "Warn", f"Taak \"{item.get('name')}\" niet overgezet: {item.get('reason')}")
        self.e.log("AudioShare", "Ok", f"{len(r.get('created') or [])} lokale taken overgezet naar AudioShare")
        self.migrated = True
        self.save()
        fresh = c.uploader_tasks(None) or {}
        d.update(tasks=fresh.get("tasks") or [], revision=fresh.get("revision"), commands=fresh.get("commands") or [])

    def report(self, c):
        entries = self.e.uploads.log_entries
        if self._log_sent > len(entries):  # logboek is ingekort
            self._log_sent = max(0, len(entries) - 50)
        new = entries[self._log_sent:][-200:]
        body = {
            "version": VERSION,
            "inputs": self.e.inrichting.input_names(),
            "folders": self.e.inrichting.folder_names(),
            "tasks": self.e.task_status(),
            "commands_done": list(self.done_commands),
            "log": [{"time": x.get("time"), "level": x.get("level"), "task": x.get("profile"), "text": x.get("text")} for x in new],
        }
        try:
            c.uploader_report(body)
        except ApiError as ex:
            self.last_error = ex.user_message()
            return
        self._log_sent = len(entries)
        self.done_commands = []
        self.last_ok = time.time()
        self.last_error = ""

    def local_tasks(self):
        return [remote_to_local(t, self.e.inrichting) for t in self.tasks]


def next_text(t: dict) -> str:
    n = rules.next_slot(t, datetime.now()) if t.get("trigger") == "schedule" else None
    return f"{rules.DAY_SHORT[n.weekday()]} {n:%d-%m %H:%M}" if n else ""
