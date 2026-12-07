"""AudioShare Uploader — uploadt programma's automatisch naar AudioShare.

Start:  AudioShareUploader.exe            (venster openen)
        AudioShareUploader.exe --verborgen (alleen het systeemvak, bij het opstarten van Windows)

Draait er al een Uploader, dan wordt alleen het venster daarvan getoond.
"""

import socket
import sys
import threading

from ausu.store import APP_NAME, set_autostart

PORT = 47851  # alleen 127.0.0.1: één Uploader per pc


def claim_instance():
    """Eén Uploader per pc. Geeft de luister-socket, of None als er al een draait
    (die krijgt dan het verzoek om zijn venster te tonen)."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        srv.bind(("127.0.0.1", PORT))
    except OSError:
        srv.close()
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=2) as c:
                c.sendall(b"SHOW")
        except OSError:
            pass
        return None
    srv.listen(2)
    return srv


def serve(srv, on_show):
    def loop():
        while True:
            try:
                c, _ = srv.accept()
                with c:
                    c.settimeout(2)
                    if c.recv(16).startswith(b"SHOW"):
                        on_show()
            except OSError:
                continue

    threading.Thread(target=loop, daemon=True).start()


def old_uploader_running() -> bool:
    """De vorige Uploader (met webinterface op poort 8470) mag niet tegelijk
    draaien: dan zouden beide dezelfde taken uploaden."""
    try:
        socket.create_connection(("127.0.0.1", 8470), timeout=1).close()
    except OSError:
        return False
    import tkinter as tk
    import webbrowser
    from tkinter import messagebox

    r = tk.Tk()
    r.withdraw()
    if messagebox.askyesno(
        APP_NAME,
        "De vorige versie van de Uploader (met de webinterface) draait nog op deze pc.\n\n"
        "Sluit die eerst af, anders uploaden ze allebei:\n"
        "webinterface → Instellingen → Uploader afsluiten.\n\n"
        "Je taken en de koppeling neemt deze versie daarna gewoon over.\n\n"
        "Webinterface nu openen?",
    ):
        webbrowser.open("http://localhost:8470")
    r.destroy()
    return True


def main():
    hidden = "--verborgen" in sys.argv
    srv = claim_instance()
    if srv is None:
        return
    if old_uploader_running():
        return
    from ausu.engine import Engine
    from ausu.gui import MainWindow

    engine = Engine()
    s = engine.store.settings
    first = not s.get("installed_once")
    if first:
        s["installed_once"] = True
        engine.store.save_settings()
    try:
        set_autostart(bool(s.get("autostart", True)))
    except OSError:
        pass
    engine.start()
    engine.log("systeem", "Info", f"{APP_NAME} gestart")
    win = MainWindow(engine, start_hidden=hidden and not first)
    serve(srv, lambda: win.root.after(0, win.show))
    win.run()
    engine.shutdown()


if __name__ == "__main__":
    main()
