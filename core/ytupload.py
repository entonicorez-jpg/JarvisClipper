"""Caricamento diretto su YouTube (API ufficiali YouTube Data v3), senza finestre da cliccare.

- collegamento una volta sola: client OAuth "App desktop" del tuo progetto Google Cloud, consenso nel browser
  (redirect su http://127.0.0.1:8766/ raccolto da un mini server locale, oppure codice incollato a mano);
- caricamento ripristinabile a pezzi da 64 MB (riprende da dove era arrivato se la rete salta);
- può aspettare che FilmCraft finisca di esportare (file fermo per 2 minuti) prima di partire.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
PORT = 8766
REDIRECT = f"http://127.0.0.1:{PORT}/"
CHUNK = 64 * 1024 * 1024

STATE = {"running": False, "phase": "", "progress": 0.0, "msg": "", "error": "", "video_id": "", "url": "",
         "file": "", "sent": 0, "total": 0, "started": 0, "log": []}
_code = {"code": None}


def _log(m):
    STATE["msg"] = m
    STATE["log"] = (STATE["log"] + [time.strftime("%H:%M:%S ") + m])[-60:]


def _req(url, data=None, headers=None, method=None, timeout=120):
    r = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as f:
            return f.status, dict(f.headers), f.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


# ------------------------------------------------------------------ collegamento
def auth_url(client_id):
    q = {"client_id": client_id, "redirect_uri": REDIRECT, "response_type": "code", "scope": SCOPES,
         "access_type": "offline", "prompt": "consent select_account", "include_granted_scopes": "true"}
    return AUTH + "?" + urllib.parse.urlencode(q)


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "code" in q:
            _code["code"] = q["code"][0]
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write("<h2>Jarvis Clipper collegato a YouTube ✓</h2>Puoi chiudere questa pagina.".encode("utf-8"))

    def log_message(self, *a):
        pass


def listen(on_code, timeout=900):
    """Mini server su 127.0.0.1:8766 che raccoglie il codice del consenso."""
    def run():
        try:
            srv = HTTPServer(("127.0.0.1", PORT), _H)
        except OSError:
            return
        srv.timeout = 2
        t0 = time.time()
        _code["code"] = None
        while time.time() - t0 < timeout and not _code["code"]:
            srv.handle_request()
        srv.server_close()
        if _code["code"]:
            try:
                on_code(_code["code"])
            except Exception as e:
                STATE["error"] = str(e)
    threading.Thread(target=run, daemon=True).start()


def exchange(client_id, client_secret, code):
    code = code.strip()
    if code.startswith("http"):
        code = urllib.parse.parse_qs(urllib.parse.urlparse(code).query).get("code", [""])[0]
    body = urllib.parse.urlencode({"code": code, "client_id": client_id, "client_secret": client_secret,
                                   "redirect_uri": REDIRECT, "grant_type": "authorization_code"}).encode()
    st, _, raw = _req(TOKEN, body, {"Content-Type": "application/x-www-form-urlencoded"}, "POST")
    d = json.loads(raw or b"{}")
    if st != 200 or "refresh_token" not in d:
        raise RuntimeError(f"Google non ha dato il permesso ({d.get('error_description') or d.get('error') or st})")
    return d


def access_token(c):
    body = urllib.parse.urlencode({"client_id": c["yt_client_id"], "client_secret": c["yt_client_secret"],
                                   "refresh_token": c["yt_refresh"], "grant_type": "refresh_token"}).encode()
    st, _, raw = _req(TOKEN, body, {"Content-Type": "application/x-www-form-urlencoded"}, "POST")
    d = json.loads(raw or b"{}")
    if st != 200:
        raise RuntimeError(f"Collegamento a YouTube scaduto, ricollega ({d.get('error') or st})")
    return d["access_token"]


def channel(c):
    tok = access_token(c)
    st, _, raw = _req(f"{API}/channels?part=snippet&mine=true", headers={"Authorization": f"Bearer {tok}"})
    d = json.loads(raw or b"{}")
    it = (d.get("items") or [{}])[0]
    return {"id": it.get("id", ""), "title": (it.get("snippet") or {}).get("title", "")}


# ------------------------------------------------------------------ caricamento
def wait_ready(path, stable=120, stop=lambda: False):
    """Aspetta che il file esista e non cresca più per `stable` secondi (export finito)."""
    last, since = -1, time.time()
    while not stop():
        size = os.path.getsize(path) if os.path.exists(path) else -1
        if size > 0 and size == last:
            if time.time() - since >= stable:
                return size
        else:
            last, since = size, time.time()
        STATE["phase"] = "attesa"
        _log(f"Aspetto che finisca l'esportazione… ({size / 1e9:.2f} GB)" if size > 0 else "Aspetto che compaia il file…")
        time.sleep(10)
    raise RuntimeError("Annullato")


def upload(c, path, meta, wait=True, stop=lambda: False):
    STATE.update(running=True, phase="", progress=0.0, error="", video_id="", url="", file=path, sent=0, total=0,
                 started=time.time(), log=[])
    try:
        if wait:
            wait_ready(path, stop=stop)
        total = os.path.getsize(path)
        STATE["total"] = total
        body = {"snippet": {"title": meta.get("title", "")[:100], "description": meta.get("description", "")[:5000],
                            "tags": meta.get("tags") or [], "categoryId": str(meta.get("category", "20")),
                            "defaultLanguage": "it", "defaultAudioLanguage": "it"},
                "status": {"privacyStatus": meta.get("privacy", "private"), "selfDeclaredMadeForKids": False,
                           "embeddable": True}}
        if meta.get("publishAt"):
            body["status"]["publishAt"] = meta["publishAt"]
            body["status"]["privacyStatus"] = "private"
        tok = access_token(c)
        st, h, raw = _req(f"{UPLOAD}?uploadType=resumable&part=snippet,status", json.dumps(body).encode(),
                          {"Authorization": f"Bearer {tok}", "Content-Type": "application/json; charset=UTF-8",
                           "X-Upload-Content-Length": str(total), "X-Upload-Content-Type": "video/*"}, "POST")
        loc = h.get("Location") or h.get("location")
        if st != 200 or not loc:
            raise RuntimeError(f"YouTube ha rifiutato il caricamento ({st}: {raw[:300].decode('utf-8', 'ignore')})")
        STATE["phase"] = "caricamento"
        sent, fails = 0, 0
        with open(path, "rb") as f:
            while sent < total:
                if stop():
                    raise RuntimeError("Annullato")
                f.seek(sent)
                chunk = f.read(min(CHUNK, total - sent))
                end = sent + len(chunk) - 1
                try:
                    st, h, raw = _req(loc, chunk, {"Authorization": f"Bearer {tok}", "Content-Length": str(len(chunk)),
                                                    "Content-Range": f"bytes {sent}-{end}/{total}"}, "PUT", timeout=900)
                except Exception as e:  # rete saltata: chiede a YouTube dove era arrivato
                    st, h, raw = 0, {}, str(e).encode()
                if st in (200, 201):
                    d = json.loads(raw)
                    STATE.update(video_id=d.get("id", ""), url=f"https://studio.youtube.com/video/{d.get('id', '')}/edit",
                                 progress=1.0, sent=total, phase="fatto")
                    _log(f"Caricato ✓ ({d.get('id', '')}) — YouTube ora lo elabora")
                    return d
                if st == 308:
                    rng = h.get("Range") or h.get("range")
                    sent = int(rng.split("-")[1]) + 1 if rng else 0
                    fails = 0
                elif st == 401:
                    tok = access_token(c)
                else:
                    fails += 1
                    if fails > 12:
                        raise RuntimeError(f"Caricamento interrotto ({st}: {raw[:200].decode('utf-8', 'ignore')})")
                    time.sleep(min(60, 5 * fails))
                    tok = access_token(c)
                    st2, h2, _ = _req(loc, b"", {"Authorization": f"Bearer {tok}", "Content-Length": "0",
                                                  "Content-Range": f"bytes */{total}"}, "PUT")
                    if st2 == 308:
                        rng = h2.get("Range") or h2.get("range")
                        sent = int(rng.split("-")[1]) + 1 if rng else 0
                    elif st2 in (200, 201):
                        continue
                STATE["sent"] = sent
                STATE["progress"] = sent / total
                el = time.time() - STATE["started"]
                speed = sent / max(1.0, el)
                eta = (total - sent) / max(1.0, speed)
                _log(f"Carico su YouTube… {sent / 1e9:.2f}/{total / 1e9:.2f} GB · {speed * 8 / 1e6:.0f} Mbit/s · ~{eta / 60:.0f} min")
    except Exception as e:
        STATE["error"] = str(e)
        STATE["phase"] = "errore"
        _log(f"Errore: {e}")
        raise
    finally:
        STATE["running"] = False
