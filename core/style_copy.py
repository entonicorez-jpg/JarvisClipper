"""Copia stile per FilmCraft Jarvis: `JarvisClipper.exe --style-learn job.json out.json`.

job = {"path": video già montato, "dir": cartella degli stili, "name": nome?}

Guarda il video montato e ne ricava lo "stile", cioè le cose che FilmCraft sa rifare:
- ritmo dei tagli: quanto durano le inquadrature e quanto restano lunghe le pause
  (ffmpeg silencedetect sull'audio);
- zoom: confronta i fotogrammi prima e dopo ogni taglio (ORB + RANSAC) per i punch-in tra un
  jump cut e l'altro, e segue i punti dentro ogni inquadratura (optical flow) per gli zoom lenti;
- colore: un fotogramma di riferimento (ref.png), che FilmCraft usa con Color Match;
- sottotitoli, titolo, impaginazione verticale e transizioni: li descrive Gemini dai fotogrammi
  (scegliendo tra gli stili che FilmCraft Jarvis ha). Senza chiave Gemini restano quelli di base.

Scrive lo stile in <dir>/<nome>/stile.json (+ ref.png) e lo stesso JSON in out."""
import json
import math
import os
import re
import subprocess

import numpy as np

from . import media

FPS = 10        # fotogrammi al secondo per l'analisi
FW = 256        # larghezza dei fotogrammi analizzati
MAX_SECONDS = 360

CAP_STYLES = ["jarvis", "hormozi", "parola", "beast", "box", "neon", "minimal"]
CAP_ANIMS = ["pop_osc", "pop", "pop_su", "rimbalzo", "scivola", "tremolio", "zoom", "nessuna"]
TRANSITIONS = ["nessuna", "zoom_blur", "whip", "cross_zoom", "spin", "push", "shake", "glitch", "flash", "light_leak", "vhs", "dissolve"]

SYSTEM = """Sei l'assistente di montaggio di MrJake (streamer italiano). Ti mando fotogrammi di un video
GIÀ MONTATO e alcuni dati misurati. Devi descrivere lo STILE di montaggio, così FilmCraft può rifarlo
uguale su un video grezzo. Guarda bene i sottotitoli (posizione verticale, quante parole per volta,
maiuscolo, colori, contorno, riquadro, parola evidenziata), se c'è un titolo fisso in alto stile TikTok,
se il video verticale è diviso (cam sopra/sotto e gioco), se lo sfondo dietro la cam è sfocato,
che transizioni si vedono tra le scene. Scegli SOLO tra i valori permessi dallo schema. Rispondi in italiano."""

SCHEMA = {
    "type": "object",
    "properties": {
        "captions": {"type": "object", "properties": {
            "present": {"type": "boolean"},
            "style": {"type": "string", "enum": CAP_STYLES,
                      "description": "jarvis=bianco contorno nero, parola evidenziata gialla; hormozi=evidenziata verde; parola=una parola alla volta; beast=gialle con evidenziata rossa; box=testo nero su riquadro bianco; neon=evidenziata viola; minimal=bianco semplice senza contorno"},
            "words": {"type": "integer", "description": "parole per sottotitolo (1-6)"},
            "upper": {"type": "boolean"},
            "y": {"type": "number", "description": "centro del sottotitolo in altezza, 0=in alto 1=in basso"},
            "size": {"type": "string", "enum": ["piccolo", "medio", "grande", "enorme"]},
            "anim": {"type": "string", "enum": CAP_ANIMS},
        }, "required": ["present"]},
        "title": {"type": "object", "properties": {
            "present": {"type": "boolean", "description": "titolo fisso stile TikTok (riquadro bianco in alto) per tutto il video"},
        }, "required": ["present"]},
        "layout": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["pieno", "cam_sopra", "cam_sotto"]},
            "split": {"type": "number", "description": "frazione di altezza occupata dalla zona della cam (0.15-0.75)"},
            "bg": {"type": "string", "enum": ["game", "cam", "none"], "description": "cosa c'è sfocato dietro la cam"},
            "cam_fill": {"type": "boolean", "description": "la cam riempie tutta la sua zona (niente sfondo visibile)"},
        }, "required": ["kind"]},
        "transitions": {"type": "object", "properties": {
            "preset": {"type": "string", "enum": TRANSITIONS},
        }, "required": ["preset"]},
        "look": {"type": "string", "description": "il colore/look in poche parole (es. saturo e contrastato, caldo, desaturato)"},
        "notes": {"type": "string", "description": "2-3 frasi sullo stile di montaggio"},
    },
    "required": ["captions", "title", "layout", "transitions", "notes"],
}


def _progress(out, f, msg):
    try:
        with open(out + ".progress", "w", encoding="utf-8") as fh:
            json.dump({"f": round(float(f), 3), "msg": msg}, fh)
    except Exception:
        pass


def read_gray(path, dur):
    """Fotogrammi in scala di grigi (FW px) a FPS, e ogni 1/FPS s anche il colore ridotto."""
    info = media.probe(path)
    sw, sh = float(info["w"]), float(info["h"])
    fh = int(round(FW * sh / sw / 2) * 2)
    p = media.popen(["-hide_banner", "-loglevel", "error", "-t", f"{dur:.2f}", "-i", path,
                     "-vf", f"fps={FPS},scale={FW}:{fh}", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    n = FW * fh
    out = []
    while True:
        b = p.stdout.read(n)
        if len(b) < n:
            break
        out.append(np.frombuffer(b, np.uint8).reshape(fh, FW))
    p.wait()
    return out


def detect_cuts(grays):
    """Indici dei fotogrammi dove inizia una nuova inquadratura."""
    if len(grays) < 3:
        return []
    d = np.array([0.0] + [float(np.mean(np.abs(grays[i].astype(np.int16) - grays[i - 1].astype(np.int16)))) for i in range(1, len(grays))])
    cuts = []
    for i in range(1, len(d)):
        lo, hi = max(1, i - 8), min(len(d), i + 9)
        med = float(np.median(d[lo:hi]))
        if d[i] > max(6.0, 3.0 * med) and d[i] >= d[max(1, i - 1)] and d[i] >= d[min(len(d) - 1, i + 1)]:
            if not cuts or i - cuts[-1] >= 2:
                cuts.append(i)
    return cuts


def _affine_scale(a, b, orb=None):
    """Scala di b rispetto ad a (ORB + RANSAC), o None se le immagini non si somigliano."""
    import cv2
    orb = orb or cv2.ORB_create(600)
    k1, d1 = orb.detectAndCompute(a, None)
    k2, d2 = orb.detectAndCompute(b, None)
    if d1 is None or d2 is None or len(k1) < 12 or len(k2) < 12:
        return None
    m = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(d1, d2)
    if len(m) < 15:
        return None
    p1 = np.float32([k1[x.queryIdx].pt for x in m])
    p2 = np.float32([k2[x.trainIdx].pt for x in m])
    M, inl = cv2.estimateAffinePartial2D(p1, p2, method=cv2.RANSAC, ransacReprojThreshold=3.0)
    if M is None or inl is None or int(inl.sum()) < 15 or inl.mean() < 0.35:
        return None
    return math.hypot(M[0, 0], M[1, 0])


def _flow_scale(a, b):
    import cv2
    pts = cv2.goodFeaturesToTrack(a, 120, 0.01, 6)
    if pts is None or len(pts) < 10:
        return 1.0
    nxt, st, _ = cv2.calcOpticalFlowPyrLK(a, b, pts, None)
    ok = st.reshape(-1) == 1
    if ok.sum() < 10:
        return 1.0
    M, _ = cv2.estimateAffinePartial2D(pts[ok], nxt[ok], method=cv2.RANSAC, ransacReprojThreshold=2.0)
    if M is None:
        return 1.0
    return math.hypot(M[0, 0], M[1, 0])


def analyse_zoom(grays, cuts):
    """Gli zoom del montaggio: punch-in tra i jump cut e zoom lenti dentro le inquadrature."""
    import cv2
    orb = cv2.ORB_create(600)
    bounds = [0] + cuts + [len(grays)]
    shots = [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1) if bounds[i + 1] - bounds[i] >= 1]
    # livello di zoom di ogni inquadratura, rispetto alle altre della stessa scena
    level, scene, levels = 1.0, 0, []
    for k, (a, b) in enumerate(shots):
        if k > 0:
            r = _affine_scale(grays[a - 1], grays[a], orb)
            if r is None or not (0.6 < r < 1.7):
                scene += 1
                level = 1.0
            else:
                level *= r
        levels.append((scene, level))
    zoomed, ratios = [], []
    for sc in set(s for s, _ in levels):
        ls = [l for s, l in levels if s == sc]
        base = min(ls)
        for l in ls:
            q = l / base
            zoomed.append(q > 1.045)
            if q > 1.045:
                ratios.append(q)
    # zoom lenti: scala che cambia piano dentro un'inquadratura
    smooth, rates = 0, []
    for a, b in shots:
        if b - a < 8:
            continue
        step = max(1, (b - a) // 12)
        cum = 1.0
        for i in range(a + step, b, step):
            cum *= _flow_scale(grays[i - step], grays[i])
        secs = (b - a) / FPS
        if abs(math.log(max(cum, 1e-3))) > math.log(1.03):
            smooth += 1
            rates.append((cum - 1.0) / secs)
    n = max(1, len(shots))
    frac = sum(zoomed) / n
    long_shots = max(1, sum(1 for a, b in shots if b - a >= 8))
    sfrac = smooth / long_shots
    if frac >= 0.2 and sfrac >= 0.3:
        mode = "mix"
    elif frac >= 0.2:
        mode = "alternate"
    elif sfrac >= 0.3:
        mode = "smooth"
    else:
        mode = "none"
    scale = float(np.median(ratios)) if ratios else 1.15
    every = max(1, round(n / max(1, sum(zoomed)))) if sum(zoomed) else 2
    rate = float(np.median([abs(r) for r in rates])) if rates else 0.03
    return {
        "mode": mode, "scale": round(min(1.6, max(1.05, scale)), 3), "every": int(min(6, every)),
        "smooth_rate": round(min(0.2, max(0.01, rate)), 3), "punch_frac": round(frac, 2), "smooth_frac": round(sfrac, 2),
        "shots": len(shots),
    }


def silences(path, dur):
    r = media.run(["-hide_banner", "-nostats", "-t", f"{dur:.2f}", "-i", path, "-vn",
                   "-af", "silencedetect=noise=-35dB:d=0.08", "-f", "null", "-"])
    out, cur = [], None
    for line in (r.stderr or "").splitlines():
        m = re.search(r"silence_start: ([\d.]+)", line)
        if m:
            cur = float(m.group(1))
        m = re.search(r"silence_end: ([\d.]+)", line)
        if m and cur is not None:
            out.append(float(m.group(1)) - cur)
            cur = None
    return out


def pauses_style(sil, speech_secs):
    """Quanto vengono lasciate le pause: dalle pause rimaste nel video montato."""
    sil = [x for x in sil if x < 3.0]
    if len(sil) < 4:
        # nessuna pausa misurabile (musica di sottofondo): tagli stretti tipo short
        return {"min": 0.35, "keep": 0.12, "measured": False}
    p90 = float(np.percentile(sil, 90))
    med = float(np.median(sil))
    return {"min": round(min(1.0, max(0.2, p90 + 0.04)), 2), "keep": round(min(0.3, max(0.04, med * 0.5)), 2),
            "measured": True, "per_min": round(len(sil) / max(1.0, speech_secs / 60.0), 1)}


def ask_gemini(samples, facts):
    from . import fc_track
    from . import ai_edit
    c = fc_track._cfg()
    key = (c.get("gemini_key") or "").strip()
    if not key:
        return None
    parts = [{"text": "DATI MISURATI: " + json.dumps(facts, ensure_ascii=False) + "\n\nFotogrammi del video montato:"}]
    for t, img in samples:
        parts.append({"text": f"secondo {t:.1f}:"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": fc_track._jpeg(img, 80)}})
    body = {"system_instruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                                 "temperature": 0.1, "maxOutputTokens": 4096}}
    last = None
    for m in ([c.get("gemini_model")] if c.get("gemini_model") else []) + ai_edit.best_models(key)[:6]:
        try:
            raw, _ = ai_edit._req(f"{ai_edit.API}/v1beta/models/{m}:generateContent", key, json.dumps(body).encode(),
                                  {"Content-Type": "application/json"}, "POST", timeout=300)
            d = json.loads(raw)
            return ai_edit.loose_json("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]))
        except RuntimeError as e:
            last = e
            low = str(e).lower()
            if any(k in low for k in ("not found", "not supported", "no longer available", "deprecated", "not available",
                                      "high demand", "overloaded", "unavailable", "try again")):
                continue
            raise
    if last:
        raise last
    return None


def color_frames(path, times, width=512):
    import cv2
    out = []
    for t in times:
        r = subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", path,
                            "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
                           capture_output=True, creationflags=media.CREATE_NO_WINDOW)
        if r.stdout:
            img = cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out.append((t, img))
    return out


SIZE = {"piccolo": 75, "medio": 100, "grande": 125, "enorme": 155}


def build(info, cuts, zoom, pause, gem, name):
    W, H = int(info["w"]), int(info["h"])
    vertical = H > W
    shot = info["dur_an"] / max(1, zoom["shots"])
    st = {
        "version": 1, "name": name, "source": "video", "w": W, "h": H, "vertical": vertical,
        "cuts": {"on": True, "min": pause["min"], "keep": pause["keep"], "fillers": False,
                 "shot_len": round(shot, 2), "measured": pause["measured"]},
        "zoom": {"on": zoom["mode"] != "none", "mode": zoom["mode"] if zoom["mode"] != "none" else "alternate",
                 "scale": zoom["scale"], "every": zoom["every"], "smooth": zoom["smooth_rate"]},
        "captions": {"on": True, "style": "jarvis", "words": 3, "upper": True, "anim": "pop", "y": 0.66 if vertical else 0.8, "size": 100},
        "title": {"on": False},
        "layout": {"on": False, "split": 0.4, "bg": "game", "cam_bottom": False, "cam_fill": False, "blur": 60.0},
        "transitions": {"on": False, "preset": "zoom_blur"},
        "sfx": {"on": zoom["mode"] in ("alternate", "mix"), "zoom": "swoosh", "gain": -8.0},
        "color": {"on": True, "ref": "ref.png", "strength": 0.7},
        "measured": {"zoom": zoom, "pauses": pause, "cuts": len(cuts)},
        "notes": "",
    }
    if gem:
        c = gem.get("captions") or {}
        st["captions"]["on"] = bool(c.get("present", True))
        if c.get("style") in CAP_STYLES:
            st["captions"]["style"] = c["style"]
        if c.get("words"):
            st["captions"]["words"] = int(min(6, max(1, c["words"])))
        if "upper" in c:
            st["captions"]["upper"] = bool(c["upper"])
        if c.get("anim") in CAP_ANIMS:
            st["captions"]["anim"] = c["anim"]
        if isinstance(c.get("y"), (int, float)):
            st["captions"]["y"] = round(min(0.95, max(0.05, float(c["y"]))), 3)
        st["captions"]["size"] = SIZE.get(c.get("size"), 100)
        st["title"]["on"] = bool((gem.get("title") or {}).get("present"))
        L = gem.get("layout") or {}
        if vertical and L.get("kind") in ("cam_sopra", "cam_sotto"):
            st["layout"].update({"on": True, "cam_bottom": L["kind"] == "cam_sotto",
                                 "split": round(min(0.75, max(0.15, float(L.get("split") or 0.4))), 3),
                                 "bg": L.get("bg") if L.get("bg") in ("game", "cam", "none") else "game",
                                 "cam_fill": bool(L.get("cam_fill"))})
        tr = (gem.get("transitions") or {}).get("preset")
        if tr in TRANSITIONS and tr != "nessuna":
            st["transitions"] = {"on": True, "preset": tr}
        st["notes"] = " ".join(x for x in [gem.get("notes") or "", ("Look: " + gem["look"]) if gem.get("look") else ""] if x).strip()
    return st


def slug(s):
    s = re.sub(r"[^\w\- ]+", "", s, flags=re.UNICODE).strip()
    return (s or "stile")[:60]


def learn(path, sdir, name=None, out=None, use_ai=True):
    import cv2
    out = out or os.devnull
    info = media.probe(path)
    dur = min(float(info["dur"]), MAX_SECONDS)
    info["dur_an"] = dur
    name = name or os.path.splitext(os.path.basename(path))[0]
    _progress(out, 0.05, "Jarvis guarda il video montato…")
    grays = read_gray(path, dur)
    if len(grays) < 5:
        raise RuntimeError("Il video è troppo corto o non si legge")
    _progress(out, 0.3, "Trovo i tagli…")
    cuts = detect_cuts(grays)
    _progress(out, 0.45, "Misuro gli zoom…")
    zoom = analyse_zoom(grays, cuts)
    _progress(out, 0.65, "Ascolto le pause…")
    pause = pauses_style(silences(path, dur) if info.get("has_audio") else [], dur)
    # fotogrammi a colori: per Gemini e per il colore
    times = [dur * (k + 0.5) / 12 for k in range(12)]
    samples = color_frames(path, times)
    gem, err = None, None
    if use_ai and samples:
        _progress(out, 0.75, "Gemini guarda sottotitoli, titolo e impaginazione…")
        facts = {"risoluzione": f"{info['w']}x{info['h']}", "durata_s": round(dur, 1), "tagli": len(cuts),
                 "inquadratura_media_s": round(dur / max(1, zoom["shots"]), 2), "zoom": zoom, "pause": pause}
        try:
            gem = ask_gemini(samples, facts)
        except Exception as e:  # lo stile resta valido anche senza Gemini
            err = str(e)[:200]
    st = build(info, cuts, zoom, pause, gem, name)
    if err:
        st["gemini_error"] = err
    elif not gem:
        st["gemini_error"] = "senza chiave Gemini: sottotitoli, titolo e impaginazione sono quelli di base (cambiali tu)"
    folder = os.path.join(sdir, slug(name))
    os.makedirs(folder, exist_ok=True)
    # riferimento colore: il fotogramma centrale dell'inquadratura più lunga (non sul primo frame di un taglio)
    bounds = [0] + cuts + [len(grays)]
    a, b = max(((bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1)), key=lambda x: x[1] - x[0])
    ref = color_frames(path, [((a + b) / 2) / FPS], 640)
    if ref:
        cv2.imwrite(os.path.join(folder, "ref.png"), ref[0][1])
    else:
        st["color"]["on"] = False
    st["dir"] = folder
    json.dump(st, open(os.path.join(folder, "stile.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    _progress(out, 1.0, "Fatto")
    return st


def run(job_path, out):
    try:
        job = json.load(open(job_path, encoding="utf-8"))
        st = learn(job["path"], job["dir"], job.get("name"), out, job.get("ai", True))
        json.dump({"style": st}, open(out, "w", encoding="utf-8"), ensure_ascii=False)
        return True
    except Exception as e:
        json.dump({"error": str(e)[:300]}, open(out, "w", encoding="utf-8"))
        return False
