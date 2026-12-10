"""Video YouTube completo "in una botta" (stile gaming di MrJake), montato direttamente in FilmCraft Jarvis.

Dalla trascrizione (fatta con la scheda video) decide tutto da solo:
- intro: trova la presa buona in cui spiega il gioco ("In questo gioco…" fino a "…ciao" / "unitevi su Kick"),
  toglie le ripartenze sbagliate, le frasi ripetute e le pause;
- cold open: la musica parte dal DROP a volume pieno su qualche clip del trailer, poi scende sotto la voce
  e sfuma a fine intro; sopra a quello che dice, clip del trailer con le transizioni Composer (solo swoosh);
- sottotitoli parola per parola in basso (y 0.88) solo nell'intro, zoom leggeri sulla faccia;
- tasto Iscriviti (Social Jarvis) sulla parola "iscrivetevi", scheda iscritti piccola in basso se ne parla;
- SPAM KICK subito dopo l'intro, poi il gioco;
- gameplay: via spam TikTok (tap tap, condivisioni, "grazie per il followino"…), domande ripetute alla chat,
  menu/impostazioni, parti morte (> 2,5 s senza parlare) e saluti finali; zoom sulla cam al 200%
  (uno ogni ~30 s quando parla o reagisce).

Tutti i tempi interni sono secondi del file (il VOD); la sequenza di FilmCraft parte da 0 = inizio file.
"""
import json
import os
import re
import subprocess
import time

import numpy as np

from . import media
from .analyze import norm_text

T = 254016000000  # tick FilmCraft per secondo

OPENERS = ["in questo gioco", "questo gioco", "in questa mod", "questa mod", "minecraft ma", "oggi giochiamo",
           "oggi gioco", "il gioco di oggi", "oggi vi porto", "oggi proviamo", "oggi si gioca"]
SPAM_RE = re.compile(
    r"tap|tapp|tattap|riconvis|ricondivis|condivision|condividet|regolivis|manett|maneta|follow|folo ?vin|polovin|"
    r"folomin|forlomin|followin|folio|seguitemi|seguite il|mettete (il )?like|lasciate (un )?like|cuoricin|spammett|"
    r"spaventaput|wolfinc|sabbettin|abbonament|chiftat|griftat|giftat|regalat|regalin|pretero|brodero|brothero")
GRAZIE_RE = re.compile(r"^grazie")
LEAD = {"grazie", "ragazzi", "rega", "raga", "comunque", "mi", "e", "ah", "oppure", "allora", "vi", "che", "si", "fate", "ciao",
        "tu", "veramente", "mille", "di", "cuore", "per", "il", "i", "gli"}
TRAIL = {"mi", "raccomando", "ragazzi", "rega", "a", "manetta", "molto", "piacere", "farebbero", "vi", "anche", "mille",
         "di", "cuore", "per", "il", "i", "pretero", "brodero", "brothero", "grazie", "tantissimo", "fate", "uno"}
QUESTION_RE = re.compile(r"^(cosa|che|quale|quali) (facciamo|famo|scegliamo|prendiamo|sceglie|scelgo|prendo|vogliamo)")
MENU_RE = re.compile(r"impostazion|volume|risoluzion|difficolt|sottotitol|lingua|caricament|si sta avvi|avviamo|conferm")
OUTRO_RE = re.compile(r"vi ringrazio|grazie a tutti|grazie ancora|ci vediamo domani|un bacione|un bacio a tutti|"
                      r"vi stacco|stacco la live|chiudo la live|alla prossima live|prossima streaming")
STOP = set("il lo la i gli le un uno una di a da in con su per tra fra e o ma che chi non si mi ti ci vi ne ho hai ha "
           "abbiamo avete hanno sono sei è era io tu lui lei noi voi loro questo questa quello quella qui qua là lì "
           "comunque appunto praticamente cioè tipo ok ragazzi rega raga poi più anche così come perché quindi allora "
           "devi dovrai deve fare fa faccio".split())
COMPOSER = ["c_zoom_in", "c_slide_left", "c_whip", "c_slide_right"]  # niente c_impact: mette il boom


def _n(w):
    return re.sub(r"[^a-z0-9%]", "", norm_text(w))


def _text(ws):
    return " ".join(_n(w["w"]) for w in ws if _n(w["w"]))


def sentences(words, gap=0.7):
    out, cur = [], []
    for w in words:
        if cur and w["s"] - cur[-1]["e"] > gap:
            out.append(cur); cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def merge(rs, tol=0.05):
    out = []
    for a, b in sorted((float(a), float(b)) for a, b in rs if b - a > 0.04):
        if out and a <= out[-1][1] + tol:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def subtract(span, cuts):
    a0, b0 = span
    keep, t = [], a0
    for a, b in merge(cuts):
        if b <= t or a >= b0:
            continue
        if a > t:
            keep.append([t, a])
        t = max(t, b)
    if t < b0:
        keep.append([t, b0])
    return [[a, b] for a, b in keep if b - a > 0.04]


class Mapper:
    """Tempo del file -> tempo della sequenza finale (dopo i tagli, il cold open e lo SPAM KICK)."""

    def __init__(self, keep, cold=0.0, ins_at=None, ins_len=0.0):
        self.keep, self.cold, self.ins_at, self.ins_len = keep, cold, ins_at, ins_len
        self.acc = np.cumsum([0.0] + [b - a for a, b in keep])

    def base(self, t):
        for i, (a, b) in enumerate(self.keep):
            if t < a:
                return float(self.acc[i])
            if t <= b:
                return float(self.acc[i] + t - a)
        return float(self.acc[-1])

    def inside(self, t):
        return any(a <= t <= b for a, b in self.keep)

    def __call__(self, t):
        x = self.base(t) + self.cold
        if self.ins_at is not None and x >= self.ins_at - 1e-6:
            x += self.ins_len
        return x


# ------------------------------------------------------------------ audio
def mic_rms(path, a, b):
    """dB ogni 20 ms di [a, b] del file."""
    r = subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-ss", f"{a:.3f}", "-i", path,
                        "-t", f"{b - a:.3f}", "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                       capture_output=True, creationflags=media.CREATE_NO_WINDOW)
    x = np.frombuffer(r.stdout, np.float32)
    hop = 320
    m = len(x) // hop
    if m < 5:
        return np.zeros(0)
    return 20 * np.log10(np.sqrt((x[:m * hop].reshape(m, hop) ** 2).mean(1)) + 1e-9)


def find_drop(path):
    """Secondo in cui parte il drop della musica: il punto dove sale di colpo fino al livello pieno del pezzo."""
    r = subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", path, "-t", "90", "-vn",
                        "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True, creationflags=media.CREATE_NO_WINDOW)
    x = np.frombuffer(r.stdout, np.float32)
    hop = 800  # 50 ms
    m = len(x) // hop
    if m < 40:
        return 0.0
    db = 20 * np.log10(np.sqrt((x[:m * hop].reshape(m, hop) ** 2).mean(1)) + 1e-9)
    full = float(np.percentile(db, 70))
    ok = db >= full - 4.0
    # primo punto da cui resta forte per almeno 2 s (90% dei blocchi da 50 ms)
    i = next((k for k in range(0, m - 40) if ok[k] and ok[k:k + 40].mean() >= 0.9), None)
    if i is None or i * 0.05 < 0.6:
        return 0.0
    # se subito prima c'è il "respiro" (un buco), il drop è lì dopo
    j0 = max(0, i - 12)
    k = j0 + int(np.argmin(db[j0:i + 1]))
    if db[k] < full - 8:
        while k < i and db[k] < full - 6:
            k += 1
        t = k * 0.05
    else:
        t = i * 0.05
    return round(max(0.0, t), 3)


# ------------------------------------------------------------------ analisi del parlato
def find_intro(words, rs, log=print):
    """(i0, i1): indici della prima e dell'ultima parola dell'intro buona, o None."""
    W = [w for w in words if w["s"] < rs + 900]
    if len(W) < 20:
        return None
    nn = [_n(w["w"]) for w in W]
    occ, skip = [], -1
    for i in range(len(W)):
        if i <= skip:
            continue
        for op in OPENERS:
            k = op.split()
            if nn[i:i + len(k)] == k:
                occ.append(i); skip = i + len(k) - 1; break
    start = None
    for j, i in enumerate(occ):
        nxt = [o for o in occ[j + 1:] if W[o]["s"] - W[i]["s"] < 15]
        if not nxt:
            # deve continuare a parlare per almeno 12 s
            run_end = i
            while run_end + 1 < len(W) and W[run_end + 1]["s"] - W[run_end]["e"] < 2.5:
                run_end += 1
            if W[run_end]["e"] - W[i]["s"] >= 12:
                start = i; break
    if start is None:
        log("Intro: non ho trovato la presa in cui spieghi il gioco (\"In questo gioco…\")")
        return None
    t0 = W[start]["s"]
    end = None
    for i in range(start + 5, len(W)):
        if W[i]["s"] - t0 > 180:
            break
        if nn[i].startswith("ciao"):
            prev = " ".join(nn[max(0, i - 7):i])
            if "vediamo" in prev or "live" in prev or "alle" in prev:
                end = i; break
    if end is None:
        for i in range(start + 5, len(W) - 1):
            if W[i]["s"] - t0 > 20 and W[i + 1]["s"] - W[i]["e"] > 3.0:
                end = i; break
    if end is None:
        return None
    # "lasciate un like, iscrivetevi, unitevi su Kick" subito dopo il ciao: fa parte dell'intro
    j = end
    for k in range(end + 1, min(len(W), end + 25)):
        if W[k]["s"] - W[end]["e"] > 8:
            break
        if re.search(r"iscriv|unitev|kick|like", nn[k]):
            j = k
    if j > end:
        while j + 1 < len(W) and W[j + 1]["s"] - W[j]["e"] < 0.4 and not re.match(r"vai|avvi|allora", nn[j + 1]):
            j += 1
    i0 = words.index(W[start])
    i1 = words.index(W[j])
    log(f"Intro trovata: {media.tc(W[start]['s'])} → {media.tc(W[j]['e'])} ({W[j]['e'] - W[start]['s']:.0f} s)")
    return i0, i1


def restarts(iw):
    """Frasi ripetute subito ("e lei contenta appunto vedendo… e lei contenta vedendo"): tiene la seconda."""
    nn = [_n(w["w"]) for w in iw]
    cuts, i = [], 0
    while i < len(iw) - 2:
        hit = None
        for j in range(i + 2, min(len(iw) - 1, i + 14)):
            if iw[j]["s"] - iw[i]["s"] > 5:
                break
            if nn[i] and nn[i] == nn[j] and nn[i + 1] == nn[j + 1] and len(nn[i] + nn[i + 1]) >= 5:
                hit = j
        if hit:
            cuts.append([iw[i]["s"] - 0.02, iw[hit]["s"] - 0.05])
            i = hit
        else:
            i += 1
    return cuts


def silences(db, t0, thr=None, mind=0.22, pad=0.06):
    if not len(db):
        return []
    if thr is None:
        thr = float(np.clip(np.percentile(db, 50) - 5, -50, -30))
    sil = db < thr
    out, i = [], 0
    while i < len(sil):
        if sil[i]:
            j = i
            while j < len(sil) and sil[j]:
                j += 1
            if (j - i) * 0.02 >= mind:
                out.append([t0 + i * 0.02 + pad, t0 + j * 0.02 - pad])
            i = j
        else:
            i += 1
    return out


def spam_cuts(words, log=print):
    out = []
    for snt in sentences(words):
        nn = [_n(w["w"]) for w in snt]
        hits = [i for i, x in enumerate(nn) if x and (SPAM_RE.search(x) or (i + 1 < len(nn) and SPAM_RE.search(x + " " + nn[i + 1])))]
        hits += [i for i in range(len(nn) - 2) if GRAZIE_RE.match(nn[i]) and "per" in nn[i + 1:i + 4]
                 and any(re.match(r"fo|po|pr|br|su|ab|re|ch|gr", y) for y in nn[i + 2:i + 6])]
        if not hits:
            continue
        a, b = min(hits), max(hits)
        # "grazie <nome> per il follow": parte dal grazie
        for k in range(a - 1, max(-1, a - 5), -1):
            if nn[k].startswith("grazie"):
                a = k; break
        while a > 0 and nn[a - 1] in LEAD and snt[a]["s"] - snt[a - 1]["e"] < 0.6:
            a -= 1
        while b + 1 < len(snt) and (nn[b + 1] in TRAIL or SPAM_RE.search(nn[b + 1] or "-")) and snt[b + 1]["s"] - snt[b]["e"] < 0.6:
            b += 1
        out.append([snt[a]["s"] - 0.08, snt[b]["e"] + 0.1])
    log(f"Spam TikTok da tagliare: {len(out)} frasi")
    return out


def question_cuts(words):
    """Domande ripetute alla chat ("quale facciamo… quale facciamo"): tiene l'ultima."""
    nn = [_n(w["w"]) for w in words]
    occ = [i for i in range(len(words) - 1) if QUESTION_RE.match(nn[i] + " " + nn[i + 1]) or (nn[i] == "quale" and nn[i + 1] in ("rega", "ragazzi", "chat"))]
    cuts, grp = [], []
    for i in occ + [None]:
        if i is not None and grp and words[i]["s"] - words[grp[-1]]["s"] < 15:
            grp.append(i); continue
        if len(grp) >= 2 and words[grp[-1]]["s"] - words[grp[0]]["s"] <= 8:
            cuts.append([words[grp[0]]["s"] - 0.08, words[grp[-1]]["s"] - 0.08])
        grp = [i] if i is not None else []
    return cuts


def menu_cuts(words):
    out = []
    for snt in sentences(words):
        if MENU_RE.search(_text(snt)) and len(snt) <= 14:
            out.append([snt[0]["s"] - 0.08, snt[-1]["e"] + 0.1])
    return out


def outro_start(words, re_):
    tail = [w for w in words if w["s"] > re_ - 480]
    for snt in sentences(tail, 1.2):
        if OUTRO_RE.search(_text(snt)):
            return snt[0]["s"] - 0.1
    return None


def gap_cuts(words, a, b, gap=2.5, before=1.0, after=0.6):
    ws = [w for w in words if a <= w["s"] <= b]
    out = []
    pts = [(a, a)] + [(w["s"], w["e"]) for w in ws] + [(b, b)]
    for (s1, e1), (s2, e2) in zip(pts, pts[1:]):
        if s2 - e1 > gap:
            out.append([e1 + before, s2 - after])
    return out


# ------------------------------------------------------------------ piano completo
def plan(words, rs, re_, rms=None, rms_t0=0.0, cam=None, info=None, log=print):
    info = info or {"w": 1920, "h": 1080}
    words = [w for w in words if rs <= w["s"] < re_ and w.get("w", "").strip()]
    if not words:
        raise RuntimeError("Non ho trovato parlato in questa parte")
    intro = find_intro(words, rs, log)
    cuts = []
    res = {"intro": None, "spam": [], "zooms_game": [], "zooms_intro": [], "sub_t": None, "percent_t": None}
    if intro:
        i0, i1 = intro
        iw = words[i0:i1 + 1]
        s, e = iw[0]["s"] - 0.14, iw[-1]["e"] + 0.05
        cuts.append([rs, s])
        if rms is not None and len(rms):
            a = int(max(0, (s - rms_t0) / 0.02)); b = int(max(0, (e - rms_t0) / 0.02))
            cuts += silences(rms[a:b], rms_t0 + a * 0.02)
        cuts += restarts(iw)
        sub = next((w for w in iw if "iscriv" in _n(w["w"])), None)
        res["intro"] = {"s": s, "e": e, "words": iw}
        res["sub_t"] = sub["s"] if sub else None
        game_from = e
    else:
        game_from = rs
    protect = []
    if intro:
        # "poi subito nel gioco": salta caricamenti e chiacchiere fino alla intro animata del gioco (il primo
        # silenzio lungo dopo l'intro, quando parte il filmato), che si tiene intera "a bomba"
        after = [w for w in words if game_from <= w["s"] <= game_from + 300]
        for p_, q_ in zip(after, after[1:]):
            g = q_["s"] - p_["e"]
            if 8 <= g <= 60:
                # tiene gli ultimi ~2,5 s di parlato prima del filmato (es. "e ora un brindisi all'inferno")
                prev = [w for w in after if p_["e"] - 2.6 <= w["s"] <= p_["s"]]
                start_g = (prev[0]["s"] if prev else p_["s"]) - 0.1
                cuts.append([game_from, start_g])
                protect.append([start_g, q_["s"] + 6])
                log(f"Inizio del gioco (intro animata) a {media.tc(start_g)}")
                break
    gw = [w for w in words if w["s"] >= game_from]
    out_t = outro_start(gw, re_)
    end = out_t if out_t and out_t > game_from + 60 else re_
    if end < re_:
        log(f"Saluti finali tagliati da {media.tc(end)}")
        cuts.append([end, re_])
    gw = [w for w in gw if w["s"] < end]
    sp = spam_cuts(gw, log)
    res["spam"] = sp
    cuts += sp + question_cuts(gw) + menu_cuts([w for w in gw if w["s"] < game_from + 360])
    gc = gap_cuts(words, game_from, end)
    cuts += [c for c in gc if all(c[1] <= a or c[0] >= b for a, b in protect)]
    keep = [k for k in subtract([rs, re_], cuts) if k[1] - k[0] >= 0.2]
    res["keep"] = keep
    # zoom nel gioco: pezzi parlati di 2–9 s, ≥5 parole, non spezzati da un taglio, uno ogni ≥12 s
    kw = [w for w in gw if any(a <= w["s"] and w["e"] <= b for a, b in keep)]
    bursts, cur = [], []
    for w in kw:
        if cur and w["s"] - cur[-1]["e"] >= 0.8:
            bursts.append(cur); cur = []
        cur.append(w)
    if cur:
        bursts.append(cur)
    last = -1e9
    for bst in bursts:
        if any(a_ <= bst[0]["s"] <= b_ for a_, b_ in protect):
            continue
        a, b = bst[0]["s"], bst[-1]["e"]
        if not (2.0 <= b - a <= 9) or len(bst) < 5:
            continue
        if not any(x <= a and b <= y for x, y in keep):
            continue
        if a - last < 12:
            continue
        res["zooms_game"].append({"s": a - 0.15, "e": b + 0.15}); last = b
    # zoom nell'intro: pezzi parlati separati da pause ≥ 1 s
    if res["intro"]:
        iw = [w for w in res["intro"]["words"] if any(a <= w["s"] <= b for a, b in keep)]
        grp, cur = [], []
        for w in iw:
            if cur and w["s"] - cur[-1]["e"] >= 1.0:
                grp.append(cur); cur = []
            cur.append(w)
        if cur:
            grp.append(cur)
        for g in grp:
            if len(g) < 3 or g[-1]["e"] - g[0]["s"] < 1.2:
                continue
            res["zooms_intro"].append({"s": g[0]["s"] - 0.15, "e": g[-1]["e"] + 0.15})
    # scheda iscritti: solo se ne parla davvero ("…quanti iscritti… per cento")
    nn = [_n(w["w"]) for w in kw]
    for i, x in enumerate(nn):
        if "iscritt" in x and any(re.search(r"percent|%|cento", y) for y in nn[max(0, i - 8):i + 8]):
            res["percent_t"] = kw[i]["s"]; break
    tot = sum(b - a for a, b in keep)
    log(f"Piano: {media.tc(re_ - rs)} → {media.tc(tot)}, {len(keep)} pezzi, {len(res['zooms_game'])} zoom nel gioco")
    return res


def cam_fixed_point(cam, info, s=2.0):
    """Punto fisso dello zoom (0..1) che porta la cam verso il centro senza bande nere."""
    if not cam:
        return None
    mx = (cam["x"] + cam["w"] / 2) / info["w"]
    my = (cam["y"] + cam["h"] / 2) / info["h"]
    f = lambda m: float(np.clip((s * m - 0.5) / (s - 1), 0.0, 1.0))
    return f(mx), f(my)


# ------------------------------------------------------------------ trailer e clip dell'intro
def trailer_shots(path):
    """[(a, b, movimento)] delle inquadrature del trailer."""
    info = media.probe(path)
    r = media.run(["-hide_banner", "-i", path, "-vf", "scale=160:-2,select='gt(scene,0.3)',showinfo", "-an", "-f", "null", "-"])
    cuts = [0.0] + [float(m.group(1)) for m in re.finditer(r"pts_time:([\d.]+)", r.stderr)] + [info["dur"]]
    cuts = sorted(set(round(c, 2) for c in cuts))
    rr = subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", path, "-vf",
                         "fps=6,scale=64:36,format=gray", "-f", "rawvideo", "-"], capture_output=True, creationflags=media.CREATE_NO_WINDOW)
    fr = np.frombuffer(rr.stdout, np.uint8)
    n = len(fr) // (64 * 36)
    fr = fr[:n * 64 * 36].reshape(n, 36, 64).astype(np.float32)
    diff = np.r_[0, np.abs(np.diff(fr, axis=0)).mean(axis=(1, 2))] if n > 1 else np.zeros(max(n, 1))
    bright = fr.mean(axis=(1, 2)) if n else np.zeros(1)
    shots = []
    for a, b in zip(cuts, cuts[1:]):
        if b - a < 0.7:
            continue
        ia, ib = int(a * 6) + 1, max(int(a * 6) + 2, int(b * 6))
        mv = float(diff[ia:ib].mean()) if ib <= len(diff) and ib > ia else 0.0
        br = float(bright[ia:ib].mean()) if ib <= len(bright) and ib > ia else 0.0
        shots.append({"a": a, "b": b, "mv": mv, "br": br})
    return shots, info["dur"]


def broll_triggers(iw, mapper, start, sub_t, spacing=3.6, max_n=6):
    """Parole dell'intro su cui far entrare una clip del trailer (a frasi, almeno ogni 3,6 s)."""
    out, last = [], start + 1.5
    name_i = None
    nn = [_n(w["w"]) for w in iw]
    for i in range(len(iw) - 1):
        if nn[i] in ("chiama", "giochiamo", "gioco") and i > 3 and nn[i - 1] in ("si", "oggi", "a"):
            name_i = i + 1; break
    for i, w in enumerate(iw):
        if not mapper.inside(w["s"]):
            continue
        t = mapper(w["s"])
        if t - last < spacing or (sub_t is not None and abs(w["s"] - sub_t) < 4):
            continue
        new_clause = i == 0 or w["s"] - iw[i - 1]["e"] > 0.22 or iw[i - 1]["w"].rstrip().endswith((",", ".", "?", "!"))
        content = len(nn[i]) >= 5 and nn[i] not in STOP
        if (new_clause or content) and (i + 1 < len(iw)):
            ctx = " ".join(x["w"] for x in iw[i:i + 6])
            out.append({"t": t, "src": w["s"], "ctx": ctx}); last = t
        if len(out) >= max_n:
            break
    if name_i is not None and mapper.inside(iw[name_i]["s"]):
        t = mapper(iw[name_i]["s"])
        out = [o for o in out if abs(o["t"] - t) >= 2.6]
        out.append({"t": t, "src": iw[name_i]["s"], "ctx": " ".join(x["w"] for x in iw[name_i - 2:name_i + 4]), "logo": True})
    return sorted(out, key=lambda o: o["t"])


def pick_shots(shots, dur, triggers, n_open=4):
    """Senza Gemini: inquadrature con più movimento per il cold open, le altre sulle frasi, il logo (quella
    più ferma verso la fine) sul nome del gioco."""
    body = [s for s in shots if s["a"] >= dur * 0.04 and s["b"] <= dur * 0.93]
    if not body:
        body = shots
    logo = None
    tailc = [s for s in body if s["a"] >= dur * 0.55 and s["b"] - s["a"] >= 1.5 and s["br"] > 15]
    if tailc:
        logo = min(tailc, key=lambda s: s["mv"])
    pool = sorted([s for s in body if s is not logo], key=lambda s: -s["mv"])
    opens = sorted(pool[:n_open], key=lambda s: s["a"])
    rest = sorted(pool[n_open:], key=lambda s: s["a"])
    if logo:
        opens = [logo] + [s for s in opens if s is not logo][:n_open - 1]
    res_open = [(s["a"] + 0.05, min(s["b"], s["a"] + 1.45)) for s in opens]
    res_b = []
    k = 0
    for tr in triggers:
        if tr.get("logo") and logo:
            res_b.append((tr, logo["a"] + 0.05, min(logo["b"], logo["a"] + 2.5)))
            continue
        if not rest:
            rest = pool[:]
        s = rest[k % len(rest)]; k += 1
        res_b.append((tr, s["a"] + 0.05, min(s["b"] + 1.0, s["a"] + 2.3)))
    return res_open, res_b


def pick_shots_gemini(key, model, trailer, dur, triggers, log=print):
    """Con Gemini: guarda il trailer e sceglie le scene giuste per il cold open e per ogni frase dell'intro."""
    from . import ai_edit
    prox = trailer + ".jarvis-gemini.mp4"
    if not os.path.exists(prox):
        media.run(["-y", "-hide_banner", "-loglevel", "error", "-i", trailer, "-vf", "scale=-2:360,fps=8", "-c:v", "libx264",
                   "-preset", "veryfast", "-crf", "30", "-an", prox])
    uri = ai_edit.upload_video(prox, key, log)
    lines = "\n".join(f"{i}: \"{t['ctx']}\"" + (" (qui dice il NOME del gioco: metti il logo/titolo)" if t.get("logo") else "")
                      for i, t in enumerate(triggers))
    prompt = (f"Questo è il trailer di un videogioco (durata {dur:.1f} s). Sto montando un video YouTube: all'inizio "
              "4 inquadrature d'impatto del trailer (cold open sulla musica: il logo o titolo del gioco, il personaggio "
              "principale che si presenta, il personaggio che beve o fa l'azione tipica del gioco, il momento più "
              "spettacolare), poi mentre lo streamer spiega il gioco, una clip del trailer di ~2,2 s legata a ogni frase "
              "qui sotto (es. se dice 'roulette russa' la scena con i bicchieri/la roulette).\n"
              f"FRASI:\n{lines}\n\n"
              "Rispondi solo con JSON: {\"open\":[{\"s\":sec,\"e\":sec}x4], \"broll\":[{\"id\":n,\"s\":sec,\"e\":sec}]}. "
              "Tempi in secondi del trailer, ogni scena senza stacchi dentro, niente schermate nere, niente crediti o "
              "loghi dell'editore, open di 1,3–1,5 s, broll di 2–2,5 s, scene diverse tra loro.")
    body = {"contents": [{"role": "user", "parts": [{"file_data": {"file_uri": uri[0], "mime_type": uri[1]}}, {"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2}}
    last = None
    for m in ([model] if model else []) + ai_edit.best_models(key)[:5]:
        try:
            raw, _ = ai_edit._req(f"{ai_edit.API}/v1beta/models/{m}:generateContent", key, json.dumps(body).encode(),
                                  {"Content-Type": "application/json"}, "POST", timeout=600)
            d = json.loads(raw)
            r = ai_edit.loose_json("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]))
            ok = lambda s, e, lo, hi: 0 <= s < e <= dur + 0.05 and lo <= e - s <= hi
            opens = [(float(o["s"]), float(o["e"])) for o in r.get("open", []) if ok(float(o["s"]), float(o["e"]), 0.6, 3.0)][:4]
            bro = []
            for o in r.get("broll", []):
                i = int(o.get("id", -1))
                if 0 <= i < len(triggers) and ok(float(o["s"]), float(o["e"]), 1.0, 3.5):
                    bro.append((triggers[i], float(o["s"]), min(float(o["e"]), float(o["s"]) + 2.5)))
            if len(opens) >= 3 and bro:
                log(f"Gemini ({m}) ha scelto le scene del trailer")
                return [(s, min(e, s + 1.5)) for s, e in opens], sorted(bro, key=lambda x: x[0]["t"])
            last = RuntimeError("risposta incompleta")
        except Exception as e:
            last = e
            continue
    raise RuntimeError(f"Gemini non ha scelto le scene ({last})")


def cut_clip(src, a, b, out):
    media.run(["-y", "-hide_banner", "-loglevel", "error", "-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", src, "-an",
               "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=60,format=yuv420p"]
              + media.venc("edit") + [out])
    return out if os.path.exists(out) else None


def music_bed(src, drop, total, cold, out, duck_db=-21.0, fade=3.0):
    """Musica dal drop: piena sul cold open, poi sotto la voce, sfuma alla fine."""
    g = 10 ** (duck_db / 20)
    c1, c2 = max(0.1, cold - 0.15), cold + 0.25
    vol = f"if(lt(t,{c1:.3f}),0.75,if(lt(t,{c2:.3f}),0.75+({g:.4f}-0.75)*(t-{c1:.3f})/{c2 - c1:.3f},{g:.4f}))"
    media.run(["-y", "-hide_banner", "-loglevel", "error", "-ss", f"{drop:.3f}", "-stream_loop", "-1", "-i", src, "-t", f"{total:.3f}",
               "-af", f"volume='{vol}':eval=frame,afade=t=out:st={max(0.0, total - fade):.3f}:d={fade:.2f}", "-ar", "48000", "-ac", "2", out])
    return out if os.path.exists(out) else None


def social_webm(preset, out, seconds, y, scale, avatar=None, value=None):
    from . import social
    job = {"preset": preset, "w": 1920, "h": 1080, "fps": 60, "seconds": seconds, "y": y, "scale": scale,
           "name": "MrJake", "theme": "dark"}
    if avatar and os.path.exists(avatar):
        job["avatar"] = avatar
    if value is not None:
        job["value"] = value
    jp = out + ".json"
    json.dump(job, open(jp, "w", encoding="utf-8"))
    ok = social.run(jp, out)
    try:
        os.remove(jp)
    except OSError:
        pass
    return out if ok else None


# ------------------------------------------------------------------ comandi per FilmCraft
def ticks(t, fps=60):
    return int(round(max(0.0, t) * fps)) * (T // int(fps))


def build_steps(src, info, pl, assets, fps=60, save_path=None):
    """Lista di comandi FilmCraft ({id, params}) che monta tutto. assets: musica, clip, spam kick, social."""
    keep = pl["keep"]
    intro = pl["intro"]
    cold = assets.get("cold", 0.0)
    spam_len = assets.get("spam_len", 0.0) if assets.get("spam") else 0.0
    m0 = Mapper(keep, cold)
    ins_at = m0(intro["e"]) if intro else None
    M = Mapper(keep, cold, ins_at if spam_len else None, spam_len)
    dur = info["dur"]
    cuts = subtract([0.0, dur], keep)
    S = []
    S.append({"id": "jarvis.removeRanges", "params": {"ranges": [[round(a, 3), round(b, 3)] for a, b in cuts]}})
    if cold:
        S.append({"id": "playhead.set", "params": {"time": 0}})
        S.append({"id": "clip.insertFrameHoldSegment", "params": {"time": 0, "seconds": round(cold, 3)}})
    if spam_len and ins_at is not None:
        S.append({"id": "playhead.set", "params": {"time": ticks(ins_at, fps)}})
        S.append({"id": "clip.insertFrameHoldSegment", "params": {"time": ticks(ins_at, fps), "seconds": round(spam_len, 3)}})
    # zoom (prima di titoli e sottotitoli: la traccia degli zoom finisce su V2)
    fp = assets.get("cam_fp")
    sub_rng = assets.get("no_zoom", [])
    def free(s, e):
        return all(e <= a or s >= b for a, b in sub_rng)
    if fp and pl["zooms_game"]:
        ev = [{"s": round(M(z["s"]), 3), "e": round(M(z["e"]), 3)} for z in pl["zooms_game"]]
        ev = [z for z in ev if free(z["s"], z["e"])]
        S.append({"id": "jarvis.zoomLayers", "params": {"events": ev, "scale": 2.0, "cx": round(fp[0], 3), "cy": round(fp[1], 3),
                                                        "zoomIn": 0.12, "dezoom": 0.18, "drift": 0.03, "shutter": 360}})
    if intro and pl["zooms_intro"]:
        face = assets.get("face", (0.5, 0.42))
        zi = [{"s": round(M(z["s"]), 3), "e": round(M(z["e"]), 3)} for z in pl["zooms_intro"]]
        zi = [z for z in zi if free(z["s"], z["e"])]
        short, longz = [], []
        for k, z in enumerate(zi):
            nxt = zi[k + 1]["s"] if k + 1 < len(zi) else ins_at or 1e9
            (longz if nxt - z["e"] >= 3.3 else short).append(z)
        base = {"scale": 1.15, "cx": round(face[0], 3), "cy": round(face[1], 3), "zoomIn": 0.25, "drift": 0.03, "shutter": 360}
        if short:
            S.append({"id": "jarvis.zoomLayers", "params": dict(base, events=short, dezoom=0.3)})
        if longz:
            S.append({"id": "jarvis.zoomLayers", "params": dict(base, events=longz, dezoom=3.0)})
    # clip del trailer
    t = 0.0
    for path, ln in assets.get("open", []):
        S.append({"id": "jarvis.placeTitle", "params": {"path": path, "time": ticks(t, fps), "track": "Episodio Jarvis"}})
        t += ln
    edges = []
    if cold:
        edges.append(cold)
    for path, at, ln in assets.get("broll", []):
        S.append({"id": "jarvis.placeTitle", "params": {"path": path, "time": ticks(at, fps), "track": "Episodio Jarvis"}})
        edges += [at, at + ln]
    if assets.get("spam"):
        S.append({"id": "jarvis.placeTitle", "params": {"path": assets["spam"], "time": ticks(ins_at, fps), "track": "Spam Kick"}})
        S.append({"id": "jarvis.placeSfx", "params": {"path": assets["spam"], "time": ticks(ins_at, fps), "gain": 0}})
    if assets.get("music"):
        S.append({"id": "jarvis.placeSfx", "params": {"path": assets["music"], "time": 0, "gain": 0}})
    for e in sorted(set(round(x, 3) for x in edges)):
        if e > 0.05:
            S.append({"id": "timeline.razor", "params": {"time": ticks(e, fps), "track": "V1"}})
    for k, e in enumerate(sorted(set(round(x, 3) for x in edges))):
        S.append({"id": "playhead.set", "params": {"time": ticks(e, fps)}})
        S.append({"id": "jarvis.composer", "params": {"preset": COMPOSER[k % len(COMPOSER)], "scope": "playhead", "sfxGain": -14}})
    if assets.get("spam"):
        for e in (ins_at, ins_at + spam_len):
            S.append({"id": "playhead.set", "params": {"time": ticks(e, fps)}})
            S.append({"id": "jarvis.composer", "params": {"preset": "c_slide_up", "scope": "playhead", "sfxGain": -14}})
    # sottotitoli dell'intro
    if intro:
        ws = [{"text": w["w"].replace(" '", "'"), "start": int(round(w["s"] * T)), "end": int(round(w["e"] * T)), "speaker": 0}
              for w in intro["words"]]
        S.append({"id": "transcript.set", "params": {"item": assets.get("item", 1), "transcript": {"language": "it", "speakers": [{"name": "MrJake"}], "words": ws}}})
        S.append({"id": "jarvis.autoCaptions", "params": {"style": "parola", "ranges": [[ticks(cold, fps), ticks(ins_at, fps)]],
                                                          "replace": True, "censor": True, "y": 0.88}})
    for path, at, secs in assets.get("social", []):
        S.append({"id": "jarvis.placeTitle", "params": {"path": path, "time": ticks(at, fps), "seconds": round(secs, 3), "track": "Social Jarvis"}})
    if save_path:
        S.append({"id": "file.saveAs", "params": {"path": save_path}})
    return S, M, ins_at


# ------------------------------------------------------------------ tutto
def make(src, info, words, rs, re_, cam, opts, out_dir, log=print, progress=lambda f, m: None, run_cmd=None,
         gemini_key="", gemini_model=""):
    """Prepara musica, clip e social, calcola i comandi e (se c'è run_cmd) li esegue in FilmCraft."""
    os.makedirs(out_dir, exist_ok=True)
    progress(0.05, "Cerco l'intro…")
    pl0 = plan(words, rs, re_, None, 0.0, cam, info, log=lambda m: None)
    rms, t0 = None, 0.0
    if pl0["intro"]:
        t0 = max(0.0, pl0["intro"]["s"] - 1)
        rms = mic_rms(src, t0, pl0["intro"]["e"] + 1)
    pl = plan(words, rs, re_, rms, t0, cam, info, log)
    fps = 60 if info.get("fps", 60) > 45 else 30
    assets = {"cam_fp": cam_fixed_point(cam, info, 2.0)}
    # faccia nell'intro (cam a tutto schermo)
    if pl["intro"]:
        try:
            from . import layout as lay
            fr = os.path.join(out_dir, "_faccia.jpg")
            media.extract_frame(src, (pl["intro"]["s"] + pl["intro"]["e"]) / 2, fr)
            c = lay.auto_cam([fr], info, 0.4)
            if c:
                assets["face"] = ((c["x"] + c["w"] / 2) / info["w"], (c["y"] + c["h"] * 0.4) / info["h"])
            os.remove(fr)
        except Exception:
            pass
    spam = opts.get("spam_kick")
    if spam and os.path.exists(spam):
        assets["spam"] = spam
        assets["spam_len"] = media.probe(spam)["dur"]
    music, trailer = opts.get("music"), opts.get("trailer")
    intro = pl["intro"]
    triggers, open_sh, b_sh = [], [], []
    if intro and trailer and os.path.exists(trailer):
        progress(0.2, "Guardo il trailer…")
        shots, tdur = trailer_shots(trailer)
        cold_guess = 5.6
        m_tmp = Mapper(pl["keep"], cold_guess)
        triggers = broll_triggers(intro["words"], m_tmp, cold_guess, pl["sub_t"])
        if gemini_key:
            try:
                open_sh, b_sh = pick_shots_gemini(gemini_key, gemini_model, trailer, tdur, triggers, log)
            except Exception as e:
                log(f"{e}: scelgo le scene da solo")
        if not open_sh:
            open_sh, b_sh = pick_shots(shots, tdur, triggers)
        progress(0.35, "Preparo le clip del trailer…")
        opens = []
        for k, (a, b) in enumerate(open_sh):
            p = cut_clip(trailer, a, b, os.path.join(out_dir, f"cold_{k + 1}.mp4"))
            if p:
                opens.append((p, b - a))
        assets["open"] = opens
        assets["cold"] = round(sum(ln for _, ln in opens), 3)
        brolls = []
        for k, (tr, a, b) in enumerate(b_sh):
            p = cut_clip(trailer, a, b, os.path.join(out_dir, f"broll_{k + 1}.mp4"))
            if p:
                brolls.append((p, tr["src"], b - a))
        assets["_broll_src"] = brolls
    cold = assets.get("cold", 0.0)
    keep = pl["keep"]
    m0 = Mapper(keep, cold)
    ins_at = m0(intro["e"]) if intro else None
    M = Mapper(keep, cold, ins_at if assets.get("spam") else None, assets.get("spam_len", 0.0))
    # clip sulle frasi: tempi finali, mai sopra il tasto iscriviti né oltre la fine dell'intro
    if assets.get("_broll_src"):
        res, last_end = [], cold + 0.6
        sub_f = M(pl["sub_t"]) if pl["sub_t"] else None
        for p, s_src, ln in assets.pop("_broll_src"):
            at = M(s_src) - 0.05
            if at < last_end + 1.2 or (ins_at and at + ln > ins_at - 0.4):
                continue
            if sub_f is not None and at < sub_f + 3.5 and at + ln > sub_f - 1.6:
                continue
            res.append((p, round(at, 3), ln)); last_end = at + ln
        assets["broll"] = res
    if intro and music and os.path.exists(music):
        progress(0.45, "Taglio la musica sul drop…")
        drop = find_drop(music)
        log(f"Drop della musica a {drop:.2f} s")
        assets["music"] = music_bed(music, drop, ins_at, cold, os.path.join(out_dir, "musica_intro.wav"))
    # social
    soc, no_zoom = [], []
    if intro and pl["sub_t"] is not None:
        at = M(pl["sub_t"]) - 1.55
        secs = max(2.5, min(4.5, (ins_at or at + 4.5) - at))
        w = social_webm("yt_sub", os.path.join(out_dir, "iscriviti.webm"), 4.5, 0.15, 0.62, opts.get("avatar"))
        if w:
            soc.append((w, at, secs))
    if pl["percent_t"] is not None:
        at = M(pl["percent_t"]) - 0.3
        w = social_webm("yt_watch", os.path.join(out_dir, "iscritti.webm"), 5.5, 0.84, 0.45, opts.get("avatar"),
                        float(opts.get("percent") or 24.2))
        if w:
            soc.append((w, at, 5.5)); no_zoom.append((at, at + 5.5))
    assets["social"] = soc
    assets["no_zoom"] = no_zoom
    assets["item"] = opts.get("item", 1)
    steps, M, ins_at = build_steps(src, info, pl, assets, fps, opts.get("save_path"))
    json.dump({"steps": steps, "plan": {k: v for k, v in pl.items() if k != "intro"},
               "intro": {k: v for k, v in (pl["intro"] or {}).items() if k != "words"}}, open(os.path.join(out_dir, "piano.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=0)
    final = M(keep[-1][1]) if keep else 0
    rep = {"durata": final, "pezzi": len(keep), "zoom": len(pl["zooms_game"]) + len(pl["zooms_intro"]), "spam": len(pl["spam"]),
           "intro": bool(intro), "clip_trailer": len(assets.get("open", [])) + len(assets.get("broll", [])),
           "musica": bool(assets.get("music")), "spam_kick": bool(assets.get("spam")), "iscriviti": bool(soc),
           "scheda_iscritti": pl["percent_t"] is not None}
    if run_cmd:
        n = len(steps)
        for k, st in enumerate(steps):
            progress(0.55 + 0.43 * k / n, f"Monto in FilmCraft… ({k + 1}/{n})")
            try:
                run_cmd(st["id"], st["params"])
            except Exception as e:
                if st["id"] in ("jarvis.removeRanges", "clip.insertFrameHoldSegment", "file.saveAs"):
                    raise RuntimeError(f"FilmCraft: {st['id']} non riuscito ({e})")
                log(f"FilmCraft: {st['id']} non riuscito ({str(e)[:120]})")
    return rep, steps
