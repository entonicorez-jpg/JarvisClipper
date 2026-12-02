"""Effetti AI sugli oggetti, per FilmCraft Jarvis (`--fc-track job out`).

Scrivi cosa vuoi ("evidenzia i cristalli e falli lampeggiare uno alla volta", "+1 su ogni anguria",
"mirino con scritto ENDER sul drago") e Jarvis:
1. guarda alcuni fotogrammi della clip con Gemini, che capisce gli effetti e dice dove sono gli oggetti;
2. segue ogni oggetto fotogramma per fotogramma (flusso ottico di OpenCV) e ne ricava il contorno (GrabCut);
3. restituisce i livelli per FilmCraft (forme, testi, mirini con keyframe) e i suoni.

Il job (da FilmCraft): path, start/dur (secondi del file), w/h (sorgente), seq_w/seq_h, scale (%), pos [x,y]
(posizione della clip in sequenza, NaN = centro), prompt. Per i test si può passare "plan" (salta Gemini)."""
import base64
import json
import math
import os
import subprocess
import time

import numpy as np

from . import media

TRACK_FPS = 12.0
MAX_DUR = 60.0
FW = 512  # larghezza dei fotogrammi di lavoro

SYSTEM = """Sei l'assistente effetti di MrJake, streamer italiano che fa gameplay (spesso Minecraft).
Ricevi alcuni fotogrammi di UNA clip (con il loro numero e il secondo) e la richiesta di MrJake.
Devi capire quali effetti vuole e TROVARE gli oggetti su cui vanno, restituendo un JSON.

Tipi di effetto ("type"):
- "highlight": colora/evidenzia l'oggetto seguendone il contorno. "color" esadecimale (es. "#ff2a2a").
  "flash": "none" (fisso), "together" (lampeggiano tutti insieme), "one_by_one" (uno alla volta, a turno).
- "popup": una scritta che salta fuori sopra l'oggetto quando compare (es. "+1", "💀", "WOW"). "text" = la scritta.
- "target": mirino che segue l'oggetto con un'etichetta. "label" = la scritta (es. "ENDER"), "color" del mirino.
- "zoom": zoom che INSEGUE l'oggetto (lo tiene al centro ingrandito). "amount" = quanto ingrandire (1.3-2.5, di solito 1.6).
- "sfx": solo un suono in un momento ("t" in secondi dall'inizio della clip), senza oggetto.
Per highlight/popup/target metti anche "sound" se serve un suono quando l'effetto parte
(uno tra: pop, boom, swoosh, glitch, transition; "" per nessuno). Per "sfx" usa "sound".

"target_desc" = descrizione breve dell'oggetto (es. "cristalli dell'End").
"detections": dove si vede l'oggetto nei fotogrammi ricevuti: [{"frame": numero, "box_2d": [ymin, xmin, ymax, xmax]}]
con coordinate normalizzate 0-1000. Un riquadro per OGNI istanza visibile (se ci sono 5 cristalli, 5 riquadri),
stretto attorno all'oggetto, in tutti i fotogrammi dove si vede bene. Non inventare oggetti che non vedi.
"start"/"end" (secondi dall'inizio della clip) solo se MrJake chiede un momento preciso, se no lascia null.
"note": 1-2 frasi in italiano semplici su cosa hai fatto (o perché non trovi l'oggetto)."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "note": {"type": "STRING"},
        "effects": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "type": {"type": "STRING"}, "target_desc": {"type": "STRING"}, "color": {"type": "STRING"},
            "flash": {"type": "STRING"}, "text": {"type": "STRING"}, "label": {"type": "STRING"},
            "sound": {"type": "STRING"}, "t": {"type": "NUMBER", "nullable": True},
            "amount": {"type": "NUMBER", "nullable": True},
            "start": {"type": "NUMBER", "nullable": True}, "end": {"type": "NUMBER", "nullable": True},
            "detections": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
                "frame": {"type": "INTEGER"}, "box_2d": {"type": "ARRAY", "items": {"type": "NUMBER"}}},
                "required": ["frame", "box_2d"]}},
        }, "required": ["type"]}},
    },
    "required": ["note", "effects"],
}


def _progress(out, f, msg):
    try:
        with open(out + ".progress", "w", encoding="utf-8") as fh:
            json.dump({"f": round(float(f), 3), "msg": msg}, fh)
    except Exception:
        pass


# ------------------------------------------------------------------ fotogrammi
def read_frames(path, start, dur, fps=TRACK_FPS, fw=FW):
    """Fotogrammi BGR (fw × h) della clip a `fps`, in memoria."""
    info = media.probe(path)
    sw, sh = float(info.get("w") or 1920), float(info.get("h") or 1080)
    fh = int(round(fw * sh / sw / 2) * 2)
    p = media.popen(["-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", path,
                     "-vf", f"fps={fps},scale={fw}:{fh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    n = fw * fh * 3
    frames = []
    while True:
        b = p.stdout.read(n)
        if len(b) < n:
            break
        frames.append(np.frombuffer(b, np.uint8).reshape(fh, fw, 3))
    p.wait()
    return frames, (sw, sh)


def _jpeg(img, q=85):
    import cv2
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])
    return base64.b64encode(buf.tobytes()).decode("ascii")


# ------------------------------------------------------------------ Gemini
def _cfg():
    p = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "JarvisClipper", "config.json")
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return {}


def ask_gemini(prompt, samples, fps):
    """samples = [(indice fotogramma, immagine)] -> piano (dict)."""
    from . import ai_edit
    c = _cfg()
    key = (c.get("gemini_key") or "").strip()
    if not key:
        raise RuntimeError("Metti la chiave di Google Gemini in Jarvis Clipper › Impostazioni")
    parts = [{"text": f"RICHIESTA DI MRJAKE: {prompt.strip()}\n\nFotogrammi della clip:"}]
    for k, (i, img) in enumerate(samples):
        parts.append({"text": f"Fotogramma {k} (secondo {i / fps:.2f}):"})
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": _jpeg(img)}})
    body = {"system_instruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                                 "temperature": 0.1, "maxOutputTokens": 16384}}
    last = None
    for m in ([c.get("gemini_model")] if c.get("gemini_model") else []) + ai_edit.best_models(key)[:6]:
        try:
            raw, _ = ai_edit._req(f"{ai_edit.API}/v1beta/models/{m}:generateContent", key, json.dumps(body).encode(),
                                  {"Content-Type": "application/json"}, "POST", timeout=600)
            d = json.loads(raw)
            res = ai_edit.loose_json("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]))
            res["model"] = m
            return res
        except RuntimeError as e:
            last = e
            low = str(e).lower()
            if any(k in low for k in ("not found", "not supported", "no longer available", "deprecated", "not available",
                                      "high demand", "overloaded", "unavailable", "try again")):
                continue
            raise
    raise last or RuntimeError("Gemini non ha risposto")


# ------------------------------------------------------------------ tracking
def _iou(a, b):
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def contour_in(img, box, n=36):
    """Contorno dell'oggetto dentro il riquadro (GrabCut), n punti; se non riesce, l'ellisse del riquadro."""
    import cv2
    h, w = img.shape[:2]
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w - 1, x1), min(h - 1, y1)
    bw, bh = x1 - x0, y1 - y0
    pts = None
    if bw >= 8 and bh >= 8:
        pad = int(max(bw, bh) * 0.15) + 2
        cx0, cy0, cx1, cy1 = max(0, x0 - pad), max(0, y0 - pad), min(w, x1 + pad), min(h, y1 + pad)
        crop = np.ascontiguousarray(img[cy0:cy1, cx0:cx1])
        mask = np.zeros(crop.shape[:2], np.uint8)
        try:
            bg, fg = np.zeros((1, 65), np.float64), np.zeros((1, 65), np.float64)
            cv2.grabCut(crop, mask, (x0 - cx0, y0 - cy0, bw, bh), bg, fg, 3, cv2.GC_INIT_WITH_RECT)
            m = np.where((mask == 1) | (mask == 3), 255, 0).astype(np.uint8)
            m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
            cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if cs:
                c = max(cs, key=cv2.contourArea)
                if cv2.contourArea(c) > 0.12 * bw * bh:
                    pts = c[:, 0, :].astype(np.float32) + [cx0, cy0]
        except Exception:
            pts = None
    if pts is None or len(pts) < 6:
        cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, max(2, bw / 2), max(2, bh / 2)
        a = np.linspace(0, 2 * np.pi, n, endpoint=False)
        return np.stack([cx + rx * np.cos(a), cy + ry * np.sin(a)], 1).astype(np.float32)
    # ricampiona a n punti lungo il perimetro
    d = np.r_[0, np.cumsum(np.hypot(*np.diff(np.vstack([pts, pts[:1]]), axis=0).T))]
    t = np.linspace(0, d[-1], n, endpoint=False)
    closed = np.vstack([pts, pts[:1]])
    return np.stack([np.interp(t, d, closed[:, 0]), np.interp(t, d, closed[:, 1])], 1).astype(np.float32)


def _features(gray, box):
    import cv2
    h, w = gray.shape
    x0, y0, x1, y1 = [int(round(v)) for v in box]
    m = np.zeros_like(gray)
    m[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = 255
    p = cv2.goodFeaturesToTrack(gray, 60, 0.01, 3, mask=m)
    if p is None or len(p) < 4:
        # oggetto senza dettagli: punti a griglia
        xs = np.linspace(x0, x1, 5)[1:-1]
        ys = np.linspace(y0, y1, 5)[1:-1]
        p = np.array([[[x, y]] for x in xs for y in ys], np.float32)
    return p.astype(np.float32)


def track_one(grays, seed, box, stop_at, direction):
    """Segue il riquadro da `seed` verso `direction` (+1/-1). -> {fotogramma: matrice 2x3 (seed -> fotogramma)}"""
    import cv2
    h, w = grays[0].shape
    out = {}
    M = np.array([[1, 0, 0], [0, 1, 0]], np.float64)
    cur_box = list(box)
    pts = _features(grays[seed], cur_box)
    i = seed
    while True:
        j = i + direction
        if j < 0 or j >= len(grays) or (direction > 0 and j > stop_at) or (direction < 0 and j < stop_at):
            break
        p1, st, _ = cv2.calcOpticalFlowPyrLK(grays[i], grays[j], pts, None, winSize=(21, 21), maxLevel=3)
        p0r, st2, _ = cv2.calcOpticalFlowPyrLK(grays[j], grays[i], p1, None, winSize=(21, 21), maxLevel=3)
        ok = (st[:, 0] == 1) & (st2[:, 0] == 1) & (np.linalg.norm((p0r - pts)[:, 0], axis=1) < 1.5)
        if ok.sum() < 4:
            break
        A, inl = cv2.estimateAffinePartial2D(pts[ok], p1[ok], method=cv2.RANSAC, ransacReprojThreshold=3.0)
        if A is None:
            break
        s = math.hypot(A[0, 0], A[1, 0])
        if not (0.8 < s < 1.25):
            break
        M = np.vstack([A, [0, 0, 1]]) @ np.vstack([M, [0, 0, 1]])
        M = M[:2]
        corners = np.array([[box[0], box[1]], [box[2], box[1]], [box[0], box[3]], [box[2], box[3]]], np.float64)
        c2 = corners @ M[:, :2].T + M[:, 2]
        nb = [c2[:, 0].min(), c2[:, 1].min(), c2[:, 0].max(), c2[:, 1].max()]
        vis = (min(nb[2], w) - max(nb[0], 0)) * (min(nb[3], h) - max(nb[1], 0))
        if vis <= 0.35 * (nb[2] - nb[0]) * (nb[3] - nb[1]):
            break  # uscito dall'inquadratura
        out[j] = M.copy()
        cur_box = nb
        good = p1[ok]
        if len(good) < 15 or (j - seed) % 6 == 0:
            pts = _features(grays[j], cur_box)
        else:
            pts = good.reshape(-1, 1, 2)
        i = j
    return out


def build_tracks(frames, dets, lo, hi):
    """dets = [(fotogramma, box px)] -> tracce [{f: (box, contorno)}] (una per oggetto)."""
    import cv2
    grays = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
    tracks = []
    for fi, box in sorted(dets, key=lambda d: d[0]):
        if not (lo <= fi <= hi):
            continue
        if any(fi in t and _iou(t[fi][0], box) > 0.3 for t in tracks):
            continue  # oggetto già seguito
        cont = contour_in(frames[fi], box)
        t = {fi: (list(box), cont)}
        for direction, stop in ((1, hi), (-1, lo)):
            for j, M in track_one(grays, fi, box, stop, direction).items():
                c2 = cont @ M[:, :2].T + M[:, 2]
                b2 = [float(c2[:, 0].min()), float(c2[:, 1].min()), float(c2[:, 0].max()), float(c2[:, 1].max())]
                t[j] = (b2, c2.astype(np.float32))
        # contorno rinfrescato ogni secondo (l'oggetto gira, la camera cambia angolo)
        step = int(TRACK_FPS)
        keys = sorted(t)
        for j in keys[step::step]:
            b = t[j][0]
            if (b[2] - b[0]) > 10 and (b[3] - b[1]) > 10:
                fresh = contour_in(frames[j], b)
                # tiene il nuovo solo se è coerente col riquadro
                if _iou([fresh[:, 0].min(), fresh[:, 1].min(), fresh[:, 0].max(), fresh[:, 1].max()], b) > 0.5:
                    for k in keys:
                        if j <= k < j + step:
                            bb = t[k][0]
                            sx = (bb[2] - bb[0]) / max(1e-3, b[2] - b[0])
                            sy = (bb[3] - bb[1]) / max(1e-3, b[3] - b[1])
                            c = (fresh - [b[0], b[1]]) * [sx, sy] + [bb[0], bb[1]]
                            t[k] = (bb, c.astype(np.float32))
        tracks.append(t)
    return tracks


# ------------------------------------------------------------------ livelli per FilmCraft
def _hex(c, a=1.0):
    try:
        c = (c or "").lstrip("#")
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
        return [r / 255, g / 255, b / 255, a]
    except Exception:
        return [1.0, 0.16, 0.16, a]


def run(job_path, out):
    import cv2  # noqa: F401  (serve OpenCV)
    job = json.load(open(job_path, encoding="utf-8"))
    path = job["path"]
    start = float(job.get("start", 0))
    dur = min(MAX_DUR, max(0.5, float(job.get("dur", 10))))
    cut = float(job.get("dur", 10)) > MAX_DUR
    _progress(out, 0.05, "Jarvis guarda la clip…")
    frames, (sw, sh) = read_frames(path, start, dur)
    if len(frames) < 2:
        raise RuntimeError("Non riesco a leggere il video della clip")
    fh, fw = frames[0].shape[:2]
    n = len(frames)
    # fotogrammi da far vedere a Gemini: ~1 ogni 1.5 s, al massimo 12
    k = max(2, min(12, int(math.ceil(dur / 1.5))))
    idx = sorted(set(int(round(i * (n - 1) / (k - 1))) for i in range(k)))
    samples = [(i, frames[i]) for i in idx]
    if job.get("plan"):
        plan = job["plan"]
    else:
        _progress(out, 0.15, "Gemini cerca gli oggetti nella clip…")
        plan = ask_gemini(job.get("prompt", ""), samples, TRACK_FPS)
    # mappa: fotogramma di lavoro -> sorgente -> sequenza (matrice di Movimento della clip, da FilmCraft)
    seq_w, seq_h = float(job.get("seq_w", sw)), float(job.get("seq_h", sh))
    k_src = sw / fw
    m = job.get("m")
    if not (isinstance(m, list) and len(m) == 6):
        scale = float(job.get("scale", 100)) / 100.0
        m = [scale, 0.0, 0.0, scale, seq_w / 2 - sw / 2 * scale, seq_h / 2 - sh / 2 * scale]
    a_, b_, c_, d_, e_, f_ = [float(v) for v in m]

    def to_seq(x, y):
        sx, sy = x * k_src, y * k_src
        return (a_ * sx + c_ * sy + e_, b_ * sx + d_ * sy + f_)

    layers, sfx, zooms = [], [], []
    effects = plan.get("effects") or []
    for ei, ef in enumerate(effects):
        typ = (ef.get("type") or "").lower()
        snd = (ef.get("sound") or "").lower().strip()
        if typ == "sfx":
            if snd and ef.get("t") is not None:
                sfx.append({"t": max(0.0, min(dur, float(ef["t"]))), "kind": snd})
            continue
        lo = 0 if ef.get("start") is None else max(0, int(float(ef["start"]) * TRACK_FPS))
        hi = n - 1 if ef.get("end") is None else min(n - 1, int(float(ef["end"]) * TRACK_FPS))
        dets = []
        for d in ef.get("detections") or []:
            try:
                fk = int(d["frame"])
                y0, x0, y1, x1 = [float(v) for v in d["box_2d"]]
            except Exception:
                continue
            if not (0 <= fk < len(samples)):
                continue
            box = [x0 / 1000 * fw, y0 / 1000 * fh, x1 / 1000 * fw, y1 / 1000 * fh]
            if box[2] - box[0] < 3 or box[3] - box[1] < 3:
                continue
            dets.append((samples[fk][0], box))
        if not dets:
            continue
        _progress(out, 0.3 + 0.6 * ei / max(1, len(effects)), f"Seguo «{ef.get('target_desc') or typ}» fotogramma per fotogramma…")
        tracks = build_tracks(frames, dets, lo, hi)
        color = ef.get("color") or ("#3dff8a" if typ == "target" else "#ff2a2a")
        flash = (ef.get("flash") or "none").lower()
        if typ == "zoom":
            tr = max(tracks, key=len) if tracks else None
            if tr and len(tr) >= 3:
                fr = sorted(tr)
                cs = np.array([[(tr[f][0][0] + tr[f][0][2]) / 2, (tr[f][0][1] + tr[f][0][3]) / 2] for f in fr])
                # media mobile (~0.4 s) così la camera non trema
                k_ = 5
                pad = np.pad(cs, ((k_ // 2, k_ // 2), (0, 0)), mode="edge")
                sm = np.stack([np.convolve(pad[:, i], np.ones(k_) / k_, mode="valid") for i in range(2)], 1)
                keys = [{"t": round(f / TRACK_FPS, 4), "c": [round(v, 2) for v in to_seq(x, y)]} for f, (x, y) in zip(fr, sm)]
                amt = ef.get("amount")
                zooms.append({"start": fr[0] / TRACK_FPS, "end": (fr[-1] + 1) / TRACK_FPS,
                              "amount": max(1.2, min(3.0, float(amt))) if amt else 1.6, "keys": keys})
                if snd:
                    sfx.append({"t": fr[0] / TRACK_FPS, "kind": snd})
            continue
        for ti, tr in enumerate(tracks):
            fr = sorted(tr)
            if len(fr) < 2 and typ != "popup":
                continue
            t0, t1 = fr[0] / TRACK_FPS, (fr[-1] + 1) / TRACK_FPS
            name = (ef.get("target_desc") or typ)[:40]
            if typ == "highlight":
                keys = []
                for f in fr:
                    box, c = tr[f]
                    cs = np.array([to_seq(x, y) for x, y in c])
                    cen = cs.mean(0)
                    keys.append({"t": round(f / TRACK_FPS, 4), "pos": [round(cen[0], 2), round(cen[1], 2)],
                                 "pts": [[round(x - cen[0], 1), round(y - cen[1], 1)] for x, y in cs]})
                op = []
                if flash in ("together", "one_by_one"):
                    per = 0.24
                    off = ti * per if flash == "one_by_one" else 0.0
                    cycle = per * (len(tracks) if flash == "one_by_one" else 2)
                    t = t0 + off
                    op.append({"t": round(t0, 4), "v": 0.0})
                    while t < t1:
                        op.append({"t": round(t, 4), "v": 100.0})
                        op.append({"t": round(min(t1, t + per), 4), "v": 0.0})
                        t += cycle
                layers.append({"kind": "path", "name": f"Evidenzia {name} {ti + 1}", "start": t0, "end": t1,
                               "fill": _hex(color, 0.55), "stroke": _hex(color, 1.0), "stroke_w": 5.0, "keys": keys, "opacity": op})
                if snd and ti == 0:
                    sfx.append({"t": t0, "kind": snd})
            elif typ == "target":
                keys = []
                for f in fr:
                    b = tr[f][0]
                    a = to_seq(b[0], b[1])
                    z = to_seq(b[2], b[3])
                    pad = 10
                    keys.append({"t": round(f / TRACK_FPS, 4), "pos": [round((a[0] + z[0]) / 2, 2), round((a[1] + z[1]) / 2, 2)],
                                 "size": [round(z[0] - a[0] + 2 * pad, 1), round(z[1] - a[1] + 2 * pad, 1)]})
                layers.append({"kind": "rect", "name": f"Mirino {name} {ti + 1}", "start": t0, "end": t1,
                               "stroke": _hex(color, 1.0), "stroke_w": 5.0, "keys": keys,
                               "label": (ef.get("label") or "").strip()[:30]})
                if snd and ti == 0:
                    sfx.append({"t": t0, "kind": snd})
            elif typ == "popup":
                f = fr[0]
                keys = []
                life = min(0.9, t1 - t0 + 0.4)
                for g in fr:
                    if g / TRACK_FPS > t0 + life:
                        break
                    b = tr[g][0]
                    a, z = to_seq(b[0], b[1]), to_seq(b[2], b[3])
                    u = (g - f) / TRACK_FPS
                    keys.append({"t": round(g / TRACK_FPS, 4), "pos": [round((a[0] + z[0]) / 2, 2), round(a[1] - 40 - 60 * u, 2)]})
                if len(keys) == 1:
                    keys.append({"t": round(t0 + life, 4), "pos": [keys[0]["pos"][0], keys[0]["pos"][1] - 50]})
                layers.append({"kind": "text", "name": f"{(ef.get('text') or '+1')[:20]} {ti + 1}", "start": t0, "end": t0 + life,
                               "text": (ef.get("text") or "+1")[:30], "size": max(60.0, min(160.0, seq_h * 0.075)),
                               "fill": _hex(ef.get("color") or "#ffffff"), "stroke": [0, 0, 0, 1], "stroke_w": 10.0,
                               "keys": keys, "pop": True})
                sfx.append({"t": t0, "kind": snd or "pop"})
    note = plan.get("note") or ""
    if not layers and not sfx and not zooms:
        note = note or "Non ho trovato gli oggetti che hai descritto in questa clip."
    if cut:
        note += f" (Ho lavorato sui primi {int(MAX_DUR)} secondi della clip.)"
    res = {"layers": layers, "sfx": sfx[:40], "zooms": zooms, "note": note.strip(), "model": plan.get("model", ""), "dur": dur}
    try:
        lp = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "JarvisClipper", "gemini_effetti_ultimo.json")
        os.makedirs(os.path.dirname(lp), exist_ok=True)
        json.dump({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "prompt": job.get("prompt"), "piano": plan,
                   "livelli": len(layers)}, open(lp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass
    _progress(out, 1.0, "Fatto")
    json.dump(res, open(out, "w", encoding="utf-8"), ensure_ascii=False, default=float)
    return True
