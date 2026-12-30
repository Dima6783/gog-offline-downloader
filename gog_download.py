"""Скачивает офлайн-установщики игр GOG (exe + все bin + DLC) с твоего аккаунта.

Окно: двойной клик по gog.bat. Без окна, в консоли:  py gog_download.py
Прервать можно в любой момент (Ctrl+C): при следующем запуске докачает с того же места.
"""
import argparse
import ctypes
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import xml.etree.ElementTree as ET
from pathlib import Path

AUTH = "https://auth.gog.com"
EMBED = "https://embed.gog.com"
API = "https://api.gog.com"
# Общеизвестные данные клиента GOG Galaxy: их используют все открытые качалки
# (lgogdownloader, Heroic, Minigalaxy). К твоему аккаунту они не относятся.
CLIENT_ID = "46899977096215655"
CLIENT_SECRET = "9d85c43b1482497dbbce61f6e4aa173a433796eeae2ca8c5f6129f2dc4de46d9"
REDIRECT = "https://embed.gog.com/on_login_success?origin=client"

# папка программы; у собранного exe это папка, где лежит сам exe
APP_DIR = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
STATE_FILE = Path.home() / ".gog_download" / "state.json"
TIMEOUT = 30          # секунд тишины, после которых соединение считается мёртвым
MAX_REFUSALS = 6      # столько раз подряд сервер может отказать, потом файл пропускаем
MAX_PAUSE = 30        # самая длинная пауза между попытками
NET_ERRORS = (OSError, http.client.HTTPException)


class SkipFile(Exception):
    """Этот файл скачать нельзя, переходим к следующему."""


# ---------- мелочи ----------

def human(n):
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024


def duration(sec):
    sec = int(sec)
    h, m = sec // 3600, sec % 3600 // 60
    return f"{h} ч {m:02d} мин" if h else f"{m} мин {sec % 60:02d} с"


def safe_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip(" .")
    return name or "file"


def status(text):
    width = shutil.get_terminal_size((100, 20)).columns - 1
    print("\r" + text[:width].ljust(width), end="", flush=True)


def say(text):
    """Печатает строку поверх строки состояния."""
    status("")
    print("\r" + text)


def wait(sec):
    time.sleep(sec)


def ask(prompt, default=""):
    return input(prompt).strip() or default


def natural(text):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text)]


def keep_awake():
    """Не даёт Windows уснуть, пока скрипт работает."""
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)


# ---------- аккаунт и API ----------

class Gog:
    def __init__(self):
        try:
            self.state = json.loads(STATE_FILE.read_text("utf-8"))
        except (OSError, ValueError):
            self.state = {}

    def save(self):
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(self.state), "utf-8")

    def _token_request(self, **params):
        query = urllib.parse.urlencode(
            {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, **params})
        data = fetch(f"{AUTH}/token?{query}")
        self.state["access"] = data["access_token"]
        self.state["refresh"] = data["refresh_token"]
        self.state["expires"] = time.time() + int(data["expires_in"]) - 120
        self.save()

    @staticmethod
    def login_url():
        return f"{AUTH}/auth?" + urllib.parse.urlencode({
            "client_id": CLIENT_ID, "redirect_uri": REDIRECT,
            "response_type": "code", "layout": "client2"})

    def login_with(self, text):
        """Входит по адресу страницы. Возвращает текст ошибки или None."""
        found = re.search(r"[?&]code=([^&\s]+)", text)
        if not found:
            return "В этом адресе нет code=... Скопируй адрес страницы целиком."
        try:
            self._token_request(grant_type="authorization_code",
                                code=urllib.parse.unquote(found[1]),
                                redirect_uri=REDIRECT)
        except urllib.error.HTTPError:
            return "GOG не принял код (он живёт недолго). Войди по ссылке ещё раз."

    def login(self):
        url = self.login_url()
        print("\nНужно один раз войти в GOG. Сейчас откроется браузер.")
        print("Войди в аккаунт. Потом GOG покажет пустую страницу или ошибку,")
        print("это нормально: скопируй АДРЕС этой страницы")
        print("(начинается с https://embed.gog.com/on_login_success) и вставь сюда.")
        print(f"\nЕсли браузер не открылся, вот ссылка:\n{url}\n")
        webbrowser.open(url)
        while True:
            error = self.login_with(ask("Адрес страницы: "))
            if not error:
                print("Вход выполнен.")
                return
            print(error)

    def token(self, force=False):
        if not self.state.get("refresh"):
            self.login()
        elif force or time.time() > self.state.get("expires", 0):
            try:
                self._token_request(grant_type="refresh_token",
                                    refresh_token=self.state["refresh"])
            except urllib.error.HTTPError:
                self.login()
        return self.state["access"]

    def get(self, url):
        try:
            return fetch(url, self.token())
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            return fetch(url, self.token(force=True))

    def library(self):
        games, page, pages = [], 1, 1
        while page <= pages:
            data = self.get(f"{EMBED}/account/getFilteredProducts?mediaType=1&page={page}")
            pages = data.get("totalPages", 1)
            games += [(g["id"], g["title"]) for g in data["products"]]
            page += 1
        return sorted(games, key=lambda g: g[1].lower())

    def owned_ids(self):
        return {int(i) for i in self.get(f"{EMBED}/user/data/games")["owned"]}

    def product(self, game_id):
        return self.get(f"{API}/products/{game_id}?expand=downloads,expanded_dlcs&locale=en-US")


def fetch(url, token=None, raw=False):
    """GET с повторами. Ошибки 4xx отдаёт наверх, обрывы и 5xx повторяет сам."""
    headers = {"User-Agent": "gog-download/1.0"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    pause = 1
    while True:
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
                body = resp.read()
            if raw:
                return body
            try:
                return json.loads(body)
            except ValueError:   # вместо данных пришла страница входа
                raise urllib.error.HTTPError(url, 401, "not JSON", None, None) from None
        except urllib.error.HTTPError as e:
            if e.code < 500 and e.code != 429:
                raise
            reason = f"сервер ответил {e.code}"
        except NET_ERRORS as e:
            reason = type(e).__name__
        status(f"  Нет связи с GOG ({reason}), повтор через {pause} с")
        wait(pause)
        pause = min(pause * 2, MAX_PAUSE)


# ---------- что качать ----------

def installers_of(product, os_name):
    d = product.get("downloads") or {}
    items = (d.get("installers") or []) + (d.get("language_packs") or [])
    return [i for i in items if i.get("os") == os_name]


def choose_language(product, os_name, preferred):
    langs = {i["language"]: i.get("language_full", i["language"])
             for i in installers_of(product, os_name)}
    if len(langs) < 2:
        return next(iter(langs), None)
    if preferred:
        return preferred if preferred in langs else ("en" if "en" in langs else next(iter(langs)))
    default = "ru" if "ru" in langs else "en" if "en" in langs else next(iter(langs))
    print(f"\n{product['title']}: есть установщики на разных языках:")
    print("  " + ", ".join(f"{code} = {name}" for code, name in langs.items()))
    while True:
        lang = ask(f"Язык [{default}]: ", default).lower()
        if lang in langs:
            return lang
        print("Такого нет в списке.")


def collect(gog, game_id, owned, args, extras):
    """Список (папка, ссылка API, примерный размер) для игры и купленных DLC."""
    game = gog.product(game_id)
    lang = choose_language(game, args.os, args.lang)
    root = Path(safe_name(game["title"]))
    jobs = []

    def add(items, folder):
        for item in items:
            files = sorted(item.get("files") or [], key=lambda f: natural(str(f["id"])))
            jobs.extend((folder, f["downlink"], f.get("size") or 0) for f in files)

    def pick(product, folder):
        items = installers_of(product, args.os)
        langs = {i["language"] for i in items}
        # у DLC может не быть нужного языка: тогда английский, иначе любой
        use = lang if lang in langs else "en" if "en" in langs else next(iter(sorted(langs)), None)
        add([i for i in items if i["language"] == use], folder)
        if extras:
            add((product.get("downloads") or {}).get("bonus_content") or [], folder / "Extras")

    pick(game, root)
    if not args.no_dlc:
        for dlc in game.get("expanded_dlcs") or []:
            if int(dlc["id"]) in owned:
                pick(dlc, root / "DLC" / safe_name(dlc["title"]))
    return game["title"], jobs


# ---------- скачивание ----------

def file_info(gog, downlink):
    """Свежая ссылка на файл, его имя и контрольные суммы кусков (если есть)."""
    try:
        link = gog.get(downlink)
    except urllib.error.HTTPError as e:
        raise SkipFile(f"GOG не дал ссылку (ошибка {e.code})")
    url, name, size, chunks = link["downlink"], None, None, []
    if link.get("checksum"):
        try:
            root = ET.fromstring(fetch(link["checksum"], raw=True))
            name = root.get("name")
            size = int(root.get("total_size") or 0) or None
            chunks = [(int(c.get("from")), int(c.get("to")), c.text.strip().lower())
                      for c in root.iter("chunk")]
        except (urllib.error.HTTPError, ET.ParseError, ValueError, TypeError, AttributeError):
            name, size, chunks = None, None, []   # у бонусов сумм часто нет
    if not name:
        parts = urllib.parse.urlsplit(url)
        path = urllib.parse.parse_qs(parts.query).get("path", [parts.path])[0]
        name = urllib.parse.unquote(path).rsplit("/", 1)[-1]
    return url, safe_name(name), size, chunks


class Progress:
    def __init__(self, label):
        self.label, self.samples, self.shown = label, [], 0

    def update(self, done, total):
        now = time.monotonic()
        if now - self.shown < 0.5:
            return
        self.shown = now
        self.samples = [s for s in self.samples if now - s[0] < 15] + [(now, done)]
        (t0, d0), speed = self.samples[0], 0
        if now > t0:
            speed = max(done - d0, 0) / (now - t0)
        eta = f", осталось {duration((total - done) / speed)}" if speed > 0 else ""
        status(f"  {self.label}: {done * 100 / max(total, 1):.1f}%  "
               f"{human(done)} / {human(total)}  {human(speed)}/с{eta}")


def transfer(gog, downlink, url, part, start, end, progress):
    """Качает байты start..end (end=None: до конца) в part, переживая обрывы.

    Возвращает (рабочая ссылка, полный размер файла)."""
    pos, total, refusals, pause = start, None, 0, 1
    with open(part, "r+b" if part.exists() else "w+b") as out:
        while True:
            before = pos
            try:
                headers = {"User-Agent": "gog-download/1.0",
                           "Range": f"bytes={pos}-{'' if end is None else end}"}
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:
                    if resp.status == 206:
                        total = int(resp.headers["Content-Range"].rsplit("/", 1)[1])
                    else:                      # сервер не умеет докачку: сначала
                        total = int(resp.headers["Content-Length"])
                        pos = before = 0
                    stop = total if end is None else min(end + 1, total)
                    out.seek(pos)
                    while pos < stop:
                        data = resp.read1(min(65536, stop - pos))
                        if not data:
                            break
                        out.write(data)
                        pos += len(data)
                        progress.update(pos, total)
                if pos >= stop:
                    if end is None:
                        out.truncate(total)
                    return url, total
                reason = "соединение оборвалось"
            except urllib.error.HTTPError as e:
                if e.code == 416:              # докачивать нечего либо .part длиннее файла
                    size = (e.headers.get("Content-Range") or "").rsplit("/", 1)[-1]
                    if size.isdigit() and int(size) == pos:
                        return url, pos
                    out.truncate(0)
                    pos = before = 0
                reason = f"сервер ответил {e.code}"
                if e.code < 500 and e.code != 429:
                    refusals += 1
                    if refusals >= MAX_REFUSALS:
                        raise SkipFile(f"сервер отказывает (ошибка {e.code})")
            except NET_ERRORS as e:
                if isinstance(e, OSError) and e.errno == 28:
                    raise SystemExit("\nНа диске кончилось место. Освободи и запусти снова.")
                reason = type(e).__name__
            out.flush()
            if pos > before:
                refusals, pause = 0, 1
            status(f"  {progress.label}: {reason}, продолжу с {human(pos)} через {pause} с")
            wait(pause)
            pause = min(pause * 2, MAX_PAUSE)
            url = file_info(gog, downlink)[0]  # ссылки GOG протухают, берём свежую


def bad_chunks(path, chunks, label):
    bad, last = [], max(c[1] for c in chunks) + 1
    with open(path, "rb") as f:
        for start, end, md5 in chunks:
            f.seek(start)
            if hashlib.md5(f.read(end - start + 1)).hexdigest() != md5:
                bad.append((start, end))
            status(f"  {label}: проверка {(end + 1) * 100 / last:.0f}%")
    return bad


def download(gog, downlink, folder, prefix):
    url, name, size, chunks = file_info(gog, downlink)
    label = f"{prefix} {name}"
    final, part = folder / name, folder / (name + ".part")
    if final.exists() and (size is None or final.stat().st_size == size):
        say(f"  {label}: уже скачан")
        return
    folder.mkdir(parents=True, exist_ok=True)
    have = part.stat().st_size if part.exists() else 0
    progress = Progress(label)
    if size is None or have != size:
        if size is not None and have > size:
            have = 0
        url, total = transfer(gog, downlink, url, part, have, None, progress)
        if size is not None and total != size:
            chunks = []                        # суммы от другой версии файла
    note = "готов, проверен" if chunks else "готов (GOG не даёт контрольных сумм)"
    if chunks:
        for _ in range(5):
            bad = bad_chunks(part, chunks, label)
            if not bad:
                break
            say(f"  {label}: битых кусков {len(bad)}, перекачиваю только их")
            for start, end in bad:
                url, _total = transfer(gog, downlink, url, part, start, end, progress)
        else:
            if bad_chunks(part, chunks, label):
                raise SkipFile("контрольная сумма не сходится даже после перекачки")
    os.replace(part, final)
    say(f"  {label}: {note}, {human(final.stat().st_size)}")


def run_plan(gog, plan, target):
    """Качает всё из plan = [(название, файлы)], возвращает список неудач."""
    keep_awake()
    failed = []
    for title, jobs in plan:
        say(f"=== {title} ===")
        for n, (folder, downlink, _) in enumerate(jobs, 1):
            try:
                download(gog, downlink, Path(target) / folder, f"[{n}/{len(jobs)}]")
            except SkipFile as e:
                say(f"  [{n}/{len(jobs)}] ПРОПУЩЕН: {e}")
                failed.append(f"{title}, файл {n}: {e}")
    return failed


# ---------- меню ----------

def parse_numbers(text, limit):
    result = []
    for piece in re.split(r"[,\s]+", text.strip()):
        found = re.fullmatch(r"(\d+)(?:-(\d+))?", piece)
        if not found:
            return None
        a, b = int(found[1]), int(found[2] or found[1])
        if not 1 <= a <= b <= limit:
            return None
        result += [n for n in range(a, b + 1) if n not in result]
    return result


def choose_games(games):
    def show(query=""):
        for n, (_, title) in enumerate(games, 1):
            if query.lower() in title.lower():
                print(f"{n:4}. {title}")
    print()
    show()
    while True:
        text = ask("\nНомера игр (например 3 или 1,4-6) либо часть названия для поиска: ")
        if not text:
            continue
        numbers = parse_numbers(text, len(games))
        if numbers:
            return [games[n - 1][0] for n in numbers]
        show(text)


def main():
    parser = argparse.ArgumentParser(description="Качалка офлайн-установщиков GOG")
    parser.add_argument("--dir", help="куда качать")
    parser.add_argument("--lang", help="язык установщика (ru, en, ...), чтобы не спрашивал")
    parser.add_argument("--os", default="windows", choices=["windows", "mac", "linux"])
    parser.add_argument("--extras", action="store_true", help="качать и бонусы (саундтреки, арты)")
    parser.add_argument("--no-dlc", action="store_true", help="не качать DLC")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")

    gog = Gog()
    gog.token()
    print("Загружаю список игр...")
    games, owned = gog.library(), gog.owned_ids()
    if not games:
        raise SystemExit("На аккаунте не нашлось игр.")
    chosen = choose_games(games)

    if args.dir:
        target = Path(args.dir)
    else:
        default = gog.state.get("dir") or str(APP_DIR / "Games")
        target = Path(ask(f"Куда качать [{default}]: ", default).strip('"'))
    target.mkdir(parents=True, exist_ok=True)
    gog.state["dir"] = str(target.resolve())
    gog.save()
    extras = args.extras or ask("Качать бонусы (саундтреки, арты)? д/Н: ").lower() in ("д", "да", "y", "yes")

    plan, failed = [], []
    for game_id in chosen:
        try:
            title, jobs = collect(gog, game_id, owned, args, extras)
        except urllib.error.HTTPError as e:
            title = dict(games)[game_id]
            print(f"{title}: GOG не отдал данные об игре (ошибка {e.code})")
            failed.append(title)
            continue
        if jobs:
            plan.append((title, jobs))
            print(f"{title}: файлов {len(jobs)}, примерно {human(sum(j[2] for j in jobs))}")
        else:
            print(f"{title}: нет установщиков для {args.os}")
            failed.append(title)
    if not plan:
        raise SystemExit("Качать нечего.")

    need = sum(j[2] for _, jobs in plan for j in jobs)
    free = shutil.disk_usage(target).free
    print(f"\nВсего примерно {human(need)}, свободно на диске {human(free)}.")
    if need > free and ask("Может не хватить места. Всё равно начать? д/Н: ").lower() not in ("д", "да", "y", "yes"):
        return

    failed += run_plan(gog, plan, target)
    if failed:
        print("\nНе скачалось:")
        for line in failed:
            print("  - " + line)
        print("Запусти скрипт ещё раз: готовое он пропустит.")
        sys.exit(1)
    print(f"\nВсё скачано в {target.resolve()}")
    print("Для установки запусти setup_....exe, bin-файлы должны лежать рядом с ним.")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n\nОстановлено. Запусти снова и выбери ту же игру: докачает с этого места.")
        sys.exit(130)
