"""Instellingen, taken en de sleutel van de koppeling.

Zelfde bestanden en dezelfde opbouw als de Rust-versie (0.3), zodat taken,
koppeling en logboek gewoon blijven staan na de overstap:
C:\\ProgramData\\AudioShareUploader\\settings.json, tasks.json, uploads.json.
"""

import copy
import json
import os
import sys
import threading
import uuid
from pathlib import Path

APP_NAME = "AudioShare Uploader"
VERSION = "1.1.0"


def data_dir() -> Path:
    if os.environ.get("AUSU_DATA"):
        return Path(os.environ["AUSU_DATA"])
    if sys.platform == "win32":
        return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "AudioShareUploader"
    return Path("data")


def app_dir() -> Path:
    """Map van de exe (of van het script tijdens ontwikkelen)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def write_json(path: Path, value) -> None:
    """Eerst naar een tijdelijk bestand, dan omwisselen: nooit een half bestand."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return copy.deepcopy(default)


def _fill(d: dict, defaults: dict) -> dict:
    out = copy.deepcopy(defaults)
    if isinstance(d, dict):
        out.update({k: v for k, v in d.items() if v is not None or k not in defaults})
    return out


# ---------------------------------------------------------------------------
# Instellingen
# ---------------------------------------------------------------------------

SETTINGS_DEFAULTS = {
    "url": "",
    "studio_name": "",
    "device_name": "",
    "linked_at": "",
    "needs_relink": False,
    "programs": [],
    "autostart": True,
    "installed_once": False,
    "start_hidden": False,
}

# ---------------------------------------------------------------------------
# Taken
# ---------------------------------------------------------------------------


def new_task() -> dict:
    return {
        "id": str(uuid.uuid4()),
        "name": "",
        "enabled": True,
        "program_id": 0,
        "source_kind": "file",      # file | folder
        "source": "",
        "trigger": "watch",         # watch | schedule
        "days": [],                 # 1 = maandag … 7 = zondag
        "time": "16:00",
        "settle_secs": 60,
        "date_rule": "today",       # today | tomorrow | next_air_day | from_name
        "air_days": [],
        "title_template": "{programma} {datum}",
        "description": "",
    }


STATE_DEFAULTS = {
    "last_fingerprint": "",
    "last_sha_for_date": {},
    "last_upload_at": "",
    "last_upload_date": "",
    "last_upload_title": "",
    "last_upload_file": "",
    "last_error": "",
    "last_error_at": "",
    "pending_job": None,
    "pending_work_file": None,
    "pending_fingerprint": "",
    "pending_src_sha": "",
    "pending_date": "",
    "last_slot": "",
    "missing_alert_day": "",
    "seen_fingerprint": "",
    "seen_since": 0,
    "slow_alerted_job": "",
}


class Store:
    """Instellingen en taken in het geheugen, met één slot, opgeslagen bij elke wijziging."""

    def __init__(self):
        self.lock = threading.RLock()
        d = data_dir()
        self.settings = _fill(read_json(d / "settings.json", {}), SETTINGS_DEFAULTS)
        tf = read_json(d / "tasks.json", {"tasks": [], "state": {}})
        self.tasks = [_fill(t, new_task()) for t in tf.get("tasks", [])]
        self.state = {k: _fill(v, STATE_DEFAULTS) for k, v in (tf.get("state") or {}).items()}

    # settings -------------------------------------------------------------
    def save_settings(self):
        with self.lock:
            # velden van de Rust-versie (webinterface) laten we staan
            old = read_json(data_dir() / "settings.json", {})
            old.update(self.settings)
            write_json(data_dir() / "settings.json", old)

    def linked(self) -> bool:
        s = self.settings
        return bool(s["url"]) and not s["needs_relink"]

    def program(self, pid):
        for p in self.settings["programs"]:
            if p.get("id") == pid:
                return p
        return None

    # tasks ----------------------------------------------------------------
    def save_tasks(self):
        with self.lock:
            write_json(data_dir() / "tasks.json", {"tasks": self.tasks, "state": self.state})

    def task(self, tid):
        with self.lock:
            for t in self.tasks:
                if t["id"] == tid:
                    return copy.deepcopy(t)
        return None

    def all_tasks(self):
        with self.lock:
            return copy.deepcopy(self.tasks)

    def put_task(self, task: dict, baseline):
        """baseline: None = bron ongewijzigd; anders de vingerafdruk van het
        bestand dat er nu staat (of "" als er niets staat)."""
        with self.lock:
            for i, t in enumerate(self.tasks):
                if t["id"] == task["id"]:
                    self.tasks[i] = task
                    break
            else:
                self.tasks.append(task)
            if baseline is not None:
                # Nieuwe taak of andere bron: het bestand dat er nu staat geldt als al verstuurd.
                import time

                st = self.state.setdefault(task["id"], copy.deepcopy(STATE_DEFAULTS))
                st["last_fingerprint"] = baseline
                st["seen_fingerprint"] = baseline
                st["seen_since"] = int(time.time())
                st["last_slot"] = ""
            self.save_tasks()

    def delete_task(self, tid):
        with self.lock:
            self.tasks = [t for t in self.tasks if t["id"] != tid]
            self.state.pop(tid, None)
            self.save_tasks()

    def get_state(self, tid) -> dict:
        with self.lock:
            return copy.deepcopy(self.state.get(tid) or STATE_DEFAULTS)

    def move_state(self, old_id, new_id):
        """Overstap: de status van een lokale taak hoort voortaan bij de taak in AudioShare."""
        with self.lock:
            if old_id in self.state:
                self.state[new_id] = self.state.pop(old_id)
                self.save_tasks()

    def update_state(self, tid, fn):
        with self.lock:
            st = self.state.setdefault(tid, copy.deepcopy(STATE_DEFAULTS))
            fn(st)
            self.save_tasks()


# ---------------------------------------------------------------------------
# Windows Credential Manager (zelfde plek als de Rust-versie)
# ---------------------------------------------------------------------------

PROFILE = "studio"


def _target(profile=PROFILE):
    return f"AudioShareUploader/AudioShare/{profile}"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", _FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIALW), wintypes.DWORD]
    _adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_CREDENTIALW))]
    _adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _adv.CredFree.argtypes = [ctypes.c_void_p]
    _GENERIC, _LOCAL_MACHINE = 1, 2

    def store_token(token: str):
        blob = token.encode("utf-8")
        buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
        c = _CREDENTIALW()
        c.Type = _GENERIC
        c.TargetName = _target()
        c.CredentialBlobSize = len(blob)
        c.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
        c.Persist = _LOCAL_MACHINE
        c.UserName = "AudioShareUploader"
        if not _adv.CredWriteW(ctypes.byref(c), 0):
            raise RuntimeError("Kan de sleutel niet opslaan in Windows Credential Manager")

    def load_token():
        p = ctypes.POINTER(_CREDENTIALW)()
        if not _adv.CredReadW(_target(), _GENERIC, 0, ctypes.byref(p)):
            return None
        try:
            c = p.contents
            return bytes(c.CredentialBlob[: c.CredentialBlobSize]).decode("utf-8")
        finally:
            _adv.CredFree(p)

    def delete_token():
        _adv.CredDeleteW(_target(), _GENERIC, 0)

else:  # ontwikkelen/testen op Linux: een bestand in de datamap

    def _cred_path():
        return data_dir() / f"cred_{_target().replace('/', '_')}.txt"

    def store_token(token: str):
        _cred_path().parent.mkdir(parents=True, exist_ok=True)
        _cred_path().write_text(token)

    def load_token():
        try:
            return _cred_path().read_text()
        except OSError:
            return None

    def delete_token():
        try:
            _cred_path().unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Automatisch starten met Windows (HKCU\...\Run)
# ---------------------------------------------------------------------------

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "AudioShareUploader"


def set_autostart(on: bool):
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{sys.executable}" --verborgen')
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def computer_name() -> str:
    import socket

    return os.environ.get("COMPUTERNAME") or socket.gethostname() or "SERVER"
