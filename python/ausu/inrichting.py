"""Inrichten: wat één keer ter plekke op de pc wordt ingesteld.

Ingangen (geluidskaart + kanalen), mappen (naam → pad), UDP (poort, afzenders,
sleutel, vertraging), opnamemap en opruimen. AudioShare kent alleen de namen.
Opgeslagen in inrichting.json in de datamap.
"""

import copy
import hashlib
import os
import secrets
import threading
from pathlib import Path

from .store import data_dir, read_json, write_json

DEFAULTS = {
    "inputs": [],    # {"name", "device", "hostapi", "channels": [1, 2], "samplerate": 48000}
    "folders": [],   # {"name", "path"}
    "udp": {"enabled": True, "port": 47820, "allowed": ["127.0.0.1"], "key": "", "delay_start_ms": 0, "delay_stop_ms": 0},
    "rec_dir": "",
    "cleanup_days": 0,          # 0 = nooit
    "silence_secs": 60,
    "admin_hash": "",           # beheerwachtwoord voor het tabblad Inrichten
}


def default_rec_dir() -> Path:
    if os.name == "nt":
        return Path(os.environ.get("SystemDrive", "C:") + "\\") / "AudioShareUploader" / "Opnames"
    return data_dir() / "opnames"


class Inrichting:
    def __init__(self):
        self.lock = threading.RLock()
        raw = read_json(self._path(), {})
        self.data = copy.deepcopy(DEFAULTS)
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k == "udp" and isinstance(v, dict):
                    self.data["udp"].update(v)
                elif k in DEFAULTS:
                    self.data[k] = v

    @staticmethod
    def _path():
        return data_dir() / "inrichting.json"

    def save(self):
        with self.lock:
            write_json(self._path(), self.data)

    # ---------------------------------------------------------------- namen
    def input(self, name):
        with self.lock:
            return copy.deepcopy(next((i for i in self.data["inputs"] if i["name"] == name), None))

    def folder_path(self, name):
        with self.lock:
            f = next((f for f in self.data["folders"] if f["name"] == name), None)
            return f["path"] if f else None

    def input_names(self):
        with self.lock:
            return [i["name"] for i in self.data["inputs"]]

    def folder_names(self):
        with self.lock:
            return [f["name"] for f in self.data["folders"]]

    def ensure_folder(self, path: str) -> str:
        """Bij de overstap: een bestaand bronpad wordt een benoemde map (naam = pad)."""
        with self.lock:
            for f in self.data["folders"]:
                if os.path.normcase(f["path"]) == os.path.normcase(path):
                    return f["name"]
            self.data["folders"].append({"name": path, "path": path})
            self.save()
            return path

    def udp(self):
        with self.lock:
            return copy.deepcopy(self.data["udp"])

    def rec_dir(self) -> Path:
        with self.lock:
            return Path(self.data["rec_dir"]) if self.data["rec_dir"] else default_rec_dir()

    # ---------------------------------------------------------------- wachtwoord
    def has_password(self) -> bool:
        return bool(self.data.get("admin_hash"))

    def set_password(self, pw: str):
        salt = secrets.token_hex(16)
        h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
        with self.lock:
            self.data["admin_hash"] = f"pbkdf2${salt}${h}"
            self.save()

    def check_password(self, pw: str) -> bool:
        try:
            _, salt, h = self.data.get("admin_hash", "").split("$")
        except ValueError:
            return False
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), 200_000).hex()
        return secrets.compare_digest(got, h)


def validate_input(i: dict, others) -> str:
    if not i.get("name", "").strip():
        return "Geef de ingang een naam."
    if any(o["name"] == i["name"] for o in others):
        return "Er is al een ingang met deze naam."
    if not i.get("device"):
        return "Kies een geluidsapparaat."
    ch = i.get("channels") or []
    if not 1 <= len(ch) <= 2 or any(not isinstance(c, int) or c < 1 for c in ch):
        return "Kies één kanaal (mono) of een kanalenpaar (stereo)."
    if i.get("samplerate") not in (44100, 48000):
        return "Kies 44,1 of 48 kHz."
    return ""


def validate_folder(f: dict, others) -> str:
    if not f.get("name", "").strip():
        return "Geef de map een naam."
    if any(o["name"] == f["name"] for o in others):
        return "Er is al een map met deze naam."
    if not f.get("path", "").strip():
        return "Kies een pad."
    return ""
