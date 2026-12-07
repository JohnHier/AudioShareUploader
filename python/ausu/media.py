"""Audio-eigenschappen lezen, controleren tegen de normen, en omzetten naar
MP3 320 als een bestand niet voldoet. Het bronbestand wordt nooit veranderd."""

import os
from datetime import datetime
from pathlib import Path

LAME_RATES = (32000, 44100, 48000)


def probe(file: Path):
    """(duur in seconden, samplerate, kanalen)."""
    ext = file.suffix.lower()
    if ext in (".mp3", ".flac", ".ogg"):
        try:
            import mutagen

            m = mutagen.File(str(file))
            if m is not None and m.info and m.info.length:
                return float(m.info.length), int(getattr(m.info, "sample_rate", 0) or 0), int(getattr(m.info, "channels", 2) or 2)
        except Exception:
            pass
    import miniaudio

    try:
        i = miniaudio.get_file_info(str(file))
    except Exception as e:  # miniaudio.DecodeError en bestandsfouten
        raise ValueError(f"Geen bruikbaar audiobestand: {e}")
    return float(i.duration), int(i.sample_rate), int(i.nchannels)


def mmss(secs: float) -> str:
    s = int(round(secs))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def precheck(file: Path, duration: float, rate: int, q: dict) -> list:
    """Lokale controle tegen de normen van het programma, vóór er iets verstuurd wordt."""
    problems = []
    ext = file.suffix.lower().lstrip(".")
    formats = q.get("formats") or ["mp3", "flac", "ogg"]
    if ext not in formats:
        problems.append(f"Formaat {ext.upper()} wordt niet geaccepteerd (wel: {', '.join(formats).upper()})")
    size = file.stat().st_size if file.exists() else 0
    max_mb = q.get("max_file_mb") or 200
    if size > max_mb * 1024 * 1024:
        problems.append(f"Bestand is {size // 1048576} MB, maximaal {max_mb} MB")
    if q.get("min_file_mb") and size < q["min_file_mb"] * 1048576:
        problems.append(f"Bestand is {size / 1048576:.1f} MB, minimaal {q['min_file_mb']} MB")
    rates = q.get("samplerates") or []
    if rates and rate and rate not in rates:
        problems.append(f"Samplerate {rate} Hz wordt niet geaccepteerd (wel: {', '.join(map(str, rates))})")
    if q.get("min_duration_sec") and duration + 0.5 < q["min_duration_sec"]:
        problems.append(f"Duur {mmss(duration)} is korter dan het minimum van {mmss(q['min_duration_sec'])}")
    if q.get("max_duration_sec") and duration > q["max_duration_sec"] + 0.5:
        problems.append(f"Duur {mmss(duration)} is langer dan het maximum van {mmss(q['max_duration_sec'])}")
    if q.get("min_bitrate_kbps") and duration > 1:
        kbps = size * 8 / duration / 1000
        if kbps + 2 < q["min_bitrate_kbps"]:
            problems.append(f"Bitrate {kbps:.0f} kbps is lager dan het minimum van {q['min_bitrate_kbps']} kbps")
    return problems


def target_rate(src_rate: int, allowed: list) -> int:
    """Samplerate van de MP3: de bron als dat mag (en MP3 het kent), anders 48 kHz of 44,1 kHz."""
    ok = [r for r in (allowed or LAME_RATES) if r in LAME_RATES] or [48000]
    if src_rate in ok:
        return src_rate
    for r in (48000, 44100):
        if r in ok:
            return r
    return ok[0]


def convert_to_mp3(src: Path, dst: Path, rate: int, channels: int, progress=None):
    import lameenc
    import miniaudio

    channels = 1 if channels == 1 else 2
    enc = lameenc.Encoder()
    enc.set_bit_rate(320)
    enc.set_in_sample_rate(rate)
    enc.set_out_sample_rate(rate)
    enc.set_channels(channels)
    enc.set_quality(2)
    tmp = dst.with_suffix(".part")
    total = None
    try:
        total = probe(src)[0] * rate
    except ValueError:
        pass
    done = 0
    try:
        stream = miniaudio.stream_file(str(src), output_format=miniaudio.SampleFormat.SIGNED16, nchannels=channels, sample_rate=rate, frames_to_read=rate)
        with open(tmp, "wb") as out:
            for chunk in stream:
                out.write(enc.encode(chunk.tobytes()))
                done += len(chunk) // channels
                if progress and total:
                    progress(min(1.0, done / total))
            out.write(enc.flush())
        os.replace(tmp, dst)
    except Exception as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise ValueError(f"Omzetten naar MP3 mislukt: {e}")


def prepare(src: Path, quality: dict, work_dir: Path, name: str, progress=None):
    """Geeft (te uploaden bestand, omgezet?, duur, samplerate).

    Een MP3 die aan de normen voldoet gaat zoals hij is; al het andere wordt een
    MP3 320 in de werkmap. Wat omzetten niet oplost (de duur) wordt een fout."""
    duration, rate, ch = probe(src)
    if src.suffix.lower() == ".mp3" and not precheck(src, duration, rate, quality):
        return src, False, duration, rate
    work_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c if c.isascii() and (c.isalnum() or c in "-_") else "_" for c in name)[:60]
    dst = work_dir / f"{safe}_{datetime.now():%Y%m%d-%H%M%S}.mp3"
    r = target_rate(rate, quality.get("samplerates"))
    convert_to_mp3(src, dst, r, ch, progress)
    d2, r2, _ = probe(dst)
    problems = precheck(dst, d2, r2, quality)
    if problems:
        dst.unlink(missing_ok=True)
        raise ValueError("Voldoet ook na omzetten niet aan de normen: " + "; ".join(problems))
    return dst, True, d2, r2
