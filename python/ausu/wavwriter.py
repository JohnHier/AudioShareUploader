"""24-bit PCM WAV, crashveilig: de kop wordt elke paar seconden bijgewerkt en
naar schijf geforceerd, zodat na een stroomstoring alles tot dan bruikbaar is."""

import os
import struct
import time

MAX_DATA = 4_200_000_000  # net onder de 4 GB-grens van WAV


def _header(channels: int, rate: int, data_bytes: int) -> bytes:
    block = channels * 3
    return (
        b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * block, block, 24)
        + b"data" + struct.pack("<I", data_bytes)
    )


class WavWriter:
    def __init__(self, path, channels: int, rate: int, sync_every=2.0):
        self.path = str(path)
        self.channels, self.rate = channels, rate
        self.data_bytes = 0
        self.sync_every = sync_every
        self._last_sync = time.monotonic()
        self.f = open(self.path, "wb")
        self.f.write(_header(channels, rate, 0))
        self._sync()

    @property
    def frames(self) -> int:
        return self.data_bytes // (self.channels * 3)

    @property
    def seconds(self) -> float:
        return self.frames / self.rate

    def full(self) -> bool:
        return self.data_bytes >= MAX_DATA

    def write(self, pcm24: bytes):
        self.f.write(pcm24)
        self.data_bytes += len(pcm24)
        if time.monotonic() - self._last_sync >= self.sync_every:
            self._sync()

    def _sync(self):
        pos = self.f.tell()
        self.f.seek(0)
        self.f.write(_header(self.channels, self.rate, self.data_bytes))
        self.f.seek(pos)
        self.f.flush()
        try:
            os.fsync(self.f.fileno())
        except OSError:
            pass
        self._last_sync = time.monotonic()

    def close(self):
        if self.f:
            self._sync()
            self.f.close()
            self.f = None


def fade(path, ms: int = 10):
    """Korte fade-in en fade-out, in het bestand zelf (alleen de eerste en laatste ms)."""
    with open(path, "r+b") as f:
        head = f.read(44)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            return
        channels, rate, bits = struct.unpack("<H", head[22:24])[0], struct.unpack("<I", head[24:28])[0], struct.unpack("<H", head[34:36])[0]
        data = struct.unpack("<I", head[40:44])[0]
        if bits != 24 or data == 0:
            return
        block = channels * 3
        total = data // block
        n = min(total // 2, max(1, rate * ms // 1000))

        def apply(offset_frames, ramp_up):
            f.seek(44 + offset_frames * block)
            raw = bytearray(f.read(n * block))
            for i in range(n):
                g = (i / n) if ramp_up else (1 - (i + 1) / n)
                for c in range(channels):
                    p = i * block + c * 3
                    v = int.from_bytes(raw[p:p + 3], "little", signed=True)
                    raw[p:p + 3] = int(v * g).to_bytes(3, "little", signed=True)
            f.seek(44 + offset_frames * block)
            f.write(raw)

        apply(0, True)
        apply(total - n, False)
