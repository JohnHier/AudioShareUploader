"""Het deel dat zelfstandig werkt: bronnen bewaken, geplande momenten,
omzetten, uploads in de wachtrij zetten, ze opvolgen en meldingen sturen."""

import json
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import rules
from .api import ApiError, Client, link_files_in, read_link_file, retire_link_file, normalize_url, sha256_file
from .inrichting import Inrichting
from .media import convert_to_mp3, prepare, probe
from .recorder import Recording, sounddevice_stream
from .remote import Remote, next_text
from .store import Store, app_dir, computer_name, data_dir, delete_token, load_token, store_token
from .udp import UdpServer
from .uploads import Uploads, new_job
from .wavwriter import fade

SOURCE_ERRORS = ("Bestand niet gevonden", "Map niet gevonden", "Geen audiobestand", "Map niet leesbaar", "Geen bron")


def stamp():
    return datetime.now().strftime("%d-%m-%Y %H:%M")


class Engine:
    def __init__(self):
        self.store = Store()
        self.uploads = Uploads()
        self.run_now = set()
        self.busy = None  # (taak-id, voortgang 0..1) tijdens omzetten
        self.stop = threading.Event()
        self._last_programs = 0
        self._lock = threading.Lock()
        self.inrichting = Inrichting()
        self.recordings = {}  # ingangsnaam → {"task", "phase": waiting|recording|stopping, "rec", "timer", "path"}
        self.rec_lock = threading.RLock()
        self.stream_factory = sounddevice_stream
        self.udp = UdpServer(self)
        self.remote = Remote(self)
        self._last_cleanup = 0
        s = self.store.settings
        if self.store.linked():
            tok = load_token()
            if tok:
                self.uploads.credentials = (s["url"], tok)
            else:
                # Bijv. eerder gekoppeld als service: die sleutel hoort bij een ander Windows-account.
                s["needs_relink"] = True
                self.store.save_settings()

    # ------------------------------------------------------------------
    def start(self):
        self.auto_link()
        threading.Thread(target=self.uploads.run, name="uploads", daemon=True).start()
        threading.Thread(target=self._loop, name="engine", daemon=True).start()
        threading.Thread(target=self.remote.run, name="remote", daemon=True).start()
        self.udp.start()

    def shutdown(self):
        """Afsluiten: lopende opnames worden netjes afgesloten (bestand blijft bruikbaar)."""
        with self.rec_lock:
            for r in self.recordings.values():
                if r.get("timer"):
                    r["timer"].cancel()
                if r.get("rec"):
                    r["rec"].stop("Uploader afgesloten")
        for r in list(self.recordings.values()):
            if r.get("rec"):
                r["rec"].wait(5)
        self.udp.stop()
        self.stop.set()
        self.uploads.stop.set()

    # taken ----------------------------------------------------------------
    def tasks(self):
        """De taken waar de Uploader nu mee werkt: uit AudioShare, of (oude AudioShare) de lokale."""
        if self.remote.active:
            return self.remote.local_tasks()
        return [dict(t, allowed=True, _error="") for t in self.store.all_tasks()]

    def task(self, tid):
        return next((t for t in self.tasks() if t["id"] == tid), None)

    def is_busy(self) -> bool:
        return bool(self.recordings) or bool(self.busy) or bool(self.uploads.progress) or any(
            j["state"] in ("Creating", "Uploading", "Finalizing") for j in self.uploads.snapshot()[0])

    def run_command(self, cmd):
        """Opdracht uit AudioShare. → (gelukt, melding)."""
        t = self.task(str(cmd.get("task_id")))
        if not t:
            return False, "Taak niet gevonden op de pc"
        if cmd.get("kind") == "upload_now":
            if t["trigger"] == "udp":
                return False, "Een UDP-taak start op START/STOP"
            self.upload_now(t["id"])
            self.log(t["name"], "Info", "Nu uploaden (opdracht uit AudioShare)")
            return True, "Gestart"
        return False, f"Onbekende opdracht {cmd.get('kind')}"

    def log(self, who, level, text):
        self.uploads.log(who, level, text)

    def client(self):
        c = self.uploads.credentials
        return Client(*c) if c else None

    def alert(self, who, level, subject, message=""):
        """Altijd in het logboek; AudioShare mailt hem naar het meldingsadres."""
        self.log(who, "Error" if level == "error" else "Warn", subject + (f": {message}" if message else ""))
        c = self.client()
        if not c:
            return

        def send():
            try:
                c.alert(level, subject, message)
            except ApiError as e:
                self.log(who, "Warn", f"Melding niet verstuurd: {e.user_message()}")

        threading.Thread(target=send, daemon=True).start()

    # koppelen -----------------------------------------------------------
    def auto_link(self):
        """De zip uit AudioShare (Recorders → Studio's → Uploader downloaden) bevat
        het koppelbestand van de studio naast de exe: daarmee koppelt hij zelf."""
        if self.store.linked():
            return
        for f in link_files_in(app_dir())[:1]:
            try:
                d = read_link_file(f)
                msg = self.link(d["url"], d["claim_code"], computer_name())
                retire_link_file(f)
                self.log("koppeling", "Ok", f"Automatisch gekoppeld met {f.name}. {msg}")
            except (ValueError, ApiError, RuntimeError) as e:
                self.log("koppeling", "Error", f"Koppelen met {f.name} mislukt: {e}")

    def link(self, url, code, device) -> str:
        url = normalize_url(url)
        claim = Client(url).claim(code, device or computer_name())
        token, user = claim["token"], claim.get("user") or {}
        authed = Client(url, token)
        if (user.get("account_type") or "").lower() != "studio":
            authed.unlink_self()  # de code is nu verbruikt: koppeling meteen intrekken
            raise ValueError(
                f"Deze koppelcode hoort bij de persoon {user.get('display_name')}, niet bij een studio. "
                "Maak in AudioShare onder Recorders → Studio's een studio aan en gebruik de koppelcode van die studio."
            )
        try:
            programs = authed.programs()
        except ApiError:
            programs = []
        store_token(token)
        self.uploads.credentials = (url, token)
        self.uploads.unlinked = False
        s = self.store.settings
        s.update(url=url, studio_name=user.get("display_name", ""), device_name=device, linked_at=stamp(), needs_relink=False, programs=programs)
        self.store.save_settings()
        self.log("koppeling", "Ok", f"Gekoppeld als {s['studio_name']}")
        self.uploads.wake()
        names = ", ".join(p["name"] for p in programs)
        if not names:
            return f"Gekoppeld als {s['studio_name']}. AudioShare staat nog geen programma's toe: vink ze aan bij Recorders → Studio's."
        return f"Gekoppeld als {s['studio_name']}. Programma's: {names}."

    def unlink(self):
        c = self.client()
        if c:
            c.unlink_self()
        delete_token()
        self.uploads.credentials = None
        s = self.store.settings
        s.update(url="", studio_name="", needs_relink=False, programs=[])
        self.store.save_settings()
        self.log("koppeling", "Warn", "Koppeling met AudioShare verwijderd")

    def refresh_programs(self):
        c = self.client()
        if not c:
            raise ValueError("Niet gekoppeld met AudioShare")
        lst = c.programs()
        if lst != self.store.settings["programs"]:
            self.store.settings["programs"] = lst
            self.store.save_settings()
        self._last_programs = time.time()
        return lst

    def baseline_for(self, task) -> str:
        try:
            return rules.fingerprint(rules.resolve_source(task)) or ""
        except ValueError:
            return ""

    def upload_now(self, tid):
        with self._lock:
            self.run_now.add(tid)

    # de lus ---------------------------------------------------------------
    def _loop(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception as e:  # nooit stoppen door één fout
                self.log("systeem", "Error", f"Interne fout: {e!r}")
            for _ in range(50):
                if self.stop.is_set() or self.run_now:
                    break
                time.sleep(0.1)

    def tick(self):
        if self.uploads.unlinked:
            self.uploads.unlinked = False
            s = self.store.settings
            if not s["needs_relink"]:
                s["needs_relink"] = True
                self.store.save_settings()
                delete_token()
                self.log("koppeling", "Error", "AudioShare heeft de koppeling ingetrokken. Koppel opnieuw met een nieuwe code (tabblad Koppeling).")
        if self.client() and time.time() - self._last_programs > 600:
            self._last_programs = time.time()
            try:
                self.refresh_programs()
            except ApiError as e:
                if e.code == "INVALID_TOKEN":
                    self.uploads.credentials = None
                    self.uploads.unlinked = True
                else:
                    self.log("koppeling", "Warn", f"Programmalijst niet opgehaald: {e}")
            except ValueError as e:
                self.log("koppeling", "Warn", f"Programmalijst niet opgehaald: {e}")
        self.follow_up()
        if time.time() - self._last_cleanup > 3600:
            self._last_cleanup = time.time()
            self.cleanup_recordings()
        with self._lock:
            wanted, self.run_now = self.run_now, set()
        for t in self.tasks():
            if t["trigger"] == "udp":
                continue
            forced = t["id"] in wanted
            if not t["enabled"] and not forced:
                continue
            if self.store.get_state(t["id"])["pending_job"]:
                if forced:
                    self.log(t["name"], "Warn", "Er loopt al een upload voor deze taak")
                continue
            self.check_task(t, forced)

    def follow_up(self):
        for t in self.tasks():
            st = self.store.get_state(t["id"])
            jid = st["pending_job"]
            if not jid:
                continue
            job = self.uploads.job(jid)
            if not job:
                self.store.update_state(t["id"], lambda s: s.update(pending_job=None))
                continue

            def clean():
                if st["pending_work_file"]:
                    Path(st["pending_work_file"]).unlink(missing_ok=True)

            if job["state"] == "Done":
                clean()

                def done(s):
                    s["last_fingerprint"] = s["pending_fingerprint"]
                    if s["pending_date"]:
                        s["last_sha_for_date"][s["pending_date"]] = s["pending_src_sha"]
                    for k in sorted(s["last_sha_for_date"])[:-60]:
                        del s["last_sha_for_date"][k]
                    s.update(last_upload_at=stamp(), last_upload_date=job["date"], last_upload_title=job["title"], last_error="", pending_job=None, pending_work_file=None)

                self.store.update_state(t["id"], done)
            elif job["state"] in ("Failed", "Cancelled"):
                clean()

                def failed(s):
                    # niet in een kringetje opnieuw; een nieuw bestand of "Nu uploaden" wel
                    s.update(last_fingerprint=s["pending_fingerprint"], last_error=job["message"], last_error_at=stamp(), pending_job=None, pending_work_file=None)

                self.store.update_state(t["id"], failed)
                if job["state"] == "Failed":
                    self.alert(t["name"], "error", f"{t['name']}: upload mislukt", job["message"])
            else:
                try:
                    created = datetime.strptime(job["created_at"], "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
                if datetime.now() - created > timedelta(hours=1) and job["attempt"] > 0 and st["slow_alerted_job"] != jid:
                    self.store.update_state(t["id"], lambda s: s.update(slow_alerted_job=jid))
                    self.alert(t["name"], "warning", f"{t['name']}: upload lukt al een uur niet", job["message"])

    def check_task(self, t, forced):
        st = self.store.get_state(t["id"])
        today = datetime.now().date()
        if t.get("_error"):
            if st["last_error"] != t["_error"]:
                self.store.update_state(t["id"], lambda s: s.update(last_error=t["_error"], last_error_at=stamp()))
                self.log(t["name"], "Error", t["_error"])
            return
        try:
            file = rules.resolve_source(t)
        except ValueError as e:
            msg = str(e)
            if st["last_error"] != msg:
                self.store.update_state(t["id"], lambda s: s.update(last_error=msg, last_error_at=stamp()))
            if forced or st["missing_alert_day"] != str(today):
                self.store.update_state(t["id"], lambda s: s.update(missing_alert_day=str(today)))
                self.alert(t["name"], "warning", f"{t['name']}: bron niet gevonden", msg)
            return
        if st["last_error"].startswith(SOURCE_ERRORS):
            self.store.update_state(t["id"], lambda s: s.update(last_error=""))
        fp = rules.fingerprint(file)
        if not fp:
            return
        stable = rules.file_age(file) >= t["settle_secs"]
        if forced:
            if not stable:
                self.log(t["name"], "Info", f"{file} wordt nog geschreven; upload start zodra het bestand {t['settle_secs']} s niet meer verandert")
                with self._lock:
                    self.run_now.add(t["id"])
                return
            self.trigger(t, file, fp, True)
            return
        if t["trigger"] == "watch":
            if fp != st["seen_fingerprint"]:
                self.store.update_state(t["id"], lambda s: s.update(seen_fingerprint=fp, seen_since=int(time.time())))
                return
            if fp != st["last_fingerprint"] and stable and time.time() - st["seen_since"] >= t["settle_secs"]:
                self.trigger(t, file, fp, False)
            return
        # vaste tijd
        n = datetime.now()
        slot = rules.last_slot(t, n)
        if not slot or slot == st["last_slot"]:
            return
        late = n - datetime.strptime(slot, "%Y-%m-%d %H:%M") > timedelta(hours=6)
        if not st["last_slot"] or late:
            self.store.update_state(t["id"], lambda s: s.update(last_slot=slot))
            if late and st["last_slot"]:
                self.log(t["name"], "Warn", f"Geplande upload van {slot} overgeslagen (meer dan 6 uur te laat, stond de pc uit?)")
            return
        if fp == st["last_fingerprint"]:
            self.store.update_state(t["id"], lambda s: s.update(last_slot=slot))
            self.alert(t["name"], "warning", f"{t['name']}: geen nieuw bestand om {slot[11:]}", f"Het nieuwste bestand ({file}) is al eerder geüpload. Er is niets verstuurd.")
            return
        if not stable:
            return  # volgende ronde opnieuw, tot het bestand compleet is
        self.store.update_state(t["id"], lambda s: s.update(last_slot=slot))
        self.trigger(t, file, fp, False)

    def trigger(self, t, file: Path, fp: str, forced: bool):
        program = self.store.program(t["program_id"])
        if not program:
            self.store.update_state(t["id"], lambda s: s.update(last_fingerprint=fp))
            self.alert(t["name"], "error", f"{t['name']}: programma niet toegestaan", "AudioShare staat dit programma (niet meer) toe voor deze studio. Controleer Recorders → Studio's.")
            return
        try:
            d = rules.broadcast_date(t, file, datetime.now().date())
        except ValueError as e:
            self.store.update_state(t["id"], lambda s: s.update(last_fingerprint=fp))
            self.alert(t["name"], "error", f"{t['name']}: geen uitzenddatum", str(e))
            return
        ds = d.isoformat()
        try:
            src_sha = sha256_file(file)
        except OSError:
            src_sha = ""
        if not forced and src_sha and self.store.get_state(t["id"])["last_sha_for_date"].get(ds) == src_sha:
            self.store.update_state(t["id"], lambda s: s.update(last_fingerprint=fp))
            self.log(t["name"], "Info", f"{file} is ongewijzigd ten opzichte van de vorige upload voor {d:%d-%m-%Y}; niets verstuurd")
            return
        title = rules.title(t["title_template"], program["name"], d, file)
        description = self.description_for(t, program)
        self.log(t["name"], "Info", f"Voorbereiden: {file} → {program['name']} {d:%d-%m-%Y}")
        self.busy = (t["id"], 0.0)
        try:
            out, converted, dur, rate = prepare(file, program.get("quality") or {}, data_dir() / "werk", t["name"], lambda p: setattr(self, "busy", (t["id"], p)))
        except (ValueError, OSError) as e:
            self.store.update_state(t["id"], lambda s: s.update(last_fingerprint=fp, last_error=str(e), last_error_at=stamp()))
            self.alert(t["name"], "error", f"{t['name']}: niet geüpload", f"{file}: {e}")
            return
        finally:
            self.busy = None
        if converted:
            self.log(t["name"], "Info", "Omgezet naar MP3 320 kbps")
        job = new_job(
            profile_name=t["name"],
            program_id=program["id"],
            program_name=program["name"],
            date=ds,
            title=title,
            description=description,
            file=str(out),
            duration_sec=dur,
            sample_rate=rate,
            quality=program.get("quality") or {},
            operator=f"Automatische upload ({t['name']})"[:80],
            task_id=t["id"],
        )
        self.store.update_state(
            t["id"],
            lambda s: s.update(
                pending_job=job["id"],
                pending_work_file=str(out) if converted else None,
                pending_fingerprint=fp,
                pending_src_sha=src_sha,
                pending_date=ds,
                last_upload_file=str(file),
            ),
        )
        self.uploads.add(job)

    def description_for(self, t, program) -> str:
        if t.get("description_from_previous"):
            c = self.client()
            if c:
                try:
                    return c.upload_info(program["id"]).get("suggested_description") or t.get("description", "")
                except ApiError:
                    pass
        return t.get("description", "")

    # status voor AudioShare -------------------------------------------------
    def task_status(self) -> dict:
        jobs = {j["id"]: j for j in self.uploads.snapshot()[0]}
        prog = self.uploads.progress
        out = {}
        with self.rec_lock:
            recs = {r["task"]["id"]: r for r in self.recordings.values()}
        for t in self.tasks():
            st = self.store.get_state(t["id"])
            d = {
                "state": "idle", "message": "", "progress": None,
                "last_upload_at": st["last_upload_at"], "last_upload_date": st["last_upload_date"],
                "last_upload_title": st["last_upload_title"], "next_at": next_text(t),
                "last_error": st["last_error"], "last_error_at": st["last_error_at"],
            }
            r = recs.get(t["id"])
            if r:
                if r["phase"] == "waiting":
                    d.update(state="waiting", message="START ontvangen, wacht de vertraging af")
                else:
                    secs = int(r["rec"].seconds) if r.get("rec") else 0
                    d.update(state="recording", message=f"REC {secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}")
            elif self.busy and self.busy[0] == t["id"]:
                d.update(state="converting", message="Omzetten naar MP3", progress=self.busy[1])
            elif st["pending_job"] and st["pending_job"] in jobs:
                j = jobs[st["pending_job"]]
                d.update(state="uploading", message=j["message"] or "Uploaden")
                if prog and prog[0] == j["id"]:
                    d["progress"] = prog[1] / max(prog[2], 1)
            elif not t["enabled"]:
                d["state"] = "off"
            out[t["id"]] = d
        return out

    # opnemen via UDP ---------------------------------------------------------
    def udp_tasks(self):
        return [t for t in self.tasks() if t["trigger"] == "udp"]

    def find_udp_task(self, slug):
        tasks = self.udp_tasks()
        if slug:
            for t in tasks:
                if t["slug"].lower() == slug.lower() or t["name"].lower() == slug.lower():
                    return t, ""
            return None, f"ERR UNKNOWN_PROGRAM geen UDP-taak voor {slug}"
        now = datetime.now()
        for t in tasks:
            if t["enabled"] and not t.get("_error") and rules.in_window(t, now):
                return t, ""
        return None, "ERR UNKNOWN_PROGRAM geen taak waarvan het roosterblok nu loopt; stuur START <slug>"

    def udp_start(self, slug, sender) -> str:
        t, err = self.find_udp_task(slug)
        if not t:
            self.log("UDP", "Warn", f"START {slug or ''} van {sender}: {err[4:]}")
            return err
        if not t["enabled"]:
            self.log(t["name"], "Warn", f"START van {sender} genegeerd: taak staat uit in AudioShare")
            return f"ERR TASK_OFF {t['name']} staat uit"
        if t.get("_error"):
            self.log(t["name"], "Error", f"START van {sender}: {t['_error']}")
            return f"ERR NO_INPUT {t['_error']}"
        inp = self.inrichting.input(t["input"])
        delay = max(0, int(self.inrichting.udp().get("delay_start_ms") or 0))
        with self.rec_lock:
            if t["input"] in self.recordings:
                cur = self.recordings[t["input"]]
                self.log(t["name"], "Warn", f"START van {sender} geweigerd: {t['input']} neemt al op ({cur['task']['name']})")
                return f"ERR ALREADY_RECORDING {t['input']} is bezig met {cur['task']['name']}"
            entry = {"task": t, "input": inp, "phase": "waiting", "rec": None, "timer": None, "path": None, "sender": sender, "cmd_at": datetime.now()}
            self.recordings[t["input"]] = entry
            if delay:
                entry["timer"] = threading.Timer(delay / 1000, self._begin, args=(entry,))
                entry["timer"].daemon = True
                entry["timer"].start()
        self.remote.wake()
        if delay:
            self.log(t["name"], "Info", f"START van {sender}; opname begint over {delay} ms")
            return f"OK WAITING {t['slug'] or t['name']} {delay}"
        err = self._begin(entry)
        return err or f"OK RECORDING {t['slug'] or t['name']}"

    def _begin(self, entry) -> str:
        t, inp = entry["task"], entry["input"]
        with self.rec_lock:
            if self.recordings.get(t["input"]) is not entry:
                return ""  # intussen geannuleerd
            now = datetime.now()
            folder = self.inrichting.rec_dir() / "".join(c if c.isalnum() or c in "-_" else "_" for c in (t["slug"] or t["name"]))
            path = folder / f"{t['slug'] or 'opname'}_{now:%Y-%m-%d_%H%M%S}.wav"
            rec = Recording(inp, path, t["max_minutes"] * 60, lambda kind, text: self._rec_event(t, kind, text),
                            lambda r: self._rec_done(entry, r), stream_factory=self.stream_factory,
                            silence_secs=int(self.inrichting.data.get("silence_secs") or 60))
            entry.update(rec=rec, path=path, phase="recording", started=now)
            try:
                rec.start()
            except RuntimeError as ex:
                self.recordings.pop(t["input"], None)
                self.alert(t["name"], "error", f"{t['name']}: opname niet gestart", str(ex))
                self.store.update_state(t["id"], lambda s: s.update(last_error=str(ex), last_error_at=stamp()))
                return f"ERR NO_INPUT {ex}"
        late = (now - entry["cmd_at"]).total_seconds()
        self.log(t["name"], "Info", f"Opname gestart op {inp['name']} ({now:%H:%M:%S}{f', {late:.1f} s na START' if late >= 0.1 else ''})")
        self.store.update_state(t["id"], lambda s: s.update(last_error=""))
        return ""

    def udp_stop(self, slug, sender) -> str:
        with self.rec_lock:
            entries = [e for e in self.recordings.values()
                       if not slug or e["task"]["slug"].lower() == slug.lower() or e["task"]["name"].lower() == slug.lower()]
            entries = [e for e in entries if e["phase"] != "stopping"]
            if not entries:
                self.log("UDP", "Warn", f"STOP {slug or ''} van {sender}: er loopt geen opname")
                return "ERR NOT_RECORDING er loopt geen opname"
            delay = max(0, int(self.inrichting.udp().get("delay_stop_ms") or 0))
            replies = []
            for e in entries:
                t = e["task"]
                if e["phase"] == "waiting":
                    if e.get("timer"):
                        e["timer"].cancel()
                    self.recordings.pop(t["input"], None)
                    self.log(t["name"], "Warn", f"STOP van {sender} terwijl START nog wachtte: geen opname gemaakt")
                    replies.append(f"OK CANCELLED {t['slug'] or t['name']}")
                    continue
                e["phase"] = "stopping"
                e["stop_cmd_at"] = datetime.now()
                if delay:
                    tm = threading.Timer(delay / 1000, e["rec"].stop, args=("STOP",))
                    tm.daemon = True
                    tm.start()
                    e["timer"] = tm
                    self.log(t["name"], "Info", f"STOP van {sender}; opname loopt nog {delay} ms door")
                    replies.append(f"OK STOPPING {t['slug'] or t['name']} {delay}")
                else:
                    e["rec"].stop("STOP")
                    secs = int(e["rec"].seconds)
                    replies.append(f"OK STOPPED {t['slug'] or t['name']} {secs // 60}:{secs % 60:02d}")
        return "; ".join(replies)

    def udp_status(self) -> str:
        with self.rec_lock:
            if not self.recordings:
                return "OK IDLE"
            parts = []
            for e in self.recordings.values():
                t = e["task"]
                if e["phase"] == "waiting":
                    parts.append(f"WAITING {t['slug'] or t['name']}")
                else:
                    secs = int(e["rec"].seconds)
                    parts.append(f"{'STOPPING' if e['phase'] == 'stopping' else 'RECORDING'} {t['slug'] or t['name']} {secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}")
            return "OK " + "; ".join(parts)

    def _rec_event(self, t, kind, text):
        if kind in ("lost", "error"):
            self.alert(t["name"], "error", f"{t['name']}: {text}")
        else:
            self.alert(t["name"], "warning", f"{t['name']}: {text}")

    def _rec_done(self, entry, rec):
        with self.rec_lock:
            if self.recordings.get(entry["task"]["input"]) is entry:
                self.recordings.pop(entry["task"]["input"])
        t = entry["task"]
        secs = int(rec.seconds)
        self.log(t["name"], "Ok" if not rec.error else "Warn",
                 f"Opname gestopt ({rec.stop_reason or 'fout'}) om {datetime.now():%H:%M:%S}, duur {secs // 60}:{secs % 60:02d}: {rec.path}")
        threading.Thread(target=self.process_recording, args=(t, rec.path, entry.get("started") or datetime.now()), daemon=True).start()

    def process_recording(self, t, wav: Path, started: datetime):
        """Na STOP: fade, opslaan in een map en/of omzetten en uploaden. Het origineel blijft staan."""
        sidecar = Path(str(wav) + ".json")
        result = {"task": t["name"], "started": started.isoformat(timespec="seconds"), "ok": False, "saved": None, "uploaded": False}
        try:
            if not wav.exists() or wav.stat().st_size <= 44:
                self.alert(t["name"], "error", f"{t['name']}: lege opname", str(wav))
                return
            fade(wav, 10)
            program = self.store.program(t["program_id"]) or {"id": t["program_id"], "name": t.get("program_name") or t["name"], "quality": {}}
            d = rules.broadcast_date(t, wav, started.date()) if t["date_rule"] != "today" else started.date()
            title = rules.title(t["title_template"], program["name"], d, wav, started.strftime("%H:%M"))
            ok = True
            if t["after_stop"] in ("save", "both"):
                ok = self.save_recording(t, wav, title) and ok
                result["saved"] = ok
            if t["after_stop"] in ("upload", "both"):
                if not self.store.program(t["program_id"]):
                    self.alert(t["name"], "error", f"{t['name']}: programma niet toegestaan", "De opname staat in de opnamemap, maar is niet geüpload.")
                    ok = False
                else:
                    self.busy = (t["id"], 0.0)
                    try:
                        out, converted, dur, rate = prepare(wav, program.get("quality") or {}, data_dir() / "werk", t["name"], lambda p: setattr(self, "busy", (t["id"], p)))
                    finally:
                        self.busy = None
                    job = new_job(profile_name=t["name"], program_id=program["id"], program_name=program["name"], date=d.isoformat(), title=title,
                                  description=self.description_for(t, program), file=str(out), duration_sec=dur, sample_rate=rate,
                                  quality=program.get("quality") or {}, operator=f"Automatische opname ({t['name']})"[:80], task_id=t["id"])
                    self.store.update_state(t["id"], lambda s: s.update(pending_job=job["id"], pending_work_file=str(out) if converted else None,
                                                                         pending_fingerprint="", pending_src_sha="", pending_date="", last_upload_file=str(wav)))
                    self.uploads.add(job)
                    result["uploaded"] = True
            result["ok"] = ok
        except (ValueError, OSError) as e:
            self.alert(t["name"], "error", f"{t['name']}: verwerken van de opname mislukt", f"{wav}: {e}")
            self.store.update_state(t["id"], lambda s: s.update(last_error=str(e), last_error_at=stamp()))
        finally:
            try:
                sidecar.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
            except OSError:
                pass
            self.remote.wake()

    def save_recording(self, t, wav: Path, title: str) -> bool:
        folder = t.get("save_folder")
        if not folder:
            self.alert(t["name"], "error", f"{t['name']}: map om op te slaan niet ingericht", t.get("save_folder_name", ""))
            return False
        name = (t.get("save_name") or title).strip()
        name = "".join("_" if c in '<>:"/\\|?*' else c for c in name).strip(". ") or "opname"
        ext = {"flac": ".flac", "wav": ".wav", "mp3": ".mp3"}[t.get("save_format") or "flac"]
        dst = Path(folder) / (name if name.lower().endswith(ext) else name + ext)
        tmp = dst.with_name(dst.stem + ".deel" + ext)
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
            fmt = t.get("save_format") or "flac"
            if fmt == "wav":
                shutil.copyfile(wav, tmp)
            elif fmt == "mp3":
                _, rate, ch = probe(wav)
                convert_to_mp3(wav, tmp, rate if rate in (32000, 44100, 48000) else 48000, ch)
            else:
                import soundfile

                with soundfile.SoundFile(str(wav)) as src, soundfile.SoundFile(str(tmp), "w", samplerate=src.samplerate, channels=src.channels, format="FLAC", subtype="PCM_24") as out:
                    for block in src.blocks(blocksize=src.samplerate * 10, dtype="int32"):
                        out.write(block)
            tmp.replace(dst)  # bestaand bestand wordt in één keer vervangen
            self.log(t["name"], "Ok", f"Opgeslagen: {dst}")
            return True
        except Exception as e:
            tmp.unlink(missing_ok=True)
            self.alert(t["name"], "error", f"{t['name']}: opslaan mislukt", f"{dst}: {e}")
            return False

    def cleanup_recordings(self):
        days = int(self.inrichting.data.get("cleanup_days") or 0)
        if days <= 0:
            return
        limit = time.time() - days * 86400
        root = self.inrichting.rec_dir()
        n = 0
        for wav in root.glob("*/*.wav"):
            side = Path(str(wav) + ".json")
            try:
                if wav.stat().st_mtime > limit or not side.exists() or not json.loads(side.read_text(encoding="utf-8")).get("ok"):
                    continue
                wav.unlink()
                side.unlink()
                n += 1
            except (OSError, ValueError):
                continue
        if n:
            self.log("Opnames", "Info", f"{n} oude opname(s) opgeruimd (ouder dan {days} dagen)")
