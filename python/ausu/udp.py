"""UDP-sturing: START en STOP van StationPlaylist of een planner.

Protocol (gelijk aan Studio Recorder 0.9): één commando per datagram, UTF-8,
hoofdletters maken niet uit. Antwoord altijd één datagram terug.
  START [slug]   STOP [slug]   STATUS        (+ optioneel key=<sleutel>)
De vertraging (ms) na START en na STOP wordt bij het inrichten ingesteld.
"""

import ipaddress
import socket
import threading


def sender_allowed(sender: str, allowed) -> bool:
    """Toegestane afzenders: een los adres (192.168.1.20), een netwerk (192.168.1.0/24
    of 192.168.1.*) of * voor iedereen."""
    try:
        ip = ipaddress.ip_address(sender)
    except ValueError:
        return False
    for a in allowed:
        a = a.strip()
        if not a:
            continue
        if a == "*":
            return True
        if a.endswith(".*"):
            parts = a[:-2].split(".")
            a = ".".join(parts + ["0"] * (4 - len(parts))) + f"/{8 * len(parts)}"
        try:
            if ip in ipaddress.ip_network(a, strict=False):
                return True
        except ValueError:
            continue
    return False


def parse(text: str):
    """→ (commando, slug of None, sleutel of None)."""
    words = text.strip().split()
    key = None
    rest = []
    for w in words:
        if w.lower().startswith("key="):
            key = w[4:]
        else:
            rest.append(w)
    if not rest:
        return "", None, key
    cmd = rest[0].upper()
    slug = " ".join(rest[1:]).strip().strip("'\"").strip() or None
    return cmd, slug, key


class UdpServer:
    """Luistert op de ingerichte poort en geeft commando's door aan de engine."""

    def __init__(self, engine):
        self.e = engine
        self.sock = None
        self.port = None
        self.error = ""
        self._stop = threading.Event()

    def start(self):
        cfg = self.e.inrichting.udp()
        if not cfg.get("enabled", True):
            self.error = "UDP staat uit"
            return
        self.port = int(cfg.get("port") or 47820)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("0.0.0.0", self.port))
        except OSError as ex:
            s.close()
            self.error = f"UDP-poort {self.port} is bezet ({ex.strerror or ex}). Draait de Studio Recorder nog in automatische modus?"
            self.e.log("UDP", "Error", self.error)
            return
        s.settimeout(0.5)
        self.sock = s
        self.error = ""
        threading.Thread(target=self._loop, name="udp", daemon=True).start()
        self.e.log("UDP", "Info", f"Luistert op poort {self.port}")

    def restart(self):
        self.stop()
        self._stop = threading.Event()
        self.start()

    def stop(self):
        self._stop.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _loop(self):
        sock = self.sock
        while not self._stop.is_set():
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                return
            reply = self.handle(data.decode("utf-8", "replace"), addr[0])
            if reply:
                try:
                    sock.sendto(reply.encode("utf-8"), addr)
                except OSError:
                    pass

    def handle(self, text: str, sender: str) -> str:
        cfg = self.e.inrichting.udp()
        if not sender_allowed(sender, cfg.get("allowed") or []):
            self.e.log("UDP", "Warn", f"Genegeerd: {text.strip()[:60]!r} van {sender} (niet in de lijst van afzenders)")
            return ""
        cmd, slug, key = parse(text)
        if cfg.get("key") and key != cfg["key"]:
            self.e.log("UDP", "Warn", f"{cmd or '?'} van {sender}: sleutel ontbreekt of klopt niet")
            return "ERR BAD_KEY sleutel ontbreekt of klopt niet"
        if cmd == "START":
            return self.e.udp_start(slug, sender)
        if cmd == "STOP":
            return self.e.udp_stop(slug, sender)
        if cmd == "STATUS":
            return self.e.udp_status()
        self.e.log("UDP", "Warn", f"Onbekend commando {text.strip()[:60]!r} van {sender}")
        return "ERR UNKNOWN_COMMAND gebruik START, STOP of STATUS"
