"""Het venster: taken, uploads, logboek en koppeling. Sluiten = verbergen in het
systeemvak; de Uploader blijft dan gewoon doorwerken."""

import os
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import rules
from .api import ApiError, read_link_file, retire_link_file
from .inrichting import validate_folder, validate_input
from .store import APP_NAME, VERSION, app_dir, computer_name, data_dir, new_task, set_autostart

GREEN, ORANGE, RED, GREY = "#1e7e34", "#c46a00", "#c0392b", "#666666"
LEVEL_COLOR = {"Ok": GREEN, "Warn": ORANGE, "Error": RED, "Info": "#222222"}
STATE_NL = {
    "Waiting": "Wacht",
    "Creating": "Aanmaken",
    "Uploading": "Uploaden",
    "Finalizing": "Vrijgeven",
    "NeedsConfirm": "Wacht op bevestiging",
    "Done": "Klaar",
    "Failed": "Mislukt",
    "Cancelled": "Geannuleerd",
}
DATE_RULES = [("today", "Vandaag"), ("tomorrow", "Morgen"), ("next_air_day", "Eerstvolgende uitzenddag"), ("from_name", "Uit de bestandsnaam")]


def resource(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / name


class MainWindow:
    def __init__(self, engine, start_hidden=False):
        self.e = engine
        self.root = tk.Tk()
        self.root.title(f"{APP_NAME} {VERSION}")
        self.root.geometry("1040x660")
        self.root.minsize(820, 440)
        try:
            self.root.iconbitmap(default=str(resource("app.ico")))
        except tk.TclError:
            pass
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Treeview", rowheight=24)
        style.configure("Big.TLabel", font=("Segoe UI", 11, "bold"))
        self.tray = None
        self._log_count = -1
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        if start_hidden:
            self.root.withdraw()
        self.root.after(200, self.refresh)

    # ------------------------------------------------------------------
    def _build(self):
        top = ttk.Frame(self.root, padding=(10, 8))
        top.pack(fill="x")
        self.status_lbl = ttk.Label(top, style="Big.TLabel")
        self.status_lbl.pack(side="left")
        self.busy_lbl = ttk.Label(top, foreground=GREY)
        self.busy_lbl.pack(side="right")

        nb = ttk.Notebook(self.root)
        nb.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.nb = nb
        nb.add(self._tab_tasks(nb), text="  Taken  ")
        nb.add(self._tab_uploads(nb), text="  Uploads  ")
        nb.add(self._tab_log(nb), text="  Logboek  ")
        self.inr_tab = InrichtenTab(self, nb)
        nb.add(self.inr_tab.frame, text="  Inrichten  ")
        nb.add(self._tab_link(nb), text="  Koppeling  ")

    def _tree(self, parent, cols):
        f = ttk.Frame(parent)
        tv = ttk.Treeview(f, columns=[c for c, _, _ in cols], show="headings", selectmode="browse")
        for c, label, w in cols:
            tv.heading(c, text=label, anchor="w")
            tv.column(c, width=w, anchor="w", stretch=c == cols[-1][0])
        sb = ttk.Scrollbar(f, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tv.tag_configure("err", foreground=RED)
        tv.tag_configure("ok", foreground=GREEN)
        tv.tag_configure("off", foreground=GREY)
        tv.tag_configure("busy", foreground="#1f5fa8")
        return f, tv

    def _tab_tasks(self, nb):
        tab = ttk.Frame(nb, padding=8)
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        self.local_btns = ttk.Frame(bar)
        ttk.Button(self.local_btns, text="Nieuwe taak", command=self.new_task).pack(side="left")
        ttk.Button(self.local_btns, text="Bewerken", command=self.edit_task).pack(side="left", padx=4)
        ttk.Button(self.local_btns, text="Aan / uit", command=self.toggle_task).pack(side="left")
        ttk.Button(self.local_btns, text="Verwijderen", command=self.delete_task).pack(side="left", padx=4)
        self.remote_lbl = ttk.Label(bar, foreground=GREY, text="De taken stel je in AudioShare in: Recorders → Studio's → Automatische taken. Hier zie je ze alleen.")
        ttk.Button(bar, text="Nu uploaden", command=self.upload_now).pack(side="right")
        self._mode_shown = None
        f, self.tasks_tv = self._tree(
            tab,
            [("name", "Taak", 140), ("program", "Programma", 130), ("source", "Bron", 210), ("moment", "Wanneer", 160), ("last", "Laatste upload", 125), ("status", "Status", 230)],
        )
        f.pack(fill="both", expand=True)
        self.tasks_tv.bind("<Double-1>", lambda _e: self.edit_task())
        return tab

    def _tab_uploads(self, nb):
        tab = ttk.Frame(nb, padding=8)
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="Opnieuw proberen", command=lambda: self._job_action("retry")).pack(side="left")
        ttk.Button(bar, text="Annuleren", command=lambda: self._job_action("cancel")).pack(side="left", padx=4)
        ttk.Button(bar, text="Afgeronde wissen", command=self.clear_jobs).pack(side="left")
        self.progress = ttk.Progressbar(bar, length=260, mode="determinate")
        self.progress.pack(side="right")
        self.progress_lbl = ttk.Label(bar, foreground=GREY)
        self.progress_lbl.pack(side="right", padx=8)
        f, self.jobs_tv = self._tree(
            tab,
            [("created", "Aangemaakt", 115), ("task", "Taak", 130), ("program", "Programma", 120), ("date", "Uitzenddatum", 95), ("title", "Titel", 190), ("state", "Status", 85), ("msg", "Melding", 230)],
        )
        f.pack(fill="both", expand=True)
        return tab

    def _tab_log(self, nb):
        tab = ttk.Frame(nb, padding=8)
        self.log_txt = tk.Text(tab, wrap="word", font=("Consolas", 9), state="disabled", relief="flat", background="#fbfbfb")
        sb = ttk.Scrollbar(tab, orient="vertical", command=self.log_txt.yview)
        self.log_txt.configure(yscrollcommand=sb.set)
        self.log_txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for lvl, col in LEVEL_COLOR.items():
            self.log_txt.tag_configure(lvl, foreground=col)
        return tab

    def _tab_link(self, nb):
        tab = ttk.Frame(nb, padding=12)
        box = ttk.LabelFrame(tab, text="Koppeling met AudioShare", padding=10)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        self.link_vars = {k: tk.StringVar() for k in ("studio", "url", "device", "since")}
        for i, (k, label) in enumerate([("studio", "Studio"), ("url", "Adres"), ("device", "Deze pc"), ("since", "Gekoppeld op")]):
            ttk.Label(box, text=label + ":").grid(row=i, column=0, sticky="w", pady=1)
            ttk.Label(box, textvariable=self.link_vars[k]).grid(row=i, column=1, sticky="w", padx=8)
        ttk.Label(box, text="Programma's:").grid(row=4, column=0, sticky="nw", pady=(6, 0))
        self.programs_lbl = ttk.Label(box, wraplength=620, justify="left")
        self.programs_lbl.grid(row=4, column=1, sticky="w", padx=8, pady=(6, 0))
        btns = ttk.Frame(box)
        btns.grid(row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Button(btns, text="Koppelen met bestand…", command=self.link_file).pack(side="left")
        ttk.Button(btns, text="Koppelen met code…", command=self.link_code).pack(side="left", padx=4)
        ttk.Button(btns, text="Programma's verversen", command=self.refresh_programs).pack(side="left")
        ttk.Button(btns, text="Ontkoppelen", command=self.unlink).pack(side="left", padx=4)
        ttk.Label(
            box,
            foreground=GREY,
            wraplength=760,
            justify="left",
            text="Welke programma's deze studio mag aanleveren, stel je in AudioShare in: Recorders → Studio's → programma's aanvinken. "
            "Daarna hier op Programma's verversen klikken (of 10 minuten wachten).",
        ).grid(row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))

        box2 = ttk.LabelFrame(tab, text="Programma", padding=10)
        box2.pack(fill="x", pady=(10, 0))
        self.autostart_var = tk.BooleanVar(value=self.e.store.settings.get("autostart", True))
        ttk.Checkbutton(box2, text="Automatisch starten als Windows opstart (in het systeemvak)", variable=self.autostart_var, command=self.toggle_autostart).pack(anchor="w")
        row = ttk.Frame(box2)
        row.pack(anchor="w", pady=(8, 0))
        ttk.Button(row, text="Datamap openen", command=lambda: open_path(data_dir())).pack(side="left")
        ttk.Button(row, text="Uploader afsluiten", command=self.quit).pack(side="left", padx=4)
        ttk.Label(box2, foreground=GREY, text=f"Gegevens: {data_dir()}").pack(anchor="w", pady=(8, 0))
        return tab

    # ------------------------------------------------------------------
    # verversen
    # ------------------------------------------------------------------
    def refresh(self):
        try:
            self._refresh()
        except Exception as ex:  # nooit de verversing laten stoppen
            print("refresh:", ex, file=sys.stderr)
        self.root.after(1000, self.refresh)

    def _refresh(self):
        s = self.e.store.settings
        if self.e.store.linked():
            self.status_lbl.configure(text=f"●  Gekoppeld als {s['studio_name']}", foreground=GREEN)
            self.root.title(f"{APP_NAME} {VERSION} — {s['studio_name']}")
        elif s.get("needs_relink"):
            self.status_lbl.configure(text="●  Koppeling ingetrokken: koppel opnieuw (tabblad Koppeling)", foreground=RED)
        else:
            self.status_lbl.configure(text="●  Niet gekoppeld met AudioShare (tabblad Koppeling)", foreground=RED)
        remote = self.e.remote.active
        if remote != self._mode_shown:
            self._mode_shown = remote
            if remote:
                self.local_btns.pack_forget()
                self.remote_lbl.pack(side="left")
            else:
                self.remote_lbl.pack_forget()
                self.local_btns.pack(side="left")
        busy = self.e.busy
        prog = self.e.uploads.progress
        recs = self.e.udp_status()
        if recs != "OK IDLE":
            self.busy_lbl.configure(text=recs[3:].replace("RECORDING", "REC").replace("WAITING", "wacht:").replace("STOPPING", "stopt:"), foreground=RED)
        elif busy:
            self.busy_lbl.configure(foreground=GREY)
            t = self.e.task(busy[0])
            self.busy_lbl.configure(text=f"Omzetten naar MP3: {t['name'] if t else ''} {busy[1] * 100:.0f}%")
        elif prog:
            self.busy_lbl.configure(text=f"Uploaden {prog[1] / max(prog[2], 1) * 100:.0f}%", foreground=GREY)
        else:
            self.busy_lbl.configure(text=self.udp_line(), foreground=GREY)

        jobs, log = self.e.uploads.snapshot()
        jobs_by_id = {j["id"]: j for j in jobs}
        programs = {p["id"]: p["name"] for p in s["programs"]}

        # taken
        sel = self.tasks_tv.selection()
        rows = []
        status_map = self.e.task_status()
        for t in self.e.tasks():
            st = self.e.store.get_state(t["id"])
            last = st["last_upload_at"] or "—"
            tag = ""
            ts = status_map.get(t["id"]) or {}
            if ts.get("state") in ("recording", "waiting"):
                status, tag = ts["message"], "busy"
            elif busy and busy[0] == t["id"]:
                status, tag = f"Omzetten {busy[1] * 100:.0f}%", "busy"
            elif st["pending_job"] and st["pending_job"] in jobs_by_id:
                j = jobs_by_id[st["pending_job"]]
                status, tag = STATE_NL.get(j["state"], j["state"]), "busy"
                if prog and prog[0] == j["id"]:
                    status = f"Uploaden {prog[1] / max(prog[2], 1) * 100:.0f}%"
                elif j["message"] and j["attempt"]:
                    status = j["message"]
            elif st["last_error"]:
                status, tag = st["last_error"], "err"
            elif not t["enabled"]:
                status, tag = "Uit", "off"
            elif t["trigger"] == "udp":
                status = "Wacht op START"
            else:
                status = "Wacht op nieuw bestand" if t["trigger"] == "watch" else self._next_text(t)
            if not t["enabled"] and tag != "busy":
                tag = "off" if tag != "err" else tag
            if t["trigger"] == "udp":
                src = "🎙 " + t.get("input", "")
            else:
                src = ("📁 " if t["source_kind"] == "folder" else "") + (t.get("folder") or t["source"]) + (f" / {Path(t['source']).name}" if t.get("folder") and t["source_kind"] == "file" else "")
            pname = programs.get(t["program_id"]) or t.get("program_name") or f"? (id {t['program_id']})"
            rows.append((t["id"], (t["name"], pname, src, rules.describe_moment(t), last, status), tag))
        self._sync(self.tasks_tv, rows)
        if sel and self.tasks_tv.exists(sel[0]):
            self.tasks_tv.selection_set(sel)

        # uploads
        rows = []
        for j in reversed(jobs):
            tag = {"Done": "ok", "Failed": "err", "Cancelled": "off"}.get(j["state"], "busy")
            rows.append((j["id"], (j["created_at"], j["profile_name"], j["program_name"], fmt_date(j["date"]), j["title"], STATE_NL.get(j["state"], j["state"]), j["message"]), tag))
        self._sync(self.jobs_tv, rows)
        if prog:
            self.progress.configure(maximum=max(prog[2], 1), value=prog[1])
            self.progress_lbl.configure(text=f"{prog[1] / 1048576:.0f} / {prog[2] / 1048576:.0f} MB")
        else:
            self.progress.configure(value=0)
            self.progress_lbl.configure(text="")

        # logboek
        if len(log) != self._log_count:
            self._log_count = len(log)
            at_end = self.log_txt.yview()[1] > 0.98
            self.log_txt.configure(state="normal")
            self.log_txt.delete("1.0", "end")
            for entry in log[-500:]:
                self.log_txt.insert("end", f"{entry['time']}  [{entry['profile']}]  {entry['text']}\n", entry["level"])
            self.log_txt.configure(state="disabled")
            if at_end or self._log_count <= 1:
                self.log_txt.see("end")

        # koppeling
        self.link_vars["studio"].set(s["studio_name"] or "—")
        self.link_vars["url"].set(s["url"] or "—")
        self.link_vars["device"].set(s.get("device_name") or computer_name())
        self.link_vars["since"].set(s.get("linked_at") or "—")
        self.programs_lbl.configure(text=", ".join(p["name"] for p in s["programs"]) or "Geen (vink ze aan in AudioShare)")

    def udp_line(self):
        u = self.e.udp
        if u.error:
            return u.error if len(u.error) < 70 else "UDP: poort bezet (zie Logboek)"
        return f"UDP: luistert op poort {u.port}" if u.sock else ""

    @staticmethod
    def _next_text(t):
        n = rules.next_slot(t, datetime.now())
        return f"Volgende: {rules.DAY_NAMES[n.weekday()]} {n:%d-%m %H:%M}" if n else "Geen moment ingesteld"

    @staticmethod
    def _sync(tv, rows):
        want = [r[0] for r in rows]
        for iid in tv.get_children():
            if iid not in want:
                tv.delete(iid)
        for i, (iid, values, tag) in enumerate(rows):
            if tv.exists(iid):
                tv.item(iid, values=values, tags=(tag,))
                if tv.index(iid) != i:
                    tv.move(iid, "", i)
            else:
                tv.insert("", i, iid=iid, values=values, tags=(tag,))

    # ------------------------------------------------------------------
    # taken
    # ------------------------------------------------------------------
    def _selected_task(self):
        sel = self.tasks_tv.selection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Kies eerst een taak in de lijst.", parent=self.root)
            return None
        return self.e.task(sel[0])

    def _local_only(self):
        if self.e.remote.active:
            messagebox.showinfo(APP_NAME, "De taken stel je in AudioShare in: Recorders → Studio's → Automatische taken.", parent=self.root)
            return False
        return True

    def new_task(self):
        if not self._local_only():
            return
        if not self.e.store.settings["programs"]:
            messagebox.showwarning(
                APP_NAME,
                "Er zijn nog geen programma's voor deze studio.\n\nKoppel eerst met AudioShare en vink in AudioShare bij Recorders → Studio's de programma's aan. Klik daarna op Programma's verversen.",
                parent=self.root,
            )
            return
        TaskDialog(self, new_task(), is_new=True)

    def edit_task(self):
        if not self.e.remote.active:
            t = self._selected_task()
            if t:
                TaskDialog(self, self.e.store.task(t["id"]), is_new=False)

    def save_task(self, task, old):
        baseline = None
        if old is None or old["source"] != task["source"] or old["source_kind"] != task["source_kind"]:
            baseline = self.e.baseline_for(task)
        self.e.store.put_task(task, baseline)
        self.e.log(task["name"], "Info", f"Taak {'aangemaakt' if old is None else 'gewijzigd'}")

    def toggle_task(self):
        t = self._selected_task() if self._local_only() else None
        if t:
            t = self.e.store.task(t["id"])
            t["enabled"] = not t["enabled"]
            self.e.store.put_task(t, None)
            self.e.log(t["name"], "Info", "Taak aangezet" if t["enabled"] else "Taak uitgezet")

    def delete_task(self):
        t = self._selected_task() if self._local_only() else None
        if t and messagebox.askyesno(APP_NAME, f"Taak '{t['name']}' verwijderen?\n\nAfleveringen in AudioShare blijven staan.", parent=self.root):
            self.e.store.delete_task(t["id"])
            self.e.log(t["name"], "Info", "Taak verwijderd")

    def upload_now(self):
        t = self._selected_task()
        if not t:
            return
        if not self.e.store.linked():
            messagebox.showwarning(APP_NAME, "De Uploader is niet gekoppeld met AudioShare.", parent=self.root)
            return
        if t["trigger"] == "udp":
            messagebox.showinfo(APP_NAME, "Een opname via UDP start met START en stopt met STOP.", parent=self.root)
            return
        if t.get("_error"):
            messagebox.showwarning(APP_NAME, t["_error"], parent=self.root)
            return
        try:
            f = rules.resolve_source(t)
        except ValueError as ex:
            messagebox.showwarning(APP_NAME, str(ex), parent=self.root)
            return
        if messagebox.askyesno(APP_NAME, f"Nu uploaden?\n\n{f}\n\nStaat er op die datum al een aflevering, dan wordt die vervangen.", parent=self.root):
            self.e.upload_now(t["id"])
            self.nb.select(1)

    # uploads ------------------------------------------------------------
    def _job_action(self, what):
        sel = self.jobs_tv.selection()
        if not sel:
            messagebox.showinfo(APP_NAME, "Kies eerst een upload in de lijst.", parent=self.root)
            return
        if what == "retry":
            j = self.e.uploads.job(sel[0])
            if j and j["state"] in ("Failed", "Cancelled"):
                # weer koppelen aan de taak zodat die het resultaat opvolgt
                st = self.e.store.get_state(j["task_id"]) if j["task_id"] else None
                if st is not None and not st["pending_job"]:
                    self.e.store.update_state(j["task_id"], lambda s: s.update(pending_job=j["id"], pending_work_file=None))
                self.e.uploads.retry(sel[0])
        elif messagebox.askyesno(APP_NAME, "Deze upload annuleren?", parent=self.root):
            self.e.uploads.cancel(sel[0])

    def clear_jobs(self):
        keep = {self.e.store.get_state(t["id"])["pending_job"] for t in self.e.store.all_tasks()}
        self.e.uploads.remove_finished(keep)

    # koppeling ------------------------------------------------------------
    def _bg(self, work, done):
        """Netwerkwerk op de achtergrond, resultaat terug in het venster."""
        self.root.configure(cursor="watch")

        def run():
            try:
                res, err = work(), None
            except (ApiError, ValueError, RuntimeError, OSError) as ex:
                res, err = None, ex
            self.root.after(0, lambda: (self.root.configure(cursor=""), done(res, err)))

        threading.Thread(target=run, daemon=True).start()

    def _confirm_relink(self):
        if self.e.store.linked():
            return messagebox.askyesno(APP_NAME, "De Uploader is al gekoppeld. Opnieuw koppelen met een andere code?", parent=self.root)
        return True

    def _do_link(self, url, code, file=None):
        def done(msg, err):
            if err:
                messagebox.showerror(APP_NAME, f"Koppelen mislukt:\n\n{err}", parent=self.root)
            else:
                if file:
                    retire_link_file(file)
                messagebox.showinfo(APP_NAME, msg, parent=self.root)

        self._bg(lambda: self.e.link(url, code, computer_name()), done)

    def link_file(self):
        if not self._confirm_relink():
            return
        f = filedialog.askopenfilename(parent=self.root, title="Koppelbestand kiezen", initialdir=str(app_dir()), filetypes=[("AudioShare-koppelbestand", "*.audioshare"), ("Alle bestanden", "*.*")])
        if not f:
            return
        try:
            d = read_link_file(Path(f))
        except ValueError as ex:
            messagebox.showerror(APP_NAME, str(ex), parent=self.root)
            return
        self._do_link(d["url"], d["claim_code"], Path(f))

    def link_code(self):
        if not self._confirm_relink():
            return
        dlg = tk.Toplevel(self.root)
        dlg.title("Koppelen met code")
        dlg.transient(self.root)
        dlg.resizable(False, False)
        f = ttk.Frame(dlg, padding=14)
        f.pack()
        url = tk.StringVar(value=self.e.store.settings["url"] or "https://platform.br6.nl")
        code = tk.StringVar()
        ttk.Label(f, text="Adres van AudioShare:").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=url, width=40).grid(row=0, column=1, pady=2)
        ttk.Label(f, text="Koppelcode van de studio:").grid(row=1, column=0, sticky="w")
        e = ttk.Entry(f, textvariable=code, width=40)
        e.grid(row=1, column=1, pady=2)
        e.focus_set()

        def ok(*_):
            if not code.get().strip():
                return
            dlg.destroy()
            self._do_link(url.get(), code.get())

        b = ttk.Frame(f)
        b.grid(row=2, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(b, text="Koppelen", command=ok).pack(side="left")
        ttk.Button(b, text="Annuleren", command=dlg.destroy).pack(side="left", padx=4)
        dlg.bind("<Return>", ok)
        dlg.grab_set()

    def refresh_programs(self):
        def done(lst, err):
            if err:
                messagebox.showerror(APP_NAME, f"Programma's ophalen mislukt:\n\n{err}", parent=self.root)
            else:
                names = "\n".join(f"• {p['name']}" for p in lst) or "(geen)"
                messagebox.showinfo(APP_NAME, f"Programma's voor deze studio:\n\n{names}", parent=self.root)

        self._bg(self.e.refresh_programs, done)

    def unlink(self):
        if not self.e.store.settings["url"]:
            return
        if messagebox.askyesno(APP_NAME, "Koppeling met AudioShare verwijderen?\n\nDaarna wordt er niets meer geüpload tot je opnieuw koppelt met een nieuwe code.", parent=self.root):
            self._bg(self.e.unlink, lambda _r, _e: None)

    def toggle_autostart(self):
        on = self.autostart_var.get()
        self.e.store.settings["autostart"] = on
        self.e.store.save_settings()
        try:
            set_autostart(on)
        except OSError as ex:
            messagebox.showerror(APP_NAME, f"Kon automatisch starten niet instellen: {ex}", parent=self.root)

    # venster en systeemvak -------------------------------------------------
    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.after(300, lambda: self.root.attributes("-topmost", False))
        self.root.focus_force()

    def hide(self):
        self.inr_tab.lock()
        if self.tray is None:
            # zonder systeemvak-icoon kan verbergen niet: dan minimaliseren
            self.root.iconify()
            return
        self.root.withdraw()
        if not getattr(self, "_told", False):
            self._told = True
            try:
                self.tray.notify("De Uploader werkt door op de achtergrond. Dubbelklik op het icoon om hem te openen.", APP_NAME)
            except Exception:
                pass

    def quit(self):
        busy = any(j["state"] in ("Creating", "Uploading", "Finalizing") for j in self.e.uploads.snapshot()[0])
        msg = "De Uploader afsluiten?\n\nZolang hij uit staat, wordt er niets geüpload."
        if busy:
            msg += "\n\nEr loopt nu een upload; die gaat verder bij de volgende start."
        if not messagebox.askyesno(APP_NAME, msg, parent=self.root):
            return
        self.e.shutdown()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.root.destroy()

    def start_tray(self):
        try:
            import pystray
            from PIL import Image
        except Exception:
            return
        try:
            img = Image.open(resource("app.ico"))
        except Exception:
            img = Image.new("RGB", (64, 64), "#1f5fa8")
        menu = pystray.Menu(
            pystray.MenuItem("Openen", lambda: self.root.after(0, self.show), default=True),
            pystray.MenuItem("Afsluiten", lambda: self.root.after(0, lambda: (self.show(), self.quit()))),
        )
        try:
            self.tray = pystray.Icon("AudioShareUploader", img, APP_NAME, menu)
            try:
                self.tray.run_detached()
            except NotImplementedError:
                threading.Thread(target=self.tray.run, daemon=True).start()
        except Exception:
            self.tray = None

    def run(self):
        self.start_tray()
        self.root.mainloop()


# ---------------------------------------------------------------------------


class TaskDialog:
    def __init__(self, win: MainWindow, task: dict, is_new: bool):
        self.win, self.t, self.old = win, task, None if is_new else dict(task)
        self.programs = win.e.store.settings["programs"]
        d = self.d = tk.Toplevel(win.root)
        d.title("Nieuwe taak" if is_new else f"Taak bewerken: {task['name']}")
        d.transient(win.root)
        d.resizable(False, False)
        f = ttk.Frame(d, padding=14)
        f.pack(fill="both")
        r = 0

        def row(label):
            nonlocal r
            ttk.Label(f, text=label).grid(row=r, column=0, sticky="nw", pady=4, padx=(0, 10))
            r += 1
            return r - 1

        self.name = tk.StringVar(value=task["name"])
        ttk.Entry(f, textvariable=self.name, width=50).grid(row=row("Naam van de taak"), column=1, sticky="w")

        self.prog = tk.StringVar()
        names = [p["name"] for p in self.programs]
        cb = ttk.Combobox(f, textvariable=self.prog, values=names, state="readonly", width=47)
        cb.grid(row=row("Programma"), column=1, sticky="w")
        cur = next((p["name"] for p in self.programs if p["id"] == task["program_id"]), "")
        self.prog.set(cur)
        cb.bind("<<ComboboxSelected>>", lambda _e: self._autoname())

        # bron
        rr = row("Bron")
        sf = ttk.Frame(f)
        sf.grid(row=rr, column=1, sticky="w")
        self.kind = tk.StringVar(value=task["source_kind"])
        ttk.Radiobutton(sf, text="Eén vast bestand", variable=self.kind, value="file", command=self.preview).pack(side="left")
        ttk.Radiobutton(sf, text="Een map (het nieuwste audiobestand)", variable=self.kind, value="folder", command=self.preview).pack(side="left", padx=10)
        pf = ttk.Frame(f)
        pf.grid(row=row(""), column=1, sticky="w")
        self.src = tk.StringVar(value=task["source"])
        ttk.Entry(pf, textvariable=self.src, width=50).pack(side="left")
        ttk.Button(pf, text="Bladeren…", command=self.browse).pack(side="left", padx=4)

        # moment
        rr = row("Wanneer uploaden")
        mf = ttk.Frame(f)
        mf.grid(row=rr, column=1, sticky="w")
        self.trig = tk.StringVar(value=task["trigger"])
        ttk.Radiobutton(mf, text="Bewaken: zodra het bestand nieuw of veranderd is", variable=self.trig, value="watch", command=self._enable).pack(anchor="w")
        ttk.Radiobutton(mf, text="Vaste tijd:", variable=self.trig, value="schedule", command=self._enable).pack(anchor="w")
        df = ttk.Frame(mf)
        df.pack(anchor="w", padx=(22, 0))
        self.days = [tk.BooleanVar(value=i + 1 in task["days"]) for i in range(7)]
        self.day_cbs = [ttk.Checkbutton(df, text=rules.DAY_SHORT[i], variable=v) for i, v in enumerate(self.days)]
        for c in self.day_cbs:
            c.pack(side="left")
        ttk.Label(df, text="  om").pack(side="left")
        self.time = tk.StringVar(value=task["time"])
        self.time_e = ttk.Entry(df, textvariable=self.time, width=6)
        self.time_e.pack(side="left", padx=4)

        wf = ttk.Frame(f)
        wf.grid(row=row("Wachttijd"), column=1, sticky="w")
        self.settle = tk.IntVar(value=task["settle_secs"])
        ttk.Spinbox(wf, from_=5, to=3600, increment=5, textvariable=self.settle, width=6).pack(side="left")
        ttk.Label(wf, text="seconden ongewijzigd voor het uploaden (tegen half weggeschreven opnames)", foreground=GREY).pack(side="left", padx=6)

        # uitzenddatum
        rr = row("Uitzenddatum")
        uf = ttk.Frame(f)
        uf.grid(row=rr, column=1, sticky="w")
        self.rule = tk.StringVar(value=dict(DATE_RULES).get(task["date_rule"], "Vandaag"))
        rc = ttk.Combobox(uf, textvariable=self.rule, values=[n for _, n in DATE_RULES], state="readonly", width=26)
        rc.pack(side="left")
        rc.bind("<<ComboboxSelected>>", lambda _e: self._enable())
        af = ttk.Frame(uf)
        af.pack(side="left", padx=8)
        self.air = [tk.BooleanVar(value=i + 1 in task["air_days"]) for i in range(7)]
        self.air_cbs = [ttk.Checkbutton(af, text=rules.DAY_SHORT[i], variable=v, command=self.preview) for i, v in enumerate(self.air)]
        for c in self.air_cbs:
            c.pack(side="left")

        self.title_t = tk.StringVar(value=task["title_template"])
        tf = ttk.Frame(f)
        tf.grid(row=row("Titel"), column=1, sticky="w")
        ttk.Entry(tf, textvariable=self.title_t, width=50).pack(anchor="w")
        ttk.Label(tf, text="{programma}  {datum}  {dag}  {bestand}", foreground=GREY).pack(anchor="w")

        self.desc = tk.StringVar(value=task["description"])
        ttk.Entry(f, textvariable=self.desc, width=50).grid(row=row("Omschrijving"), column=1, sticky="w")

        self.enabled = tk.BooleanVar(value=task["enabled"])
        ttk.Checkbutton(f, text="Taak staat aan", variable=self.enabled).grid(row=row(""), column=1, sticky="w")

        self.prev = ttk.Label(f, foreground="#1f5fa8", wraplength=520, justify="left")
        self.prev.grid(row=r, column=0, columnspan=2, sticky="w", pady=(10, 0))
        r += 1
        if is_new:
            ttk.Label(f, foreground=GREY, wraplength=520, justify="left", text="Het bestand dat er nu al staat, telt als verstuurd. Wil je dat toch uploaden, gebruik dan Nu uploaden.").grid(
                row=r, column=0, columnspan=2, sticky="w", pady=(4, 0)
            )
            r += 1

        b = ttk.Frame(f)
        b.grid(row=r, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(b, text="Opslaan", command=self.save).pack(side="left")
        ttk.Button(b, text="Annuleren", command=d.destroy).pack(side="left", padx=4)

        for v in (self.src, self.title_t, self.prog, self.rule):
            v.trace_add("write", lambda *_: self.preview())
        self._enable()
        d.grab_set()

    def _autoname(self):
        if not self.name.get().strip():
            self.name.set(self.prog.get())

    def _enable(self):
        on = self.trig.get() == "schedule"
        for c in self.day_cbs + [self.time_e]:
            c.state(["!disabled"] if on else ["disabled"])
        air = self.rule.get() == dict(DATE_RULES)["next_air_day"]
        for c in self.air_cbs:
            c.state(["!disabled"] if air else ["disabled"])
        self.preview()

    def browse(self):
        if self.kind.get() == "folder":
            p = filedialog.askdirectory(parent=self.d, title="Map kiezen", initialdir=self.src.get() or None)
        else:
            p = filedialog.askopenfilename(parent=self.d, title="Bestand kiezen", filetypes=[("Audio", "*.mp3 *.wav *.flac *.ogg"), ("Alle bestanden", "*.*")])
        if p:
            self.src.set(os.path.normpath(p))

    def collect(self) -> dict:
        t = dict(self.t)
        prog = next((p for p in self.programs if p["name"] == self.prog.get()), None)
        try:
            settle = int(self.settle.get())
        except (tk.TclError, ValueError):
            settle = 0
        t.update(
            name=self.name.get().strip(),
            program_id=prog["id"] if prog else 0,
            source_kind=self.kind.get(),
            source=self.src.get().strip().strip('"'),
            trigger=self.trig.get(),
            days=[i + 1 for i, v in enumerate(self.days) if v.get()],
            time=self.time.get().strip(),
            settle_secs=settle,
            date_rule=next((k for k, n in DATE_RULES if n == self.rule.get()), "today"),
            air_days=[i + 1 for i, v in enumerate(self.air) if v.get()],
            title_template=self.title_t.get(),
            description=self.desc.get(),
            enabled=self.enabled.get(),
        )
        return t

    def preview(self):
        t = self.collect()
        try:
            f = rules.resolve_source(t)
        except ValueError as ex:
            self.prev.configure(text=f"Nu: {ex}", foreground=ORANGE)
            return
        prog = next((p for p in self.programs if p["id"] == t["program_id"]), None)
        try:
            d = rules.broadcast_date(t, f, datetime.now().date())
            txt = f"Nu zou hij uploaden: {f.name}\nals “{rules.title(t['title_template'], prog['name'] if prog else '(programma)', d, f)}” voor {rules.DAY_NAMES[d.weekday()]} {d:%d-%m-%Y}"
            self.prev.configure(text=txt, foreground="#1f5fa8")
        except ValueError as ex:
            self.prev.configure(text=f"Nu: {f.name}, maar {ex}", foreground=ORANGE)

    def save(self):
        t = self.collect()
        msg = rules.validate(t, self.programs)
        if msg:
            messagebox.showwarning(APP_NAME, msg, parent=self.d)
            return
        self.win.save_task(t, self.old)
        self.d.destroy()


def fmt_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%d-%m-%Y")
    except (TypeError, ValueError):
        return s or ""


def open_path(p: Path):
    p.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(str(p))  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", str(p)])


# ---------------------------------------------------------------------------
# Inrichten: één keer ter plekke (ingangen, mappen, UDP, opnames)
# ---------------------------------------------------------------------------


class InrichtenTab:
    def __init__(self, win: MainWindow, nb):
        self.win, self.e = win, win.e
        self.frame = ttk.Frame(nb, padding=10)
        self.unlocked = False
        self.gate = ttk.Frame(self.frame)
        self.body = ttk.Frame(self.frame)
        self._build_gate()
        self._build_body()
        self.gate.pack(fill="both", expand=True)

    # wachtwoord -------------------------------------------------------------
    def _build_gate(self):
        g = self.gate
        ttk.Label(g, text="Inrichten van deze pc", style="Big.TLabel").pack(anchor="w")
        ttk.Label(g, foreground=GREY, wraplength=760, justify="left",
                  text="Hier stel je één keer in wat bij deze pc hoort: de geluidsingangen (Dante), de mappen die de Uploader mag gebruiken, "
                       "de UDP-sturing en de opnamemap. Welke programma's en wanneer stel je in AudioShare in.").pack(anchor="w", pady=(4, 12))
        row = ttk.Frame(g)
        row.pack(anchor="w")
        self.pw = tk.StringVar()
        self.pw_lbl = ttk.Label(row, text="Beheerwachtwoord:")
        self.pw_lbl.pack(side="left")
        e = ttk.Entry(row, textvariable=self.pw, show="•", width=24)
        e.pack(side="left", padx=6)
        e.bind("<Return>", lambda _e: self.unlock())
        self.pw_btn = ttk.Button(row, text="Ontgrendelen", command=self.unlock)
        self.pw_btn.pack(side="left")
        self.pw_hint = ttk.Label(g, foreground=GREY)
        self.pw_hint.pack(anchor="w", pady=(8, 0))
        self._gate_text()

    def _gate_text(self):
        if self.e.inrichting.has_password():
            self.pw_lbl.configure(text="Beheerwachtwoord:")
            self.pw_btn.configure(text="Ontgrendelen")
            self.pw_hint.configure(text="")
        else:
            self.pw_lbl.configure(text="Kies een beheerwachtwoord:")
            self.pw_btn.configure(text="Instellen")
            self.pw_hint.configure(text="Minimaal 6 tekens. Daarmee kan niet iedereen in de studio de inrichting veranderen.")

    def unlock(self):
        pw = self.pw.get()
        inr = self.e.inrichting
        if not inr.has_password():
            if len(pw) < 6:
                messagebox.showwarning(APP_NAME, "Kies een wachtwoord van minimaal 6 tekens.", parent=self.win.root)
                return
            inr.set_password(pw)
        elif not inr.check_password(pw):
            messagebox.showerror(APP_NAME, "Wachtwoord klopt niet.", parent=self.win.root)
            return
        self.pw.set("")
        self.unlocked = True
        self.gate.pack_forget()
        self.load()
        self.body.pack(fill="both", expand=True)

    def lock(self):
        if self.unlocked:
            self.unlocked = False
            self.body.pack_forget()
            self._gate_text()
            self.gate.pack(fill="both", expand=True)

    # opbouw -------------------------------------------------------------------
    def _build_body(self):
        b = self.body
        top = ttk.Frame(b)
        top.pack(fill="x")
        ttk.Label(top, foreground=GREY, text="Wijzigingen gelden direct. AudioShare ziet alleen de namen van ingangen en mappen.").pack(side="left")
        ttk.Button(top, text="Vergrendelen", command=self.lock).pack(side="right")

        cols = ttk.Frame(b)
        cols.pack(fill="both", expand=True, pady=(8, 0))
        cols.columnconfigure(0, weight=1, uniform="inr")
        cols.columnconfigure(1, weight=1, uniform="inr")

        # ingangen
        box = ttk.LabelFrame(cols, text="Ingangen (geluidskaart)", padding=8)
        box.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 6))
        self.in_tv = self._list(box, [("name", "Naam", 130), ("ch", "Kanalen", 60), ("dev", "Apparaat", 160)])
        r = ttk.Frame(box)
        r.pack(anchor="w", pady=(6, 0))
        ttk.Button(r, text="Toevoegen", command=lambda: self.edit_input(None)).pack(side="left")
        ttk.Button(r, text="Bewerken", command=lambda: self.edit_input(self._sel(self.in_tv))).pack(side="left", padx=4)
        ttk.Button(r, text="Verwijderen", command=self.del_input).pack(side="left")
        ttk.Button(r, text="Niveau testen", command=self.test_input).pack(side="left", padx=(4, 0))
        self.level_lbl = ttk.Label(box, foreground=GREY, wraplength=440, justify="left")
        self.level_lbl.pack(anchor="w", pady=(4, 0))

        # mappen
        box = ttk.LabelFrame(cols, text="Mappen", padding=8)
        box.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 6))
        self.fo_tv = self._list(box, [("name", "Naam", 130), ("path", "Pad", 160)])
        r = ttk.Frame(box)
        r.pack(anchor="w", pady=(6, 0))
        ttk.Button(r, text="Toevoegen", command=lambda: self.edit_folder(None)).pack(side="left")
        ttk.Button(r, text="Bewerken", command=lambda: self.edit_folder(self._sel(self.fo_tv))).pack(side="left", padx=4)
        ttk.Button(r, text="Verwijderen", command=self.del_folder).pack(side="left")
        ttk.Label(box, foreground=GREY, wraplength=440, justify="left", text="Alleen uit deze mappen mag de Uploader lezen, en alleen hierin opslaan.").pack(anchor="w", pady=(4, 0))

        # UDP
        box = ttk.LabelFrame(cols, text="UDP-sturing (START / STOP)", padding=8)
        box.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        self.udp_vars = {k: tk.StringVar() for k in ("port", "allowed", "key", "delay_start_ms", "delay_stop_ms")}
        self.udp_on = tk.BooleanVar()
        ttk.Checkbutton(box, text="Luisteren naar START en STOP", variable=self.udp_on).grid(row=0, column=0, columnspan=2, sticky="w")
        for i, (k, lbl) in enumerate([("port", "Poort"), ("allowed", "Toegestane afzenders"), ("key", "Sleutel (optioneel)"),
                                      ("delay_start_ms", "Vertraging na START (ms)"), ("delay_stop_ms", "Vertraging na STOP (ms)")], start=1):
            ttk.Label(box, text=lbl).grid(row=i, column=0, sticky="w", pady=2)
            ttk.Entry(box, textvariable=self.udp_vars[k], width=24 if k == "allowed" else 12).grid(row=i, column=1, sticky="w", padx=6)
        ttk.Label(box, foreground=GREY, wraplength=380, justify="left",
                  text="Afzenders, met komma's: een adres (192.168.1.20), een netwerk (192.168.1.* of 192.168.1.0/24) of * voor iedereen; 127.0.0.1 = deze pc. Vertraging: StationPlaylist stuurt vaak te vroeg; "
                       "na START begint de opname zoveel ms later, na STOP loopt hij zoveel ms door.").grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 4))
        ttk.Button(box, text="UDP opslaan", command=self.save_udp).grid(row=7, column=0, sticky="w")

        # opnames
        box = ttk.LabelFrame(cols, text="Opnames", padding=8)
        box.grid(row=1, column=1, sticky="nsew", padx=(6, 0))
        self.rec_dir = tk.StringVar()
        self.cleanup = tk.StringVar()
        self.silence = tk.StringVar()
        ttk.Label(box, text="Opnamemap").grid(row=0, column=0, sticky="w", pady=2)
        rr = ttk.Frame(box)
        rr.grid(row=0, column=1, sticky="w", padx=6)
        ttk.Entry(rr, textvariable=self.rec_dir, width=28).pack(side="left")
        ttk.Button(rr, text="…", width=3, command=self.browse_rec).pack(side="left", padx=2)
        ttk.Label(box, text="Originele WAV's opruimen na").grid(row=1, column=0, sticky="w", pady=2)
        rr = ttk.Frame(box)
        rr.grid(row=1, column=1, sticky="w", padx=6)
        ttk.Entry(rr, textvariable=self.cleanup, width=6).pack(side="left")
        ttk.Label(rr, text="dagen (0 = nooit)").pack(side="left", padx=4)
        ttk.Label(box, text="Melding bij stilte na").grid(row=2, column=0, sticky="w", pady=2)
        rr = ttk.Frame(box)
        rr.grid(row=2, column=1, sticky="w", padx=6)
        ttk.Entry(rr, textvariable=self.silence, width=6).pack(side="left")
        ttk.Label(rr, text="seconden").pack(side="left", padx=4)
        ttk.Label(box, foreground=GREY, wraplength=380, justify="left",
                  text="Opnames: 24-bit WAV, crashveilig. Opruimen alleen bij opnames die zonder fouten verwerkt zijn.").grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 4))
        ttk.Button(box, text="Opnames opslaan", command=self.save_rec).grid(row=4, column=0, sticky="w")

    def _list(self, parent, cols):
        tv = ttk.Treeview(parent, columns=[c for c, _, _ in cols], show="headings", height=4, selectmode="browse")
        for c, label, w in cols:
            tv.heading(c, text=label, anchor="w")
            tv.column(c, width=w, anchor="w", stretch=c == cols[-1][0])
        tv.pack(fill="x")
        return tv

    @staticmethod
    def _sel(tv):
        s = tv.selection()
        return s[0] if s else None

    def load(self):
        d = self.e.inrichting.data
        self.in_tv.delete(*self.in_tv.get_children())
        for i in d["inputs"]:
            ch = "-".join(map(str, i["channels"]))
            self.in_tv.insert("", "end", iid=i["name"], values=(i["name"], ch, f"{i['device']} · {short_api(i.get('hostapi', ''))}"))
        self.fo_tv.delete(*self.fo_tv.get_children())
        for f in d["folders"]:
            self.fo_tv.insert("", "end", iid=f["name"], values=(f["name"], f["path"]))
        u = d["udp"]
        self.udp_on.set(bool(u.get("enabled", True)))
        self.udp_vars["port"].set(str(u.get("port", 47820)))
        self.udp_vars["allowed"].set(", ".join(u.get("allowed") or []))
        self.udp_vars["key"].set(u.get("key") or "")
        self.udp_vars["delay_start_ms"].set(str(u.get("delay_start_ms") or 0))
        self.udp_vars["delay_stop_ms"].set(str(u.get("delay_stop_ms") or 0))
        self.rec_dir.set(str(self.e.inrichting.rec_dir()))
        self.cleanup.set(str(d.get("cleanup_days") or 0))
        self.silence.set(str(d.get("silence_secs") or 60))

    def _changed(self, what):
        self.level_lbl.configure(text="")
        self.e.inrichting.save()
        self.e.log("Inrichten", "Info", what)
        self.e.remote.wake()  # nieuwe namen meteen naar AudioShare
        self.load()

    # ingangen ---------------------------------------------------------------
    def edit_input(self, name):
        cur = self.e.inrichting.input(name) if name else None
        InputDialog(self, cur)

    def save_input(self, new, old_name):
        inr = self.e.inrichting
        with inr.lock:
            others = [i for i in inr.data["inputs"] if i["name"] != old_name]
            err = validate_input(new, others)
            if err:
                return err
            idx = next((k for k, i in enumerate(inr.data["inputs"]) if i["name"] == old_name), None)
            if idx is None:
                inr.data["inputs"].append(new)
            else:
                inr.data["inputs"][idx] = new
        self._changed(f"Ingang {new['name']} {'toegevoegd' if old_name is None else 'gewijzigd'}")
        if old_name and old_name != new["name"]:
            messagebox.showinfo(APP_NAME, f"Let op: taken in AudioShare die \"{old_name}\" gebruiken, moet je daar omzetten naar \"{new['name']}\".", parent=self.win.root)
        return ""

    def del_input(self):
        n = self._sel(self.in_tv)
        if n and messagebox.askyesno(APP_NAME, f"Ingang \"{n}\" verwijderen?\n\nTaken in AudioShare die hem gebruiken, kunnen dan niet meer opnemen.", parent=self.win.root):
            inr = self.e.inrichting
            with inr.lock:
                inr.data["inputs"] = [i for i in inr.data["inputs"] if i["name"] != n]
            self._changed(f"Ingang {n} verwijderd")

    def test_input(self):
        n = self._sel(self.in_tv)
        if not n:
            messagebox.showinfo(APP_NAME, "Kies eerst een ingang.", parent=self.win.root)
            return
        inp = self.e.inrichting.input(n)
        if any(r["input"]["name"] == n for r in self.e.recordings.values()):
            self.level_lbl.configure(text=f"{n} neemt nu op; testen kan niet tegelijk.")
            return
        self.level_lbl.configure(text=f"{n}: 3 seconden meten…", foreground=GREY)

        def work():
            from .recorder import level_meter

            try:
                db = level_meter(inp, 3)
                txt = f"{n}: piek {db:.1f} dBFS" + ("  (stil: komt er geluid binnen?)" if db < -60 else "")
                col = ORANGE if db < -60 else GREEN
            except Exception as ex:
                txt, col = f"{n}: {ex}", RED
            self.win.root.after(0, lambda: self.level_lbl.configure(text=txt, foreground=col))

        threading.Thread(target=work, daemon=True).start()

    # mappen ------------------------------------------------------------------
    def edit_folder(self, name):
        inr = self.e.inrichting
        cur = next((f for f in inr.data["folders"] if f["name"] == name), None) if name else None
        d = tk.Toplevel(self.win.root)
        d.title("Map" if cur else "Nieuwe map")
        d.transient(self.win.root)
        d.resizable(False, False)
        f = ttk.Frame(d, padding=14)
        f.pack()
        nm = tk.StringVar(value=cur["name"] if cur else "")
        pt = tk.StringVar(value=cur["path"] if cur else "")
        ttk.Label(f, text="Naam (zoals AudioShare hem ziet)").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=nm, width=40).grid(row=0, column=1, pady=3, sticky="w")
        ttk.Label(f, text="Pad").grid(row=1, column=0, sticky="w")
        pr = ttk.Frame(f)
        pr.grid(row=1, column=1, sticky="w")
        ttk.Entry(pr, textvariable=pt, width=40).pack(side="left")

        def browse():
            p = filedialog.askdirectory(parent=d, initialdir=pt.get() or None)
            if p:
                pt.set(os.path.normpath(p))
                if not nm.get().strip():
                    nm.set(os.path.normpath(p))

        ttk.Button(pr, text="Bladeren…", command=browse).pack(side="left", padx=4)

        def ok():
            new = {"name": nm.get().strip(), "path": pt.get().strip().strip('"')}
            with inr.lock:
                others = [x for x in inr.data["folders"] if not cur or x["name"] != cur["name"]]
                err = validate_folder(new, others)
                if err:
                    messagebox.showwarning(APP_NAME, err, parent=d)
                    return
                if not os.path.isdir(new["path"]) and not messagebox.askyesno(APP_NAME, f"{new['path']} bestaat (nu) niet. Toch opslaan?", parent=d):
                    return
                if cur:
                    inr.data["folders"][inr.data["folders"].index(cur)] = new
                else:
                    inr.data["folders"].append(new)
            d.destroy()
            self._changed(f"Map {new['name']} {'gewijzigd' if cur else 'toegevoegd'}")

        b = ttk.Frame(f)
        b.grid(row=2, column=0, columnspan=2, sticky="e", pady=(10, 0))
        ttk.Button(b, text="Opslaan", command=ok).pack(side="left")
        ttk.Button(b, text="Annuleren", command=d.destroy).pack(side="left", padx=4)
        d.grab_set()

    def del_folder(self):
        n = self._sel(self.fo_tv)
        if n and messagebox.askyesno(APP_NAME, f"Map \"{n}\" verwijderen?\n\nDe map zelf blijft bestaan; taken in AudioShare die hem gebruiken, werken dan niet meer.", parent=self.win.root):
            inr = self.e.inrichting
            with inr.lock:
                inr.data["folders"] = [f for f in inr.data["folders"] if f["name"] != n]
            self._changed(f"Map {n} verwijderd")

    # UDP en opnames --------------------------------------------------------------
    def save_udp(self):
        v = {k: x.get().strip() for k, x in self.udp_vars.items()}
        try:
            port = int(v["port"])
            ds, dt = int(v["delay_start_ms"] or 0), int(v["delay_stop_ms"] or 0)
        except ValueError:
            messagebox.showwarning(APP_NAME, "Poort en vertraging moeten getallen zijn.", parent=self.win.root)
            return
        if not 1024 <= port <= 65535 or not 0 <= ds <= 300000 or not 0 <= dt <= 300000:
            messagebox.showwarning(APP_NAME, "Poort 1024–65535; vertraging 0–300000 ms.", parent=self.win.root)
            return
        allowed = [a.strip() for a in v["allowed"].replace(";", ",").split(",") if a.strip()] or ["127.0.0.1"]
        from .udp import sender_allowed

        bad = [a for a in allowed if a != "*" and not sender_allowed("127.0.0.1", [a]) and not _valid_net(a)]
        if bad:
            messagebox.showwarning(APP_NAME, f"Geen geldig adres of netwerk: {', '.join(bad)}\n\nVoorbeelden: 192.168.1.20, 192.168.1.*, 192.168.1.0/24, *", parent=self.win.root)
            return
        inr = self.e.inrichting
        with inr.lock:
            inr.data["udp"].update(enabled=self.udp_on.get(), port=port, allowed=allowed, key=v["key"], delay_start_ms=ds, delay_stop_ms=dt)
        self._changed(f"UDP: poort {port}, afzenders {', '.join(allowed)}, vertraging {ds}/{dt} ms")
        if self.e.recordings:
            messagebox.showinfo(APP_NAME, "Opgeslagen. Er loopt een opname: de UDP-poort wordt pas na de opname opnieuw geopend.", parent=self.win.root)
            return
        self.e.udp.restart()

    def browse_rec(self):
        p = filedialog.askdirectory(parent=self.win.root, initialdir=self.rec_dir.get() or None)
        if p:
            self.rec_dir.set(os.path.normpath(p))

    def save_rec(self):
        try:
            days, sil = int(self.cleanup.get() or 0), int(self.silence.get() or 60)
        except ValueError:
            messagebox.showwarning(APP_NAME, "Dagen en seconden moeten getallen zijn.", parent=self.win.root)
            return
        path = self.rec_dir.get().strip().strip('"')
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
        except OSError as ex:
            messagebox.showerror(APP_NAME, f"Kan de opnamemap niet maken: {ex}", parent=self.win.root)
            return
        inr = self.e.inrichting
        with inr.lock:
            inr.data.update(rec_dir=path, cleanup_days=max(0, days), silence_secs=max(5, sil))
        self._changed(f"Opnamemap {path}, opruimen na {days or 'nooit'} dagen")


def _valid_net(a: str) -> bool:
    import ipaddress

    if a.endswith(".*"):
        parts = a[:-2].split(".")
        if not 1 <= len(parts) <= 3:
            return False
        a = ".".join(parts + ["0"] * (4 - len(parts))) + f"/{8 * len(parts)}"
    try:
        ipaddress.ip_network(a, strict=False)
        return True
    except ValueError:
        return False


def short_api(api: str) -> str:
    return {"Windows WASAPI": "WASAPI", "Windows WDM-KS": "WDM-KS", "Windows DirectSound": "DirectSound"}.get(api, api)


class InputDialog:
    def __init__(self, tab: InrichtenTab, cur):
        self.tab, self.cur = tab, cur
        root = tab.win.root
        d = self.d = tk.Toplevel(root)
        d.title("Ingang" if cur else "Nieuwe ingang")
        d.transient(root)
        d.resizable(False, False)
        f = ttk.Frame(d, padding=14)
        f.pack()
        try:
            from .recorder import list_devices

            self.devices = list_devices()
            err = ""
        except Exception as ex:
            self.devices, err = [], f"Geluidsapparaten niet op te vragen: {ex}"
        self.name = tk.StringVar(value=cur["name"] if cur else "")
        self.dev = tk.StringVar()
        self.ch = tk.StringVar()
        self.rate = tk.StringVar(value=str(cur["samplerate"]) if cur else "48000")
        labels = [f"{n}  ·  {short_api(a)}  ·  {c} kan." for n, a, c, _ in self.devices]
        if cur:
            lbl = next((l for l, x in zip(labels, self.devices) if x[0] == cur["device"] and x[1] == cur.get("hostapi")), None)
            if not lbl:
                lbl = f"{cur['device']}  ·  {short_api(cur.get('hostapi', ''))}  ·  niet gevonden"
                labels.insert(0, lbl)
                self.devices.insert(0, (cur["device"], cur.get("hostapi", ""), max(cur["channels"]), cur["samplerate"]))
            self.dev.set(lbl)
        ttk.Label(f, text="Naam (zoals AudioShare hem ziet)").grid(row=0, column=0, sticky="w")
        ttk.Entry(f, textvariable=self.name, width=44).grid(row=0, column=1, sticky="w", pady=3)
        ttk.Label(f, text="Geluidsapparaat").grid(row=1, column=0, sticky="w")
        self.dev_cb = ttk.Combobox(f, textvariable=self.dev, values=labels, state="readonly", width=72)
        self.dev_cb.grid(row=1, column=1, sticky="w", pady=3)
        self.dev_cb.bind("<<ComboboxSelected>>", lambda _e: self._channels())
        ttk.Label(f, text="Kanalen").grid(row=2, column=0, sticky="w")
        self.ch_cb = ttk.Combobox(f, textvariable=self.ch, state="readonly", width=20)
        self.ch_cb.grid(row=2, column=1, sticky="w", pady=3)
        ttk.Label(f, text="Samplerate").grid(row=3, column=0, sticky="w")
        ttk.Combobox(f, textvariable=self.rate, values=["48000", "44100"], state="readonly", width=10).grid(row=3, column=1, sticky="w", pady=3)
        ttk.Label(f, foreground=GREY, wraplength=620, justify="left",
                  text="Dante: kies de Dante Virtual Soundcard via 'Windows WASAPI' (niet WDM-KS) en het kanalenpaar waarop het programma binnenkomt. "
                       "Bij 'DVS Receive 3-4' zijn kanaal 1-2 de Dante-kanalen 3 en 4. De samplerate volgt het Dante-netwerk, meestal 48 kHz." + (f"\n{err}" if err else "")).grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
        b = ttk.Frame(f)
        b.grid(row=5, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(b, text="Opslaan", command=self.ok).pack(side="left")
        ttk.Button(b, text="Annuleren", command=d.destroy).pack(side="left", padx=4)
        self._channels()
        if cur:
            self.ch.set(self._ch_label(cur["channels"]))
        d.grab_set()

    def _device(self):
        labels = list(self.dev_cb["values"])
        try:
            return self.devices[labels.index(self.dev.get())]
        except ValueError:
            return None

    @staticmethod
    def _ch_label(chs):
        return f"{chs[0]}-{chs[1]} (stereo)" if len(chs) == 2 else f"{chs[0]} (mono)"

    def _channels(self):
        dev = self._device()
        n = dev[2] if dev else 2
        opts = [self._ch_label([i, i + 1]) for i in range(1, n, 2)] + [self._ch_label([i]) for i in range(1, n + 1)]
        self.ch_cb.configure(values=opts)
        if self.ch.get() not in opts and opts:
            self.ch.set(opts[0])

    def ok(self):
        dev = self._device()
        chs = [int(x) for x in self.ch.get().split(" ")[0].split("-")] if self.ch.get() else []
        new = {"name": self.name.get().strip(), "device": dev[0] if dev else "", "hostapi": dev[1] if dev else "", "channels": chs, "samplerate": int(self.rate.get())}
        err = self.tab.save_input(new, self.cur["name"] if self.cur else None)
        if err:
            messagebox.showwarning(APP_NAME, err, parent=self.d)
            return
        self.d.destroy()
