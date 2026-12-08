"""Opnemen van een ingang (Dante of een andere geluidskaart) naar 24-bit WAV.

De geluidskaart levert blokken via een callback; een schrijfthread zet ze weg.
Bewaking: stilte, een ingang die niets meer levert, weinig schijfruimte,
maximale duur. Tijdens een opname gaat de pc niet in slaapstand.
"""

import queue
import shutil
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .wavwriter import WavWriter

SILENCE_DBFS = -60.0
NO_DATA_SECS = 5.0
LOW_DISK_BYTES = 2 * 1024**3


# ---------------------------------------------------------------------------
# Geluidsapparaten (sounddevice / PortAudio)
# ---------------------------------------------------------------------------

def _sd():
    import sounddevice  # pas laden als het nodig is (op Linux zonder PortAudio faalt de import)

    return sounddevice


_active_lock = threading.Lock()
_active = 0  # open ingangen; zolang er een open is, de apparatenlijst niet verversen


def refresh_devices():
    """PortAudio opnieuw de apparaten laten opvragen. De Dante Virtual Soundcard
    meldt zijn ingangen soms opnieuw aan; dan wijzen oude apparaatnummers naar
    een ander apparaat (bijv. dezelfde naam via WDM-KS)."""
    sd = _sd()
    with _active_lock:
        if _active:
            return False
        try:
            sd._terminate()
            sd._initialize()
            return True
        except Exception:
            return False


class _Tracked:
    """Een geopende ingang die bijhoudt of hij nog open is."""

    def __init__(self, stream, desc):
        self.stream, self.desc = stream, desc
        self._open = True

    def start(self):
        self.stream.start()

    def stop(self):
        self.stream.stop()

    def close(self):
        global _active
        if self._open:
            self._open = False
            try:
                self.stream.close()
            finally:
                with _active_lock:
                    _active = max(0, _active - 1)


def list_devices():
    """[(naam, hostapi, max_ingangskanalen, standaard_samplerate)] — WASAPI eerst."""
    sd = _sd()
    refresh_devices()
    apis = sd.query_hostapis()
    out = []
    for d in sd.query_devices():
        if d["max_input_channels"] < 1:
            continue
        api = apis[d["hostapi"]]["name"]
        out.append((d["name"], api, d["max_input_channels"], int(d["default_samplerate"])))
    order = {"Windows WASAPI": 0, "Windows WDM-KS": 1, "MME": 2, "Windows DirectSound": 3}
    out.sort(key=lambda x: (order.get(x[1], 9), x[0].lower()))
    return out


def find_device(name: str, hostapi: str):
    sd = _sd()
    apis = sd.query_hostapis()
    for idx, d in enumerate(sd.query_devices()):
        if d["name"] == name and apis[d["hostapi"]]["name"] == hostapi and d["max_input_channels"] > 0:
            return idx, d["max_input_channels"]
    return None, 0


def sounddevice_stream(inp: dict, callback):
    """Opent de ingang en geeft een object met start()/stop()/close().

    Eerst 32-bit; weigert het apparaat dat (bijv. Dante via WDM-KS), dan 16-bit.
    De callback krijgt altijd int32 (16-bit wordt opgeschoven)."""
    global _active
    sd = _sd()
    refresh_devices()
    idx, maxch = find_device(inp["device"], inp.get("hostapi", ""))
    if idx is None:
        raise RuntimeError(f"Geluidsapparaat niet gevonden: {inp['device']} ({inp.get('hostapi', '')}). Staat de Dante Virtual Soundcard aan?")
    info = sd.query_devices(idx)
    desc = f"#{idx} {info['name']} via {sd.query_hostapis(info['hostapi'])['name']}"
    need = max(inp["channels"])
    if need > maxch:
        raise RuntimeError(f"{inp['device']} heeft maar {maxch} kanalen")
    extra = None
    if sys.platform == "win32" and inp.get("hostapi") == "Windows WASAPI":
        try:
            extra = sd.WasapiSettings(exclusive=False)
        except Exception:
            extra = None
    errors = []
    for dtype in ("int32", "int16"):
        if dtype == "int32":
            cb = lambda data, frames, t, status: callback(data)  # noqa: E731
        else:
            cb = lambda data, frames, t, status: callback(data.astype(np.int32) << 16)  # noqa: E731
        stream = None
        try:
            stream = sd.InputStream(device=idx, channels=need, samplerate=inp["samplerate"], dtype=dtype,
                                    blocksize=0, latency="high", callback=cb, extra_settings=extra)
            stream.start()
            stream.stop()  # alleen proberen; start() volgt bij de opname zelf
            with _active_lock:
                _active += 1
            return _Tracked(stream, desc)
        except Exception as ex:
            errors.append(str(ex).split("\n")[0])
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
    hint = ""
    if inp.get("hostapi") != "Windows WASAPI":
        hint = " Kies hetzelfde apparaat met 'Windows WASAPI' (of 'MME') in plaats van " + (inp.get("hostapi") or "deze aansturing") + "."
    raise RuntimeError(f"{desc} weigert {inp['samplerate']} Hz / {need} kanalen: {errors[-1][:160]}.{hint}")


class _KeepAwake:
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    count = 0
    lock = threading.Lock()

    @classmethod
    def on(cls):
        with cls.lock:
            cls.count += 1
            if sys.platform == "win32":
                import ctypes

                ctypes.windll.kernel32.SetThreadExecutionState(cls.ES_CONTINUOUS | cls.ES_SYSTEM_REQUIRED)

    @classmethod
    def off(cls):
        with cls.lock:
            cls.count = max(0, cls.count - 1)
            if cls.count == 0 and sys.platform == "win32":
                import ctypes

                ctypes.windll.kernel32.SetThreadExecutionState(cls.ES_CONTINUOUS)


def to_pcm24(block: np.ndarray, channels) -> bytes:
    """int32-blok (frames × kanalen) → gekozen kanalen als 24-bit little endian."""
    sel = block[:, [c - 1 for c in channels]]
    a = np.ascontiguousarray((sel >> 8).astype("<i4"))
    return a.view(np.uint8).reshape(-1, 4)[:, :3].tobytes()


class Recording:
    """Eén lopende opname. on_event(kind, text) meldt stilte, wegvallen, schijfruimte.
    on_done(recording) volgt altijd, ook na een fout (met wat er is opgenomen)."""

    def __init__(self, inp: dict, path: Path, max_seconds: int, on_event, on_done, stream_factory=sounddevice_stream, silence_secs=60):
        self.inp, self.path, self.max_seconds = inp, Path(path), max_seconds
        self.on_event, self.on_done = on_event, on_done
        self.stream_factory = stream_factory
        self.silence_secs = silence_secs
        self.q = queue.Queue(maxsize=2000)
        self.stop_reason = ""
        self.error = ""
        self.started_at = None
        self.peak_dbfs = -120.0
        self._stop = threading.Event()
        self._done = threading.Event()
        self.writer = None

    @property
    def seconds(self) -> float:
        return self.writer.seconds if self.writer else 0.0

    def start(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.writer = WavWriter(self.path, len(self.inp["channels"]), self.inp["samplerate"])
        self.stream = None
        try:
            self.stream = self.stream_factory(self.inp, self._callback)
            self.stream.start()
        except Exception as e:
            if self.stream is not None:
                try:
                    self.stream.close()
                except Exception:
                    pass
            self.writer.close()
            self.path.unlink(missing_ok=True)
            raise RuntimeError(f"Ingang {self.inp['name']} niet beschikbaar: {e}")
        self.started_at = time.time()
        _KeepAwake.on()
        threading.Thread(target=self._run, name=f"rec-{self.inp['name']}", daemon=True).start()

    def _callback(self, data):
        try:
            self.q.put_nowait(np.array(data, dtype=np.int32, copy=True))
        except queue.Full:
            pass

    def stop(self, reason="STOP"):
        if not self.stop_reason:
            self.stop_reason = reason
        self._stop.set()

    def wait(self, timeout=None):
        return self._done.wait(timeout)

    def _run(self):
        last_data = time.monotonic()
        silent_since = None
        silence_told = False
        disk_told = False
        next_disk = 0
        thr = 2**31 * 10 ** (SILENCE_DBFS / 20)
        try:
            while True:
                try:
                    block = self.q.get(timeout=0.25)
                except queue.Empty:
                    block = None
                if block is not None and len(block):
                    last_data = time.monotonic()
                    self.writer.write(to_pcm24(block, self.inp["channels"]))
                    peak = int(np.abs(block[:, [c - 1 for c in self.inp["channels"]]].astype(np.int64)).max())
                    self.peak_dbfs = 20 * np.log10(max(peak, 1) / 2**31)
                    if peak < thr:
                        silent_since = silent_since or time.monotonic()
                        if not silence_told and time.monotonic() - silent_since >= self.silence_secs:
                            silence_told = True
                            self.on_event("silence", f"Al {self.silence_secs} s stilte op {self.inp['name']}")
                    else:
                        silent_since, silence_told = None, False
                if self._stop.is_set() and self.q.empty():
                    break
                if time.monotonic() - last_data > NO_DATA_SECS:
                    self.error = f"Ingang {self.inp['name']} levert geen geluid meer (weggevallen?)"
                    self.on_event("lost", self.error)
                    self.stop("ingang weggevallen")
                    break
                if not self._stop.is_set() and self.writer.seconds >= self.max_seconds:
                    self.stop(f"maximale duur ({self.max_seconds // 60} min)")
                    self.on_event("max", f"Geen STOP ontvangen: gestopt na {self.max_seconds // 60} minuten")
                if not self._stop.is_set() and self.writer.full():
                    self.stop("bestand vol (4 GB)")
                if time.monotonic() > next_disk:
                    next_disk = time.monotonic() + 30
                    try:
                        if shutil.disk_usage(self.path.parent).free < LOW_DISK_BYTES and not disk_told:
                            disk_told = True
                            self.on_event("disk", f"Minder dan 2 GB vrij op de schijf van {self.path.parent}")
                    except OSError:
                        pass
        except Exception as e:  # schrijffout e.d.: bewaren wat er is
            self.error = f"Opname afgebroken: {e}"
            self.on_event("error", self.error)
        finally:
            try:
                self.stream.stop()
                self.stream.close()
            except Exception:
                pass
            try:
                self.writer.close()
            except Exception:
                pass
            _KeepAwake.off()
            self._done.set()
            self.on_done(self)


def level_meter(inp: dict, seconds=2.0, stream_factory=sounddevice_stream) -> float:
    """Piekniveau in dBFS over een paar seconden: om bij het inrichten te zien of er geluid binnenkomt."""
    peak = [0]

    def cb(data):
        sel = np.asarray(data)[:, [c - 1 for c in inp["channels"]]]
        peak[0] = max(peak[0], int(np.abs(sel.astype(np.int64)).max()) if sel.size else 0)

    s = stream_factory(inp, cb)
    try:
        s.start()
        time.sleep(seconds)
        s.stop()
    finally:
        s.close()
    return 20 * np.log10(max(peak[0], 1) / 2**31)
