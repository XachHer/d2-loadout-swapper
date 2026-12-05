"""
D2 Loadout Swapper
Setup:  pip install pynput
Run:    python d2_loadout_swapper.pyw   (run as admin if the game ignores inputs)
Tip:    play in Borderless Windowed so alt-tabbing for calibration is easy.

Swap = press inventory key (F1) -> press loadouts key (Left) -> click loadout -> press close key (F1)
"""
import json, os, threading, time, copy
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog
from pynput import keyboard, mouse

# make mouse coords real pixels even with Windows display scaling
try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "loadout_config.json")
CAL_WAIT = 3      # seconds to get your mouse in place when calibrating/testing
MAX_LOADOUTS = 12

DEFAULT_PROFILE = {
    "resolution": [1920, 1080],
    "inventory_key": "f1",
    "loadouts_key": "left",
    "close_key": "f1",
    "delays": {"key_hold": 0.05, "menu_open": 0.6, "move": 0.08,
               "click_hold": 0.05, "after_click": 0.4, "after_equip": 0.4},
    # each loadout's spot saved as a fraction of the screen, so it scales with resolution
    "layout": {"slots": {}},
    "binds": [],
}
DELAY_LABELS = [("key_hold", "Key hold"), ("menu_open", "Wait after opening menu"),
                ("move", "Wait after mouse move"), ("click_hold", "Click hold"),
                ("after_click", "Wait after pressing Left"), ("after_equip", "Wait after picking loadout")]
RES_PRESETS = ["1280x720", "1600x900", "1920x1080", "2560x1080", "2560x1440", "3440x1440", "3840x2160"]
MODS = {"ctrl": "ctrl", "ctrl_l": "ctrl", "ctrl_r": "ctrl", "alt": "alt", "alt_l": "alt",
        "alt_r": "alt", "alt_gr": "alt", "shift": "shift", "shift_l": "shift", "shift_r": "shift"}


def fill_defaults(p):
    for k, v in DEFAULT_PROFILE.items():
        if k not in p:
            p[k] = copy.deepcopy(v)
        elif isinstance(v, dict):
            for k2, v2 in v.items():
                p[k].setdefault(k2, copy.deepcopy(v2))
    return p


def to_key(s):
    s = s.strip().lower()
    if hasattr(keyboard.Key, s):
        return getattr(keyboard.Key, s)
    if len(s) == 1:
        return s
    raise ValueError(f"Unknown key: '{s}'")


def to_hotkey(s):
    """'ctrl+1' -> '<ctrl>+1' (pynput format)"""
    parts = [x.strip().lower() for x in s.split("+") if x.strip()]
    hk = "+".join(x if len(x) == 1 or x.startswith("<") else f"<{x}>" for x in parts)
    keyboard.HotKey.parse(hk)  # throws if bad
    return hk


def key_name(k):
    """turn a pynput key into a name like 'f5', 'a', '1', 'ctrl_l'"""
    if isinstance(k, keyboard.Key):
        return k.name
    vk = getattr(k, "vk", None)
    if vk is not None and (48 <= vk <= 57 or 65 <= vk <= 90):  # top-row numbers + letters
        return chr(vk).lower()
    if k.char and k.char.isprintable():
        return k.char.lower()
    return f"<{vk}>" if vk is not None else None


class App:
    def __init__(self, root):
        self.root = root
        root.title("D2 Loadout Swapper")
        self.kb, self.ms = keyboard.Controller(), mouse.Controller()
        self.listener = None
        self.capturing = False
        self.busy = threading.Lock()
        self.data = self.load()
        self.cur = self.data.get("last") if self.data.get("last") in self.data["profiles"] else next(iter(self.data["profiles"]))
        self.build()
        self.push()

    # ---------- config ----------
    def load(self):
        try:
            with open(CONFIG) as f:
                d = json.load(f)
            if d.get("profiles"):
                for p in d["profiles"].values():
                    fill_defaults(p)
                return d
        except Exception:
            pass
        return {"last": "Default", "profiles": {"Default": copy.deepcopy(DEFAULT_PROFILE)}}

    def save(self):
        self.data["last"] = self.cur
        with open(CONFIG, "w") as f:
            json.dump(self.data, f, indent=2)

    @property
    def prof(self):
        return self.data["profiles"][self.cur]

    # ---------- UI ----------
    def build(self):
        pad = {"padx": 6, "pady": 3}
        top = ttk.Frame(self.root); top.pack(fill="x", **pad)
        ttk.Label(top, text="Profile:").pack(side="left")
        self.profile_box = ttk.Combobox(top, state="readonly", width=20)
        self.profile_box.pack(side="left", padx=4)
        self.profile_box.bind("<<ComboboxSelected>>", self.switch_profile)
        ttk.Button(top, text="New", command=self.new_profile).pack(side="left")
        ttk.Button(top, text="Delete", command=self.delete_profile).pack(side="left", padx=4)

        # screen + keys
        sf = ttk.LabelFrame(self.root, text="Screen & keys"); sf.pack(fill="x", **pad)
        ttk.Label(sf, text="Resolution:").grid(row=0, column=0, sticky="w")
        self.res_box = ttk.Combobox(sf, values=RES_PRESETS, width=11)
        self.res_box.grid(row=0, column=1, sticky="w")
        ttk.Label(sf, text="(type WxH for custom)").grid(row=0, column=2, sticky="w", padx=4)
        self.key_entries = {}
        for i, (k, label) in enumerate([("inventory_key", "Open inventory key:"),
                                        ("loadouts_key", "Open loadouts key:"),
                                        ("close_key", "Close menu key:")]):
            ttk.Label(sf, text=label).grid(row=i + 1, column=0, sticky="w")
            e = ttk.Entry(sf, width=10); e.grid(row=i + 1, column=1, sticky="w")
            self.key_entries[k] = e

        # delays
        df = ttk.LabelFrame(self.root, text="Delays (seconds)"); df.pack(fill="x", **pad)
        self.delay_entries = {}
        for i, (k, label) in enumerate(DELAY_LABELS):
            ttk.Label(df, text=label + ":").grid(row=i // 2, column=(i % 2) * 2, sticky="w", padx=2)
            e = ttk.Entry(df, width=7); e.grid(row=i // 2, column=(i % 2) * 2 + 1, sticky="w", padx=2)
            self.delay_entries[k] = e

        # hotkeys
        hf = ttk.LabelFrame(self.root, text="Hotkeys"); hf.pack(fill="both", expand=True, **pad)
        self.tree = ttk.Treeview(hf, columns=("hk", "lo"), show="headings", height=6)
        self.tree.heading("hk", text="Hotkey"); self.tree.heading("lo", text="Loadout #")
        self.tree.column("hk", width=140); self.tree.column("lo", width=80, anchor="center")
        self.tree.pack(fill="both", expand=True)
        row = ttk.Frame(hf); row.pack(fill="x", pady=3)
        ttk.Label(row, text="Loadout:").pack(side="left")
        self.lo_spin = ttk.Spinbox(row, from_=1, to=MAX_LOADOUTS, width=4); self.lo_spin.set(1)
        self.lo_spin.pack(side="left", padx=3)
        ttk.Button(row, text="Add hotkey", command=self.add_bind).pack(side="left")
        ttk.Button(row, text="Change hotkey", command=self.change_bind).pack(side="left", padx=3)
        ttk.Button(row, text="Remove", command=self.remove_bind).pack(side="left")

        # calibration
        cf = ttk.LabelFrame(self.root, text=f"Calibrate (click, then hover the loadout in game within {CAL_WAIT}s)")
        cf.pack(fill="x", **pad)
        crow = ttk.Frame(cf); crow.pack(fill="x", pady=2)
        ttk.Label(crow, text="Loadout #").pack(side="left")
        self.cal_spin = ttk.Spinbox(crow, from_=1, to=MAX_LOADOUTS, width=4); self.cal_spin.set(1)
        self.cal_spin.pack(side="left", padx=3)
        ttk.Button(crow, text="Calibrate", command=self.start_calibrate).pack(side="left")
        ttk.Button(crow, text="Test", command=self.test).pack(side="left", padx=3)
        self.cal_label = ttk.Label(cf, text=""); self.cal_label.pack(anchor="w")

        # bottom
        bot = ttk.Frame(self.root); bot.pack(fill="x", **pad)
        ttk.Button(bot, text="Save", command=self.save_clicked).pack(side="left")
        self.start_btn = ttk.Button(bot, text="Start", command=self.toggle)
        self.start_btn.pack(side="left", padx=4)
        self.status_lbl = ttk.Label(bot, text="Stopped"); self.status_lbl.pack(side="left", padx=6)

    def status(self, msg):
        self.root.after(0, lambda: self.status_lbl.config(text=msg))

    def refresh_cal(self):
        done = sorted(self.prof["layout"]["slots"], key=int)
        self.cal_label.config(text="Calibrated loadouts: " + (", ".join(done) if done else "none yet"))

    def push(self):
        """profile -> widgets"""
        p = self.prof
        self.profile_box["values"] = list(self.data["profiles"].keys())
        self.profile_box.set(self.cur)
        self.res_box.set(f"{p['resolution'][0]}x{p['resolution'][1]}")
        for k, e in self.key_entries.items():
            e.delete(0, "end"); e.insert(0, p[k])
        for k, e in self.delay_entries.items():
            e.delete(0, "end"); e.insert(0, str(p["delays"][k]))
        self.tree.delete(*self.tree.get_children())
        for b in p["binds"]:
            self.tree.insert("", "end", values=(b["hotkey"], b["loadout"]))
        self.refresh_cal()

    def pull(self):
        """widgets -> profile; returns False if something's invalid"""
        p = self.prof
        try:
            w, h = self.res_box.get().lower().replace(" ", "").split("x")
            p["resolution"] = [int(w), int(h)]
            for k, e in self.delay_entries.items():
                p["delays"][k] = max(0.0, float(e.get()))
            for k, e in self.key_entries.items():
                to_key(e.get())
                p[k] = e.get().strip().lower()
        except Exception as ex:
            messagebox.showerror("Oops", f"Check your settings:\n{ex}")
            return False
        p["binds"] = [{"hotkey": str(v[0]), "loadout": int(v[1])}
                      for v in (self.tree.item(i, "values") for i in self.tree.get_children())]
        return True

    # ---------- profiles ----------
    def switch_profile(self, _=None):
        if self.listener:
            self.toggle()
        self.pull()
        self.cur = self.profile_box.get()
        self.save(); self.push()

    def new_profile(self):
        name = simpledialog.askstring("New profile", "Profile name:", parent=self.root)
        if not name or name in self.data["profiles"]:
            return
        self.pull()
        self.data["profiles"][name] = copy.deepcopy(self.prof)  # copies current settings
        self.cur = name
        self.save(); self.push()

    def delete_profile(self):
        if len(self.data["profiles"]) == 1:
            return messagebox.showinfo("Nope", "You need at least one profile.")
        if messagebox.askyesno("Delete", f"Delete profile '{self.cur}'?"):
            del self.data["profiles"][self.cur]
            self.cur = next(iter(self.data["profiles"]))
            self.save(); self.push()

    # ---------- hotkey capture ----------
    def capture_hotkey(self, done):
        """waits for you to press a combo like ctrl+1, then calls done('ctrl+1')"""
        if self.capturing:
            return
        was_running = bool(self.listener)
        if was_running:
            self.toggle()
        self.capturing = True
        mods = set()
        self.status("Press your hotkey now... (Esc to cancel)")

        def finish(combo):
            self.capturing = False
            def ui():
                if combo:
                    done(combo)
                    self.status(f"Hotkey set: {combo}")
                else:
                    self.status("Cancelled")
                if was_running:
                    self.toggle()
            self.root.after(0, ui)

        def on_press(k):
            n = key_name(k)
            if n in MODS:
                mods.add(MODS[n]); return
            if n == "esc":
                finish(None); return False
            if n is None:
                return
            combo = "+".join([m for m in ("ctrl", "alt", "shift") if m in mods] + [n])
            try:
                to_hotkey(combo)
            except Exception:
                return  # key pynput can't bind, keep waiting
            finish(combo); return False

        def on_release(k):
            n = key_name(k)
            if n in MODS:
                mods.discard(MODS[n])

        keyboard.Listener(on_press=on_press, on_release=on_release).start()

    def hotkey_taken(self, combo, skip=None):
        for i in self.tree.get_children():
            if i != skip and self.tree.item(i, "values")[0] == combo:
                messagebox.showinfo("Taken", f"{combo} is already used.")
                return True
        return False

    def add_bind(self):
        n = int(self.lo_spin.get())
        def done(combo):
            if not self.hotkey_taken(combo):
                self.tree.insert("", "end", values=(combo, n))
                self.pull(); self.save()
        self.capture_hotkey(done)

    def change_bind(self):
        sel = self.tree.selection()
        if not sel:
            return messagebox.showinfo("Pick one", "Select a hotkey in the list first.")
        item = sel[0]
        def done(combo):
            if not self.hotkey_taken(combo, skip=item):
                self.tree.item(item, values=(combo, self.tree.item(item, "values")[1]))
                self.pull(); self.save()
        self.capture_hotkey(done)

    def remove_bind(self):
        for i in self.tree.selection():
            self.tree.delete(i)
        self.pull(); self.save()

    def save_clicked(self):
        if self.pull():
            self.save(); self.status("Saved")

    # ---------- calibration / test ----------
    def start_calibrate(self):
        if not self.pull():
            return
        n = int(self.cal_spin.get())
        self.countdown(CAL_WAIT, lambda: self.grab(n))

    def countdown(self, n, done):
        if n > 0:
            self.status(f"Get your mouse in place... {n}")
            self.root.after(1000, lambda: self.countdown(n - 1, done))
        else:
            done()

    def grab(self, n):
        x, y = self.ms.position
        w, h = self.prof["resolution"]
        self.prof["layout"]["slots"][str(n)] = [x / w, y / h]
        self.save(); self.refresh_cal()
        self.status(f"Loadout {n} saved at ({x}, {y})")

    def test(self):
        if not self.pull():
            return
        n = int(self.cal_spin.get())
        self.countdown(CAL_WAIT, lambda: threading.Thread(target=self.run_loadout, args=(n,), daemon=True).start())

    # ---------- the actual macro ----------
    def tap(self, key, d):
        k = to_key(key)
        self.kb.press(k); time.sleep(d["key_hold"]); self.kb.release(k)

    def click(self, x, y, d):
        self.ms.position = (int(x), int(y))
        self.ms.move(1, 0); self.ms.move(-1, 0)  # tiny wiggle so the game registers the hover
        time.sleep(d["move"])
        self.ms.press(mouse.Button.left); time.sleep(d["click_hold"]); self.ms.release(mouse.Button.left)

    def run_loadout(self, n):
        if not self.busy.acquire(blocking=False):
            return  # already swapping
        try:
            p = copy.deepcopy(self.prof); d = p["delays"]
            spot = p["layout"]["slots"].get(str(n))
            if not spot:
                return self.status(f"Loadout {n} isn't calibrated yet")
            w, h = p["resolution"]
            self.status(f"Equipping loadout {n}...")
            self.tap(p["inventory_key"], d); time.sleep(d["menu_open"])
            self.tap(p["loadouts_key"], d); time.sleep(d["after_click"])
            self.click(spot[0] * w, spot[1] * h, d); time.sleep(d["after_equip"])
            self.tap(p["close_key"], d)
            self.status(f"Loadout {n} done" + (" (listening)" if self.listener else ""))
        except Exception as ex:
            self.status(f"Error: {ex}")
        finally:
            self.busy.release()

    def toggle(self):
        if self.listener:
            self.listener.stop(); self.listener = None
            self.start_btn.config(text="Start"); self.status("Stopped")
            return
        if not self.pull():
            return
        self.save()
        mapping = {}
        for b in self.prof["binds"]:
            try:
                hk = to_hotkey(b["hotkey"])
            except Exception:
                return messagebox.showerror("Oops", f"Bad hotkey: {b['hotkey']}")
            n = b["loadout"]
            mapping[hk] = lambda n=n: threading.Thread(target=self.run_loadout, args=(n,), daemon=True).start()
        if not mapping:
            return messagebox.showinfo("No hotkeys", "Add at least one hotkey first.")
        self.listener = keyboard.GlobalHotKeys(mapping)
        self.listener.start()
        self.start_btn.config(text="Stop"); self.status(f"Listening ({self.cur})")


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
