#!/usr/bin/env python3
"""
takeout_gui.py - the window for takeout.py.

    python takeout_gui.py

Choose your Takeout, choose what happens to the originals, press Check, press
Start. All the work is done by takeout.py; this only shows it. Standard library
only (tkinter comes with Python; on Debian/Ubuntu: sudo apt install python3-tk).
"""
import os
import queue
import re
import signal
import subprocess
import sys
import threading

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError:
    sys.exit("This window needs tkinter (Debian/Ubuntu: sudo apt install python3-tk).\n"
             "Or use the command instead: python takeout.py")

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fix_takeout_dates as ftd  # noqa: E402

BG, INK, SOFT, LINE = "#ffffff", "#1c2430", "#5b6675", "#d5dbe3"
BLUE, BLUE_DARK, GREY, RED, GREEN = "#1f6feb", "#1858c4", "#a9b4c2", "#b42318", "#137333"
FONT = "Segoe UI" if os.name == "nt" else "Helvetica"
PROGRESS = re.compile(r"^\s+(\S.*?)\s+(\d+)%\s+(.*\S)")
KEEP = "Keep the originals and make a duplicate with correct dates"
REPLACE = "Delete the wrong-date ones and keep only the correct-date photos"


class App:
    def __init__(self, win, path=""):
        self.win, self.proc, self.lines, self.log = win, None, queue.Queue(), []
        self.stopping, self.result, self.mode, self.any_photos = False, "", None, False
        win.title("Takeout Date Fixer")
        win.configure(bg=BG)
        style = ttk.Style(win)
        style.configure("Pick.TRadiobutton", background=BG, foreground=INK, font=(FONT, 11))
        style.map("Pick.TRadiobutton", background=[("active", BG)], foreground=[("disabled", GREY)])
        self.path, self.choice = tk.StringVar(value=path), tk.StringVar(value="keep")

        box = tk.Frame(win, bg=BG, padx=28, pady=22)
        box.pack(fill="both", expand=True)
        self.text(box, "Fix the dates of your Google Photos Takeout", 17, bold=True).pack(anchor="w")
        found = ftd.find_exiftool()
        if not found:
            hint = {"nt": "winget install OliverBetz.ExifTool"}.get(
                os.name, "brew install exiftool" if sys.platform == "darwin"
                else "sudo apt install libimage-exiftool-perl")
            self.text(box, "ExifTool is missing, so the date INSIDE the photos can't be fixed. Close this "
                           f"window, run this in a terminal, then open it again:\n{hint}",
                      10, RED, wrap=True).pack(anchor="w", fill="x", pady=(8, 0))

        self.text(box, "1.  Where is your Takeout?", 12, bold=True).pack(anchor="w", pady=(18, 6))
        row = tk.Frame(box, bg=BG)
        row.pack(fill="x")
        edge = tk.Frame(row, bg="#ffffff", highlightthickness=1, highlightbackground="#8b97a6", padx=8)
        edge.pack(side="left", fill="both", expand=True)
        self.entry = tk.Entry(edge, textvariable=self.path, font=(FONT, 11), fg=INK, relief="flat", bd=0,
                              disabledbackground="#ffffff")
        self.entry.pack(fill="both", expand=True)
        self.pick = [self.button(row, "Folder…", self.choose_folder), self.button(row, "Zip file…", self.choose_file)]
        for b in self.pick:
            b.pack(side="left", padx=(8, 0))

        self.text(box, "2.  What should happen to the originals?", 12, bold=True).pack(anchor="w", pady=(18, 4))
        self.radios = []
        for value, title, note in (
                ("keep", KEEP, "Needs double the space. Your folder stays exactly as it is."),
                ("replace", REPLACE, "Needs no extra space. The dates are corrected in the photos you have, "
                                     "so the wrong dates can't be brought back.")):
            r = ttk.Radiobutton(box, text=title, value=value, variable=self.choice, style="Pick.TRadiobutton")
            r.pack(anchor="w", fill="x", pady=(4, 0))
            self.radios.append(r)
            self.text(box, note, 10, SOFT, wrap=True).pack(anchor="w", fill="x", padx=(26, 0))

        row = tk.Frame(box, bg=BG)
        row.pack(fill="x", pady=(18, 0))
        self.main = self.button(row, "Check", self.check, primary=True)
        self.main.pack(side="left")
        self.stop_btn = self.button(row, "Stop", self.stop)
        self.open_btn = self.button(row, "Open my photos", self.open_result)
        self.details = self.button(row, "Show details", self.toggle)
        self.details.pack(side="right")

        self.status = self.text(box, "Check looks at your Takeout and changes nothing.", 11, wrap=True)
        self.status.pack(anchor="w", fill="x", pady=(14, 6))
        self.bar = ttk.Progressbar(box, maximum=100)
        self.bar.pack(fill="x")
        frame = tk.Frame(box, bg=LINE, padx=1, pady=1)
        frame.pack(fill="both", expand=True, pady=(12, 0))
        scroll = ttk.Scrollbar(frame)
        scroll.pack(side="right", fill="y")
        self.out = tk.Text(frame, height=9, font=(FONT, 10), fg=INK, bg="#f7f9fb", relief="flat", padx=12,
                           pady=8, wrap="word", state="disabled", yscrollcommand=scroll.set)
        self.out.pack(side="left", fill="both", expand=True)
        scroll.config(command=self.out.yview)
        self.summary, self.show_log = "", False

        self.path.trace_add("write", self.reset)
        self.choice.trace_add("write", self.reset)
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.out.bind("<Destroy>", lambda e: win.after_cancel(self.timer))
        win.update_idletasks()                    # fits any display scaling
        k = win.winfo_fpixels("1i") / 96
        room_w, room_h = win.winfo_screenwidth(), win.winfo_screenheight() - int(80 * k)
        w = min(int(700 * k), room_w)
        win.geometry(f"{w}x{min(int(690 * k), room_h)}")
        win.minsize(min(int(560 * k), room_w), min(int(560 * k), room_h))
        self.tick()

    # -------------------------------------------------------------- widgets
    def text(self, parent, s, size, color=INK, bold=False, wrap=False):
        w = tk.Label(parent, text=s, bg=BG, fg=color, justify="left", anchor="w",
                     font=(FONT, size, "bold" if bold else "normal"))
        if wrap:
            w.bind("<Configure>", lambda e: w.config(wraplength=max(100, e.width - 4)))
        return w

    def button(self, parent, s, command, primary=False):
        c = dict(bg=BLUE, fg="#ffffff", activebackground=BLUE_DARK, activeforeground="#ffffff") if primary \
            else dict(bg="#eef1f5", fg=INK, activebackground=LINE)
        return tk.Button(parent, text=s, command=command, relief="flat", bd=0, padx=16, pady=6,
                         font=(FONT, 11 if primary else 10, "bold" if primary else "normal"),
                         disabledforeground="#ffffff" if primary else GREY, **c)

    def say(self, s, color=INK):
        self.status.config(text=s, fg=color)

    def refresh(self):
        self.out.config(state="normal")
        self.out.delete("1.0", "end")
        self.out.insert("1.0", "\n".join(self.log) if self.show_log else self.summary)
        self.out.config(state="disabled")
        if self.show_log:
            self.out.see("end")

    def toggle(self):
        self.show_log = not self.show_log
        self.details.config(text="Hide details" if self.show_log else "Show details")
        self.refresh()

    def primary(self, s, command, on=True):
        self.main.config(text=s, command=command, state="normal" if on else "disabled",
                         bg=BLUE if on else GREY)

    def reset(self, *_):
        if self.proc:
            return
        self.primary("Check", self.check)
        self.open_btn.pack_forget()
        self.bar.config(value=0)
        self.summary = ""
        self.say("Check looks at your Takeout and changes nothing.")
        self.refresh()

    def lock(self, busy):
        for w in [self.entry, *self.pick, *self.radios]:
            w.config(state="disabled" if busy else "normal")
        if busy:
            self.open_btn.pack_forget()
            self.stop_btn.pack(side="left", padx=(8, 0))
        else:
            self.stop_btn.pack_forget()

    def choose_folder(self):
        p = filedialog.askdirectory(title="Choose the folder your Takeout is in", mustexist=True)
        if p:
            self.path.set(os.path.normpath(p))

    def choose_file(self):
        p = filedialog.askopenfilename(title="Choose one of the Takeout files",
                                       filetypes=[("Takeout archives", "*.zip *.tgz *.tar *.gz")])
        if p:
            self.path.set(os.path.normpath(p))

    # ----------------------------------------------------------------- work
    def check_any(self):
        self.any_photos = True
        self.launch("check", ["--dry-run"], "Reading the dates inside the photos…")

    def check(self):
        self.any_photos = False
        if not self.path.get().strip():
            self.say("Choose your Takeout folder first.", RED)
            return
        self.launch("check", ["--dry-run"], "Looking at your Takeout…")

    def start(self):
        if self.choice.get() == "replace" and not messagebox.askokcancel(
                "Correct the photos themselves?",
                "No duplicate is made. The dates are corrected in the photos in your folder and the "
                "wrong dates are gone for good.\n\nZip files you downloaded are not deleted.",
                icon="warning", default="cancel", parent=self.win):
            return
        self.launch("start", ["--yes"], "Starting…")

    def launch(self, mode, args, message):
        self.mode, self.stopping, self.log, self.result = mode, False, [], ""
        if mode == "check":
            self.summary = ""
        cmd = [sys.executable, "-u", os.path.join(HERE, "takeout.py"), self.path.get().strip().strip('"'), *args]
        if self.choice.get() == "keep":
            cmd.append("--keep-original")
        if self.any_photos:
            cmd.append("--any-photos")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", TAKEOUT_GUI="1")
        how = dict(creationflags=subprocess.CREATE_NO_WINDOW) if os.name == "nt" else dict(start_new_session=True)
        self.lock(True)
        self.primary("Checking…" if mode == "check" else "Working…", self.check, on=False)
        self.say(message)
        self.bar.config(mode="indeterminate", value=0)
        self.bar.start(40)
        self.refresh()
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, env=env, encoding="utf-8", errors="replace", **how)
        threading.Thread(target=self.read, args=(self.proc,), daemon=True).start()

    def read(self, proc):
        with proc.stdout:
            for line in proc.stdout:
                self.lines.put(line.rstrip())
        self.lines.put(proc.wait())

    def tick(self):
        new = False
        try:
            while True:
                item = self.lines.get_nowait()
                if isinstance(item, int):
                    self.finished(item)
                else:
                    new = True
                    self.line(item)
        except queue.Empty:
            pass
        if new and self.show_log:
            self.refresh()
        self.timer = self.win.after(100, self.tick)

    def line(self, s):
        m = PROGRESS.match(s)
        if m:
            self.bar.stop()
            self.bar.config(mode="determinate", value=int(m.group(2)))
            self.say(f"{m.group(1)}…  {m.group(2)}%,  {m.group(3)}")
            return
        self.log.append(s)
        if s.startswith("Your photos: "):
            self.result = s[len("Your photos: "):]
        elif " done in " in s and s.startswith("  "):
            self.bar.config(mode="indeterminate")
            self.bar.start(40)
            self.say("Working…")

    def finished(self, code):
        self.proc = None
        self.bar.stop()
        self.bar.config(mode="determinate", value=0)
        self.lock(False)
        self.primary("Check", self.check)
        if self.stopping:
            self.say("Stopped. Press Check and Start to begin again.", RED)
            self.summary = ("Your originals are unchanged." if self.choice.get() == "keep" else
                            "Photos already corrected stay corrected. The rest is as before.")
        elif any(x.startswith("Nothing left to fix") for x in self.log):
            self.say("Nothing left to fix.", GREEN)
            self.summary = "These photos were already corrected by an earlier run."
        elif any("add --any-photos" in x for x in self.log):
            self.say("There are photos here, but no Google Photos JSON files.")
            self.summary = ("Maybe they come from Google Drive, or the JSON files were removed.\n\n"
                            "Their dates can still be corrected with the date inside each photo, or else the "
                            "one in its name. Only do this if the folder holds just your photos.")
            self.primary("Use these photos", self.check_any)
        elif code or (self.mode == "start" and not self.result):
            self.say("That didn't work. Nothing more was changed.", RED)
            first = next((i for i, x in enumerate(self.log) if x.startswith(("! ", "Traceback"))), 0)
            self.summary = "\n".join(self.log[first:]).lstrip("! ")
        elif self.mode == "check":
            self.say("Ready. This is what will happen:", GREEN)
            self.summary = self.plan()
            self.primary("Start", self.start)
        else:
            self.bar.config(value=100)
            done = next(x for x in self.log if x.startswith("=== Done: ")).strip("= ")
            self.say(done, GREEN)
            at = next(i for i, x in enumerate(self.log) if x.startswith("=== Done: "))
            self.summary = "\n".join(self.log[at + 1:]).strip()
            if self.choice.get() == "keep":
                self.summary += "\nYour originals are unchanged."
            self.open_btn.pack(side="left", padx=(8, 0))
        self.refresh()

    def plan(self):
        log = self.log
        if "=== What will happen ===" in log:
            keep = log[log.index("=== What will happen ===") + 1:]
            if any("looks INCOMPLETE" in x for x in log):
                keep.append("\nCareful: part of your export seems to be missing. Put all parts (-001, -002, …) "
                            "in the same folder first if you have them.")
        else:                                     # archives: the rest is known after unpacking
            at = next((i for i, x in enumerate(log) if x.startswith("Found ")), 0)
            keep = log[at:] + ["Then the dates are fixed in the unpacked photos.",
                               "Your archives are the originals and are not changed or deleted."]
        return "\n".join(x.strip() if x.startswith("  ") else x for x in keep
                         if x and not x.startswith("(dry run"))

    def stop(self):
        if self.proc and messagebox.askyesno("Stop?", "Stop now? You can start again later.", parent=self.win):
            self.kill()

    def kill(self):
        proc = self.proc
        if not proc or proc.poll() is not None:
            return
        self.stopping = True
        if os.name == "nt":                       # takeout.py and the ExifTools it started
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGTERM)

    def close(self):
        if self.proc:
            if not messagebox.askyesno("Close?", "It is still working. Stop and close?", parent=self.win):
                return
            self.kill()
        self.win.destroy()

    def open_result(self):
        if os.name == "nt":
            os.startfile(self.result)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", self.result])


def main():
    if os.name == "nt":                           # sharp text on scaled screens
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    try:
        win = tk.Tk()
    except tk.TclError as e:
        sys.exit(f"Can't open a window here ({e}). Use the command instead: python takeout.py")
    App(win, " ".join(sys.argv[1:]))
    print("Takeout Date Fixer is open in its own window. Close the window to come back here.")
    win.mainloop()


if __name__ == "__main__":
    main()
