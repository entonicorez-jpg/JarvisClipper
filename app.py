"""Jarvis Clipper - trova le clip virali di un VOD Kick o Twitch o di una registrazione.
Avvio: python app.py  (si apre il browser su http://127.0.0.1:7865)
"""
import json, os, re, sys, threading, time, traceback, webbrowser
from flask import Flask, jsonify, request, send_file, send_from_directory, abort

FROZEN = getattr(sys, "frozen", False)
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))  # file dell'app (sola lettura)
sys.path.insert(0, BASE)
from core import media, analyze, render, shortfx, premiere, gpu, autoedit, updater, kdenlive, filmcraft, impara, publish, layout as lay  # noqa: E402

# dati scrivibili: accanto allo script, oppure in %LOCALAPPDATA%\JarvisClipper se è l'app installata
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "JarvisClipper") if FROZEN else BASE
PROJ_DIR = os.path.join(DATA_DIR, "progetti")
CFG_PATH = os.path.join(DATA_DIR, "config.json")
WINDOW = None  # finestra pywebview quando gira come app desktop
USER_DIR = os.path.join(os.path.expanduser("~"), "Videos", "JarvisClipper")
os.makedirs(PROJ_DIR, exist_ok=True)
os.makedirs(USER_DIR, exist_ok=True)

DEFAULT_CFG = {"api_key": "", "ai_model": "claude-sonnet-5-5", "gemini_key": "", "gemini_model": "", "ai_video": False,
               "ai_prompts": [], "impara": True, "model": "small", "max_clips": 15,
               "split": 0.4, "min_len": 15, "max_len": 59, "pre": 14, "post": 8, "lang": "it",
               "yt_client_id": "", "yt_client_secret": "", "yt_refresh": "", "yt_channel": ""}

app = Flask(__name__, static_folder=os.path.join(BASE, "static"))
LOCK = threading.RLock()
JOBS = {}  # pid -> {"stop": bool}


# ------------------------------------------------------------------ storage
def cfg():
    c = dict(DEFAULT_CFG)
    if os.path.exists(CFG_PATH):
        try:
            c.update(json.load(open(CFG_PATH, encoding="utf-8")))
        except Exception:
            pass
    return c


def pdir(pid):
    if not re.fullmatch(r"[\w-]+", pid or ""):
        abort(404)
    return os.path.join(PROJ_DIR, pid)


def load(pid):
    with LOCK:
        f = os.path.join(pdir(pid), "project.json")
        if not os.path.exists(f):
            abort(404)
        return json.load(open(f, encoding="utf-8"))


def save(p):
    with LOCK:
        d = pdir(p["id"]); os.makedirs(d, exist_ok=True)
        tmp = os.path.join(d, "project.tmp")
        json.dump(p, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(tmp, os.path.join(d, "project.json"))


def update(pid, **kw):
    with LOCK:
        p = load(pid); p.update(kw); save(p); return p


def set_job(pid, **kw):
    with LOCK:
        p = load(pid); j = p.get("job") or {}
        if "log" in kw:
            j.setdefault("log", []).append(time.strftime("%H:%M:%S ") + kw.pop("log"))
            j["log"] = j["log"][-60:]
        j.update(kw); p["job"] = j; save(p); return p


def start_job(pid, name, fn):
    if pid in JOBS and JOBS[pid].get("alive"):
        return False
    JOBS[pid] = {"stop": False, "alive": True}
    set_job(pid, name=name, running=True, progress=0, msg="Avvio…", error=None)

    def wrap():
        try:
            fn()
            set_job(pid, running=False, progress=1)
        except Exception as e:
            traceback.print_exc()
            msg = ANSI.sub("", str(e)).replace("ERROR: ", "")
            set_job(pid, running=False, error=msg, msg="Errore: " + msg, log="ERRORE " + msg)
        finally:
            JOBS[pid]["alive"] = False
            if name != "previews" and PREVQ.get(pid):
                start_job(pid, "previews", lambda: run_prev_queue(pid))
    threading.Thread(target=wrap, daemon=True).start()
    return True


PREVQ = {}  # pid -> set di id clip con l'anteprima da rifare


def queue_previews(pid, ids):
    """Rifà le anteprime di queste clip appena può (anche mentre ne sta già facendo altre)."""
    with LOCK:
        PREVQ.setdefault(pid, set()).update(int(i) for i in ids)
    start_job(pid, "previews", lambda: run_prev_queue(pid))


def run_prev_queue(pid):
    trh = {}
    done = 0
    while True:
        with LOCK:
            q = PREVQ.get(pid) or set()
            if not q:
                break
            cid = min(q); q.discard(cid)
            left = len(q)
        render_previews(pid, only=[cid], trh=trh, label=f" ({done + 1}/{done + 1 + left})")
        done += 1


def stopped(pid):
    return JOBS.get(pid, {}).get("stop", False)


# ------------------------------------------------------------------ fasi
def job_prepare(pid, source):
    p = load(pid)
    src = source.strip().strip('"')
    if re.match(r"https?://", src):
        set_job(pid, msg="Scarico il VOD…", log="Download: " + src)
        src = download(pid, src)
        update(pid, src_path=src, name=os.path.splitext(os.path.basename(src))[0])
    if not os.path.exists(src):
        raise RuntimeError("File non trovato: " + src)
    set_job(pid, msg="Leggo il video…", progress=0.95)
    info = media.probe(src)
    d = pdir(pid); frames = []
    for i, f in enumerate((0.12, 0.35, 0.6, 0.85)):
        fp = os.path.join(d, f"frame_{i}.jpg")
        if media.extract_frame(src, info["dur"] * f, fp):
            frames.append(f"frame_{i}.jpg")
    c = cfg()
    L = lay.default_layout(info, c["split"])
    cam = lay.auto_cam([os.path.join(d, f) for f in frames], info, c["split"])
    if cam:
        L["cam"], L["auto"] = cam, True
    update(pid, src_path=src, info=info, frames=frames, layout=L, edit_cam=L["cam"], range=[0.0, info["dur"]],
           status="overview",
           out_dir=os.path.join(os.path.dirname(src), os.path.splitext(os.path.basename(src))[0][:60] + "_JarvisClips"))
    set_job(pid, log=f"Video {info['w']}x{info['h']} {info['fps']:.2f}fps, {media.tc(info['dur'])}")
    build_overview(pid, src, info)
    update(pid, status="range")
    set_job(pid, msg="Scegli la parte del VOD da usare")


def build_overview(pid, src, info):
    """Volume ogni 0.5 s (salvato e riusato dalle analisi) + striscia di miniature per la timeline."""
    import numpy as np
    d = pdir(pid); dur = info["dur"]
    prog = {"a": 0.0, "t": 0.0}

    def upd():
        set_job(pid, progress=0.95 * (0.5 * prog["a"] + 0.5 * prog["t"]), msg="Preparo la panoramica del VOD (volume e miniature)…")

    def thumbs():
        n = int(min(400, max(40, dur / 15)))
        media.run(["-y", "-hide_banner", "-loglevel", "error", "-skip_frame", "nokey", "-i", src, "-an",
                   "-vf", f"fps={n / dur:.6f},scale=160:90,tile={n}x1", "-frames:v", "1", "-q:v", "5",
                   os.path.join(d, "strip.jpg")])
        update(pid, strip={"file": "strip.jpg", "n": n})
        prog["t"] = 1.0; upd()
    th = threading.Thread(target=thumbs, daemon=True); th.start()
    half = analyze.audio_energy(src, dur, lambda f: (prog.__setitem__("a", f), upd()), lambda: stopped(pid))
    np.save(os.path.join(d, "energy.npy"), half)
    th.join()


def load_half(pid):
    import numpy as np
    f = os.path.join(pdir(pid), "energy.npy")
    return np.load(f) if os.path.exists(f) else None


ANSI = re.compile(r"\x1b\[[0-9;]*m")
KICK_RE = re.compile(r"kick\.com/(?:(?P<ch>[\w-]+)/videos?|video)/(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def http_json(url):
    """GET JSON passando Cloudflare (curl_cffi imita Chrome); ripiego su urllib."""
    try:
        from curl_cffi import requests as cr
        r = cr.get(url, impersonate="chrome", timeout=30)
        if r.status_code == 200:
            return r.json()
        err = f"HTTP {r.status_code}"
    except Exception as e:
        err = str(e)
    try:
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36",
                                                   "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except Exception as e2:
        raise RuntimeError(f"Kick non risponde ({err} / {e2})")


def kick_vod(url):
    """Ritorna (link m3u8, titolo) di un VOD Kick usando l'API di Kick."""
    m = KICK_RE.search(url)
    if not m:
        return None
    uuid, ch = m.group("uuid"), m.group("ch")
    src, title = None, None
    try:
        d = http_json(f"https://kick.com/api/v1/video/{uuid}")
        src = d.get("source")
        ls = d.get("livestream") or {}
        title = ls.get("session_title")
        ch = ch or (ls.get("channel") or {}).get("slug")
    except Exception:
        if not ch:
            raise
    if not src and ch:
        for v in http_json(f"https://kick.com/api/v2/channels/{ch}/videos"):
            if (v.get("video") or {}).get("uuid") == uuid:
                src, title = v.get("source"), v.get("session_title"); break
    if not src:
        raise RuntimeError("Kick non mi dà il link di questo VOD (è privato o è stato cancellato?)")
    return src, f"{ch or 'kick'} - {title or uuid}"


def ytdl(pid, url, tmpl):
    import yt_dlp

    def hook(d):
        if stopped(pid):
            raise RuntimeError("Annullato")
        if d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            frac = d.get("downloaded_bytes", 0) / tot if tot else 0
            if d.get("fragment_count"):
                frac = (d.get("fragment_index") or 0) / d["fragment_count"]
            set_job(pid, progress=0.9 * frac, msg=f"Scarico il VOD… {frac * 100:.0f}%")
    opts = {"outtmpl": tmpl,
            "format": "bv*+ba/b", "merge_output_format": "mp4", "concurrent_fragment_downloads": 8,
            "progress_hooks": [hook], "quiet": True, "noprogress": True, "windowsfilenames": True,
            "ffmpeg_location": media.ffmpeg_exe()}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=True)
        rd = info.get("requested_downloads") or []
        path = rd[0].get("filepath") if rd else y.prepare_filename(info)
    if not os.path.exists(path):
        base = os.path.splitext(path)[0]
        for ext in (".mp4", ".mkv", ".ts", ".mpg", ".webm"):
            if os.path.exists(base + ext):
                path = base + ext; break
    return path


def download(pid, url):
    out = os.path.join(USER_DIR, "VOD")
    os.makedirs(out, exist_ok=True)
    url = url.split("?")[0] if ("kick.com" in url or "twitch.tv" in url) else url
    if "twitch.tv" in url and not re.search(r"twitch\.tv/(videos/\d+|\w+/clip/|\w+/v/\d+)|clips\.twitch\.tv/", url, re.I):
        raise RuntimeError("Questo link di Twitch non è un VOD: apri il video passato del canale (twitch.tv/videos/…) e copia quel link")
    # 1) yt-dlp sul link originale (se il VOD è già scaricato lo riusa subito)
    try:
        return ytdl(pid, url, os.path.join(out, "%(uploader)s - %(title).70s [%(id).12s].%(ext)s"))
    except Exception as e:
        if "Annullato" in str(e) or not KICK_RE.search(url):
            raise
        first = ANSI.sub("", str(e))
    # 2) ripiego: link del video chiesto direttamente all'API di Kick
    set_job(pid, log="yt-dlp non ce la fa (" + first[:100] + "), provo con l'API di Kick")
    try:
        kv = kick_vod(url)
    except Exception as e:
        raise RuntimeError(f"Non riesco a scaricare questo VOD. yt-dlp: {first[:150]} | Kick: {e}")
    set_job(pid, msg="Trovato il VOD su Kick, scarico…", log="Kick: " + kv[1])
    name = re.sub(r'[\\/:*?"<>|]+', "", kv[1])[:90].strip()
    update(pid, name=name)
    return ytdl(pid, kv[0], os.path.join(out, name + ".%(ext)s"))


def job_analyze(pid, opts):
    p = load(pid)
    c = cfg(); c.update(opts or {})
    c["range"] = p.get("range") or [0, p["info"]["dur"]]
    c["_half"] = load_half(pid)
    set_job(pid, log=f"Analisi avviata su {media.tc(c['range'][0])} → {media.tc(c['range'][1])}")
    clips = analyze.analyze(p["src_path"], p["info"], p["layout"], c,
                            lambda f, m: set_job(pid, progress=0.9 * f, msg=m),
                            lambda m: set_job(pid, log=m), lambda: stopped(pid))
    st = shortfx.settings(cfg())
    half_full = load_half(pid)
    for cl in clips:
        cl["selected"] = cl["score"] >= 60
        cl["preview"] = None
        cl["fx"] = shortfx.default_fx(cl, half_full, st)
    if c.get("impara", True):
        try:
            impara.learn()
            clips = impara.apply_clips(clips, p["info"]["dur"], lambda m: set_job(pid, log=m))
        except Exception as e:
            set_job(pid, log=f"Stile imparato non applicato: {e}")
    update(pid, clips=clips, status="clips", layout_ver=p.get("layout_ver", 0))
    set_job(pid, log=f"Trovate {len(clips)} clip")
    render_previews(pid, 0.9)


def clip_censor(p, c):
    if not p.get("clip_censor"):
        return None
    from core import words as W
    return W.censor_ranges(c.get("words") or [])


def clip_words(pid, p, c, trh):
    """Parole buone per i sottotitoli della clip (modello grande sulla scheda video; salvate nella clip)."""
    a, b = float(c["start"]), float(c["end"])
    r = c.get("capw_range")
    if c.get("capwords") is not None and r and r[0] <= a + 0.05 and r[1] >= b - 0.05:
        return c["capwords"]
    from core import fc_transcribe
    if "tr" not in trh:
        set_job(pid, msg="Carico il modello per i sottotitoli (la prima volta lo scarica, ~1,5 GB)…")
        import gc
        gc.collect()  # libera il modello della ricerca clip prima di caricare quello grande
        trh["tr"] = fc_transcribe.load(cfg().get("lang", "it"), None)
    set_job(pid, msg=f"Trascrivo la clip {c['id']} per i sottotitoli…")
    ra, rb = max(0.0, a - 1.0), min(p["info"]["dur"], b + 1.0)
    w = fc_transcribe.words_for(trh["tr"], p["src_path"], ra, rb, cfg().get("lang", "it"))
    with LOCK:
        q = load(pid)
        for qc in q["clips"]:
            if qc["id"] == c["id"]:
                qc["capwords"], qc["capw_range"] = w, [ra, rb]
        save(q)
    return w


def render_clip(pid, p, c, out, preview, trh, progress=lambda f: None):
    """Short verticale della clip: con zoom/titolo/sottotitoli se ci sono, se no il render veloce."""
    st = shortfx.settings(cfg())
    fx = c.get("fx")
    if fx is None:
        fx = shortfx.default_fx(c, load_half(pid), st)
        with LOCK:
            q = load(pid)
            for qc in q["clips"]:
                if qc["id"] == c["id"]:
                    qc["fx"] = fx
            save(q)
    words = None
    if fx.get("caps"):
        try:
            words = clip_words(pid, p, c, trh)
        except Exception as e:
            set_job(pid, log=f"Sottotitoli della clip {c['id']} non fatti: {e}")
    g = fx.get("gancio")
    if g and float(g["e"]) - float(g["s"]) > 0.3:
        # gancio: il momento più forte (zoomato) prima, poi la clip da capo; due pezzi uniti senza ricodificare
        gfx = {"zooms": [{"s": g["s"], "e": g["e"], "z": max(1.3, float(st.get("zoom") or 1.3) + 0.05), "out": 0.15}],
               "caps": fx.get("caps"), "cap": fx.get("cap"), "title": {"on": False, "text": "", "s": g["s"], "e": g["s"]}}
        part1, part2 = out + ".gancio.mp4", out + ".resto.mp4"
        shortfx.render(p["src_path"], p["info"], p["layout"], float(g["s"]), float(g["e"]), part1, gfx, st, words,
                       preview=preview, censor=clip_censor(p, c), progress=lambda f: progress(0.1 * f), stop=lambda: stopped(pid))
        fx2 = dict(fx); fx2.pop("gancio", None)
        fx2.setdefault("zooms", [])
        shortfx.render(p["src_path"], p["info"], p["layout"], c["start"], c["end"], part2, fx2, st, words,
                       preview=preview, censor=clip_censor(p, c), progress=lambda f: progress(0.1 + 0.9 * f), stop=lambda: stopped(pid))
        lst = out + ".lista.txt"
        with open(lst, "w", encoding="utf-8") as f:
            for q in (part1, part2):
                f.write("file '" + q.replace("\\", "/").replace("'", "'\\''") + "'\n")
        r = media.run(["-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", lst, "-c", "copy",
                       "-movflags", "+faststart", out])
        if r.returncode != 0 or not os.path.exists(out) or os.path.getsize(out) < 1000:
            media.run(["-y", "-hide_banner", "-loglevel", "error", "-i", part1, "-i", part2, "-filter_complex",
                       "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a]", "-map", "[v]", "-map", "[a]"]
                      + media.venc("preview" if preview else "high") + ["-c:a", "aac", "-b:a", "192k", out])
        for q in (part1, part2, lst):
            try:
                os.remove(q)
            except OSError:
                pass
        return out
    if shortfx.needs_fx(fx, st, words):
        return shortfx.render(p["src_path"], p["info"], p["layout"], c["start"], c["end"], out, fx, st, words,
                              preview=preview, censor=clip_censor(p, c), progress=progress, stop=lambda: stopped(pid))
    return render.render(p["src_path"], p["info"], p["layout"], c["start"], c["end"], out, preview=preview, censor=clip_censor(p, c))


def render_previews(pid, base=0.0, only=None, trh=None, label=""):
    p = load(pid)
    trh = {} if trh is None else trh
    todo = [c for c in p["clips"] if (only is None or c["id"] in only)]
    for k, c in enumerate(todo):
        if stopped(pid):
            raise RuntimeError("Annullato")
        msg = f"Preparo le anteprime verticali {k + 1}/{len(todo)}…" if not label else f"Aggiorno l'anteprima della clip {c['id']}{label}…"
        set_job(pid, progress=base + (1 - base) * k / max(1, len(todo)), msg=msg)
        ver = int(time.time() * 1000) % 10 ** 8
        name = f"prev_{c['id']}_{ver}.mp4"
        render_clip(pid, p, c, os.path.join(pdir(pid), name), True, trh)
        with LOCK:
            q = load(pid)
            for qc in q["clips"]:
                if qc["id"] == c["id"]:
                    old = qc.get("preview")
                    qc["preview"] = name
                    if old and old != name:
                        try:
                            os.remove(os.path.join(pdir(pid), old))
                        except OSError:
                            pass
            save(q)
    set_job(pid, msg="Anteprime pronte")


def job_export(pid, ids, do_render, to_filmcraft=False):
    p = load(pid)
    sel = [c for c in p["clips"] if c["id"] in ids]
    if not sel:
        raise RuntimeError("Nessuna clip selezionata")
    out = p["out_dir"]; os.makedirs(out, exist_ok=True)
    rendered = {}
    trh = {}
    if do_render:
        for k, c in enumerate(sel):
            if stopped(pid):
                raise RuntimeError("Annullato")
            set_job(pid, progress=k / len(sel), msg=f"Renderizzo la clip {k + 1}/{len(sel)} in 1080x1920…")
            safe = re.sub(r'[\\/:*?"<>|]+', "", c.get("title", ""))[:40].strip()
            fp = os.path.join(out, f"Clip_{c['id']:02d}_{c['score']}_{safe}.mp4".replace(" ", "_"))
            render_clip(pid, p, c, fp, False, trh,
                        lambda f, k=k: set_job(pid, progress=(k + f) / len(sel)))
            rendered[c["id"]] = fp
    stamp = time.strftime("%Y%m%d_%H%M%S")
    kind = "FilmCraft" if to_filmcraft else "Premiere"
    xml = os.path.join(out, f"{p.get('name', 'clips')[:50]}_{kind}_{stamp}.xml")
    folder = f"Clip Jarvis {time.strftime('%H:%M')} - {p.get('name', '')[:40]}" if to_filmcraft else "Jarvis Clipper"
    light = {}
    if to_filmcraft:
        # pezzi leggeri della VOD: frame rate costante e un keyframe ogni mezzo secondo (le VOD di
        # Kick/OBS sono a frame rate variabile con keyframe radi: FilmCraft le legge a fatica)
        ldir = os.path.join(out, "Media leggeri")
        os.makedirs(ldir, exist_ok=True)
        fps, tb, _ = media.edit_rate(p["info"])
        for k, c in enumerate(sel):
            if stopped(pid):
                raise RuntimeError("Annullato")
            set_job(pid, progress=k / len(sel), msg=f"Preparo il video leggero per FilmCraft {k + 1}/{len(sel)}…")
            off = max(0.0, c["start"] - 3.0)
            ldur = min(p["info"]["dur"], c["end"] + 3.0) - off
            lp = os.path.join(ldir, f"Clip_{c['id']:02d}_{int(c['start'])}.mp4")
            if not os.path.exists(lp):
                r = media.run(["-y", "-hide_banner", "-loglevel", "error", "-ss", f"{off:.3f}", "-t", f"{ldur:.3f}", "-i", p["src_path"],
                               "-map", "0:v:0", "-map", "0:a:0?", "-fps_mode", "cfr", "-r", f"{fps:.5f}"]
                              + media.venc("edit", gop=max(2, round(fps / 2)))
                              + ["-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-movflags", "+faststart", lp + ".part.mp4"])
                if r.returncode != 0 or not os.path.exists(lp + ".part.mp4"):
                    set_job(pid, log=f"Video leggero non creato per la clip {c['id']} (uso la VOD intera): {r.stderr[-200:]}")
                    continue
                os.replace(lp + ".part.mp4", lp)
            light[c["id"]] = (lp, off, ldur)
    # zoom, sottotitoli e titolo come livelli separati (modificabili) nella sequenza
    layers = {}
    st = shortfx.settings(cfg())
    ldir2 = os.path.join(out, "Livelli Jarvis", stamp)
    for k, c in enumerate(sel):
        if stopped(pid):
            raise RuntimeError("Annullato")
        fx = c.get("fx")
        if not fx:
            continue
        set_job(pid, progress=k / len(sel), msg=f"Preparo titolo, sottotitoli e zoom a livelli {k + 1}/{len(sel)}…")
        words = None
        if fx.get("caps"):
            try:
                words = clip_words(pid, load(pid), c, trh)
            except Exception as e:
                set_job(pid, log=f"Sottotitoli della clip {c['id']} non fatti: {e}")
        try:
            layers[c["id"]] = shortfx.export_layers(c, fx, st, words, p["layout"], ldir2)
        except Exception as e:
            set_job(pid, log=f"Livelli della clip {c['id']} non fatti: {e}")
    flavor = "filmcraft" if (to_filmcraft and filmcraft.has_cap("adjustment")) else "premiere"
    premiere.build_xml(sel, p["src_path"], p["info"], p["layout"], rendered, xml, folder=folder, light=light,
                       layers=layers, flavor=flavor)
    opened = False
    if to_filmcraft:
        impara.save_clips_proposal(p["src_path"], sel, light)
        try:
            opened = filmcraft.open_xml(xml)
        except Exception as e:
            set_job(pid, log="FilmCraft non si apre: " + str(e))
    update(pid, last_export={"xml": xml, "dir": out, "n": len(sel), "filmcraft": to_filmcraft, "opened": opened})
    if opened:
        set_job(pid, msg=f"Esportate {len(sel)} clip: si aprono in FilmCraft Jarvis", log="XML: " + xml)
        return
    set_job(pid, msg=f"Esportate {len(sel)} clip", log="XML: " + xml)
    try:
        os.startfile(out)  # apre la cartella (Windows)
    except Exception:
        pass


def job_edit_analyze(pid, opts):
    p = load(pid)
    cam = p.get("edit_cam")
    if not cam:
        set_job(pid, log="Nessuna cam: faccio solo i tagli, senza zoom")
    opts = dict(opts or {}); opts["range"] = p.get("range") or [0, p["info"]["dur"]]
    ed = autoedit.analyze_edit(p["src_path"], p["info"], cam, opts, load_half(pid),
                               lambda f, m: set_job(pid, progress=f, msg=m),
                               lambda m: set_job(pid, log=m), lambda: stopped(pid))
    if cfg().get("impara", True):
        try:
            impara.learn()
            ed = impara.apply_edit(ed, lambda m: set_job(pid, log=m))
        except Exception as e:
            set_job(pid, log=f"Stile imparato non applicato: {e}")
    update(pid, edit=ed, status="editor")
    prompt = (opts.get("ai_prompt") or "").strip()
    if prompt:
        if not (cfg().get("gemini_key") or "").strip():
            set_job(pid, log="Per usare le istruzioni a parole metti la chiave Gemini in Impostazioni")
        else:
            set_job(pid, msg="Ora Gemini monta come hai detto…")
            try:
                job_edit_ai(pid, prompt, bool(opts.get("ai_video")))
                return
            except Exception as e:
                if "Annullato" in str(e):
                    raise
                set_job(pid, log=f"Gemini: {e}", msg=f"Montaggio automatico pronto (Gemini non ha risposto: {str(e)[:120]})")
                return
    set_job(pid, msg="Montaggio pronto: sistemalo nella timeline")


def job_edit_preview(pid, t0):
    p = load(pid); ed = p["edit"]
    name = f"edprev_{int(time.time()) % 10 ** 7}.mp4"
    autoedit.render(p["src_path"], p["info"], p.get("edit_cam"), ed, os.path.join(pdir(pid), name),
                    lambda f, m: set_job(pid, progress=f, msg="Creo l'anteprima con il motion blur vero…"),
                    lambda: stopped(pid), preview=True, window=(t0, t0 + 30))
    old = p.get("edit_preview")
    if old:
        try:
            os.remove(os.path.join(pdir(pid), old))
        except OSError:
            pass
    update(pid, edit_preview=name)
    set_job(pid, msg="Anteprima vera pronta")


def job_edit_export(pid, premiere_xml, mp4, kden=False, fcraft=False, davinci=False):
    p = load(pid); ed = p["edit"]; cam = p.get("edit_cam")
    out = p["out_dir"]; os.makedirs(out, exist_ok=True)
    base = re.sub(r'[\\/:*?"<>|]+', "", p.get("name", "video"))[:50]
    stamp = time.strftime("%H%M%S")
    res = {}
    proj = premiere_xml or kden or fcraft or davinci
    steps = (1 if proj else 0) + (1 if mp4 else 0)
    k = 0
    if proj:
        fxdir = os.path.join(out, f"{base}_zoom_blur_{stamp}")
        os.makedirs(fxdir, exist_ok=True)
        fx = None
        fc_adj = fcraft and filmcraft.has_cap("adjustment")
        if premiere_xml or kden or davinci or (fcraft and not fc_adj):  # con i livelli di regolazione FilmCraft non ne ha bisogno
            fx = autoedit.render_fx(p["src_path"], p["info"], cam, ed, fxdir,
                                    lambda f, m: set_job(pid, progress=f / steps, msg=m), lambda: stopped(pid))
        bip = None
        if any(c.get("on", True) for c in ed.get("censor") or []):
            bip = os.path.join(fxdir, "censura.wav")
            sfx = autoedit.censor_sfx()
            src = ["-i", sfx] if sfx else ["-f", "lavfi", "-i", "sine=f=1000:sample_rate=48000"]
            media.run(["-y", "-hide_banner", "-loglevel", "error"] + src + ["-t", "3", "-af",
                       f"volume={autoedit.SFX_VOL if sfx else 2.4}", "-ar", "48000", "-ac", "2", bip])
        if premiere_xml:
            xml = os.path.join(out, f"{base}_MONTATO_{stamp}.xml")
            premiere.build_autoedit_xml(ed, p["src_path"], p["info"], cam, xml, name=f"{base} - Montaggio Jarvis", fx=fx, bip=bip)
            res["xml"] = xml
            set_job(pid, log="XML Premiere: " + xml)
        if fcraft:
            fp_ = os.path.join(out, f"{base}_FILMCRAFT_{time.strftime('%H%M%S')}.xml")
            seqn = f"{base} - Jarvis {time.strftime('%H:%M')}"
            impara.save_edit_proposal(p["src_path"], ed, seqn)
            premiere.build_autoedit_xml(ed, p["src_path"], p["info"], cam, fp_, name=seqn,
                                        fx=None if fc_adj else fx, bip=bip, flavor="filmcraft" if fc_adj else "premiere",
                                        folder=f"Jarvis {time.strftime('%H:%M')} - {base[:40]}")
            res["filmcraft"] = fp_
            set_job(pid, log="Per FilmCraft: " + fp_)
            try:
                res["filmcraft_opened"] = filmcraft.open_xml(fp_)
            except Exception as e:
                set_job(pid, log="FilmCraft non si apre: " + str(e))
        if davinci:
            # DaVinci Resolve legge lo stesso XML (FCP 7): File › Importa › Timeline
            dv = os.path.join(out, f"{base}_DAVINCI_{stamp}.xml")
            premiere.build_autoedit_xml(ed, p["src_path"], p["info"], cam, dv, name=f"{base} - Montaggio Jarvis", fx=fx, bip=bip)
            res["davinci"] = dv
            set_job(pid, log="Timeline DaVinci Resolve: " + dv)
        if kden:
            kp = os.path.join(out, f"{base}_MONTATO_{stamp}.kdenlive")
            kdenlive.build(ed, p["src_path"], p["info"], cam, kp, name=f"{base} - Montaggio Jarvis", fx=fx, sfx=bip)
            res["kdenlive"] = kp
            set_job(pid, log="Progetto Kdenlive: " + kp)
        k = 1
    if mp4:
        fp = os.path.join(out, f"{base}_MONTATO_{stamp}.mp4")
        autoedit.render(p["src_path"], p["info"], cam, ed, fp,
                        lambda f, m: set_job(pid, progress=(k + f) / steps, msg=m), lambda: stopped(pid))
        res["mp4"] = fp
        set_job(pid, log="Video: " + fp)
    update(pid, last_edit_export=res)
    set_job(pid, msg="Esportato!")
    if not res.get("filmcraft_opened"):
        try:
            os.startfile(out)
        except Exception:
            pass


# ------------------------------------------------------------------ video YouTube completo in una botta
def _recent(dirs, exts, must=None, days=7):
    """Il file più recente con queste estensioni (e, se c'è, una di queste parole nel nome)."""
    best, now = None, time.time()
    for d in dirs:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            low = n.lower()
            if not low.endswith(exts) or ".jarvis" in low or low.startswith("pukey live audio"):
                continue
            if must and not any(m in low for m in must):
                continue
            fp = os.path.join(d, n)
            try:
                mt = os.path.getmtime(fp)
            except OSError:
                continue
            if now - mt <= days * 86400 and (best is None or mt > best[0]):
                best = (mt, fp)
    return best[1] if best else ""


def youtube_defaults(p=None):
    """Musica, trailer, SPAM KICK e avatar trovati da soli (quello che hai scaricato di recente)."""
    home = os.path.expanduser("~")
    dl = [os.path.join(home, "Downloads", "Jarvis Downloader"), os.path.join(home, "Downloads")]
    if p and p.get("src_path"):
        dl.insert(0, os.path.dirname(p["src_path"]))
    c = cfg()
    music = _recent(dl, (".mp3", ".wav", ".m4a", ".ogg", ".flac"), ["ost", "music", "theme", "soundtrack", "loop", "song"], 2) \
        or _recent(dl, (".mp3", ".wav", ".ogg", ".flac"), None, 1)
    trailer = _recent(dl, (".mp4", ".mkv", ".webm", ".mov"), ["trailer", "teaser", "gameplay reveal"], 10)
    spam = c.get("spam_kick") or next((os.path.join(d, n) for d in dl if os.path.isdir(d) for n in os.listdir(d)
                                       if n.lower().startswith("spam kick") and n.lower().endswith((".mp4", ".mov", ".webm"))), "")
    avatar = c.get("yt_avatar") or next((x for x in [os.path.join(home, "Desktop", "Immagini Live", "channels4_profile.jpg")]
                                         if os.path.exists(x)), "")
    pdir_ = c.get("fc_projects") or next((x for x in ["D:\\Progetti FilmCraft", os.path.join(home, "Documents", "Progetti FilmCraft")]
                                          if os.path.isdir(x)), os.path.join(home, "Documents", "Progetti FilmCraft"))
    return {"music": music, "trailer": trailer, "spam_kick": spam, "avatar": avatar, "projects": pdir_}


def job_youtube(pid, opts):
    from core import youtube_auto
    p = load(pid)
    src, info = p["src_path"], p["info"]
    rs, re_ = p.get("range") or [0, info["dur"]]
    c = cfg()
    d = youtube_defaults(p)
    for k in ("music", "trailer", "spam_kick", "avatar"):
        if opts.get(k) is None or opts.get(k) == "auto":
            opts[k] = d[k]
    if not filmcraft.exe():
        raise RuntimeError("Prima installa FilmCraft Jarvis (Taglia e aggiungi zoom › Esporta per FilmCraft)")
    base = re.sub(r'[\\/:*?"<>|]+', "", p.get("name", "video")).strip()[:60] or "video"
    stamp = time.strftime("%H%M%S")
    out = os.path.join(p["out_dir"], f"YouTube_{stamp}")
    os.makedirs(d["projects"], exist_ok=True)
    save_path = os.path.join(d["projects"], f"{base[:50]} - Jarvis {time.strftime('%d-%m %H.%M')}.fcproj")
    t0 = time.time()
    set_job(pid, progress=0.02, msg="Leggo cosa dici (con la scheda video se c'è)…",
            log=f"Musica: {os.path.basename(opts['music']) or '—'} · Trailer: {os.path.basename(opts['trailer']) or '—'} · SPAM KICK: {'sì' if opts['spam_kick'] else 'no'}")
    words = range_words(p, rs, re_, {"model": opts.get("model") or c.get("model", "small"), "lang": "it"},
                        lambda f, m: set_job(pid, progress=0.02 + 0.4 * f, msg=m), lambda m: set_job(pid, log=m), lambda: stopped(pid))
    if stopped(pid):
        raise RuntimeError("Annullato")
    set_job(pid, log=f"Trascrizione pronta in {time.time() - t0:.0f} s ({len(words)} parole)")
    rep, steps = youtube_auto.make(
        src, info, words, rs, re_, p.get("edit_cam"),
        {"music": opts["music"], "trailer": opts["trailer"], "spam_kick": opts["spam_kick"], "avatar": opts["avatar"],
         "percent": opts.get("percent"), "save_path": save_path, "item": 0},
        out, log=lambda m: set_job(pid, log=m), progress=lambda f, m: set_job(pid, progress=0.42 + 0.2 * f, msg=m),
        gemini_key=(c.get("gemini_key") or "").strip(), gemini_model=c.get("gemini_model") or "")
    if stopped(pid):
        raise RuntimeError("Annullato")
    set_job(pid, progress=0.64, msg="Apro FilmCraft Jarvis…")
    filmcraft.ensure_control()
    r = filmcraft.invoke("file.import", {"paths": [src]}, timeout=600) or {}
    items = r.get("items") or []
    if not items:
        raise RuntimeError("FilmCraft non è riuscito a importare il video")
    item = items[0]
    r2 = filmcraft.invoke("file.newSequenceFromClip", {"items": [item]})
    if isinstance(r2, dict):
        seq = r2.get("sequence") or r2.get("item") or (r2.get("sequences") or r2.get("items") or [None])[0]
    else:
        seq = r2 if isinstance(r2, int) else None
    if seq:
        try:
            filmcraft.invoke("sequence.open", {"item": seq})
        except Exception:
            pass
    n = len(steps)
    for k, st in enumerate(steps):
        if stopped(pid):
            raise RuntimeError("Annullato")
        prm = st["params"]
        if st["id"] == "transcript.set":
            prm["item"] = item
        set_job(pid, progress=0.66 + 0.33 * k / n, msg=f"Monto in FilmCraft… {k + 1}/{n}")
        try:
            filmcraft.invoke(st["id"], prm)
        except Exception as e:
            if st["id"] in ("jarvis.removeRanges", "clip.insertFrameHoldSegment"):
                raise RuntimeError(f"FilmCraft: {st['id']} non riuscito ({e})")
            set_job(pid, log=f"FilmCraft: {st['id']} non riuscito ({str(e)[:140]})")
    try:
        filmcraft._control("ui.focus", {})
    except Exception:
        pass
    rep.update(progetto=save_path, cartella=out, minuti=round((time.time() - t0) / 60, 1))
    update(pid, last_youtube=rep)
    set_job(pid, log=f"Fatto in {rep['minuti']} min: {media.tc(rep['durata'])}, {rep['zoom']} zoom, {rep['spam']} spam tagliati")
    set_job(pid, msg=f"✅ Montato in FilmCraft ({media.tc(rep['durata'])}) · salvato in {os.path.basename(save_path)}")


@app.route("/api/project/<pid>/youtube", methods=["GET", "POST"])
def api_youtube(pid):
    p = load(pid)
    if request.method == "GET":
        return jsonify(youtube_defaults(p))
    opts = request.json or {}
    return jsonify({"ok": start_job(pid, "youtube", lambda: job_youtube(pid, opts))})


@app.route("/api/pick_media")
def api_pick_media():
    kind = request.args.get("kind", "video")
    pats = {"audio": ("Audio (*.mp3;*.wav;*.m4a;*.ogg;*.flac)", "*.mp3 *.wav *.m4a *.ogg *.flac"),
            "image": ("Immagini (*.jpg;*.jpeg;*.png;*.webp)", "*.jpg *.jpeg *.png *.webp")}.get(
        kind, ("Video (*.mp4;*.mkv;*.mov;*.webm)", "*.mp4 *.mkv *.mov *.webm"))
    if WINDOW is not None:
        try:
            import webview
            r = WINDOW.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=(pats[0], "Tutti i file (*.*)"))
            return jsonify({"path": (r[0] if r else "") or ""})
        except Exception as e:
            return jsonify({"path": "", "error": str(e)})
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
        f = filedialog.askopenfilename(filetypes=[(kind, pats[1]), ("Tutti", "*.*")])
        root.destroy()
        return jsonify({"path": f or ""})
    except Exception as e:
        return jsonify({"path": "", "error": str(e)})


# ------------------------------------------------------------------ montaggio a parole (Gemini)
def range_words(p, rs, re_, opts, progress, log, stop):
    """Le parole di [rs, re_]: dalla trascrizione salvata accanto al video, se no la fa adesso."""
    from core import sidecar
    fp = sidecar.path_for(p["src_path"])
    if os.path.exists(fp):
        try:
            d = json.load(open(fp, encoding="utf-8"))
            if any(a <= rs + 1 and b >= re_ - 1 for a, b in d.get("ranges", [])):
                return [w for w in d.get("words", []) if rs <= w["s"] < re_]
        except Exception:
            pass
    segs = autoedit.transcribe_range(p["src_path"], rs, re_ - rs, opts, progress, log, stop)
    return [w for sg in segs for w in sg["words"] if rs <= w["s"] < re_]


def job_edit_ai(pid, prompt, use_video):
    from core import ai_edit
    import numpy as np
    c = cfg()
    key = (c.get("gemini_key") or "").strip()
    if not key:
        raise RuntimeError("Metti la chiave di Google Gemini in Impostazioni (⚙)")
    p = load(pid); ed = p.get("edit")
    if not ed:
        raise RuntimeError("Prima fai partire il montaggio automatico, poi dimmi come lo vuoi")
    rs, re_ = ed.get("range") or p.get("range") or [0, p["info"]["dur"]]
    opts = dict(ed.get("opts") or {}); opts.setdefault("model", c.get("model", "small")); opts.setdefault("lang", "it")
    set_job(pid, progress=0.05, msg="Leggo cosa dici nel video…")
    words = range_words(p, rs, re_, opts, lambda f, m: set_job(pid, progress=0.05 + 0.4 * f, msg=m),
                        lambda m: set_job(pid, log=m), lambda: stopped(pid))
    peaks = []
    half = load_half(pid)
    if half is not None and len(half) >= int(re_ * 2) - 2:
        zz = autoedit.voice_z(half[int(rs * 2):int(re_ * 2)], ed.get("keep", []), rs)
        last = -9.0
        for i in np.argsort(-zz)[:400]:
            t = rs + i * 0.5
            if zz[i] < 4 or len(peaks) >= 80:
                break
            if all(abs(t - q) >= 2.0 for q, _ in peaks):
                peaks.append((t, float(zz[i])))
        peaks.sort()
    # video lunghi: a parti da ~15 minuti (tagliate in una pausa), ognuna montata con le stesse istruzioni
    parts = [(rs, re_)]
    if re_ - rs > 25 * 60:
        step, t, parts = 15 * 60.0, rs, []
        keep_now = ed.get("keep", [])
        while re_ - t > step * 1.3:
            want = t + step
            gaps = [(keep_now[i][1] + keep_now[i + 1][0]) / 2 for i in range(len(keep_now) - 1)
                    if want - 90 <= keep_now[i][1] <= want + 90 and keep_now[i + 1][0] - keep_now[i][1] > 0.4]
            cut = min(gaps, key=lambda g: abs(g - want)) if gaps else want
            parts.append((t, cut)); t = cut
        parts.append((t, re_))
        set_job(pid, log=f"Video lungo: lo faccio montare in {len(parts)} parti")
    all_res = {"keep": [], "zooms": [], "censor": None, "note": []}
    model = ""
    for k, (a, b) in enumerate(parts):
        if stopped(pid):
            raise RuntimeError("Annullato")
        tag = f" (parte {k + 1} di {len(parts)})" if len(parts) > 1 else ""
        sub = dict(ed)
        sub["keep"] = [[max(x, a), min(y, b)] for x, y in ed.get("keep", []) if y > a and x < b]
        sub["zooms"] = [z for z in ed.get("zooms", []) if a <= z["s"] < b]
        sub["censor"] = [c_ for c_ in ed.get("censor", []) if a <= c_["s"] < b]
        video = None
        if use_video:
            set_job(pid, progress=0.5 + 0.45 * k / len(parts), msg=f"Preparo il video per Gemini{tag}…")
            prox = os.path.join(pdir(pid), f"gemini_proxy_{k}.mp4")
            media.run(["-y", "-hide_banner", "-loglevel", "error", "-ss", f"{a:.2f}", "-t", f"{b - a:.2f}", "-i", p["src_path"],
                       "-vf", "scale=-2:360,fps=4", "-c:v", "libx264", "-preset", "veryfast", "-crf", "32",
                       "-ac", "1", "-c:a", "aac", "-b:a", "48k", prox])
            video = ai_edit.upload_video(prox, key, lambda m: set_job(pid, log=m))
        set_job(pid, progress=0.5 + 0.45 * (k + 0.5) / len(parts), msg=f"Gemini sta montando come gli hai detto{tag}…")
        pw = [w for w in words if a <= w["s"] < b]
        pp = [q for q in peaks if a <= q[0] < b]
        instr = prompt if len(parts) == 1 else (prompt + f"\n\n(Questa è la parte {k + 1} di {len(parts)} di un video lungo: "
                                                       "monta solo questo pezzo, con lo stesso stile delle altre parti.)")
        res, model = ai_edit.plan(key, c.get("gemini_model") or "", instr, a, b, pw, pp, sub, video, lambda m: set_job(pid, log=m))
        kk, zz_, cc, nn = ai_edit.clean(res, a, b)
        all_res["keep"] += kk; all_res["zooms"] += zz_
        if cc is not None:
            all_res["censor"] = (all_res["censor"] or []) + [[x["s"], x["e"]] for x in cc]
        if nn:
            all_res["note"].append(nn)
    res = {"keep": all_res["keep"], "zooms": all_res["zooms"], "censor": all_res["censor"],
           "note": " ".join(all_res["note"]) if len(parts) == 1 else f"Montato in {len(parts)} parti. " + (all_res["note"][0] if all_res["note"] else "")}
    keep, zooms, censor, note = ai_edit.clean(res, rs, re_)
    if not keep:
        raise RuntimeError("Gemini non ha lasciato nessun pezzo: prova a spiegarlo in un altro modo")
    with LOCK:
        p = load(pid); ed = p.get("edit") or {}
        ed.update(keep=keep, zooms=zooms if p.get("edit_cam") else [], ai_note=note, ai_prompt=prompt)
        if censor is not None:
            ed["censor"] = censor
        ed["report"] = autoedit.report(ed)
        p["edit"] = ed; save(p)
    set_job(pid, log=f"Gemini ({model}): {note}", msg="✨ " + (note or "Montaggio fatto da Gemini"))


VOICE = {"proc": None, "path": None}
_WHISPER = {}


def voice_to_text(path, lang="it"):
    """Trascrive il messaggio vocale (le istruzioni) con Whisper sul PC."""
    from core import analyze
    tr = _WHISPER.get("t")
    if tr is None:
        tr = analyze.Transcriber(cfg().get("model", "small"), lang, print)
        tr.load()
        _WHISPER["t"] = tr
    wav = os.path.join(DATA_DIR, "voce_16k.wav")
    media.run(["-y", "-hide_banner", "-loglevel", "error", "-i", path, "-ac", "1", "-ar", "16000", wav])
    dur = os.path.getsize(wav) / 32000.0 if os.path.exists(wav) else 60.0
    segs = tr.transcribe(wav, 0.0, max(1.0, dur + 1), 5 if getattr(tr, "gpu", False) else 1)
    return " ".join(s["text"] for s in segs).strip()


@app.route("/api/project/<pid>/edit/ai", methods=["POST"])
def api_edit_ai(pid):
    d = request.json or {}
    prompt = str(d.get("prompt", "")).strip()
    if not prompt:
        return jsonify({"error": "Dimmi come vuoi il video"}), 400
    vid = bool(d.get("video", False))
    c = cfg(); c["ai_video"] = vid
    json.dump(c, open(CFG_PATH, "w", encoding="utf-8"), indent=1)
    return jsonify({"ok": start_job(pid, "edit_ai", lambda: job_edit_ai(pid, prompt, vid))})


@app.route("/api/voice", methods=["POST"])
def api_voice():
    """Audio registrato nella finestra (webm/ogg) -> testo."""
    f = os.path.join(DATA_DIR, "voce.webm")
    with open(f, "wb") as fh:
        fh.write(request.get_data())
    try:
        return jsonify({"text": voice_to_text(f)})
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


@app.route("/api/voice/rec", methods=["POST"])
def api_voice_rec():
    """Ripiego se la finestra non può usare il microfono: registra con ffmpeg (Windows, dshow)."""
    d = request.json or {}
    if d.get("start"):
        r = media.run(["-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"])
        devs = re.findall(r'"([^"]+)"\s*\(audio\)', r.stderr)
        if not devs:
            return jsonify({"error": "Non trovo il microfono"}), 500
        out = os.path.join(DATA_DIR, "voce.wav")
        VOICE["path"] = out
        VOICE["proc"] = media.subprocess.Popen([media.ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", "-f", "dshow",
                                                "-i", f"audio={devs[0]}", "-ac", "1", "-ar", "16000", out],
                                               stdin=media.subprocess.PIPE, creationflags=media.CREATE_NO_WINDOW)
        return jsonify({"ok": True, "device": devs[0]})
    pr = VOICE.get("proc")
    if not pr:
        return jsonify({"error": "Non sto registrando"}), 400
    try:
        pr.communicate(b"q", timeout=5)
    except Exception:
        pr.kill()
    VOICE["proc"] = None
    try:
        return jsonify({"text": voice_to_text(VOICE["path"])})
    except Exception as e:
        return jsonify({"error": str(e)[:300]}), 500


# ------------------------------------------------------------------ API
@app.route("/api/project/<pid>/range", methods=["POST"])
def api_range(pid):
    d = request.json or {}
    p = load(pid)
    a = max(0.0, float(d.get("start", 0))); b = min(p["info"]["dur"], float(d.get("end", p["info"]["dur"])))
    if b - a < 5:
        return jsonify({"error": "La parte scelta è troppo corta"}), 400
    update(pid, range=[a, b], status="choose")
    return jsonify({"ok": True})


@app.route("/api/project/<pid>/energy")
def api_energy(pid):
    """Volume (dB, interi) per la timeline: step = secondi per valore."""
    half = load_half(pid)
    if half is None:
        return jsonify({"step": 0.5, "v": []})
    a = float(request.args.get("start", 0)); b = float(request.args.get("end", len(half) / 2))
    step = max(0.5, float(request.args.get("step", 0.5)))
    seg = half[int(a * 2):int(b * 2)]
    k = int(round(step * 2))
    if k > 1 and len(seg) >= k:
        seg = seg[: len(seg) // k * k].reshape(-1, k).max(axis=1)
    return jsonify({"step": k / 2, "start": a, "v": [int(x) for x in seg]})


@app.route("/api/project/<pid>/src")
def api_src(pid):
    p = load(pid)
    return send_file(p["src_path"], conditional=True)


@app.route("/api/project/<pid>/editcam", methods=["POST"])
def api_editcam(pid):
    p = load(pid)
    cam = request.json.get("cam")
    if cam:
        cam = render.clamp_rect(cam, p["info"])
    update(pid, edit_cam=cam)
    return jsonify({"ok": True, "cam": cam})


@app.route("/api/project/<pid>/edit/analyze", methods=["POST"])
def api_edit_analyze(pid):
    opts = request.json or {}
    return jsonify({"ok": start_job(pid, "edit_analyze", lambda: job_edit_analyze(pid, opts))})


@app.route("/api/project/<pid>/edit/save", methods=["POST"])
def api_edit_save(pid):
    d = request.json or {}
    with LOCK:
        p = load(pid); ed = p.get("edit") or {}
        rs, re_ = ed.get("range") or p.get("range")
        keep = sorted([[max(rs, float(a)), min(re_, float(b))] for a, b in d.get("keep", []) if float(b) - float(a) > 0.05])
        zooms = [{"id": int(z.get("id", i + 1)), "s": float(z["s"]), "e": float(z["e"]), "lv": int(z.get("lv", 1)),
                  "fx": "cut" if z.get("fx") == "cut" else "blur"}
                 for i, z in enumerate(d.get("zooms", [])) if float(z["e"]) - float(z["s"]) > 0.2]
        ed.update(keep=keep, zooms=zooms)
        if "censor" in d:
            ed["censor"] = [{"s": float(c["s"]), "e": float(c["e"]), "w": str(c.get("w", ""))[:40], "on": bool(c.get("on", True))}
                            for c in d["censor"]]
        if isinstance(d.get("full"), (int, float)):
            ed["full"] = max(0.5, min(1.1, float(d["full"])))
        for k in ("zoom", "blur", "out", "sfx", "zoom_sfx"):
            if k in d:
                ed[k] = d[k]
        ed["report"] = autoedit.report(ed)
        p["edit"] = ed; save(p)
    return jsonify({"ok": True, "report": ed["report"]})


@app.route("/api/project/<pid>/edit/preview", methods=["POST"])
def api_edit_preview(pid):
    t0 = float((request.json or {}).get("t", 0))
    return jsonify({"ok": start_job(pid, "edit_preview", lambda: job_edit_preview(pid, t0))})


@app.route("/api/project/<pid>/edit/export", methods=["POST"])
def api_edit_export(pid):
    d = request.json or {}
    return jsonify({"ok": start_job(pid, "edit_export", lambda: job_edit_export(pid, d.get("premiere", True), d.get("mp4", False), d.get("kdenlive", False), d.get("filmcraft", False), d.get("davinci", False)))})


@app.route("/api/filmcraft", methods=["GET", "POST"])
def api_filmcraft():
    if request.method == "POST":
        return jsonify({"ok": filmcraft.start_install()})
    return jsonify(filmcraft.status())


@app.route("/api/project/<pid>/status", methods=["POST"])
def api_status(pid):
    update(pid, status=(request.json or {}).get("status", "choose"))
    return jsonify({"ok": True})


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/config", methods=["GET", "POST"])
def api_config():
    if request.method == "POST":
        c = cfg(); c.update({k: v for k, v in request.json.items() if k in DEFAULT_CFG})
        json.dump(c, open(CFG_PATH, "w", encoding="utf-8"), indent=1)
    c = cfg(); c["api_key_set"] = bool(c.get("api_key")); c["api_key"] = ""
    c["gemini_key_set"] = bool(c.get("gemini_key")); c["gemini_key"] = ""
    c["yt_connected"] = bool(c.get("yt_refresh")); c["yt_refresh"] = ""; c["yt_client_secret"] = ""
    return jsonify(c)


# ------------------------------------------------------------------ caricamento su YouTube
def _save_cfg(**kv):
    c = cfg(); c.update(kv)
    json.dump(c, open(CFG_PATH, "w", encoding="utf-8"), indent=1)


def _yt_save_code(code):
    from core import ytupload
    c = cfg()
    d = ytupload.exchange(c["yt_client_id"], c["yt_client_secret"], code)
    _save_cfg(yt_refresh=d["refresh_token"])
    try:
        ch = ytupload.channel(cfg())
        _save_cfg(yt_channel=ch.get("title", ""))
    except Exception:
        pass


@app.route("/api/ytup", methods=["GET"])
def api_ytup():
    from core import ytupload
    c = cfg()
    return jsonify({"connected": bool(c.get("yt_refresh")), "channel": c.get("yt_channel", ""),
                    "client_id": c.get("yt_client_id", ""), "state": ytupload.STATE})


@app.route("/api/ytup/connect", methods=["POST"])
def api_ytup_connect():
    from core import ytupload
    b = request.json or {}
    kv = {}
    if b.get("client_id"):
        kv["yt_client_id"] = b["client_id"].strip()
    if b.get("client_secret"):
        kv["yt_client_secret"] = b["client_secret"].strip()
    if kv:
        _save_cfg(**kv)
    c = cfg()
    if not c.get("yt_client_id") or not c.get("yt_client_secret"):
        return jsonify({"error": "Servono ID client e secret del progetto Google"}), 400
    ytupload.listen(_yt_save_code)
    return jsonify({"url": ytupload.auth_url(c["yt_client_id"])})


@app.route("/api/ytup/code", methods=["POST"])
def api_ytup_code():
    try:
        _yt_save_code((request.json or {}).get("code", ""))
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    c = cfg()
    return jsonify({"connected": True, "channel": c.get("yt_channel", "")})


YT_STOP = {"stop": False}


@app.route("/api/ytup/upload", methods=["POST"])
def api_ytup_upload():
    from core import ytupload
    b = request.json or {}
    c = cfg()
    if not c.get("yt_refresh"):
        return jsonify({"error": "Prima collega YouTube"}), 400
    if ytupload.STATE["running"]:
        return jsonify({"error": "C'è già un caricamento in corso"}), 400
    tags = b.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    meta = {"title": b.get("title", ""), "description": b.get("description", ""), "tags": tags,
            "privacy": b.get("privacy", "private"), "category": b.get("category", "20"), "publishAt": b.get("publishAt")}
    YT_STOP["stop"] = False
    threading.Thread(target=lambda: _yt_run(c, b.get("path", ""), meta, bool(b.get("wait", True))), daemon=True).start()
    return jsonify({"ok": True})


def _yt_run(c, path, meta, wait):
    from core import ytupload
    try:
        ytupload.upload(c, path, meta, wait=wait, stop=lambda: YT_STOP["stop"])
    except Exception:
        pass


@app.route("/api/ytup/stop", methods=["POST"])
def api_ytup_stop():
    YT_STOP["stop"] = True
    return jsonify({"ok": True})


@app.route("/api/gpu", methods=["GET", "POST"])
def api_gpu():
    if request.method == "POST" and not gpu.STATE["running"]:
        gpu.STATE["running"] = True
        threading.Thread(target=gpu.install, daemon=True).start()
    return jsonify(dict(gpu.STATE, installed=gpu.installed(), nvidia=gpu.has_nvidia()))


@app.route("/api/update", methods=["GET", "POST"])
def api_update():
    if request.method == "POST":
        if not updater.STATE["running"]:
            threading.Thread(target=updater.install, args=(lambda: os._exit(0),), daemon=True).start()
        return jsonify({"ok": True})
    info = updater.check(force=request.args.get("force") == "1")
    return jsonify(dict(info, state=updater.STATE))


@app.route("/api/projects")
def api_projects():
    out = []
    for pid in sorted(os.listdir(PROJ_DIR), reverse=True)[:20]:
        f = os.path.join(PROJ_DIR, pid, "project.json")
        if os.path.exists(f):
            try:
                p = json.load(open(f, encoding="utf-8"))
                out.append({"id": pid, "name": p.get("name"), "status": p.get("status"),
                            "n": len(p.get("clips") or []), "frame": (p.get("frames") or [None])[0]})
            except Exception:
                pass
    return jsonify(out)


@app.route("/api/pick_file")
def api_pick_file():
    if WINDOW is not None:
        try:
            import webview
            r = WINDOW.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=(
                "Video (*.mp4;*.mkv;*.mov;*.flv;*.ts;*.mpg;*.mpeg;*.m2ts;*.mts;*.m4v;*.webm;*.avi;*.wmv)", "Tutti i file (*.*)"))
            return jsonify({"path": (r[0] if r else "") or ""})
        except Exception as e:
            return jsonify({"path": "", "error": str(e)})
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
        f = filedialog.askopenfilename(title="Scegli il VOD o la registrazione", filetypes=[
            ("Video", "*.mp4 *.mkv *.mov *.flv *.ts *.mpg *.mpeg *.m2ts *.mts *.m4v *.webm *.avi *.wmv"), ("Tutti", "*.*")])
        root.destroy()
        return jsonify({"path": f or ""})
    except Exception as e:
        return jsonify({"path": "", "error": str(e)})


@app.route("/api/project/new", methods=["POST"])
def api_new():
    source = (request.json or {}).get("source", "").strip()
    if not source:
        return jsonify({"error": "Incolla un link Kick o Twitch o scegli un file"}), 400
    pid = time.strftime("%Y%m%d_%H%M%S")
    name = os.path.splitext(os.path.basename(source.strip('"')))[0] if not source.startswith("http") else ("VOD Twitch" if "twitch.tv" in source.lower() else "VOD Kick")
    save({"id": pid, "source": source, "name": name, "status": "prepare", "clips": [], "job": {}})
    start_job(pid, "prepare", lambda: job_prepare(pid, source))
    return jsonify({"id": pid})


@app.route("/api/project/<pid>")
def api_get(pid):
    p = load(pid)
    for c in p.get("clips", []):
        c.pop("words", None)
    return jsonify(p)


@app.route("/api/project/<pid>/layout", methods=["POST"])
def api_layout(pid):
    L = request.json
    p = load(pid)
    for k in ("cam", "game"):
        if L.get(k):
            L[k] = render.clamp_rect(L[k], p["info"])
    if L.get("mode") == "full":
        L["cam"] = None
    p["layout"] = L
    save(p)
    if p.get("clips") and request.args.get("rerender") == "1":
        start_job(pid, "previews", lambda: render_previews(pid))
    return jsonify({"ok": True, "layout": L})


@app.route("/api/project/<pid>/autocam", methods=["POST"])
def api_autocam(pid):
    p = load(pid); split = float(request.json.get("split", 0.4))
    cam = lay.auto_cam([os.path.join(pdir(pid), f) for f in p.get("frames", [])], p["info"], split)
    return jsonify({"cam": cam})


@app.route("/api/project/<pid>/analyze", methods=["POST"])
def api_analyze(pid):
    opts = request.json or {}
    update(pid, status="analyzing", clip_censor=bool(opts.get("censor")))
    ok = start_job(pid, "analyze", lambda: job_analyze(pid, opts))
    return jsonify({"ok": ok})


@app.route("/api/project/<pid>/clip/<int:cid>", methods=["POST"])
def api_clip(pid, cid):
    data = request.json or {}
    out = None
    if any(k in data for k in ("fx", "start", "end")):
        MP4ST.pop(f"{pid}/{cid}", None)  # l'MP4 esportato prima non è più quello giusto
    with LOCK:
        p = load(pid)
        for c in p["clips"]:
            if c["id"] == cid:
                if "start" in data:
                    c["start"] = max(0.0, float(data["start"]))
                if "end" in data:
                    c["end"] = min(p["info"]["dur"], float(data["end"]))
                if "selected" in data:
                    c["selected"] = bool(data["selected"])
                if "title" in data:
                    c["title"] = str(data["title"])[:120]
                if isinstance(data.get("fx"), dict):
                    c["fx"] = clean_fx(data["fx"], c)
                if data.get("autozoom"):
                    fx = c.get("fx") or shortfx.default_fx(c, load_half(pid), shortfx.settings(cfg()))
                    fx["zooms"] = shortfx.auto_zooms(c, load_half(pid), shortfx.settings(cfg()))
                    c["fx"] = fx
                out = c.get("fx")
        save(p)
    if data.get("rerender"):
        queue_previews(pid, [cid])
    return jsonify({"ok": True, "fx": out})


def clean_fx(fx, c):
    zs = []
    for z in fx.get("zooms") or []:
        try:
            s0, e0 = float(z["s"]), float(z["e"])
            if e0 - s0 >= 0.3:
                q = {"s": round(s0, 2), "e": round(e0, 2), "z": max(1.02, min(2.5, float(z.get("z", 1.3))))}
                if isinstance(z.get("out"), (int, float)):  # dezoom: secondi del ritorno al 100% alla fine
                    q["out"] = round(max(0.1, min(e0 - s0 - 0.2, float(z["out"]))), 2)
                zs.append(q)
        except Exception:
            pass
    zs.sort(key=lambda z: z["s"])
    for i, z in enumerate(zs):
        z["id"] = i + 1
    t = fx.get("title") or {}
    try:
        ts, te = float(t.get("s", c["start"])), float(t.get("e", c["end"]))
    except Exception:
        ts, te = c["start"], c["end"]
    tt = {"on": bool(t.get("on")), "text": str(t.get("text", ""))[:200], "s": round(ts, 2), "e": round(max(ts + 0.3, te), 2)}
    for k in ("anim", "style"):
        if isinstance(t.get(k), str):
            tt[k] = t[k][:20]
    for k in ("size", "y"):
        if isinstance(t.get(k), (int, float)):
            tt[k] = float(t[k])
    if isinstance(t.get("upper"), bool):
        tt["upper"] = t["upper"]
    # tagli dentro la clip (pezzi da saltare)
    cuts = []
    for k in fx.get("cuts") or []:
        try:
            s0, e0 = max(c["start"], float(k["s"])), min(c["end"], float(k["e"]))
            if e0 - s0 >= 0.1:
                cuts.append({"s": round(s0, 2), "e": round(e0, 2)})
        except Exception:
            pass
    cuts.sort(key=lambda k: k["s"])
    # sottotitoli di questa clip: posizione, grandezza e stile (se non c'è, vale quello di tutte le clip)
    cap = {}
    cp = fx.get("cap") or {}
    if isinstance(cp.get("y"), (int, float)):
        cap["y"] = max(0.08, min(0.95, float(cp["y"])))
    if isinstance(cp.get("size"), (int, float)):
        cap["size"] = max(40, min(200, float(cp["size"])))
    if isinstance(cp.get("style"), str) and cp["style"]:
        cap["style"] = cp["style"][:20]
    out = {"zooms": zs, "caps": bool(fx.get("caps")), "title": tt}
    g = fx.get("gancio")
    if isinstance(g, dict):
        try:
            gs, ge = max(c["start"], float(g["s"])), min(c["end"], float(g["e"]))
            if ge - gs >= 0.4:
                out["gancio"] = {"s": round(gs, 2), "e": round(ge, 2)}
        except Exception:
            pass
    sp = sorted({round(float(x), 2) for x in (fx.get("splits") or []) if isinstance(x, (int, float)) and c["start"] < float(x) < c["end"]})
    if sp:
        out["splits"] = sp[:200]
    if cuts:
        out["cuts"] = cuts
    if cap:
        out["cap"] = cap
    return out


@app.route("/api/project/<pid>/titlestyle", methods=["POST"])
def api_titlestyle(pid):
    """Lo stesso aspetto del titolo (animazione, stile, grandezza, altezza) su tutte le clip."""
    look = (request.json or {}).get("look") or {}
    with LOCK:
        p = load(pid)
        for c in p.get("clips", []):
            fx = c.get("fx")
            if not fx:
                continue
            t = fx.setdefault("title", {})
            for k in ("anim", "style", "size", "y", "upper"):
                if k in look:
                    t[k] = look[k]
        save(p)
    queue_previews(pid, [c["id"] for c in p.get("clips", [])])
    return jsonify({"ok": True})


@app.route("/api/shortfx", methods=["GET", "POST"])
def api_shortfx():
    """Stile degli short (uguale per tutte le clip): zoom, titolo, sottotitoli."""
    c = cfg()
    d = request.get_json(silent=True) if request.method == "POST" else None
    if d:
        cur = dict(c.get("short_fx") or {})
        for k, v in (d.get("set") or {}).items():
            if k in shortfx.DEFAULTS:
                cur[k] = v
        c["short_fx"] = cur
        json.dump(c, open(CFG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        pid = d.get("pid")
        if pid and d.get("rerender"):
            p = load(pid)
            queue_previews(pid, [x["id"] for x in p.get("clips", [])])
    st = shortfx.settings(cfg())
    hexc = lambda c: "#%02x%02x%02x" % tuple(c) if c else None
    return jsonify({"set": st, "styles": [{"id": k, "name": v[0], "font": v[1], "fill": hexc(v[2]), "hl": [hexc(x) for x in v[3]], "hls": v[4],
                                           "stroke": hexc(v[5]), "sw": v[6], "shadow": v[7], "box": hexc(v[8]), "words": v[9], "upper": v[10]}
                                          for k, v in shortfx.STYLES.items()],
                    "anims": [{"id": a, "name": n} for a, n in shortfx.ANIMS],
                    "title_anims": [{"id": a, "name": n} for a, n in shortfx.TITLE_ANIMS],
                    "title_styles": [{"id": a, "name": n} for a, n in shortfx.TITLE_STYLES],
                    "font_ok": bool(shortfx.font_path(st.get("font") or "Provicali"))})


# ------------------------------------------------------------------ stili di montaggio salvati ("Monta come MrJake")
PRESETS_DIR = os.path.join(USER_DIR, "Stili di montaggio")
BUILTIN_PRESETS = {
    "reaction": {
        "name": "🎭 Reaction", "kind": "reaction",
        "short_fx": {"zoom_on": True, "zoom": 1.35, "zoom_len": 3.0, "zoom_out": 0.3, "caps_on": True, "style": "parola",
                     "anim": "pop", "cap_y": 0.74, "cap_size": 100, "censor": True, "title_on": True, "title_len": 4.0,
                     "title_anim": "pop", "title_style": "classico"},
        "filmcraft": {
            "zoom": {"scala_cam_riquadro": 2.0, "scala_cam_piena": 1.15, "entrata_s": 0.12, "dezoom_s": 0.18,
                     "drift": 0.03, "otturatore": 360, "traccia": "V2",
                     "quando": "solo quando parlo con la chat a video fermo, mai mentre il video va",
                     "forma": "un ZOOM viola per tutto il pezzo parlato + DEZOOM arancione corto appena smetto"},
            "tagli": {"pausa_max_s": 0.2, "silenzio_db": -38, "margine_s": 0.06, "zitto_durante_video_s": 2.5,
                      "togli": ["countdown e preparazione stream", "frasi ripetute", "tap tap / follow / like dentro la reaction"]},
            "sottotitoli": {"dove": "solo nell'intro", "stile": "parola", "colore": "bianco", "y": 0.88, "censura": True},
            "intro": {"musica_db": -21, "swoosh_db": -14, "transizioni": "Jarvis Composer", "broll": "momenti dell'episodio"},
            "social": {"iscriviti": "su 'iscriviti al canale'", "scheda_iscritti": "niente zoom e niente sottotitoli sopra",
                       "spam_kick": "alla fine"},
        },
    },
    "gioco": {
        "name": "🎮 Gioco", "kind": "gioco",
        "short_fx": {"zoom_on": True, "zoom": 1.25, "zoom_len": 2.4, "zoom_out": 0.35, "caps_on": True, "style": "jarvis",
                     "anim": "pop", "cap_y": 0.66, "cap_size": 100, "censor": True, "title_on": True, "title_len": 4.0,
                     "title_anim": "pop", "title_style": "classico"},
        "filmcraft": {
            "zoom": {"scala_cam_riquadro": 1.6, "scala_cam_piena": 1.15, "entrata_s": 0.16, "dezoom_s": 0.35,
                     "drift": 0.03, "otturatore": 360, "traccia": "V2",
                     "quando": "sulle reazioni forti (urla, risate, morti, colpi di scena)",
                     "forma": "ZOOM veloce + DEZOOM corto"},
            "tagli": {"pausa_max_s": 0.35, "silenzio_db": -40, "margine_s": 0.1,
                      "togli": ["menu, caricamenti e tratti morti senza voce", "tratti ripetitivi (grind, camminate lunghe)"],
                      "regola": "taglia per contenuto, non solo per volume"},
            "sottotitoli": {"dove": "tutto il video", "stile": "jarvis", "y": 0.66, "censura": True,
                            "font_short_vexmon": "Provicali"},
            "social": {"spam_kick": "alla fine"},
        },
    },
}


def presets_all():
    c = cfg()
    out = {k: dict(v, builtin=True) for k, v in BUILTIN_PRESETS.items()}
    for k, v in (c.get("edit_presets") or {}).items():
        out[k] = dict(out.get(k, {}), **v)
        out[k]["builtin"] = k in BUILTIN_PRESETS
    return out


def preset_file(pid_, pr):
    """Lo stile anche come file JSON in Video/JarvisClipper/Stili di montaggio: lo legge Jarvis (Claude)
    quando monta in FilmCraft, così usa le stesse regole."""
    try:
        os.makedirs(PRESETS_DIR, exist_ok=True)
        fp = os.path.join(PRESETS_DIR, f"{pid_}.json")
        json.dump({"id": pid_, **{k: v for k, v in pr.items() if k != "builtin"}}, open(fp, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        return fp
    except Exception:
        return None


@app.route("/api/presets", methods=["GET", "POST"])
def api_presets():
    d = request.get_json(silent=True) if request.method == "POST" else None
    c = cfg()
    if d:
        act, pid_ = d.get("action"), re.sub(r"[^\w-]+", "_", str(d.get("id") or "")).strip("_")[:40]
        user = dict(c.get("edit_presets") or {})
        if act == "save" and pid_:
            cur = presets_all().get(pid_, {})
            pr = dict(user.get(pid_, {}))
            pr["name"] = str(d.get("name") or cur.get("name") or pid_)[:40]
            pr["kind"] = str(d.get("kind") or cur.get("kind") or "altro")[:20]
            pr["short_fx"] = {k: v for k, v in shortfx.settings(c).items() if k in shortfx.DEFAULTS}
            if isinstance(d.get("filmcraft"), dict):
                pr["filmcraft"] = d["filmcraft"]
            elif "filmcraft" not in pr and cur.get("filmcraft"):
                pr["filmcraft"] = cur["filmcraft"]
            user[pid_] = pr
            c["edit_presets"] = user
        elif act == "delete" and pid_ in user:
            user.pop(pid_)
            c["edit_presets"] = user
        elif act == "apply" and pid_:
            pr = presets_all().get(pid_)
            if not pr:
                return jsonify({"error": "Stile non trovato"}), 404
            cur = dict(c.get("short_fx") or {})
            cur.update({k: v for k, v in (pr.get("short_fx") or {}).items() if k in shortfx.DEFAULTS})
            c["short_fx"] = cur
            c["edit_preset"] = pid_
            json.dump(c, open(CFG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            pp = d.get("pid")
            if pp and d.get("clips"):
                # rifà zoom/sottotitoli delle clip del progetto con lo stile nuovo (titoli e tagli restano)
                st = shortfx.settings(cfg())
                with LOCK:
                    p = load(pp)
                    half = load_half(pp)
                    for cl in p.get("clips", []):
                        fx = cl.get("fx") or shortfx.default_fx(cl, half, st)
                        fx["zooms"] = shortfx.auto_zooms(cl, half, st) if st["zoom_on"] else []
                        fx["caps"] = bool(st["caps_on"])
                        fx.pop("cap", None)
                        cl["fx"] = fx
                    save(p)
                queue_previews(pp, [x["id"] for x in p.get("clips", [])])
            elif pp:
                queue_previews(pp, [x["id"] for x in load(pp).get("clips", [])])
        json.dump(c, open(CFG_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    allp = presets_all()
    for k, v in allp.items():
        preset_file(k, v)
    return jsonify({"presets": [{"id": k, "name": v.get("name", k), "kind": v.get("kind"), "builtin": v.get("builtin", False),
                                 "short_fx": v.get("short_fx", {}), "filmcraft": v.get("filmcraft", {})} for k, v in allp.items()],
                    "current": cfg().get("edit_preset"), "folder": PRESETS_DIR})


@app.route("/api/project/<pid>/export", methods=["POST"])
def api_export(pid):
    d = request.json or {}
    ids = [int(i) for i in d.get("ids", [])]
    ok = start_job(pid, "export", lambda: job_export(pid, ids, d.get("render", True), d.get("filmcraft", False)))
    return jsonify({"ok": ok})


# ------------------------------------------------------------------ anteprima in tempo reale dell'editor dello short
# Il video verticale "pulito" della clip (con qualche secondo in più prima e dopo) si fa una volta sola;
# zoom, tagli, titolo e sottotitoli li disegna l'editor sopra, subito, senza rifare il video.
LIVE = {}  # "pid/cid" -> {running, file, off, dur, error}
LIVE_PAD = 12.0


@app.route("/api/project/<pid>/clip/<int:cid>/live", methods=["GET", "POST"])
def api_clip_live(pid, cid):
    key = f"{pid}/{cid}"
    p = load(pid)
    c = next((x for x in p["clips"] if x["id"] == cid), None)
    if not c:
        abort(404)
    d = request.get_json(silent=True) or {}
    a = float(d.get("a", c["start"])); b = float(d.get("end", d.get("b", c["end"])))
    cur = LIVE.get(key) or {}
    ok = cur.get("file") and cur["off"] <= a + 0.01 and cur["off"] + cur["dur"] >= b - 0.01 and os.path.exists(os.path.join(pdir(pid), cur["file"]))
    if not ok and not cur.get("running"):
        off = max(0.0, a - LIVE_PAD)
        end = min(p["info"]["dur"], b + LIVE_PAD)
        name = f"live_{cid}_{int(time.time() * 1000) % 10 ** 8}.mp4"
        LIVE[key] = dict(cur, running=True, error=None)

        def work():
            try:
                render.render(p["src_path"], p["info"], p["layout"], off, end, os.path.join(pdir(pid), name), preview=True)
                old = (LIVE.get(key) or {}).get("file")
                LIVE[key] = {"running": False, "file": name, "off": round(off, 3), "dur": round(end - off, 3), "error": None}
                if old and old != name:
                    try:
                        os.remove(os.path.join(pdir(pid), old))
                    except OSError:
                        pass
            except Exception as e:
                traceback.print_exc()
                LIVE[key] = dict(LIVE.get(key) or {}, running=False, error=str(e)[:300])
        threading.Thread(target=work, daemon=True).start()
    cur = LIVE.get(key) or {}
    W, H = 540, 960
    cx, cy = shortfx.cam_center(p["layout"], W, H)
    ready = bool(cur.get("file")) and not cur.get("running") and cur["off"] <= a + 0.01 and cur["off"] + cur["dur"] >= b - 0.01
    return jsonify({"ready": ready, "running": bool(cur.get("running")), "error": cur.get("error"),
                    "url": f"/p/{pid}/{cur['file']}" if cur.get("file") else None, "off": cur.get("off"), "dur": cur.get("dur"),
                    "cam": [cx / W, cy / H], "words": c.get("capwords") or []})


@app.route("/api/project/<pid>/clip/<int:cid>/titlepng", methods=["POST"])
def api_clip_titlepng(pid, cid):
    """Il titolo TikTok come immagine, uguale a quella del video finale (per l'anteprima in tempo reale)."""
    import base64, io
    p = load(pid)
    tt = (request.json or {}).get("title") or {}
    if not (tt.get("text") or "").strip():
        return jsonify({"png": None})
    img = shortfx.title_image(tt, shortfx.settings(cfg()), p["layout"], 540, 960)
    if img is None:
        return jsonify({"png": None})
    bb = img.getbbox()
    buf = io.BytesIO()
    img.save(buf, "PNG", compress_level=1)
    return jsonify({"png": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
                    "cx": (bb[0] + bb[2]) / 2 / 540, "cy": (bb[1] + bb[3]) / 2 / 960})


CAPW = {}


@app.route("/api/project/<pid>/clip/<int:cid>/capwords", methods=["POST"])
def api_clip_capwords(pid, cid):
    """Trascrive la clip per i sottotitoli (in sottofondo) se non l'ha ancora fatto."""
    key = f"{pid}/{cid}"
    if not CAPW.get(key):
        CAPW[key] = True

        def work():
            try:
                p = load(pid)
                c = next(x for x in p["clips"] if x["id"] == cid)
                clip_words(pid, p, c, {})
            except Exception:
                traceback.print_exc()
            finally:
                CAPW[key] = False
        threading.Thread(target=work, daemon=True).start()
    c = next((x for x in load(pid)["clips"] if x["id"] == cid), {})
    return jsonify({"running": bool(CAPW.get(key)), "words": c.get("capwords") or []})


# ------------------------------------------------------------------ coda di pubblicazione + titoli con Gemini
def _said(c):
    return " ".join((w.get("w") or "").strip() for w in (c.get("capwords") or []))


def _gkey():
    c = cfg()
    return (c.get("gemini_key") or "").strip(), c.get("gemini_model") or ""


@app.route("/api/project/<pid>/publish", methods=["GET", "POST"])
def api_publish(pid):
    p = load(pid)
    if request.method == "POST":
        d = request.json or {}
        if d.get("plan") is not None:  # salva le modifiche fatte a mano
            with LOCK:
                q = load(pid); q["pubplan"] = d["plan"]; save(q)
            return jsonify({"ok": True})
        ids = [int(i) for i in d.get("ids") or []] or [c["id"] for c in p["clips"] if c.get("selected", True)]
        clips = [c for c in p["clips"] if c["id"] in ids]
        key, model = _gkey()
        tx, ai = publish.texts(clips, key, model, _said)
        when = publish.schedule(len(clips), d.get("per_day", 2))
        items = []
        for c, t, w in zip(clips, tx, when):
            items.append({"id": c["id"], "scelto": 0, "quando": w, **{k: t.get(k, "") for k in ("titoli", "tiktok", "shorts_titolo", "shorts_desc", "reel")},
                          "fatto": {}})
        plan = {"items": items, "ai": ai, "per_day": d.get("per_day", 2), "creato": time.strftime("%Y-%m-%d %H:%M")}
        with LOCK:
            q = load(pid); q["pubplan"] = plan; save(q)
        return jsonify(plan)
    return jsonify(p.get("pubplan") or {"items": []})


@app.route("/api/project/<pid>/publish/txt", methods=["POST"])
def api_publish_txt(pid):
    p = load(pid); plan = p.get("pubplan") or {"items": []}
    out = p["out_dir"]; os.makedirs(out, exist_ok=True)
    fp = os.path.join(out, f"Piano pubblicazione {time.strftime('%Y-%m-%d %H%M')}.txt")
    lines = []
    for it in plan["items"]:
        w = it.get("quando") or {}
        tit = (it.get("titoli") or [""])[it.get("scelto", 0) if it.get("scelto", 0) < len(it.get("titoli") or [""]) else 0]
        lines += [f"=== Clip {it['id']} · {tit}", f"Giorno {w.get('giorno', '')} · TikTok {w.get('tiktok', '')} · Shorts {w.get('shorts', '')} · Reel {w.get('reel', '')}",
                  "", "TIKTOK:", it.get("tiktok", ""), "", "YOUTUBE SHORTS:", it.get("shorts_titolo", ""), it.get("shorts_desc", ""),
                  "", "INSTAGRAM REEL:", it.get("reel", ""), "", ""]
    open(fp, "w", encoding="utf-8").write("\n".join(lines))
    try:
        os.startfile(fp)
    except Exception:
        pass
    return jsonify({"path": fp})


@app.route("/api/project/<pid>/clip/<int:cid>/gancio")
def api_clip_gancio(pid, cid):
    p = load(pid)
    c = next((x for x in p["clips"] if x["id"] == cid), None)
    if not c:
        abort(404)
    a = float(request.args.get("a", c["start"])); b = float(request.args.get("b", c["end"]))
    return jsonify({"gancio": shortfx.pick_gancio(dict(c, start=a, end=b), load_half(pid), shortfx.settings(cfg()))})


@app.route("/api/project/<pid>/clip/<int:cid>/titles", methods=["POST"])
def api_clip_titles(pid, cid):
    p = load(pid)
    c = next((x for x in p["clips"] if x["id"] == cid), None)
    if not c:
        abort(404)
    key, model = _gkey()
    tx, ai = publish.texts([c], key, model, _said)
    return jsonify({"ai": ai, **tx[0]})


# ------------------------------------------------------------------ esporta UNA clip in MP4 e condividi
MP4ST = {}  # "pid/cid" -> {running, progress, path, error}


@app.route("/api/project/<pid>/clip/<int:cid>/mp4", methods=["GET", "POST"])
def api_clip_mp4(pid, cid):
    key = f"{pid}/{cid}"
    if request.method == "POST" and not (MP4ST.get(key) or {}).get("running"):
        p = load(pid)
        c = next((x for x in p["clips"] if x["id"] == cid), None)
        if not c:
            abort(404)
        out = p["out_dir"]
        os.makedirs(out, exist_ok=True)
        safe = re.sub(r"[^\w\s-]+", "", ((c.get("fx") or {}).get("title") or {}).get("text") or c.get("title", ""))[:40].strip()
        fp = os.path.join(out, f"Short_{cid:02d}_{safe}.mp4".replace(" ", "_"))
        MP4ST[key] = {"running": True, "progress": 0.0, "path": fp, "error": None}

        def work():
            try:
                render_clip(pid, load(pid), c, fp + ".part.mp4", False, {},
                            lambda f: MP4ST[key].update(progress=round(f, 3)))
                os.replace(fp + ".part.mp4", fp)
                MP4ST[key].update(running=False, progress=1.0)
            except Exception as e:
                traceback.print_exc()
                MP4ST[key].update(running=False, error=str(e)[:400])
        threading.Thread(target=work, daemon=True).start()
    return jsonify(MP4ST.get(key) or {"running": False, "progress": 0, "path": None, "error": None})


SHARE_URLS = {"tiktok": "https://www.tiktok.com/tiktokstudio/upload",
              "instagram": "https://www.instagram.com/",
              "youtube": "https://studio.youtube.com/"}


@app.route("/api/share", methods=["POST"])
def api_share():
    """Apre la pagina di caricamento del social, mette la descrizione negli appunti e mostra il file
    nella cartella: basta trascinarlo nella pagina e incollare (Ctrl+V) la descrizione."""
    d = request.json or {}
    path, target, cap = d.get("path") or "", d.get("target") or "", d.get("caption") or ""
    if target not in SHARE_URLS:
        return jsonify({"error": "social sconosciuto"}), 400
    import subprocess
    if cap:
        try:
            import base64
            b64 = base64.b64encode(cap.encode("utf-8")).decode()
            ps = f"Set-Clipboard -Value ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{b64}')))"
            subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", base64.b64encode(ps.encode("utf-16-le")).decode()],
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=15)
        except Exception:
            pass
    if path and os.path.exists(path) and d.get("show_file", True):
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        except Exception:
            pass
    webbrowser.open(SHARE_URLS[target])
    return jsonify({"ok": True})


@app.route("/api/project/<pid>/stop", methods=["POST"])
def api_stop(pid):
    if pid in JOBS:
        JOBS[pid]["stop"] = True
    return jsonify({"ok": True})


@app.route("/api/project/<pid>/open", methods=["POST"])
def api_open(pid):
    p = load(pid)
    try:
        os.makedirs(p["out_dir"], exist_ok=True); os.startfile(p["out_dir"])
    except Exception as e:
        return jsonify({"error": str(e)})
    return jsonify({"ok": True})


@app.route("/sfx/censor")
def sfx_censor():
    p = autoedit.censor_sfx()
    if not p:
        abort(404)
    return send_file(p, conditional=True)


@app.route("/p/<pid>/<path:fname>")
def files(pid, fname):
    return send_file(os.path.join(pdir(pid), os.path.basename(fname)), conditional=True)


def start_learner():
    """Jarvis impara dai montaggi corretti in FilmCraft: controlla ogni minuto."""
    def loop():
        while True:
            try:
                if cfg().get("impara", True):
                    n = impara.learn(log=print)
                    if n:
                        print(f"Impara: {n} montaggi nuovi confrontati")
            except Exception as e:
                print("Impara:", e)
            time.sleep(60)
    threading.Thread(target=loop, daemon=True).start()


@app.route("/api/impara", methods=["GET", "POST"])
def api_impara():
    if request.method == "POST":
        if (request.get_json(silent=True) or {}).get("reset"):
            impara.reset()
        else:
            impara.learn()
    return jsonify(impara.summary())


if __name__ == "__main__":
    start_learner()
    port = 7865
    print(f"\n  JARVIS CLIPPER attivo su http://127.0.0.1:{port}\n  (chiudi questa finestra per spegnerlo)\n")
    if "--no-browser" not in sys.argv:
        threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    app.run(host="127.0.0.1", port=port, threaded=True)
