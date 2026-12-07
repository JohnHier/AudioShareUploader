"""Tests: python -m pytest tests  (vanuit de map python/)."""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture(autouse=True)
def datadir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUSU_DATA", str(tmp_path / "data"))
    yield tmp_path


from ausu import rules  # noqa: E402
from ausu.media import precheck, prepare, probe, target_rate  # noqa: E402


def d(y, m, dd):
    return date(y, m, dd)


# ---------------------------------------------------------------- regels
def test_dates_in_names():
    assert rules.date_from_name("Blik 2026-11-14 uur1.mp3") == d(2026, 11, 14)
    assert rules.date_from_name("blik_2026_11_14.wav") == d(2026, 11, 14)
    assert rules.date_from_name("blik-20261114.mp3") == d(2026, 11, 14)
    assert rules.date_from_name("14-11-2026 De Blik.flac") == d(2026, 11, 14)
    assert rules.date_from_name("take 12345678.mp3") is None
    assert rules.date_from_name("De Blik.mp3") is None
    assert rules.date_from_name("2026-13-40.mp3") is None


def test_broadcast_dates():
    from ausu.store import new_task

    t = new_task()
    f = Path("x.mp3")
    fri = d(2026, 11, 13)
    assert rules.broadcast_date(t, f, fri) == fri
    t["date_rule"] = "tomorrow"
    assert rules.broadcast_date(t, f, fri) == d(2026, 11, 14)
    t["date_rule"] = "next_air_day"
    t["air_days"] = [6]
    assert rules.broadcast_date(t, f, fri) == d(2026, 11, 14)
    t["air_days"] = [5]
    assert rules.broadcast_date(t, f, fri) == fri
    t["air_days"] = []
    with pytest.raises(ValueError):
        rules.broadcast_date(t, f, fri)
    t["date_rule"] = "from_name"
    assert rules.broadcast_date(t, Path("Blik 20261120.mp3"), fri) == d(2026, 11, 20)


def test_titles():
    dt = d(2026, 11, 14)
    assert rules.title("{programma} {datum}", "De Blik", dt, Path("a.mp3")) == "De Blik 14-11-2026"
    assert rules.title("{programma} van {dag}", "De Blik", dt, Path("a.mp3")) == "De Blik van zaterdag"
    assert rules.title("{bestand}", "X", dt, Path("/m/Show 1.wav")) == "Show 1"
    assert rules.title("", "X", dt, Path("a.mp3")) == "X 14-11-2026"


def test_schedule_slots():
    t = {"days": [5], "time": "16:00"}
    fri15, fri17 = datetime(2026, 11, 13, 15), datetime(2026, 11, 13, 17)
    assert rules.last_slot(t, fri17) == "2026-11-13 16:00"
    assert rules.last_slot(t, fri15) == "2026-11-06 16:00"
    assert rules.next_slot(t, fri15) == datetime(2026, 11, 13, 16)
    assert rules.next_slot(t, fri17) == datetime(2026, 11, 20, 16)
    t["days"] = []
    assert rules.last_slot(t, fri17) is None


def test_newest_in_folder(tmp_path):
    (tmp_path / "old.mp3").write_bytes(b"a")
    os.utime(tmp_path / "old.mp3", (time.time() - 100, time.time() - 100))
    (tmp_path / "notes.txt").write_bytes(b"b")
    (tmp_path / "new.wav").write_bytes(b"c")
    t = {"source_kind": "folder", "source": str(tmp_path)}
    assert rules.resolve_source(t).name == "new.wav"
    with pytest.raises(ValueError):
        rules.resolve_source({"source_kind": "file", "source": str(tmp_path / "weg.mp3")})


# ---------------------------------------------------------------- audio
def make_wav(path: Path, secs=3, rate=48000, bits=24, ch=2):
    if shutil.which("ffmpeg"):
        fmt = {16: "pcm_s16le", 24: "pcm_s24le"}[bits]
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", f"sine=f=440:d={secs}", "-ac", str(ch), "-ar", str(rate), "-c:a", fmt, str(path)], check=True)
    else:
        with wave.open(str(path), "wb") as w:
            w.setnchannels(ch)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x00\x00" * ch * rate * secs)
    return path


Q = {"formats": ["mp3"], "min_bitrate_kbps": 256, "samplerates": [44100, 48000], "max_file_mb": 200}


def test_target_rate():
    assert target_rate(48000, [44100, 48000]) == 48000
    assert target_rate(96000, [44100, 48000]) == 48000
    assert target_rate(96000, [44100]) == 44100
    assert target_rate(22050, []) == 48000


def test_convert_wav(tmp_path):
    src = make_wav(tmp_path / "show.wav")
    before = src.read_bytes()
    out, converted, dur, rate = prepare(src, Q, tmp_path / "werk", "De Blik")
    assert converted and out.suffix == ".mp3" and out.parent.name == "werk"
    assert abs(dur - 3) < 0.2 and rate == 48000
    assert not precheck(out, dur, rate, Q)
    assert src.read_bytes() == before  # bron onaangeroerd


def test_convert_mono_96k(tmp_path):
    src = make_wav(tmp_path / "m.wav", rate=96000, ch=1)
    out, converted, dur, rate = prepare(src, Q, tmp_path / "werk", "x")
    assert converted and rate == 48000 and abs(dur - 3) < 0.2


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg nodig voor testbestanden")
def test_good_mp3_untouched_low_bitrate_converted(tmp_path):
    src = make_wav(tmp_path / "a.wav")
    good, low = tmp_path / "good.mp3", tmp_path / "low.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-b:a", "320k", str(good)], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-b:a", "128k", str(low)], check=True)
    out, converted, *_ = prepare(good, Q, tmp_path / "werk", "x")
    assert out == good and not converted
    out, converted, dur, rate = prepare(low, Q, tmp_path / "werk", "x")
    assert converted and not precheck(out, dur, rate, Q)


def test_duration_cannot_be_fixed(tmp_path):
    src = make_wav(tmp_path / "kort.wav")
    with pytest.raises(ValueError, match="korter"):
        prepare(src, {**Q, "min_duration_sec": 600}, tmp_path / "werk", "x")
    assert not list((tmp_path / "werk").glob("*.mp3"))


# ---------------------------------------------------------------- nep-AudioShare
class Fake:
    def __init__(self):
        self.episodes = {}  # (program, date) -> episode
        self.drafts = {}
        self.calls = []
        self.alerts = []
        self.fail_next_put = 0
        self.account_type = "studio"
        self.token = "as_mk_test"
        self.next_id = 100


class Handler(BaseHTTPRequestHandler):
    fake: Fake = None

    def log_message(self, *a):
        pass

    def _json(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _err(self, code, c, details=None):
        self._json(code, {"error": {"code": c, "message": c, "details": details or {}}})

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n)

    def _authed(self):
        if self.headers.get("Authorization") != f"Bearer {self.fake.token}":
            self._err(401, "INVALID_TOKEN")
            return False
        return True

    def do_POST(self):
        f, p = self.fake, self.path
        body = json.loads(self._body() or b"{}")
        f.calls.append(("POST", p, body))
        if p == "/api/v1/claim":
            if body["claim_code"] != "ABCD-EFGH-JKLM":
                return self._err(404, "INVALID_CLAIM_CODE")
            return self._json(201, {"token": f.token, "user": {"id": 1, "display_name": "Server Studio 2", "account_type": f.account_type}, "device_id": 1})
        if not self._authed():
            return
        if p == "/api/v1/me/alerts":
            f.alerts.append(body)
            return self._json(200, {"ok": True})
        if p.startswith("/api/v1/me/programs/") and p.endswith("/episodes"):
            pid = int(p.split("/")[5])
            key = (pid, body["broadcast_date"])
            if key in f.episodes:
                return self._err(409, "EPISODE_EXISTS", {"episode_id": f.episodes[key]["id"], "is_own": True, "owner": "Server Studio 2"})
            f.next_id += 1
            f.drafts[f.next_id] = {"key": key, "body": body, "replace": None, "data": None}
            return self._json(201, {"draft_id": f.next_id, "status": "draft"})
        if p.startswith("/api/v1/me/episodes/") and p.endswith("/replace"):
            eid = int(p.split("/")[5])
            if not body.get("confirm"):
                return self._err(409, "CONFIRM_REQUIRED")
            key = next(k for k, e in f.episodes.items() if e["id"] == eid)
            f.next_id += 1
            f.drafts[f.next_id] = {"key": key, "body": body, "replace": eid, "data": None}
            return self._json(201, {"draft_id": f.next_id})
        if p.endswith("/finalize"):
            did = int(p.split("/")[5])
            dr = f.drafts[did]
            if dr["data"] is None:
                return self._err(422, "PARTS_MISSING")
            if dr["replace"]:
                ep = next(e for e in f.episodes.values() if e["id"] == dr["replace"])
                ep["revision"] += 1
                ep["data"], ep["title"] = dr["data"], dr["body"]["title"]
                return self._json(200, {"episode_id": ep["id"], "replaced": True, "revision": ep["revision"], "warnings": []})
            f.next_id += 1
            f.episodes[dr["key"]] = {"id": f.next_id, "revision": 1, "data": dr["data"], "title": dr["body"]["title"], "operator": dr["body"].get("operator")}
            return self._json(200, {"episode_id": f.next_id, "replaced": False, "revision": 1, "warnings": [{"code": "LUFS", "message": "Let op: luid"}]})
        self._err(404, "NOT_FOUND")

    def do_GET(self):
        if not self._authed():
            return
        if self.path == "/api/v1/me/programs":
            return self._json(200, {"programs": [{"id": 4, "slug": "DeBlik1", "name": "De Blik uur 1", "quality": {"formats": ["mp3", "flac", "ogg"], "min_bitrate_kbps": 256, "samplerates": [44100, 48000]}}]})
        self._err(404, "NOT_FOUND")

    def do_PUT(self):
        f = self.fake
        data = self._body()
        f.calls.append(("PUT", self.path, len(data)))
        if not self._authed():
            return
        if f.fail_next_put:
            f.fail_next_put -= 1
            return self._err(503, "UNAVAILABLE")
        import hashlib

        if hashlib.sha256(data).hexdigest() != self.headers.get("X-Content-SHA256"):
            return self._err(422, "CHECKSUM_MISMATCH")
        did = int(self.path.split("/")[5])
        f.drafts[did]["data"] = data
        self._json(200, {"ok": True})

    def do_DELETE(self):
        self.fake.calls.append(("DELETE", self.path, None))
        self._json(200, {"ok": True})


@pytest.fixture
def server():
    fake = Fake()
    Handler.fake = fake
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield fake, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def wait(cond, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def test_end_to_end(server, tmp_path, monkeypatch):
    import ausu.uploads as up

    monkeypatch.setattr(up, "backoff", lambda a: 0)  # niet echt wachten bij opnieuw proberen
    fake, url = server
    from ausu.engine import Engine
    from ausu.store import new_task

    # koppelbestand naast de "exe"
    exe_dir = tmp_path / "exe"
    exe_dir.mkdir()
    (exe_dir / "studio.audioshare").write_text(json.dumps({"type": "audioshare-maker-link", "version": 1, "url": url, "claim_code": "abcd-efgh-jklm", "kind": "studio"}))
    monkeypatch.setattr("ausu.engine.app_dir", lambda: exe_dir)

    e = Engine()
    e.start()
    try:
        assert e.store.linked() and e.store.settings["studio_name"] == "Server Studio 2"
        assert (exe_dir / "studio.audioshare.gebruikt").exists()
        assert e.store.settings["programs"][0]["name"] == "De Blik uur 1"

        src = tmp_path / "bron"
        src.mkdir()
        make_wav(src / "oud.wav")
        os.utime(src / "oud.wav", (time.time() - 600, time.time() - 600))
        t = new_task()
        t.update(name="Blik", program_id=4, source_kind="folder", source=str(src), settle_secs=5)
        e.store.put_task(t, e.baseline_for(t))

        # bestaand bestand telt als verstuurd
        time.sleep(1.5)
        assert not fake.episodes

        # nieuw bestand (eerste PUT faalt tijdelijk)
        fake.fail_next_put = 1
        new = make_wav(src / "nieuw.wav")
        os.utime(new, (time.time() - 30, time.time() - 30))
        assert wait(lambda: fake.episodes and e.store.get_state(t["id"])["last_upload_at"]), e.uploads.log_entries
        ep = next(iter(fake.episodes.values()))
        assert ep["operator"] == "Automatische upload (Blik)"
        assert ep["data"][:3] in (b"ID3", b"\xff\xfb", b"\xff\xf3") or ep["data"][0] == 0xFF
        st = e.store.get_state(t["id"])
        assert not st["pending_job"] and not st["last_error"]
        assert not list((Path(os.environ["AUSU_DATA"]) / "werk").glob("*.mp3"))  # werkkopie opgeruimd
        texts = [x["text"] for x in e.uploads.log_entries]
        assert any("gelukt" in x for x in texts) and any("luid" in x for x in texts)

        # zelfde inhoud opnieuw opgeslagen: niet nog een keer
        n_puts = sum(1 for c in fake.calls if c[0] == "PUT")
        os.utime(new, (time.time() - 20, time.time() - 20))
        time.sleep(7)
        assert sum(1 for c in fake.calls if c[0] == "PUT") == n_puts

        # Nu uploaden: zelfde datum → vervangen
        e.upload_now(t["id"])
        assert wait(lambda: ep["revision"] == 2), e.uploads.log_entries

        # bron weg → melding naar AudioShare
        shutil.rmtree(src)
        e.upload_now(t["id"])
        assert wait(lambda: any("bron niet gevonden" in a["subject"] for a in fake.alerts))
        assert e.store.get_state(t["id"])["last_error"].startswith("Map niet gevonden")

        # koppeling ingetrokken
        fake.token = "anders"
        e._last_programs = 0
        assert wait(lambda: e.store.settings["needs_relink"])
    finally:
        e.shutdown()


def test_person_code_refused(server):
    fake, url = server
    fake.account_type = "person"
    from ausu.engine import Engine

    e = Engine()
    with pytest.raises(ValueError, match="niet bij een studio"):
        e.link(url, "ABCD-EFGH-JKLM", "PC")
    assert not e.store.linked()
    assert any(c[0] == "DELETE" for c in fake.calls)


def test_reads_rust_data(datadir):
    """Taken uit de Rust-versie (0.3) blijven werken."""
    dd = Path(os.environ["AUSU_DATA"])
    dd.mkdir(parents=True)
    (dd / "settings.json").write_text(json.dumps({"port": 8470, "accounts": [{"name": "john", "hash": "x"}], "url": "https://p", "studio_name": "S2", "programs": []}))
    (dd / "tasks.json").write_text(
        json.dumps({"tasks": [{"id": "a", "name": "Blik", "enabled": True, "program_id": 4, "source_kind": "folder", "source": "Y:\\x", "trigger": "schedule", "days": [5], "time": "16:00", "settle_secs": 60, "date_rule": "next_air_day", "air_days": [6], "title_template": "{programma}", "description": ""}], "state": {"a": {"last_fingerprint": "f", "pending_job": None, "last_sha_for_date": {}}}})
    )
    from ausu.store import Store

    s = Store()
    assert s.tasks[0]["trigger"] == "schedule" and s.state["a"]["last_fingerprint"] == "f"
    s.save_settings()
    saved = json.loads((dd / "settings.json").read_text())
    assert saved["accounts"][0]["name"] == "john"  # velden van de oude versie blijven staan
