"""Uploadwachtrij (koppelspecificatie §6): blijft bewaard na een herstart,
probeert tijdelijke problemen opnieuw en maakt nooit dubbele afleveringen
(dezelfde client_upload_id bij elke nieuwe poging). Zelfde uploads.json als
de Rust-versie."""

import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .api import ApiError, Client, sha256_file
from .media import precheck
from .store import data_dir, read_json, write_json

ACTIVE = ("Waiting", "Creating", "Uploading", "Finalizing")


def now() -> int:
    return int(time.time())


def backoff(attempt: int) -> int:
    """10 s, 30 s, 1 min, daarna elke 5 min."""
    return {0: 10, 1: 10, 2: 30, 3: 60}.get(attempt, 300)


def new_job(**kw) -> dict:
    j = {
        "id": str(uuid.uuid4()),
        "profile_id": "studio",
        "profile_name": "",
        "program_id": 0,
        "program_name": "",
        "date": "",
        "title": "",
        "description": "",
        "file": "",
        "duration_sec": 0.0,
        "sample_rate": 0,
        "quality": {},
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "state": "Waiting",
        "draft_id": None,
        "episode_id": None,
        "replace_episode": None,
        "confirm_replace": False,
        "confirm_details": None,
        "sha256": "",
        "attempt": 0,
        "next_try": 0,
        "message": "",
        "revision": None,
        "warnings": [],
        "operator": "",
        "auto_replace": True,
        "task_id": "",
    }
    j.update(kw)
    return j


class Uploads:
    def __init__(self):
        self.lock = threading.RLock()
        d = read_json(self._path(), {"jobs": [], "log": []})
        self.jobs = d.get("jobs") or []
        self.log_entries = d.get("log") or []
        for j in self.jobs:  # een onderbroken stap wordt gewoon opnieuw geprobeerd
            if j.get("state") in ACTIVE:
                j["next_try"] = 0
        self.credentials = None  # (url, token)
        self.unlinked = False  # AudioShare gaf INVALID_TOKEN
        self.progress = None  # (job_id, verstuurd, totaal)
        self._wake = threading.Event()
        self.stop = threading.Event()

    @staticmethod
    def _path() -> Path:
        return data_dir() / "uploads.json"

    def save(self):
        with self.lock:
            write_json(self._path(), {"jobs": self.jobs, "log": self.log_entries})

    def log(self, who: str, level: str, text: str):
        """level: Info, Ok, Warn, Error."""
        with self.lock:
            self.log_entries.append({"time": datetime.now().strftime("%d-%m %H:%M:%S"), "profile": who, "level": level, "text": text})
            del self.log_entries[:-1000]
            self.save()

    def add(self, job: dict):
        with self.lock:
            self.jobs.append(job)
            self.save()
        self._wake.set()

    def job(self, jid):
        with self.lock:
            for j in self.jobs:
                if j["id"] == jid:
                    return dict(j)
        return None

    def snapshot(self):
        with self.lock:
            return [dict(j) for j in self.jobs], list(self.log_entries)

    def cancel(self, jid):
        with self.lock:
            for j in self.jobs:
                if j["id"] == jid and j["state"] not in ("Done", "Failed", "Cancelled"):
                    j["state"] = "Cancelled"
                    j["message"] = "Geannuleerd"
            self.save()

    def retry(self, jid):
        with self.lock:
            for j in self.jobs:
                if j["id"] == jid and j["state"] in ("Failed", "Cancelled"):
                    j.update(state="Waiting", attempt=0, next_try=0, message="")
            self.save()
        self._wake.set()

    def remove_finished(self, keep_ids=()):
        with self.lock:
            self.jobs = [j for j in self.jobs if j["state"] not in ("Done", "Failed", "Cancelled") or j["id"] in keep_ids]
            self.save()

    def wake(self):
        self._wake.set()

    # ------------------------------------------------------------------
    def run(self):
        while not self.stop.is_set():
            t = now()
            with self.lock:
                pick = next((dict(j) for j in self.jobs if j["state"] in ACTIVE and j["next_try"] <= t), None)
                creds = self.credentials
            if not pick or not creds:
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            client = Client(*creds)
            job = pick
            while not self.stop.is_set():
                pause = self._step(client, job)
                with self.lock:
                    cur = next((j for j in self.jobs if j["id"] == job["id"]), None)
                    cancelled = cur is not None and cur["state"] == "Cancelled"
                    if cur is not None and not cancelled:
                        cur.update(job)
                    self.save()
                if cancelled or pause or job["state"] not in ACTIVE:
                    break

    def _fail(self, job, e: ApiError) -> bool:
        if e.temporary:
            job["attempt"] += 1
            wait = backoff(job["attempt"])
            job["next_try"] = now() + wait
            job["message"] = f"{e.user_message()}; opnieuw proberen om {(datetime.now() + timedelta(seconds=wait)):%H:%M:%S}"
            if job["attempt"] == 1 or job["attempt"] % 5 == 0:
                self.log(job["profile_name"], "Warn", f"{job['program_name']} — {job['title']}: {job['message']}")
            return True
        if e.code == "INVALID_TOKEN":
            # Blijft in de wachtrij: na opnieuw koppelen gaat hij verder.
            with self.lock:
                self.unlinked = True
                self.credentials = None
            job["message"] = e.user_message()
            job["next_try"] = now() + 30
            return True
        job["state"] = "Failed"
        job["message"] = e.user_message()
        self.log(job["profile_name"], "Error", f"Upload {job['program_name']} — {job['title']} mislukt: {job['message']}")
        return True

    def _step(self, c: Client, job: dict) -> bool:
        """Eén stap. True = even stoppen (wachten of klaar), False = meteen door."""
        st = job["state"]
        f = Path(job["file"])
        if st == "Waiting":
            if not f.exists():
                job["state"], job["message"] = "Failed", f"Bestand niet gevonden: {f}"
                self.log(job["profile_name"], "Error", job["message"])
                return True
            problems = precheck(f, job["duration_sec"], job["sample_rate"], job["quality"] or {})
            if problems:
                job["state"], job["message"] = "Failed", "Voldoet niet aan de normen: " + "; ".join(problems)
                self.log(job["profile_name"], "Error", f"{job['program_name']} — {job['title']}: {job['message']}")
                return True
            job["message"] = "Controlegetal berekenen…"
            try:
                job["sha256"] = sha256_file(f)
            except OSError as e:
                job["state"], job["message"] = "Failed", f"Bestand niet leesbaar: {e}"
                return True
            job["state"] = "Creating"
            return False
        if st == "Creating":
            job["message"] = "Aflevering aanmaken…"
            try:
                if job["replace_episode"] and job["confirm_replace"]:
                    d = c.replace(job["replace_episode"], job["id"], job["title"], job["description"], True, job["operator"])
                else:
                    d = c.create_episode(job["program_id"], job["id"], job["date"], job["title"], job["description"], job["operator"])
            except ApiError as e:
                if e.code == "EPISODE_EXISTS":
                    det = e.details if isinstance(e.details, dict) else {}
                    ep = det.get("episode_id")
                    if not det.get("is_own") or not ep:
                        owner = det.get("owner") or "een andere maker"
                        job["state"] = "Failed"
                        job["message"] = f"Op deze datum staat al een aflevering van {owner}. Neem contact op met {owner} of de admin."
                        self.log(job["profile_name"], "Error", f"{job['program_name']} — {job['title']}: {job['message']}")
                        return True
                    job["replace_episode"], job["confirm_replace"] = ep, True
                    self.log(job["profile_name"], "Info", f"{job['program_name']} — {job['title']}: bestaande aflevering wordt vervangen")
                    return False
                return self._fail(job, e)
            job["draft_id"], job["attempt"], job["state"] = d.get("draft_id"), 0, "Uploading"
            return False
        if st == "Uploading":
            if not job["draft_id"]:
                job["state"] = "Creating"
                return False
            job["message"] = "Uploaden…"
            total = f.stat().st_size if f.exists() else 0
            self.progress = (job["id"], 0, total)

            def prog(sent, size):
                self.progress = (job["id"], sent, size)

            try:
                c.put_part(job["draft_id"], 1, f, job["sha256"], prog)
            except ApiError as e:
                if e.code == "ALREADY_FINALIZED":
                    job["state"] = "Finalizing"
                    return False
                if e.code == "CHECKSUM_MISMATCH" and job["attempt"] < 3:
                    job["attempt"] += 1
                    job["sha256"] = sha256_file(f)
                    return False
                return self._fail(job, e)
            except OSError as e:
                return self._fail(job, ApiError(0, "NETWORK", f"bestand: {e}"))
            finally:
                self.progress = None
            job["attempt"], job["state"] = 0, "Finalizing"
            return False
        if st == "Finalizing":
            if not job["draft_id"]:
                job["state"] = "Creating"
                return False
            job["message"] = "Vrijgeven…"
            try:
                r = c.finalize(job["draft_id"]) or {}
            except ApiError as e:
                if e.code == "PARTS_MISSING":
                    job["state"] = "Uploading"
                    return False
                return self._fail(job, e)
            job.update(episode_id=r.get("episode_id"), revision=r.get("revision"), warnings=r.get("warnings") or [], state="Done")
            what = f"Vervangen (revisie {r.get('revision')})" if r.get("replaced") else "gelukt"
            job["message"] = what if r.get("replaced") else "Gepubliceerd"
            self.log(job["profile_name"], "Ok", f"Upload {job['program_name']} — {job['title']}: {what}")
            for w in job["warnings"]:
                self.log(job["profile_name"], "Warn", (w or {}).get("message", ""))
            return True
        return True
