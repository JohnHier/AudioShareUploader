"""HTTP-client voor de AudioShare Maker API (koppelspecificatie v0.6)."""

import hashlib
import json
from datetime import datetime
from pathlib import Path

import requests

from .store import APP_NAME, VERSION


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = "", details=None):
        super().__init__(message or code)
        self.status = status  # 0 = geen antwoord (netwerk)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def temporary(self) -> bool:
        return self.status == 0 or self.status >= 500

    def user_message(self) -> str:
        c, d = self.code, self.details if isinstance(self.details, dict) else {}
        if self.status == 0:
            return f"Geen verbinding met AudioShare ({self.message})"
        msgs = {
            "INVALID_TOKEN": "AudioShare heeft de koppeling ingetrokken. Koppel opnieuw met een nieuwe code.",
            "INVALID_CLAIM_CODE": "Deze koppelcode bestaat niet of is ingetrokken.",
            "CLAIM_CODE_USED": "Deze koppelcode is al gebruikt. Download de Uploader opnieuw in AudioShare voor een nieuwe code.",
            "CLAIM_CODE_EXPIRED": "Deze koppelcode is verlopen. Download de Uploader opnieuw in AudioShare voor een nieuwe code.",
            "TOO_MANY_ATTEMPTS": "Te veel pogingen. Probeer het over een uur opnieuw.",
            "NOT_ASSIGNED": "Dit programma is niet (meer) toegestaan voor deze studio.",
            "NO_PERMISSION": "Geen toestemming (meer) om programma's aan te leveren.",
            "FILE_TOO_LARGE": "Het bestand is groter dan 200 MB.",
            "INVALID_BROADCAST_DATE": "De uitzenddatum ligt in het verleden.",
        }
        if c == "NOT_OWNER":
            o = d.get("owner") or "een andere maker"
            return f"Deze aflevering is van {o}; neem contact op met {o} of de admin."
        if c in msgs:
            return msgs[c]
        return self.message or f"AudioShare gaf fout {self.status} ({c})"

    def __str__(self):
        return self.user_message()


def normalize_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    return u if u.startswith(("http://", "https://")) else f"https://{u}"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


class _Counting:
    """Bestandslezer die bijhoudt hoeveel er al verstuurd is (voor de voortgangsbalk)."""

    def __init__(self, f, size, on_progress):
        self.f, self.size, self.sent, self.cb = f, size, 0, on_progress

    def __len__(self):
        return self.size

    def read(self, n=-1):
        b = self.f.read(n if n and n > 0 else 1024 * 1024)
        self.sent += len(b)
        if self.cb:
            self.cb(self.sent, self.size)
        return b


class Client:
    def __init__(self, base: str, token: str = None):
        self.base = normalize_url(base)
        self.token = token
        self.s = requests.Session()
        self.s.headers["User-Agent"] = f"{APP_NAME.replace(' ', '')}/{VERSION}"

    def _h(self):
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _req(self, method, path, timeout=60, **kw):
        try:
            r = self.s.request(method, self.base + path, headers={**self._h(), **kw.pop("headers", {})}, timeout=timeout, **kw)
        except requests.RequestException as e:
            raise ApiError(0, "NETWORK", str(e).split("(Caused by")[0].strip()[:200])
        if 200 <= r.status_code < 300:
            if not r.content.strip():
                return None
            try:
                return r.json()
            except ValueError:
                raise ApiError(r.status_code, "BAD_RESPONSE", "Onverwacht antwoord van AudioShare")
        try:
            err = (r.json() or {}).get("error") or {}
        except ValueError:
            err = {}
        if isinstance(err, str):
            err = {"message": err}
        raise ApiError(r.status_code, err.get("code") or f"HTTP_{r.status_code}", err.get("message") or "", err.get("details") or {})

    # koppelen ---------------------------------------------------------------
    def claim(self, code: str, device_name: str) -> dict:
        return self._req("POST", "/api/v1/claim", json={"claim_code": code.strip().upper(), "device_name": device_name})

    def me(self) -> dict:
        return self._req("GET", "/api/v1/me")

    def unlink_self(self):
        try:
            self._req("DELETE", "/api/v1/me/device", timeout=15)
        except ApiError:
            pass

    def alert(self, level: str, subject: str, message: str):
        return self._req("POST", "/api/v1/me/alerts", json={"level": level, "subject": subject, "message": message})

    def programs(self) -> list:
        return parse_programs(self._req("GET", "/api/v1/me/programs"))

    # uploaden ---------------------------------------------------------------
    def create_episode(self, program_id, client_upload_id, date, title, description, operator) -> dict:
        body = {"client_upload_id": client_upload_id, "broadcast_date": date, "title": title, "description": description, "parts": 1}
        if operator:
            body["operator"] = operator
        return self._req("POST", f"/api/v1/me/programs/{program_id}/episodes", json=body)

    def replace(self, episode_id, client_upload_id, title, description, confirm, operator) -> dict:
        body = {"client_upload_id": client_upload_id, "parts": 1, "title": title, "description": description, "confirm": confirm}
        if operator:
            body["operator"] = operator
        return self._req("POST", f"/api/v1/me/episodes/{episode_id}/replace", json=body)

    def put_part(self, draft_id, nr, file: Path, sha256_hex, on_progress=None):
        size = file.stat().st_size
        ctype = {".mp3": "audio/mpeg", ".flac": "audio/flac", ".ogg": "audio/ogg"}.get(file.suffix.lower(), "application/octet-stream")
        ascii_name = "".join(c if 32 <= ord(c) < 127 else "_" for c in file.name)
        with open(file, "rb") as f:
            return self._req(
                "PUT",
                f"/api/v1/me/drafts/{draft_id}/parts/{nr}",
                timeout=(15, 600),
                data=_Counting(f, size, on_progress),
                headers={"Content-Type": ctype, "Content-Length": str(size), "X-Filename": ascii_name, "X-Content-SHA256": sha256_hex},
            )

    def finalize(self, draft_id) -> dict:
        return self._req("POST", f"/api/v1/me/drafts/{draft_id}/finalize", json={})

    def upload_info(self, program_id) -> dict:
        return self._req("GET", f"/api/v1/me/programs/{program_id}/upload-info") or {}

    # bediening op afstand (AudioShare 1.9.0) -----------------------------------
    def uploader_tasks(self, since=None):
        """→ None als er niets veranderd is (304), anders {revision, tasks, commands}."""
        try:
            r = self.s.get(self.base + "/api/v1/me/uploader/tasks", params={"since": since} if since else None, headers=self._h(), timeout=30)
        except requests.RequestException as e:
            raise ApiError(0, "NETWORK", str(e).split("(Caused by")[0].strip()[:200])
        if r.status_code == 304:
            return None
        if r.status_code == 404:
            raise ApiError(404, "NOT_SUPPORTED", "Deze AudioShare kent nog geen taken op afstand")
        if r.status_code >= 400:
            try:
                err = (r.json() or {}).get("error") or {}
            except ValueError:
                err = {}
            if isinstance(err, str):
                err = {"message": err}
            raise ApiError(r.status_code, err.get("code") or f"HTTP_{r.status_code}", err.get("message") or "")
        return r.json()

    def uploader_report(self, body: dict) -> dict:
        return self._req("POST", "/api/v1/me/uploader/report", json=body) or {}

    def uploader_import(self, tasks: list) -> dict:
        return self._req("POST", "/api/v1/me/uploader/import", json={"tasks": tasks}) or {}


# ---------------------------------------------------------------------------


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def parse_quality(q) -> dict:
    q = q if isinstance(q, dict) else {}
    lst = lambda k: [x for x in (q.get(k) or []) if x is not None]  # noqa: E731
    out = {
        "formats": [str(f).lower() for f in lst("formats")],
        "samplerates": [i for i in (_int(x) for x in lst("samplerates")) if i],
    }
    for k in ("min_bitrate_kbps", "min_duration_sec", "max_duration_sec", "max_file_mb", "min_file_mb"):
        out[k] = _int(q.get(k))
    for k in ("lufs_min", "lufs_max", "true_peak_max"):
        out[k] = _num(q.get(k))
    return out


def parse_programs(v) -> list:
    if isinstance(v, dict):
        v = v.get("programs") or v.get("data") or []
    out = []
    for p in v if isinstance(v, list) else []:
        if not isinstance(p, dict):
            continue
        pid = _int(p.get("id")) or _int(p.get("program_id"))
        if not pid:
            continue
        name = p.get("name") or p.get("title") or p.get("slug") or ""
        out.append({"id": pid, "slug": p.get("slug") or "", "name": name, "description": p.get("description") or "", "quality": parse_quality(p.get("quality"))})
    return out


def read_link_file(path: Path) -> dict:
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as e:
        raise ValueError(f"Kan koppelbestand niet lezen: {e}")
    except ValueError:
        raise ValueError("Dit is geen geldig koppelbestand.")
    if not isinstance(d, dict) or d.get("type") != "audioshare-maker-link" or not d.get("claim_code") or not d.get("url"):
        raise ValueError("Dit is geen AudioShare-koppelbestand.")
    return d


def link_files_in(folder: Path) -> list:
    """Niet-verlopen .audioshare-bestanden in een map, nieuwste eerst."""
    found = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    for p in entries:
        if p.suffix.lower() != ".audioshare":
            continue
        try:
            d = read_link_file(p)
        except ValueError:
            continue
        exp = d.get("expires") or ""
        try:
            if exp and datetime.fromisoformat(exp.replace("Z", "+00:00")) < datetime.now().astimezone():
                continue
        except ValueError:
            pass
        found.append((p.stat().st_mtime, p))
    return [p for _, p in sorted(found, reverse=True)]


def retire_link_file(path: Path):
    try:
        Path(path).rename(str(path) + ".gebruikt")
    except OSError:
        pass
