"""Het deel dat zelfstandig werkt: bronnen bewaken, geplande momenten,
omzetten, uploads in de wachtrij zetten, ze opvolgen en meldingen sturen."""

import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import rules
from .api import ApiError, Client, link_files_in, read_link_file, retire_link_file, normalize_url, sha256_file
from .media import prepare
from .store import Store, app_dir, computer_name, data_dir, delete_token, load_token, store_token
from .uploads import Uploads, new_job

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

    def shutdown(self):
        self.stop.set()
        self.uploads.stop.set()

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
        with self._lock:
            wanted, self.run_now = self.run_now, set()
        for t in self.store.all_tasks():
            forced = t["id"] in wanted
            if not t["enabled"] and not forced:
                continue
            if self.store.get_state(t["id"])["pending_job"]:
                if forced:
                    self.log(t["name"], "Warn", "Er loopt al een upload voor deze taak")
                continue
            self.check_task(t, forced)

    def follow_up(self):
        for t in self.store.all_tasks():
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
            description=t["description"],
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
