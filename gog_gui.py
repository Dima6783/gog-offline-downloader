"""Окно для gog_download.py: вход в GOG, выбор игр, языка и папки, скачивание."""
import ctypes
import os
import queue
import shutil
import threading
import tkinter as tk
import urllib.error
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from types import SimpleNamespace

import gog_download as core

ON, OFF = "☑", "☐"


class Cancelled(Exception):
    pass


class NeedLogin(Exception):
    pass


class GuiGog(core.Gog):
    """Не спрашивает вход в консоли и помнит уже загруженные данные об играх."""

    def __init__(self):
        super().__init__()
        self.lock = threading.RLock()
        self.cache = {}

    def login(self):
        raise NeedLogin

    def token(self, force=False):
        with self.lock:
            return super().token(force)

    def product(self, game_id):
        if game_id not in self.cache:
            self.cache[game_id] = super().product(game_id)
        return self.cache[game_id]


class App:
    def __init__(self, root):
        self.root = root
        self.gog = GuiGog()
        self.events = queue.Queue()      # потоки сюда пишут, окно отсюда читает
        self.cancel = threading.Event()
        self.games, self.owned, self.selected = [], set(), set()
        self.langs = {}                  # название языка -> код
        self.busy = self.stale = False
        self.info_id = 0
        self.watching = False            # ждём адрес с кодом в буфере обмена
        self.seen = ""
        self._hook_core()
        self._build()
        self.root.after(100, self._poll)
        if self.gog.state.get("refresh"):
            self.load_library()
        else:
            self._login_text("Вход не выполнен")

    # ---------- связь с качалкой ----------

    def _hook_core(self):
        app, base = self, core.Progress

        def check():
            if app.cancel.is_set() and threading.current_thread().name == "download":
                raise Cancelled

        def status(text):
            check()
            app.events.put((app._status, text.strip()))

        def wait(sec):
            if threading.current_thread().name == "download":
                app.cancel.wait(sec)
                check()
            else:
                core.time.sleep(sec)

        class Progress(base):
            def update(self, done, total):
                check()
                before = self.shown
                super().update(done, total)
                if self.shown != before:
                    app.events.put((app._percent, done * 100 / max(total, 1)))

        core.status, core.wait, core.Progress = status, wait, Progress
        core.say = lambda text: app.events.put((app._log, text))

    def _poll(self):
        while True:
            try:
                func, *args = self.events.get_nowait()
            except queue.Empty:
                break
            func(*args)
        self.root.after(100, self._poll)

    def _thread(self, work, done, name="worker"):
        """Выполняет work() в фоне, потом done(результат, ошибка) в окне."""
        def run():
            try:
                result, error = work(), None
            except (Exception, SystemExit) as e:
                result, error = None, e
            self.events.put((done, result, error))
        threading.Thread(target=run, name=name, daemon=True).start()

    # ---------- окно ----------

    def _build(self):
        root = self.root
        root.title("Качалка GOG")
        root.minsize(720, 640)
        try:
            self.icon = tk.PhotoImage(file=Path(__file__).resolve().parent / "icon.png")
            root.iconphoto(True, self.icon)
        except tk.TclError:
            pass                             # без иконки тоже работает
        main = ttk.Frame(root, padding=12)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=3)
        main.rowconfigure(4, weight=1)

        box = ttk.LabelFrame(main, text="1. Аккаунт GOG", padding=8)
        box.grid(row=0, sticky="ew")
        box.columnconfigure(1, weight=1)
        self.open_btn = ttk.Button(box, text="Войти в GOG", command=self.open_login)
        self.open_btn.grid(row=0, column=0, columnspan=2, sticky="w", ipadx=10, ipady=4)
        ttk.Label(box, text="Ссылка вручную:").grid(row=2, column=0, sticky="w")
        self.link = tk.StringVar()
        entry = ttk.Entry(box, textvariable=self.link)
        entry.grid(row=2, column=1, sticky="ew", padx=6)
        entry.bind("<Return>", lambda e: self.do_login())
        ttk.Button(box, text="Вставить", command=self.paste).grid(row=2, column=2)
        self.login_btn = ttk.Button(box, text="Войти по ссылке", command=self.do_login)
        self.login_btn.grid(row=2, column=3, padx=(6, 0))
        self.login_label = ttk.Label(box)
        self.login_label.grid(row=1, column=0, columnspan=4, sticky="w", pady=6)

        box = ttk.LabelFrame(main, text="2. Игры (отметь щелчком)", padding=8)
        box.grid(row=1, sticky="nsew", pady=8)
        box.columnconfigure(1, weight=1)
        box.rowconfigure(1, weight=1)
        ttk.Label(box, text="Поиск:").grid(row=0, column=0, sticky="w")
        self.query = tk.StringVar()
        self.query.trace_add("write", lambda *_: self.fill_games())
        ttk.Entry(box, textvariable=self.query).grid(row=0, column=1, sticky="ew", padx=6, pady=(0, 6))
        self.tree = ttk.Treeview(box, show="tree", selectmode="browse", height=8)
        self.tree.grid(row=1, column=0, columnspan=2, sticky="nsew")
        bar = ttk.Scrollbar(box, command=self.tree.yview)
        bar.grid(row=1, column=2, sticky="ns")
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.bind("<ButtonRelease-1>", lambda e: self.toggle(self.tree.identify_row(e.y)))
        self.tree.bind("<space>", lambda e: self.toggle(self.tree.focus()))

        box = ttk.LabelFrame(main, text="3. Что и куда качать", padding=8)
        box.grid(row=2, sticky="ew")
        box.columnconfigure(1, weight=1)
        ttk.Label(box, text="Язык:").grid(row=0, column=0, sticky="w")
        line = ttk.Frame(box)
        line.grid(row=0, column=1, columnspan=2, sticky="ew", padx=6)
        self.lang = tk.StringVar()
        self.lang_box = ttk.Combobox(line, textvariable=self.lang, state="disabled", width=24)
        self.lang_box.pack(side="left")
        self.lang_box.bind("<<ComboboxSelected>>", self._lang_chosen)
        self.dlc = tk.BooleanVar(value=True)
        self.extras = tk.BooleanVar(value=False)
        ttk.Checkbutton(line, text="DLC", variable=self.dlc,
                        command=self.update_info).pack(side="left", padx=(16, 0))
        ttk.Checkbutton(line, text="Бонусы (саундтреки, арты)", variable=self.extras,
                        command=self.update_info).pack(side="left", padx=(12, 0))
        ttk.Label(box, text="Папка:").grid(row=1, column=0, sticky="w", pady=6)
        default = self.gog.state.get("dir") or str(core.APP_DIR / "Games")
        self.folder = tk.StringVar(value=default)
        self.folder.trace_add("write", lambda *_: self._show_size())
        ttk.Entry(box, textvariable=self.folder).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(box, text="Обзор...", command=self.browse).grid(row=1, column=2)
        self.size = 0
        self.size_label = ttk.Label(box)
        self.size_label.grid(row=2, column=0, columnspan=3, sticky="w")

        box = ttk.Frame(main)
        box.grid(row=3, sticky="ew", pady=8)
        box.columnconfigure(1, weight=1)
        self.start_btn = ttk.Button(box, text="Скачать", command=self.start_or_stop)
        self.start_btn.grid(row=0, column=0, ipadx=10, ipady=4)
        self.bar = ttk.Progressbar(box, maximum=100)
        self.bar.grid(row=0, column=1, sticky="ew", padx=(10, 0))
        self.status_label = ttk.Label(box)
        self.status_label.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.log = tk.Text(main, height=6, state="disabled", wrap="word", font=("Segoe UI", 9))
        self.log.grid(row=4, sticky="nsew")

        root.bind_all("<Control-KeyPress>", self._cyrillic_hotkeys)
        self._show_size()

    @staticmethod
    def _cyrillic_hotkeys(event):
        """В русской раскладке Tk не понимает Ctrl+C/V/X/A, помогаем ему."""
        if event.keysym.lower() in ("c", "v", "x", "a"):
            return
        action = {67: "<<Copy>>", 86: "<<Paste>>", 88: "<<Cut>>", 65: "<<SelectAll>>"}.get(event.keycode)
        if action:
            event.widget.event_generate(action)

    def _status(self, text):
        self.status_label.config(text=text)

    def _percent(self, value):
        self.bar["value"] = value

    def _login_text(self, text):
        self.login_label.config(text=text)

    def _log(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def _explain(self, error):
        if isinstance(error, NeedLogin):
            self._login_text("Вход устарел: войди в GOG заново")
            return "Нужно заново войти в GOG (шаг 1)."
        if isinstance(error, urllib.error.HTTPError):
            return f"GOG ответил ошибкой {error.code}."
        return str(error).strip() or type(error).__name__

    # ---------- вход ----------

    def open_login(self):
        """Вход в обычном браузере; скопированный адрес программа подхватит сама."""
        self.seen = self._clipboard()        # старую ссылку не берём
        if not self.watching:
            self.watching = True
            self.root.after(500, self._watch_clipboard)
        webbrowser.open(self.gog.login_url())
        self._login_text(
            "1. Войди в GOG в браузере, как обычно (можно через Google).\n"
            "2. Откроется пустая страница или ошибка: это нормально, вход уже сделан.\n"
            "3. На этой странице нажми Ctrl+L, потом Ctrl+C. Дальше программа войдёт сама.")

    def _clipboard(self):
        try:
            return self.root.clipboard_get().strip()
        except tk.TclError:
            return ""

    def _watch_clipboard(self):
        if not self.watching:
            return
        text = self._clipboard()
        if text != self.seen:
            self.seen = text
            if text.startswith(core.EMBED + "/on_login_success") and "code=" in text:
                self.link.set(text)
                self.do_login()
        self.root.after(500, self._watch_clipboard)

    def paste(self):
        text = self._clipboard()
        self.link.set(text)
        if "code=" in text:
            self.do_login()
        elif not text:
            self._login_text("В буфере обмена нет текста")

    def do_login(self):
        text = self.link.get()
        self.login_btn.config(state="disabled")
        self._login_text("Вхожу...")

        def done(problem, error):
            self.login_btn.config(state="normal")
            if error or problem:
                self._login_text(problem or self._explain(error))
                return
            self.link.set("")
            self.watching = False
            self.root.lift()
            self.gog.cache.clear()
            self.load_library()
        self._thread(lambda: self.gog.login_with(text), done)

    def load_library(self):
        self._login_text("Загружаю список игр...")

        def done(result, error):
            self._status("")
            if error:
                self._login_text(self._explain(error))
                return
            self.games, self.owned = result
            self.selected &= {g[0] for g in self.games}
            self._login_text(f"Вход выполнен, игр на аккаунте: {len(self.games)}")
            self.fill_games()
            self.update_info()
        self._thread(lambda: (self.gog.library(), self.gog.owned_ids()), done)

    # ---------- выбор ----------

    def fill_games(self):
        self.tree.delete(*self.tree.get_children())
        query = self.query.get().strip().lower()
        for game_id, title in self.games:
            if query in title.lower():
                mark = ON if game_id in self.selected else OFF
                self.tree.insert("", "end", iid=str(game_id), text=f"{mark}  {title}")

    def toggle(self, row):
        if not row or self.busy:
            return
        self.selected ^= {int(row)}
        mark = ON if int(row) in self.selected else OFF
        self.tree.item(row, text=mark + self.tree.item(row, "text")[1:])
        self.update_info()

    def _lang_chosen(self, _event):
        self.gog.state["lang"] = self.langs[self.lang.get()]
        self.lang_box.selection_clear()
        self.update_info()

    def _args(self, lang):
        return SimpleNamespace(os="windows", lang=lang, no_dlc=not self.dlc.get())

    def update_info(self):
        """Узнаёт языки и размер отмеченных игр."""
        if self.busy:
            self.stale = True                # пересчитаем, когда закончится скачивание
            return
        self.info_id += 1
        my_id, chosen = self.info_id, [g for g in self.games if g[0] in self.selected]
        want = self.gog.state.get("lang", "ru")
        args, extras = self._args(want), self.extras.get()
        self.plan = None
        self.start_btn.config(state="disabled")
        if chosen:
            self.size_label.config(text="Узнаю языки и размер...")

        def work():
            langs, plan, problems = {}, [], []
            for game_id, title in chosen:
                try:
                    product = self.gog.product(game_id)
                    _, jobs = core.collect(self.gog, game_id, self.owned, args, extras)
                except urllib.error.HTTPError as e:
                    problems.append(f"{title}: GOG не отдал данные об игре (ошибка {e.code})")
                    continue
                for item in core.installers_of(product, "windows"):
                    langs[item["language"]] = item.get("language_full") or item["language"]
                if jobs:
                    plan.append((title, jobs))
                else:
                    problems.append(f"{title}: нет установщиков для Windows")
            return langs, plan, problems

        def done(result, error):
            if my_id != self.info_id:
                return                       # выбор уже поменяли
            self.start_btn.config(state="normal")
            self.size = 0
            if error:
                self.size_label.config(text=self._explain(error))
                return
            langs, self.plan, problems = result
            for line in problems:
                self._log(line)
            self.langs = {name: code for code, name in sorted(langs.items())}
            self.lang_box.config(values=list(self.langs),
                                 state="readonly" if langs else "disabled")
            shown = want if want in langs else "en" if "en" in langs else next(iter(langs), None)
            self.lang.set(langs.get(shown, ""))
            self.size = sum(j[2] for _, jobs in self.plan for j in jobs)
            self._show_size()
        self._thread(work, done)

    def browse(self):
        path = filedialog.askdirectory(title="Куда качать игры", initialdir=self._existing_folder())
        if path:
            self.folder.set(str(Path(path)))

    def _existing_folder(self):
        path = Path(self.folder.get().strip() or ".")
        while not path.is_dir() and path != path.parent:
            path = path.parent
        return path

    def _free(self):
        try:
            return shutil.disk_usage(self._existing_folder()).free
        except OSError:
            return 0

    def _show_size(self):
        text = f"Свободно на диске: {core.human(self._free())}"
        if self.size:
            text = f"Скачать нужно: {core.human(self.size)}.  {text}"
        self.size_label.config(text=text)

    # ---------- скачивание ----------

    def start_or_stop(self):
        if self.busy:
            self.cancel.set()
            self.start_btn.config(state="disabled")
            self._status("Останавливаю...")
            return
        if not self.selected or not getattr(self, "plan", None):
            messagebox.showinfo("Качалка GOG", "Сначала войди в GOG и отметь хотя бы одну игру.")
            return
        if self.size > self._free() and not messagebox.askyesno(
                "Мало места", "На диске может не хватить места. Всё равно начать?"):
            return
        target = Path(self.folder.get().strip())
        try:
            if not target.is_absolute():
                raise OSError("нужен полный путь, например G:\\Games")
            target.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror("Папка", f"Сюда качать нельзя: {e}")
            return
        self.gog.state["dir"] = str(target)
        self.gog.save()
        self.busy = True
        self.cancel.clear()
        self.start_btn.config(text="Остановить")
        plan = self.plan
        self._thread(lambda: core.run_plan(self.gog, plan, target), self._finished, "download")

    def _finished(self, failed, error):
        self.busy = False
        self.start_btn.config(text="Скачать", state="normal")
        self.bar["value"] = 0
        if isinstance(error, Cancelled):
            self._status("Остановлено. Нажми «Скачать», и докачает с этого места.")
        elif error:
            self._status("Скачивание прервано: " + self._explain(error))
            self._log("Скачивание прервано: " + self._explain(error))
        elif failed:
            self._status(f"Готово, но не скачалось файлов: {len(failed)}. Нажми «Скачать» ещё раз.")
        else:
            self.bar["value"] = 100
            self._status("Всё скачано. Для установки запусти setup_....exe из папки игры.")
        self._show_size()
        if self.stale:
            self.stale = False
            self.update_info()


def main():
    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)   # чёткий текст
        except OSError:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
