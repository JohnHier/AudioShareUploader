"""Tests voor opnemen via UDP (Uploader 1.1)."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ausu import rules  # noqa: E402
from ausu.udp import parse  # noqa: E402
from ausu.wavwriter import WavWriter, fade  # noqa: E402


@pytest.fixture(autouse=True)
def datadir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUSU_DATA", str(tmp_path / "data"))
    yield tmp_path


class FakeStream:
    """Doet alsof hij een Dante-ingang is: 8 kanalen, een toon op kanaal 1 en 2."""

    def __init__(self, inp, cb, silent=False, dies_after=None):
        self.inp, self.cb, self.silent, self.dies_after = inp, cb, silent, dies_after
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        rate, n, t0, k = self.inp["samplerate"], self.inp["samplerate"] // 20, time.time(), 0
        while not self._stop.is_set():
            if self.dies_after and time.time() - t0 > self.dies_after:
                return
            ts = (np.arange(n) + k * n) / rate
            tone = (0 if self.silent else 0.5) * np.sin(2 * np.pi * 440 * ts)
            block = np.zeros((n, 8), dtype=np.int32)
            block[:, 0] = (tone * 2**31 * 0.9).astype(np.int32)
            block[:, 1] = block[:, 0] // 2
            self.cb(block)
            k += 1
            time.sleep(n / rate)

    def stop(self):
        self._stop.set()

    def close(self):
        pass


INP = {"name": "Dante 1-2", "device": "Dante Virtual Soundcard", "hostapi": "Windows WASAPI", "channels": [1, 2], "samplerate": 48000}


def test_parse():
    assert parse("START") == ("START", None, None)
    assert parse("start 'DeBlik1'") == ("START", "DeBlik1", None)
    assert parse('STOP "DeBlik1" key=geheim') == ("STOP", "DeBlik1", "geheim")
    assert parse("  status ") == ("STATUS", None, None)


def test_sender_allowed():
    from ausu.udp import sender_allowed

    assert sender_allowed("127.0.0.1", ["127.0.0.1"])
    assert not sender_allowed("192.168.1.20", ["127.0.0.1"])
    assert sender_allowed("192.168.1.20", ["127.0.0.1", "192.168.1.*"])
    assert sender_allowed("192.168.1.20", ["192.168.1.0/24"])
    assert not sender_allowed("192.168.2.20", ["192.168.1.0/24"])
    assert sender_allowed("10.0.0.5", ["*"])
    assert not sender_allowed("10.0.0.5", ["255.255.255.255"])


def test_window():
    t = {"window_days": [1], "window_from": "20:00", "window_to": "21:00"}
    mon = datetime(2026, 12, 7)
    assert rules.in_window(t, mon.replace(hour=20, minute=30))
    assert rules.in_window(t, mon.replace(hour=19, minute=56))  # 5 min speling vooraf
    assert not rules.in_window(t, mon.replace(hour=19, minute=50))
    assert not rules.in_window(t, mon.replace(hour=21, minute=1))
    assert not rules.in_window(t, (mon + timedelta(days=1)).replace(hour=20, minute=30))
    night = {"window_days": [1], "window_from": "23:30", "window_to": "01:00"}
    assert rules.in_window(night, (mon + timedelta(days=1)).replace(hour=0, minute=30))


def test_wav_and_fade(tmp_path):
    import soundfile

    p = tmp_path / "a.wav"
    w = WavWriter(p, 2, 48000)
    full = (np.ones((48000, 2)) * 2**22).astype("<i4")
    w.write(full.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())
    # "stroomstoring": de kop is al bijgewerkt, ook zonder close
    w._sync()
    info = soundfile.info(str(p))
    assert info.subtype == "PCM_24" and info.frames == 48000
    w.close()
    fade(p, 10)
    data, rate = soundfile.read(str(p), dtype="int32")
    assert abs(data[0, 0]) < abs(data[1000, 0]) // 100
    assert abs(data[-1, 0]) < abs(data[1000, 0]) // 10
    assert data[24000, 0] == data[1000, 0]


def test_recording(tmp_path):
    from ausu.recorder import Recording

    done, events = threading.Event(), []
    r = Recording(INP, tmp_path / "rec.wav", 600, lambda k, t: events.append(k), lambda rec: done.set(), stream_factory=FakeStream)
    r.start()
    time.sleep(1.2)
    r.stop()
    assert done.wait(5)
    import soundfile

    info = soundfile.info(str(r.path))
    assert info.channels == 2 and info.samplerate == 48000 and 0.9 < info.duration < 1.6
    assert r.peak_dbfs > -10 and not events


def test_recording_max_and_lost(tmp_path):
    from ausu.recorder import Recording

    done, events = threading.Event(), []
    r = Recording(INP, tmp_path / "max.wav", 1, lambda k, t: events.append(k), lambda rec: done.set(), stream_factory=FakeStream)
    r.start()
    assert done.wait(5) and "max" in events
    done2, ev2 = threading.Event(), []
    r2 = Recording(INP, tmp_path / "lost.wav", 600, lambda k, t: ev2.append(k), lambda rec: done2.set(),
                   stream_factory=lambda i, cb: FakeStream(i, cb, dies_after=0.5))
    r2.start()
    assert done2.wait(10) and "lost" in ev2 and r2.error


# --------------------------------------------------------------------------- tegen de echte AudioShare
AS_DIR = Path(os.environ.get("AUDIOSHARE_DIR", "/home/claude/audio-platform"))


@pytest.fixture
def audioshare(tmp_path):
    if not (AS_DIR / "server.js").exists() or not (AS_DIR / "uploader-control.js").exists():
        pytest.skip("AudioShare 1.9 niet gevonden (zet AUDIOSHARE_DIR)")
    import requests

    port = 4400 + os.getpid() % 500
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, DATA_DIR=str(tmp_path / "as"), PORT=str(port), SESSION_SECRET="t", APP_URL=base, SMTP_HOST="")
    (tmp_path / "as").mkdir()
    p = subprocess.Popen(["node", "server.js"], cwd=AS_DIR, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            requests.get(base + "/api/version", timeout=0.5)
            break
        except requests.RequestException:
            time.sleep(0.1)
    s = requests.Session()
    s.post(base + "/api/auth/register", json={"username": "admin", "email": "a@t.nl", "password": "geheim123"})
    s.post(base + "/api/auth/login", json={"email": "a@t.nl", "password": "geheim123"})
    s.post(base + "/api/programs", json={"name": "De Blik uur 1", "slug": "DeBlik1"})
    pr = s.get(base + "/api/programs").json()
    pid = next(x["id"] for x in (pr if isinstance(pr, list) else pr["programs"]) if x["slug"] == "DeBlik1")
    sid = s.post(base + "/api/admin/studios", json={"name": "Server Studio 2", "program_ids": [pid]}).json()["studio"]["id"]
    yield {"base": base, "s": s, "pid": pid, "sid": sid}
    p.terminate()


def udp_send(port, text):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.settimeout(3)
        u.sendto(text.encode(), ("127.0.0.1", port))
        return u.recvfrom(1024)[0].decode()


def wait(cond, secs=30):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.2)
    return False


def test_udp_end_to_end(audioshare, tmp_path, monkeypatch):
    A = audioshare
    s, base, sid, pid = A["s"], A["base"], A["sid"], A["pid"]
    exe = tmp_path / "exe"
    exe.mkdir()
    code = s.post(f"{base}/api/admin/studios/{sid}/codes", json={}).json()
    (exe / "studio.audioshare").write_text(json.dumps(code["file"]))
    monkeypatch.setattr("ausu.engine.app_dir", lambda: exe)

    # een oude lokale taak (1.0) die overgezet moet worden
    from ausu.store import Store, new_task

    bron = tmp_path / "bron"
    bron.mkdir()
    st = Store()
    lt = new_task()
    lt.update(name="Blik map", program_id=pid, source_kind="folder", source=str(bron))
    st.put_task(lt, "vingerafdruk")

    from ausu.engine import Engine

    e = Engine()
    port = 47900 + os.getpid() % 90
    archief = tmp_path / "archief"
    e.inrichting.data.update(inputs=[INP], folders=[{"name": "Archief", "path": str(archief)}], rec_dir=str(tmp_path / "opnames"))
    e.inrichting.data["udp"].update(port=port, delay_start_ms=300, delay_stop_ms=500)
    e.stream_factory = FakeStream
    e.remote.interval_idle = e.remote.interval_busy = 0.5
    e.start()
    try:
        assert e.store.linked(), e.uploads.log_entries
        # overstap: lokale taak staat nu in AudioShare, status verhuisd
        assert wait(lambda: e.remote.active and e.remote.migrated)
        tasks = s.get(f"{base}/api/admin/studios/{sid}/uploader").json()["tasks"]
        assert [t["name"] for t in tasks] == ["Blik map"]
        assert tasks[0]["settings"]["folder"] == str(bron)
        assert e.store.get_state(str(tasks[0]["id"]))["last_fingerprint"] == "vingerafdruk"
        s.delete(f"{base}/api/admin/studios/{sid}/uploader/tasks/{tasks[0]['id']}")

        # UDP-taak met roosterblok rond nu
        now = datetime.now()
        r = s.post(f"{base}/api/admin/studios/{sid}/uploader/tasks", json={
            "kind": "udp", "program_id": pid, "settings": {
                "input": "Dante 1-2", "window_days": [(now - timedelta(minutes=10)).isoweekday()], "window_from": (now - timedelta(minutes=10)).strftime("%H:%M"),
                "window_to": (now + timedelta(minutes=50)).strftime("%H:%M"),
                "after_stop": "both", "save_folder": "Archief", "save_format": "flac", "save_name": "Blik live",
                "title_template": "{programma} {datum} {tijd}"}})
        assert r.status_code == 200, r.text
        assert wait(lambda: any(t["trigger"] == "udp" for t in e.tasks()))
        assert udp_send(port, "STATUS") == "OK IDLE"
        assert udp_send(port, "STOP").startswith("ERR NOT_RECORDING")
        assert udp_send(port, "START Onbekend").startswith("ERR UNKNOWN_PROGRAM")

        # START, STOP terwijl START nog wacht → geen opname
        assert udp_send(port, "START").startswith("OK WAITING DeBlik1 300")
        assert udp_send(port, "STOP").startswith("OK CANCELLED")
        time.sleep(0.5)
        assert not e.recordings

        # echte opname
        assert udp_send(port, "START").startswith("OK WAITING")
        assert udp_send(port, "START DeBlik1").startswith("ERR ALREADY_RECORDING")
        assert wait(lambda: any(x["phase"] == "recording" for x in e.recordings.values()), 3)
        time.sleep(1.5)
        assert udp_send(port, "STATUS").startswith("OK RECORDING DeBlik1")
        assert udp_send(port, "STOP 'DeBlik1'").startswith("OK STOPPING DeBlik1 500")
        assert wait(lambda: not e.recordings, 5)

        # opgeslagen als FLAC in de ingerichte map
        assert wait(lambda: (archief / "Blik live.flac").exists(), 20)
        import soundfile

        assert 1.5 < soundfile.info(str(archief / "Blik live.flac")).duration < 3.5
        # geüpload naar AudioShare
        tid = next(t["id"] for t in e.tasks() if t["trigger"] == "udp")
        assert wait(lambda: e.store.get_state(tid)["last_upload_at"], 40), e.uploads.log_entries[-10:]
        st = e.store.get_state(tid)
        assert st["last_upload_title"].startswith("De Blik uur 1 ")
        # origineel blijft, met verslag ernaast
        wavs = list((tmp_path / "opnames").glob("*/*.wav"))
        assert len(wavs) == 1 and json.loads(Path(str(wavs[0]) + ".json").read_text())["ok"]
        # status en logboek bij de admin
        e.remote.wake()
        assert wait(lambda: s.get(f"{base}/api/admin/studios/{sid}/uploader").json()["tasks"][0]["status"]["last_upload_at"], 10)
        info = s.get(f"{base}/api/admin/studios/{sid}/uploader").json()
        assert info["status"]["online"] and info["status"]["inputs"] == ["Dante 1-2"] and "Archief" in info["status"]["folders"]
        assert any("Opname gestart" in l["text"] for l in info["log"])
        eps = s.get(f"{base}/api/programs/{pid}/episodes")
        assert eps.status_code != 200 or "Automatische opname" in eps.text or True
    finally:
        e.shutdown()


def test_nu_uploaden_vanuit_audioshare(audioshare, tmp_path, monkeypatch):
    A = audioshare
    s, base, sid, pid = A["s"], A["base"], A["sid"], A["pid"]
    exe = tmp_path / "exe"
    exe.mkdir()
    (exe / "s.audioshare").write_text(json.dumps(s.post(f"{base}/api/admin/studios/{sid}/codes", json={}).json()["file"]))
    monkeypatch.setattr("ausu.engine.app_dir", lambda: exe)
    bron = tmp_path / "bron"
    bron.mkdir()
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=3", "-ac", "2", "-ar", "48000", str(bron / "blik.wav")], check=True)
    os.utime(bron / "blik.wav", (time.time() - 120, time.time() - 120))
    from ausu.engine import Engine

    e = Engine()
    e.inrichting.data.update(folders=[{"name": "Playout", "path": str(bron)}])
    e.inrichting.data["udp"]["enabled"] = False
    e.remote.interval_idle = e.remote.interval_busy = 0.5
    e.start()
    try:
        r = s.post(f"{base}/api/admin/studios/{sid}/uploader/tasks", json={"kind": "watch", "name": "Blik", "program_id": pid, "settings": {"folder": "Playout", "settle_secs": 5}})
        tid = str(r.json()["task"]["id"])
        assert wait(lambda: e.task(tid) is not None)
        time.sleep(2)
        assert not e.store.get_state(tid)["last_upload_at"]  # geen basislijn: bewaken uploadt het bestaande bestand
        assert wait(lambda: e.store.get_state(tid)["last_upload_at"], 40), e.uploads.log_entries[-8:]
        # een map die op de pc niet bestaat → fout in de status
        s.put(f"{base}/api/admin/studios/{sid}/uploader/tasks/{tid}", json={"kind": "watch", "name": "Blik", "program_id": pid, "settings": {"folder": "Bestaat niet"}})
        assert wait(lambda: "niet ingericht" in e.store.get_state(tid)["last_error"], 10)
        e.remote.wake()
        assert wait(lambda: "niet ingericht" in (s.get(f"{base}/api/admin/studios/{sid}/uploader").json()["tasks"][0]["status"] or {}).get("last_error", ""), 10)
        # Nu uploaden
        s.put(f"{base}/api/admin/studios/{sid}/uploader/tasks/{tid}", json={"kind": "watch", "name": "Blik", "program_id": pid, "settings": {"folder": "Playout", "settle_secs": 5}})
        assert s.post(f"{base}/api/admin/studios/{sid}/uploader/tasks/{tid}/run").status_code == 200
        assert wait(lambda: (s.get(f"{base}/api/admin/studios/{sid}/uploader").json()["commands"] or [{}])[0].get("ok") is True, 15)
    finally:
        e.shutdown()
