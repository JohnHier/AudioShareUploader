"""De regels van een taak als losse functies: welk bestand, welke uitzenddatum,
welke titel, en of een gepland moment is aangebroken. Makkelijk te testen."""

import os
import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg"}
DAY_NAMES = ["maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag"]
DAY_SHORT = ["ma", "di", "wo", "do", "vr", "za", "zo"]


def is_audio(p: Path) -> bool:
    return p.suffix.lower() in AUDIO_EXT


def resolve_source(task: dict) -> Path:
    """Het bestand dat de taak nu zou uploaden. Geeft ValueError met een Nederlandse melding."""
    src = (task.get("source") or "").strip().strip('"')
    if not src:
        raise ValueError("Geen bron ingesteld")
    p = Path(src)
    if task.get("source_kind") == "folder":
        if not p.is_dir():
            raise ValueError(f"Map niet gevonden: {p}")
        try:
            files = [f for f in p.iterdir() if f.is_file() and is_audio(f)]
        except OSError as e:
            raise ValueError(f"Map niet leesbaar: {e}")
        newest = None
        for f in files:
            try:
                m = f.stat().st_mtime
            except OSError:
                continue
            if newest is None or m > newest[0]:
                newest = (m, f)
        if not newest:
            raise ValueError(f"Geen audiobestand in {p}")
        return newest[1]
    if not p.is_file():
        raise ValueError(f"Bestand niet gevonden: {p}")
    return p


def fingerprint(p: Path):
    """Pad + grootte + wijzigtijd: verandert als het bestand vervangen of herschreven wordt."""
    try:
        st = p.stat()
    except OSError:
        return None
    return f"{p}|{st.st_size}|{int(st.st_mtime * 1000)}"


def file_age(p: Path) -> float:
    try:
        return max(0.0, datetime.now().timestamp() - p.stat().st_mtime)
    except OSError:
        return 0.0


def wd(d: date) -> int:
    """1 = maandag … 7 = zondag."""
    return d.isoweekday()


_YMD = re.compile(r"(?<!\d)(\d{4})[-_.](\d{2})[-_.](\d{2})(?!\d)")
_DMY = re.compile(r"(?<!\d)(\d{2})[-_.](\d{2})[-_.](\d{4})(?!\d)")
_COMPACT = re.compile(r"(?<!\d)(\d{8})(?!\d)")


def _mk(y, m, d):
    y = int(y)
    if not 2000 <= y <= 2100:
        return None
    try:
        return date(y, int(m), int(d))
    except ValueError:
        return None


def date_from_name(name: str):
    """2026-11-14, 2026_11_14, 20261114 of 14-11-2026 in een bestandsnaam."""
    for m in _YMD.finditer(name):
        d = _mk(*m.groups())
        if d:
            return d
    for m in _DMY.finditer(name):
        d = _mk(m.group(3), m.group(2), m.group(1))
        if d:
            return d
    for m in _COMPACT.finditer(name):
        s = m.group(1)
        d = _mk(s[:4], s[4:6], s[6:])
        if d:
            return d
    return None


def broadcast_date(task: dict, file: Path, today: date) -> date:
    rule = task.get("date_rule", "today")
    if rule == "tomorrow":
        return today + timedelta(days=1)
    if rule == "next_air_day":
        days = task.get("air_days") or []
        if not days:
            raise ValueError("Kies bij de taak op welke dagen het programma wordt uitgezonden")
        for i in range(7):
            d = today + timedelta(days=i)
            if wd(d) in days:
                return d
        raise ValueError("Geen uitzenddag gevonden")
    if rule == "from_name":
        d = date_from_name(file.name)
        if not d:
            raise ValueError(f"Geen datum gevonden in de bestandsnaam {file.name} (verwacht bijv. 2026-11-14, 20261114 of 14-11-2026)")
        return d
    return today


def title(template: str, program: str, d: date, file: Path, tijd: str = "") -> str:
    t = template if (template or "").strip() else "{programma} {datum}"
    out = (
        t.replace("{programma}", program)
        .replace("{tijd}", tijd or datetime.now().strftime("%H:%M"))
        .replace("{datum}", d.strftime("%d-%m-%Y"))
        .replace("{dag}", DAY_NAMES[d.weekday()])
        .replace("{bestand}", file.stem)
    )
    return " ".join(out.split())[:200]


def parse_time(s: str):
    try:
        return datetime.strptime((s or "").strip(), "%H:%M").time()
    except ValueError:
        return None


def last_slot(task: dict, now: datetime):
    """Het laatste geplande moment op of vóór nu (binnen 7 dagen), als "YYYY-MM-DD HH:MM"."""
    t = parse_time(task.get("time", ""))
    days = task.get("days") or []
    if not t or not days:
        return None
    for i in range(8):
        d = now.date() - timedelta(days=i)
        if wd(d) in days:
            dt = datetime.combine(d, t)
            if dt <= now:
                return dt.strftime("%Y-%m-%d %H:%M")
    return None


def next_slot(task: dict, now: datetime):
    t = parse_time(task.get("time", ""))
    days = task.get("days") or []
    if not t or not days:
        return None
    for i in range(8):
        d = now.date() + timedelta(days=i)
        if wd(d) in days:
            dt = datetime.combine(d, t)
            if dt > now:
                return dt
    return None


def in_window(task: dict, now: datetime, lead_minutes: int = 5) -> bool:
    """Valt nu (met 5 minuten speling vooraf) in het roosterblok van een UDP-taak?"""
    days = task.get("window_days") or []
    t0, t1 = parse_time(task.get("window_from", "")), parse_time(task.get("window_to", ""))
    if not days or not t0 or not t1:
        return False
    probe = now + timedelta(minutes=lead_minutes)
    for cand in (now, probe):
        for back in (0, 1):  # een blok over middernacht begon gisteren
            day = cand.date() - timedelta(days=back)
            if wd(day) not in days:
                continue
            start = datetime.combine(day, t0)
            end = datetime.combine(day, t1)
            if end <= start:
                end += timedelta(days=1)
            if start <= cand < end:
                return True
    return False


def describe_moment(task: dict) -> str:
    if task.get("trigger") == "udp":
        days = task.get("window_days") or []
        if days:
            dd = "elke dag" if len(days) == 7 else ", ".join(DAY_SHORT[d - 1] for d in sorted(days))
            return f"UDP {dd} {task.get('window_from', '')}–{task.get('window_to', '')}"
        return f"UDP START {task.get('slug', '')}"
    if task.get("trigger") == "schedule":
        days = task.get("days") or []
        if len(days) == 7:
            dd = "elke dag"
        else:
            dd = ", ".join(DAY_SHORT[d - 1] for d in sorted(days)) or "geen dagen"
        return f"{dd} om {task.get('time', '')}"
    return "bewaken"


def validate(task: dict, programs) -> str:
    """Lege string als de taak klopt, anders de melding."""
    if not task["name"].strip():
        return "Geef de taak een naam."
    if not task["program_id"]:
        return "Kies een programma."
    if programs is not None and not any(p.get("id") == task["program_id"] for p in programs):
        return "Dit programma staat AudioShare niet (meer) toe voor deze studio."
    if not task["source"].strip():
        return "Kies een bestand of map."
    if task["trigger"] == "schedule":
        if not task["days"]:
            return "Kies op welke dagen er geüpload moet worden."
        if not parse_time(task["time"]):
            return "Vul de tijd in als UU:MM, bijvoorbeeld 16:00."
    if task["date_rule"] == "next_air_day" and not task["air_days"]:
        return "Kies de uitzenddag(en) van het programma."
    if not 5 <= int(task["settle_secs"]) <= 3600:
        return "De wachttijd moet tussen 5 en 3600 seconden liggen."
    return ""
