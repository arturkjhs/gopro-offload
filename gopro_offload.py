#!/usr/bin/env python3
"""
GoPro Offload — завантаження файлів із GoPro по USB через Open GoPro HTTP API.

Камера має бути в режимі USB = GoPro Connect. Скрипт знаходить її через
`networksetup -listallhardwareports`, обчислює адресу (.51 у підмережі інтерфейсу)
і відкриває в браузері локальний інтерфейс для вибору й завантаження файлів.

Запуск:  python3 gopro_offload.py
Лише стандартна бібліотека Python 3.8+.

Змінні оточення (для налагодження):
  GOPRO_IP=1.2.3.4     — не шукати камеру, використати цю адресу
  GOPRO_PORT=8080      — порт HTTP API камери
  GOPRO_UI_PORT=8765   — порт локального інтерфейсу
  GOPRO_DEST=~/GoPro   — тека для завантаження за замовчуванням
  GOPRO_NO_BROWSER=1   — не відкривати браузер автоматично
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CAM_PORT = int(os.environ.get("GOPRO_PORT", "8080"))
UI_PORT = int(os.environ.get("GOPRO_UI_PORT", "8765"))

state = {
    "cam_ip": None,
    "port_name": None,
    "device": None,
    "dest": os.path.expanduser(os.environ.get("GOPRO_DEST", "~/GoPro")),
    "media": {},  # path -> item
}


# ---------------------------------------------------------------- detection

def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""


def detect():
    if os.environ.get("GOPRO_IP"):
        return {"found": True, "port_name": "GOPRO_IP", "device": "-",
                "host_ip": None, "cam_ip": os.environ["GOPRO_IP"]}

    out = run(["networksetup", "-listallhardwareports"])
    if not out:
        return {"found": False, "error": "networksetup нічого не повернув — це точно macOS?"}

    ports = re.findall(r"Hardware Port:\s*(.+?)\s*\nDevice:\s*(\S+)", out)
    cams = [(n, d) for n, d in ports if re.search(r"hero|gopro", n, re.I)]
    if not cams:
        return {"found": False,
                "error": "Камеру не знайдено. Перевір: камера увімкнена, USB-режим = GoPro Connect, кабель передає дані.",
                "ports": [n for n, _ in ports]}

    name, dev = cams[0]
    m = re.search(r"inet (\d+\.\d+\.\d+)\.(\d+)", run(["ifconfig", dev]))
    if not m:
        return {"found": False, "port_name": name, "device": dev,
                "error": f"Інтерфейс {dev} ({name}) є, але адресу ще не отримано. Зачекай кілька секунд."}

    return {"found": True, "port_name": name, "device": dev,
            "host_ip": f"{m.group(1)}.{m.group(2)}", "cam_ip": f"{m.group(1)}.51"}


# ---------------------------------------------------------------- camera API

def cam_url(path):
    return f"http://{state['cam_ip']}:{CAM_PORT}{path}"


def cam_get(path, timeout=10):
    with urllib.request.urlopen(cam_url(path), timeout=timeout) as r:
        return r.read()


def cam_json(path, timeout=10):
    return json.loads(cam_get(path, timeout))


def summary(st):
    s = st.get("status", {})
    free_kb = s.get("54")
    return {
        "battery": s.get("70"),
        "free_bytes": free_kb * 1024 if isinstance(free_kb, (int, float)) else None,
        "cam_name": s.get("30") or state.get("port_name"),
        "cam_ip": state["cam_ip"],
        "port_name": state["port_name"],
        "device": state["device"],
    }


def connect(ip=None):
    if ip:
        state.update(cam_ip=ip, port_name="вручну", device="-")
    else:
        d = detect()
        if not d.get("found"):
            return d
        state.update(cam_ip=d["cam_ip"], port_name=d["port_name"], device=d["device"])

    try:  # без цього частина команд може не працювати
        cam_get("/gopro/camera/control/wired_usb?p=1", 5)
    except Exception:
        pass
    try:
        st = cam_json("/gopro/camera/state", 5)
    except Exception as e:
        return {"found": False, "error": f"Камера на {state['cam_ip']}:{CAM_PORT} не відповідає ({e})."}
    return {"found": True, **summary(st)}


def kind_of(name):
    ext = name.rsplit(".", 1)[-1].upper()
    if ext in ("MP4", "MOV", "360"):
        return "video"
    if ext in ("JPG", "JPEG", "GPR"):
        return "photo"
    return "other"


def load_media():
    data = cam_json("/gopro/media/list", 30)
    items = []
    for folder in data.get("media", []):
        d = folder.get("d", "")
        for f in folder.get("fs", []):
            n = f.get("n")
            if not n:
                continue
            size = int(f.get("s", 0) or 0)
            cre = int(f.get("cre", 0) or 0)
            final = os.path.join(state["dest"], n)
            # GoPro пише в cre локальний час камери, тому форматуємо як UTC
            t = time.gmtime(cre) if cre else None
            items.append({
                "path": f"{d}/{n}",
                "name": n,
                "folder": d,
                "size": size,
                "cre": cre,
                "date": time.strftime("%Y-%m-%d", t) if t else "",
                "time": time.strftime("%H:%M", t) if t else "",
                "kind": kind_of(n),
                "done": os.path.isfile(final) and os.path.getsize(final) == size,
            })
    items.sort(key=lambda x: (x["cre"], x["name"]), reverse=True)
    state["media"] = {it["path"]: it for it in items}
    return items


# ---------------------------------------------------------------- thumbnails

thumb_cache = {}
thumb_sem = threading.Semaphore(2)  # не перевантажувати камеру паралельними запитами


def get_thumb(path):
    if path in thumb_cache:
        return thumb_cache[path]
    with thumb_sem:
        data = cam_get("/gopro/media/thumbnail?path=" + urllib.parse.quote(path), 15)
    if len(thumb_cache) > 2000:
        thumb_cache.clear()
    thumb_cache[path] = data
    return data


# ---------------------------------------------------------------- downloader

class Cancelled(Exception):
    pass


class Downloader:
    def __init__(self):
        self.queue = []
        self.current = None
        self.cur_bytes = 0
        self.speed = 0.0
        self.done = []
        self.errors = []
        self.cancel = False
        self.cv = threading.Condition()
        threading.Thread(target=self._loop, daemon=True).start()

    def add(self, items, dest):
        with self.cv:
            queued = {i["path"] for i in self.queue}
            if self.current:
                queued.add(self.current["path"])
            n = 0
            for it in items:
                if it["path"] not in queued:
                    self.queue.append({**it, "dest": dest})
                    n += 1
            self.cv.notify()
        return n

    def stop(self):
        with self.cv:
            self.queue.clear()
            self.cancel = True

    def snapshot(self):
        cur = self.current
        return {
            "active": bool(cur or self.queue),
            "current": {"name": cur["name"], "path": cur["path"], "bytes": self.cur_bytes,
                        "total": cur["size"]} if cur else None,
            "queue": len(self.queue),
            "queue_bytes": sum(i["size"] for i in self.queue),
            "speed": self.speed,
            "done": list(self.done),
            "errors": list(self.errors[-10:]),
        }

    def _loop(self):
        while True:
            with self.cv:
                while not self.queue:
                    self.cv.wait()
                it = self.queue.pop(0)
                self.current = it
                self.cancel = False
            try:
                self._fetch(it)
                self.done.append(it["path"])
                m = state["media"].get(it["path"])
                if m and it["dest"] == state["dest"]:
                    m["done"] = True
            except Cancelled:
                pass
            except Exception as e:
                self.errors.append({"name": it["name"], "error": str(e)})
            finally:
                self.current = None
                self.speed = 0.0

    def _fetch(self, it):
        os.makedirs(it["dest"], exist_ok=True)
        final = os.path.join(it["dest"], it["name"])
        part = final + ".part"
        total = it["size"]
        if os.path.isfile(final) and os.path.getsize(final) == total:
            return

        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have > total:
            os.remove(part)
            have = 0

        req = urllib.request.Request(cam_url("/videos/DCIM/" + urllib.parse.quote(it["path"])))
        if have:
            req.add_header("Range", f"bytes={have}-")
        self.cur_bytes = have

        with urllib.request.urlopen(req, timeout=30) as r:
            if have and r.status != 206:  # камера не підтримала докачування — починаємо заново
                have = 0
                self.cur_bytes = 0
            with open(part, "ab" if have else "wb") as f:
                t0, b0 = time.time(), self.cur_bytes
                while True:
                    if self.cancel:
                        raise Cancelled()
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    self.cur_bytes += len(chunk)
                    dt = time.time() - t0
                    if dt >= 1:
                        self.speed = (self.cur_bytes - b0) / dt
                        t0, b0 = time.time(), self.cur_bytes

        got = os.path.getsize(part)
        if got != total:
            raise IOError(f"отримано {got} з {total} байт — запусти ще раз, докачається")
        os.replace(part, final)
        if it.get("cre"):
            ts = time.mktime(time.gmtime(it["cre"]))  # час камери як локальний
            os.utime(final, (ts, ts))


downloader = Downloader()


def keep_alive():
    while True:
        time.sleep(5)
        if state["cam_ip"]:
            try:
                cam_get("/gopro/camera/keep_alive", 3)
            except Exception:
                pass


# ---------------------------------------------------------------- macOS helpers

def choose_folder():
    script = 'POSIX path of (choose folder with prompt "Куди зберігати файли GoPro")'
    out = run(["osascript", "-e", script]).strip()
    return out.rstrip("/") or None


def open_folder(path):
    os.makedirs(path, exist_ok=True)
    subprocess.Popen(["open", path])


# ---------------------------------------------------------------- HTTP server

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if "json" in ctype or "html" in ctype else "max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return {}

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if u.path == "/":
                return self.send(200, PAGE, "text/html; charset=utf-8")
            if u.path == "/api/status":
                if not state["cam_ip"]:
                    return self.send(200, {"found": False})
                try:
                    return self.send(200, {"found": True, **summary(cam_json("/gopro/camera/state", 5))})
                except Exception as e:
                    return self.send(200, {"found": False, "error": str(e)})
            if u.path == "/api/media":
                return self.send(200, {"items": load_media(), "dest": state["dest"]})
            if u.path == "/api/thumb":
                return self.send(200, get_thumb(q.get("path", [""])[0]), "image/jpeg")
            if u.path == "/api/progress":
                return self.send(200, downloader.snapshot())
            if u.path == "/api/dest":
                return self.send(200, {"dest": state["dest"]})
            self.send(404, {"error": "not found"})
        except Exception as e:
            self.send(502, {"error": str(e)})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        b = self.body()
        try:
            if u.path == "/api/connect":
                return self.send(200, connect(b.get("ip")))
            if u.path == "/api/download":
                items = [state["media"][p] for p in b.get("paths", []) if p in state["media"]]
                return self.send(200, {"added": downloader.add(items, state["dest"])})
            if u.path == "/api/cancel":
                downloader.stop()
                return self.send(200, {"ok": True})
            if u.path == "/api/choose-dest":
                p = choose_folder()
                if p:
                    state["dest"] = p
                return self.send(200, {"dest": state["dest"], "changed": bool(p)})
            if u.path == "/api/open-dest":
                open_folder(state["dest"])
                return self.send(200, {"ok": True})
            self.send(404, {"error": "not found"})
        except Exception as e:
            self.send(502, {"error": str(e)})


# ---------------------------------------------------------------- UI

PAGE = r"""<!doctype html>
<html lang="uk">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>GoPro Offload</title>
<style>
:root{
  --bg:#f4f4f2;--panel:#ffffff;--ink:#16181a;--muted:#6b7177;--line:#e3e3df;
  --accent:#0a84ff;--accent-ink:#fff;--ok:#1f9d55;--warn:#d97706;--err:#d33a2c;
  --sel:rgba(10,132,255,.14);--shadow:0 1px 2px rgba(0,0,0,.06),0 4px 16px rgba(0,0,0,.05);
}
@media (prefers-color-scheme:dark){:root{
  --bg:#111214;--panel:#1b1d20;--ink:#ececea;--muted:#9097a0;--line:#2b2e33;
  --accent:#3b9bff;--sel:rgba(59,155,255,.18);--shadow:0 1px 2px rgba(0,0,0,.4);
}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.4 -apple-system,BlinkMacSystemFont,"SF Pro Text",system-ui,sans-serif;-webkit-font-smoothing:antialiased}
button{font:inherit;border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:8px;padding:6px 12px;cursor:pointer}
button:hover{border-color:var(--muted)}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-ink);font-weight:600}
button.primary:disabled{opacity:.4;cursor:default}
button.ghost{border-color:transparent;background:transparent;color:var(--muted)}
button.ghost:hover{color:var(--ink)}
input{font:inherit;border:1px solid var(--line);background:var(--panel);color:var(--ink);border-radius:8px;padding:6px 10px}

header{position:sticky;top:0;z-index:5;background:color-mix(in srgb,var(--bg) 88%,transparent);backdrop-filter:blur(12px);border-bottom:1px solid var(--line)}
.bar{max-width:1400px;margin:0 auto;padding:12px 20px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
.brand{font-weight:700;letter-spacing:-.01em;font-size:15px;display:flex;align-items:center;gap:8px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted)}
.dot.on{background:var(--ok);box-shadow:0 0 0 3px color-mix(in srgb,var(--ok) 25%,transparent)}
.meta{color:var(--muted);display:flex;gap:14px;flex-wrap:wrap;font-variant-numeric:tabular-nums}
.spacer{flex:1}
.dest{display:flex;gap:6px;align-items:center;color:var(--muted);min-width:0}
.dest code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--ink);background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:4px 8px;max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;direction:rtl;text-align:left}

.tools{max-width:1400px;margin:0 auto;padding:10px 20px 0;display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.seg{display:inline-flex;background:var(--panel);border:1px solid var(--line);border-radius:9px;padding:2px}
.seg button{border:0;border-radius:7px;padding:5px 12px;background:transparent;color:var(--muted)}
.seg button.on{background:var(--bg);color:var(--ink);box-shadow:var(--shadow)}
.count{color:var(--muted);font-variant-numeric:tabular-nums}

main{max-width:1400px;margin:0 auto;padding:6px 20px 140px}
h2{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:22px 0 10px;display:flex;gap:10px;align-items:center}
h2 button{font-size:11px;padding:2px 8px;text-transform:none;letter-spacing:0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(190px,1fr));gap:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;cursor:pointer;user-select:none;position:relative;transition:border-color .1s,background .1s}
.card:hover{border-color:var(--muted)}
.card.sel{border-color:var(--accent);background:var(--sel);box-shadow:0 0 0 1px var(--accent)}
.thumb{aspect-ratio:16/9;background:var(--line);display:block;width:100%;object-fit:cover}
.check{position:absolute;top:8px;left:8px;width:22px;height:22px;border-radius:50%;border:2px solid #fff;background:rgba(0,0,0,.25);display:grid;place-items:center;color:#fff;font-size:13px;font-weight:700}
.card.sel .check{background:var(--accent);border-color:var(--accent)}
.badge{position:absolute;top:8px;right:8px;font-size:11px;font-weight:600;padding:2px 7px;border-radius:999px;background:rgba(0,0,0,.55);color:#fff}
.badge.done{background:var(--ok)}
.badge.queued{background:var(--warn)}
.info{padding:8px 10px;display:flex;justify-content:space-between;gap:8px;font-variant-numeric:tabular-nums}
.info .n{font-weight:600;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.info .s{color:var(--muted);font-size:12px;white-space:nowrap}

.empty{max-width:520px;margin:12vh auto;text-align:center;padding:0 20px}
.empty h1{font-size:22px;letter-spacing:-.01em;margin:0 0 8px}
.empty p{color:var(--muted);margin:0 0 20px}
.empty .row{display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
.spinner{width:28px;height:28px;border:3px solid var(--line);border-top-color:var(--accent);border-radius:50%;animation:spin .8s linear infinite;margin:0 auto 18px}
@keyframes spin{to{transform:rotate(360deg)}}

.dock{position:fixed;left:0;right:0;bottom:0;z-index:6;background:var(--panel);border-top:1px solid var(--line);box-shadow:0 -8px 24px rgba(0,0,0,.06)}
.dock .bar{padding:12px 20px}
.prog{flex:1;min-width:240px}
.prog .top{display:flex;justify-content:space-between;gap:12px;margin-bottom:6px;font-variant-numeric:tabular-nums}
.prog .top span:last-child{color:var(--muted)}
.track{height:6px;background:var(--line);border-radius:999px;overflow:hidden}
.fill{height:100%;background:var(--accent);width:0;transition:width .3s}
.errs{color:var(--err);font-size:12px;max-width:1400px;margin:0 auto;padding:0 20px 10px}
.hidden{display:none!important}
.toast{position:fixed;top:70px;left:50%;transform:translateX(-50%);background:var(--ink);color:var(--bg);padding:8px 14px;border-radius:8px;z-index:10;font-size:13px}
</style>
</head>
<body>

<header class="hidden" id="hdr">
  <div class="bar">
    <div class="brand"><span class="dot on" id="dot"></span><span id="camName">GoPro</span></div>
    <div class="meta" id="meta"></div>
    <div class="spacer"></div>
    <div class="dest">
      <span>Зберігати в</span><code id="dest" title=""></code>
      <button id="chooseDest">Змінити…</button>
      <button id="openDest" title="Відкрити у Finder">Відкрити</button>
    </div>
  </div>
</header>

<div id="empty" class="empty">
  <div class="spinner" id="spin"></div>
  <h1 id="emptyTitle">Шукаю камеру…</h1>
  <p id="connMsg">Підключи GoPro по USB, режим USB-підключення — GoPro Connect.</p>
  <div class="row">
    <button id="retry">Шукати знову</button>
    <input id="manualIp" placeholder="або IP вручну, напр. 172.26.108.51" size="30">
    <button id="manualGo">Підключитися</button>
  </div>
</div>

<div id="app" class="hidden">
  <div class="tools">
    <div class="seg" id="filters">
      <button data-f="all" class="on">Усі</button>
      <button data-f="new">Нові</button>
      <button data-f="video">Відео</button>
      <button data-f="photo">Фото</button>
    </div>
    <button class="ghost" id="selNew">Вибрати нові</button>
    <button class="ghost" id="selAll">Вибрати всі</button>
    <button class="ghost" id="selNone">Зняти вибір</button>
    <button class="ghost" id="reload">Оновити</button>
    <div class="spacer"></div>
    <span class="count" id="count"></span>
    <button class="primary" id="dl" disabled>Завантажити</button>
  </div>
  <main id="list"></main>
</div>

<div class="dock hidden" id="dock">
  <div class="bar">
    <div class="prog">
      <div class="top"><span id="pName"></span><span id="pStat"></span></div>
      <div class="track"><div class="fill" id="pFill"></div></div>
    </div>
    <button id="cancel">Зупинити</button>
  </div>
  <div class="errs" id="errs"></div>
</div>

<script>
const $ = s => document.querySelector(s);
let items = [], sel = new Set(), filter = 'all', anchor = null, connected = false;
let doneSet = new Set(), queuedSet = new Set(), polling = null, view = [];

const fmtSize = b => { if (b == null) return '—'; const u = ['B','KB','MB','GB','TB']; let i = 0;
  while (b >= 1024 && i < 4) { b /= 1024; i++; } return (i > 2 ? b.toFixed(2) : i > 1 ? b.toFixed(1) : Math.round(b)) + ' ' + u[i]; };
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmtDate = d => { if (!d) return 'Без дати'; const [y,m,dd] = d.split('-').map(Number);
  return new Date(y, m-1, dd).toLocaleDateString('uk-UA', {weekday:'short', day:'numeric', month:'long', year:'numeric'}); };

async function api(path, body) {
  const opt = body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)};
  const r = await fetch(path, opt); return r.json();
}
function toast(msg) { const t = document.createElement('div'); t.className = 'toast'; t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), 3500); }

function showEmpty(title, msg, busy) {
  connected = false;
  $('#hdr').classList.add('hidden'); $('#app').classList.add('hidden'); $('#empty').classList.remove('hidden');
  $('#emptyTitle').textContent = title; $('#connMsg').textContent = msg; $('#spin').classList.toggle('hidden', !busy);
}

function renderHeader(r) {
  $('#camName').textContent = r.cam_name || 'GoPro';
  const parts = [];
  if (r.battery != null) parts.push('🔋 ' + r.battery + '%');
  if (r.free_bytes != null) parts.push('Вільно ' + fmtSize(r.free_bytes));
  parts.push(r.cam_ip + (r.device && r.device !== '-' ? ' · ' + r.device : ''));
  $('#meta').innerHTML = parts.map(p => '<span>' + esc(p) + '</span>').join('');
}

async function connect(ip) {
  showEmpty('Шукаю камеру…', ip ? 'Підключаюся до ' + ip + '…' : 'Переглядаю мережеві інтерфейси…', true);
  let r; try { r = await api('/api/connect', ip ? {ip} : {}); } catch (e) { r = {error: String(e)}; }
  if (!r.found) { showEmpty('Камеру не знайдено', r.error || '', false); return false; }
  connected = true; renderHeader(r);
  $('#empty').classList.add('hidden'); $('#hdr').classList.remove('hidden'); $('#app').classList.remove('hidden');
  await loadMedia(); return true;
}

async function loadMedia() {
  $('#list').innerHTML = '<div class="empty"><div class="spinner"></div><p>Завантажую список файлів…</p></div>';
  const r = await api('/api/media');
  if (r.error) { $('#list').innerHTML = ''; toast('Не вдалося отримати список: ' + r.error); return; }
  items = r.items; setDest(r.dest);
  const paths = new Set(items.map(i => i.path)); for (const p of [...sel]) if (!paths.has(p)) sel.delete(p);
  render();
}

function setDest(d) { $('#dest').textContent = d; $('#dest').title = d; }
const isDone = it => it.done || doneSet.has(it.path);

function visible() {
  return items.filter(it => filter === 'all' ? true : filter === 'new' ? !isDone(it) : it.kind === filter);
}

function render() {
  view = visible();
  if (!view.length) { $('#list').innerHTML = '<div class="empty"><p>' + (items.length ? 'Під фільтр нічого не потрапило.' : 'На карті немає файлів.') + '</p></div>'; updateCount(); return; }
  let html = '', curDate = null, idx = 0;
  for (const it of view) {
    if (it.date !== curDate) {
      if (curDate !== null) html += '</div>';
      curDate = it.date;
      html += '<h2>' + esc(fmtDate(curDate)) + ' <button class="ghost" data-day="' + esc(curDate) + '">вибрати день</button></h2><div class="grid">';
    }
    const s = sel.has(it.path), done = isDone(it), q = queuedSet.has(it.path);
    html += '<div class="card' + (s ? ' sel' : '') + '" data-i="' + idx + '">' +
      '<img class="thumb" loading="lazy" alt="" src="/api/thumb?path=' + encodeURIComponent(it.path) + '" onerror="this.style.visibility=\'hidden\'">' +
      '<div class="check">' + (s ? '✓' : '') + '</div>' +
      (done ? '<div class="badge done">завантажено</div>' : q ? '<div class="badge queued">у черзі</div>' : it.kind === 'video' ? '<div class="badge">відео</div>' : '') +
      '<div class="info"><span class="n" title="' + esc(it.name) + '">' + esc(it.name) + '</span><span class="s">' + esc(it.time) + ' · ' + fmtSize(it.size) + '</span></div></div>';
    idx++;
  }
  html += '</div>';
  $('#list').innerHTML = html; updateCount();
}

function updateCount() {
  let bytes = 0; for (const it of items) if (sel.has(it.path)) bytes += it.size;
  const newCount = items.filter(i => !isDone(i)).length;
  $('#count').textContent = sel.size ? 'Вибрано ' + sel.size + ' · ' + fmtSize(bytes) : items.length + ' файлів · нових ' + newCount;
  $('#dl').disabled = !sel.size; $('#dl').textContent = sel.size ? 'Завантажити ' + sel.size : 'Завантажити';
}

$('#list').addEventListener('click', e => {
  const day = e.target.closest('[data-day]');
  if (day) { const d = day.dataset.day; const dayItems = view.filter(i => i.date === d);
    const all = dayItems.every(i => sel.has(i.path)); dayItems.forEach(i => all ? sel.delete(i.path) : sel.add(i.path)); render(); return; }
  const card = e.target.closest('.card'); if (!card) return;
  const i = +card.dataset.i, path = view[i].path;
  if (e.shiftKey && anchor !== null) {
    const [a, b] = [Math.min(anchor, i), Math.max(anchor, i)], on = sel.has(view[anchor].path);
    for (let k = a; k <= b; k++) on ? sel.add(view[k].path) : sel.delete(view[k].path);
  } else { sel.has(path) ? sel.delete(path) : sel.add(path); anchor = i; }
  render();
});

$('#filters').addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return;
  filter = b.dataset.f; document.querySelectorAll('#filters button').forEach(x => x.classList.toggle('on', x === b)); anchor = null; render(); });
$('#selAll').onclick = () => { view.forEach(i => sel.add(i.path)); render(); };
$('#selNew').onclick = () => { items.filter(i => !isDone(i)).forEach(i => sel.add(i.path)); render(); };
$('#selNone').onclick = () => { sel.clear(); anchor = null; render(); };
$('#reload').onclick = () => loadMedia();
$('#retry').onclick = () => connect();
$('#manualGo').onclick = () => { const ip = $('#manualIp').value.trim(); if (ip) connect(ip); };
$('#manualIp').addEventListener('keydown', e => { if (e.key === 'Enter') $('#manualGo').click(); });
$('#chooseDest').onclick = async () => { const r = await api('/api/choose-dest', {}); if (r.changed) { setDest(r.dest); doneSet.clear(); await loadMedia(); } };
$('#openDest').onclick = () => api('/api/open-dest', {});
$('#cancel').onclick = () => api('/api/cancel', {});

$('#dl').onclick = async () => {
  const paths = items.filter(i => sel.has(i.path) && !isDone(i)).map(i => i.path);
  const skipped = sel.size - paths.length;
  if (!paths.length) { toast('Усі вибрані файли вже завантажено'); return; }
  paths.forEach(p => queuedSet.add(p));
  const r = await api('/api/download', {paths});
  if (skipped) toast('Пропущено вже завантажених: ' + skipped);
  sel.clear(); render(); if (r.added) startPolling();
};

function startPolling() { if (!polling) { polling = setInterval(poll, 700); poll(); } }

async function poll() {
  let p; try { p = await api('/api/progress'); } catch { return; }
  let changed = false;
  for (const d of p.done) if (!doneSet.has(d)) { doneSet.add(d); changed = true; }
  const q = new Set(); if (p.current) q.add(p.current.path);
  // сервер віддає чергу лічильником; позначаємо «у черзі» те, що вибрали й ще не завантажили
  for (const it of items) if (queuedSet.has(it.path) && !doneSet.has(it.path)) q.add(it.path);
  if (!p.active) q.clear();
  if (q.size !== queuedSet.size) changed = true; queuedSet = q;

  $('#dock').classList.toggle('hidden', !p.active && !p.errors.length);
  if (p.current) {
    const c = p.current, pct = c.total ? c.bytes / c.total * 100 : 0;
    const left = p.speed > 0 ? Math.round((c.total - c.bytes + p.queue_bytes) / p.speed) : null;
    $('#pName').textContent = c.name + (p.queue ? '  ·  ще ' + p.queue + ' у черзі' : '');
    $('#pStat').textContent = fmtSize(c.bytes) + ' / ' + fmtSize(c.total) + (p.speed ? '  ·  ' + fmtSize(p.speed) + '/с' : '') +
      (left != null ? '  ·  ~' + (left > 90 ? Math.round(left / 60) + ' хв' : left + ' с') : '');
    $('#pFill').style.width = pct.toFixed(1) + '%';
  } else if (!p.active) {
    $('#pName').textContent = 'Готово'; $('#pStat').textContent = doneSet.size + ' файлів завантажено'; $('#pFill').style.width = '100%';
    clearInterval(polling); polling = null;
  }
  $('#errs').innerHTML = p.errors.map(e => esc(e.name) + ': ' + esc(e.error)).join('<br>');
  $('#cancel').classList.toggle('hidden', !p.active);
  if (changed) render();
}

// автопошук, поки камеру не знайдено; перевірка зв’язку, поки знайдено
setInterval(async () => {
  if (!connected) { if ($('#spin').classList.contains('hidden')) connect(); return; }
  try { const r = await api('/api/status'); if (r.found) renderHeader(r); else showEmpty('Зв’язок із камерою втрачено', r.error || 'Камера відключилася або заснула.', false); } catch {}
}, 5000);

connect().then(() => api('/api/progress').then(p => { if (p.active) startPolling(); }));
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- main

def main():
    threading.Thread(target=keep_alive, daemon=True).start()
    port = UI_PORT
    for _ in range(20):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            port += 1
    else:
        sys.exit("Не знайшов вільного порту для інтерфейсу")
    url = f"http://127.0.0.1:{port}/"
    print(f"GoPro Offload: {url}  (Ctrl+C — вихід)")
    if not os.environ.get("GOPRO_NO_BROWSER"):
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nБувай!")


if __name__ == "__main__":
    main()
