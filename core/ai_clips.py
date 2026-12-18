"""Clip virali scelte da Gemini: tra i momenti candidati trovati da Jarvis (picchi di voce, reazioni,
movimento) Gemini legge la trascrizione e sceglie i migliori (o quelli che chiedi tu), sistema inizio e
fine perché la clip parta col gancio e finisca sulla battuta, e scrive titolo e testo d'apertura."""
import json
import re

from . import ai_edit


def clean_title(t, n=60):
    """Titolo corto e pulito: Gemini a volte si incanta e scrive elenchi infiniti di parole chiave."""
    t = re.sub(r"#\w+", "", str(t or "")).strip()
    if len(t) > n:
        t = re.split(r" [-–|·] ", t)[0].strip()
    if len(t) > n:
        t = t[:n].rsplit(" ", 1)[0].rstrip(",;:-–") + "…"
    return t


def salvage(raw, keys):
    """Se la risposta di Gemini è rotta (si è incantato a metà), recupera almeno tempi e punteggi di ogni clip."""
    out = []
    for m in re.finditer(r"\{[^{}]*?\"start\"\s*:\s*([\d.]+)[^{}]*?\"end\"\s*:\s*([\d.]+)", raw):
        chunk = raw[max(0, m.start() - 200):m.end() + 400]
        o = {"start": float(m.group(1)), "end": float(m.group(2))}
        for k in keys:
            mm = re.search(r'"%s"\s*:\s*(-?\d+)' % k, raw[m.start():m.end() + 200]) or re.search(r'"%s"\s*:\s*(-?\d+)' % k, chunk)
            if mm:
                o[k] = int(mm.group(1))
        for k in ("motivo", "hook", "categoria"):
            mm = re.search(r'"%s"\s*:\s*"([^"]{1,200})"' % k, raw[m.start():m.end() + 600])
            if mm:
                o[k] = mm.group(1)
        out.append(o)
    return {"clips": out}


def parse(raw, keys):
    """(risultato, rotto?)"""
    try:
        return json.loads(raw), False
    except Exception:
        pass
    sv = salvage(raw, keys)
    try:
        lj = ai_edit.loose_json(raw)
        if len(lj.get("clips", [])) >= len(sv["clips"]):
            return lj, True
    except Exception:
        pass
    return sv, True

SYSTEM = """Sei l'esperto di short virali (TikTok, YouTube Shorts, Reels) di MrJake, streamer italiano di gaming.
Ti do dei momenti candidati presi da una sua live: per ognuno la finestra di tempo con la trascrizione (tempo di
inizio di ogni parola, secondi), i segnali misurati (urla, risate, azione) e la clip proposta (inizio/fine).
Scegli i migliori come short verticali: gancio nei primi 2 secondi, reazione genuina, comicità, tensione e
payoff, si capisce anche senza contesto. Se MrJake chiede un tipo preciso di momenti, scegli SOLO quelli.
Per ogni clip scelta dai:
- "id" del candidato, "score" 0-100 (quanto può andare virale),
- "start" e "end" in secondi DENTRO la finestra del candidato: inizia poco prima del gancio/della frase che
  introduce il momento e finisci subito dopo la battuta o la reazione (non a metà frase: ~0.1 s prima della
  prima parola, ~0.3 s dopo l'ultima). Durata tra MIN e MAX secondi indicati,
- "titolo" breve e accattivante per lo short: UNA frase corta, massimo 60 caratteri, niente hashtag e MAI elenchi
  di parole chiave, "hook" testo da sovraimpressione nei primi 2 secondi (corto, anche con emoji), "motivo" una frase
  semplice sul perché.
Scegli TANTE clip: se ci sono abbastanza momenti buoni arriva al numero massimo richiesto.
Non scegliere momenti doppioni o sovrapposti. Ordina dal più virale."""

SCHEMA = {
    "type": "OBJECT",
    "properties": {"clips": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "id": {"type": "INTEGER"}, "score": {"type": "INTEGER"}, "start": {"type": "NUMBER"}, "end": {"type": "NUMBER"},
        "titolo": {"type": "STRING"}, "hook": {"type": "STRING"}, "motivo": {"type": "STRING"}},
        "required": ["id", "score", "start", "end"],
        "propertyOrdering": ["id", "score", "start", "end", "motivo", "hook", "titolo"]}}},
    "required": ["clips"],
}


def pick(cands, opts, max_clips, min_len, max_len, dur, log=print):
    key = opts["gemini_key"].strip()
    want = (opts.get("clip_prompt") or "").strip()
    parts = []
    for c in cands:
        ws, we = c["_win"]
        sig = ", ".join(r["t"] for r in c.get("reasons", [])[:5])
        words = [w for w in c["_wwords"] if ws <= w["s"] <= we]
        parts.append(f"### Candidato {c['id']} · finestra {ws:.1f}-{we:.1f} s · clip proposta {c['start']:.1f}-{c['end']:.1f} s · "
                     f"punteggio automatico {c['score']} · segnali: {sig or '-'}\n{ai_edit.words_text(words) or '(nessun parlato)'}")
    text = (f"RICHIESTA DI MRJAKE: {want or 'trovami i momenti più virali'}\n"
            f"Quante clip al massimo: {max_clips} · durata MIN {min_len:.0f} s, MAX {max_len:.0f} s\n\n" + "\n\n".join(parts))
    body = {"system_instruction": {"parts": [{"text": SYSTEM + _stile("clips")}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA, "temperature": 0.4,
                                 "maxOutputTokens": 32768}}
    res, last, broken = None, None, False
    for m in ai_edit.best_models(key)[:6]:
        try:
            raw, _ = ai_edit._req(f"{ai_edit.API}/v1beta/models/{m}:generateContent", key, json.dumps(body).encode(),
                                  {"Content-Type": "application/json"}, "POST", timeout=600)
            d = json.loads(raw)
            res, broken = parse("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]), ["id", "score"])
            log(f"Gemini ({m}) ha scelto {len(res.get('clips', []))} clip" + (" (risposta rotta: recuperata)" if broken else ""))
            break
        except RuntimeError as e:
            last = e
            if any(k in str(e).lower() for k in ("not found", "not supported", "no longer available", "deprecated", "not available", "high demand", "overloaded", "unavailable", "try again")):
                continue
            raise
    if res is None:
        raise last or RuntimeError("Gemini non risponde")
    by_id = {c["id"]: c for c in cands}
    out = []
    for o in res.get("clips", []):
        c = by_id.get(int(o.get("id", -1)))
        if not c or any(x is c for x in out):
            continue
        ws, we = c["_win"]
        st = max(ws, min(float(o.get("start", c["start"])), we - 1))
        en = max(st + 1, min(float(o.get("end", c["end"])), we))
        if en - st < min_len:
            en = min(dur, st + min_len)
        if en - st > max_len:
            en = st + max_len
        if any(min(en, x["end"]) - max(st, x["start"]) > 0.4 * (en - st) for x in out):
            continue
        c["score_regole"] = c["score"]
        c["score_ai"] = max(0, min(100, int(o.get("score", c["score"]))))
        c["score"] = c["score_ai"]
        c["start"], c["end"] = round(st, 2), round(en, 2)
        c["words"] = [w for w in c["_wwords"] if st <= w["s"] <= en]
        c["transcript"] = " ".join(w["w"] for w in c["words"])
        if o.get("titolo") and clean_title(o["titolo"]):
            c["title"] = clean_title(o["titolo"])
        c["hook"] = clean_title(o.get("hook", ""), 50)
        if o.get("motivo"):
            c["reasons"].insert(0, {"t": "✨ " + o["motivo"], "p": 0})
        out.append(c)
        if len(out) >= max_clips:
            break
    # Gemini ne ha scelte poche (o si è incantato): completa con le migliori trovate da Jarvis
    if len(out) < max_clips and (broken or not want or len(out) < max(3, max_clips // 3)):
        n0 = len(out)
        for c in sorted(cands, key=lambda q: -q["score"]):
            if len(out) >= max_clips:
                break
            if any(x is c for x in out) or any(min(c["end"], x["end"]) - max(c["start"], x["start"]) > 0.4 * (c["end"] - c["start"]) for x in out):
                continue
            c["words"] = [w for w in c["_wwords"] if c["start"] <= w["s"] <= c["end"]]
            c["reasons"].insert(0, {"t": "🤖 Aggiunta da Jarvis (Gemini non l'aveva scelta)", "p": 0})
            out.append(c)
        if len(out) > n0:
            log(f"Gemini ne ha scelte {n0}: ne aggiungo {len(out) - n0} trovate da Jarvis")
    if not out:
        raise RuntimeError("Gemini non ha scelto nessuna clip")
    return out


def _stile(kind):
    """Lo stile imparato dalle correzioni di Jake (vuoto se non c'è ancora o se è spento)."""
    try:
        from . import impara
        import json as _j, os as _o
        c = _o.path.join(_o.environ.get("LOCALAPPDATA", _o.path.expanduser("~")), "JarvisClipper", "config.json")
        if _o.path.exists(c) and _j.load(open(c, encoding="utf-8")).get("impara", True) is False:
            return ""
        return impara.prompt_text(kind)
    except Exception:
        return ""


FIND = """Sei l'esperto di short virali (TikTok, YouTube Shorts, Reels) di MrJake, streamer italiano di gaming.
Ti do la trascrizione COMPLETA di una sua live (ogni riga: [inizio-fine in secondi] frase) e i momenti in cui
alza molto la voce (⚡ picchi: urla, spaventi, reazioni forti). MrJake ti dice quali momenti vuole.
La sua richiesta può contenere PIÙ TIPI di momenti (es. "le parti spaventose, quando canta, quando va a
cambiarsi, la foto dei piedi"): cercali TUTTI, tipo per tipo, in tutta la live, e per ogni tipo prendi tutte le
volte che succede (non fermarti al primo). Per le parti spaventose/reazioni usa anche i picchi ⚡.
Ogni clip deve contenere la SCENA INTERA che lui descrive: se dice "da quando chiedo X fino a quando lei dice Y",
parti dalla richiesta e finisci DOPO la frase finale. In quel caso puoi superare la durata MAX (fino a 240 s);
altrimenti stai tra MIN e MAX. Inizia ~1 s prima della prima frase della scena, finisci ~1 s dopo l'ultima.
Per ogni clip: "start" e "end" (secondi, come nella trascrizione), "categoria" (quale parte della richiesta
soddisfa, poche parole), "score" 0-100 (quanto può andare virale), "titolo" breve per lo short (UNA frase corta,
massimo 60 caratteri, niente hashtag, mai elenchi di parole chiave), "hook" testo da sovraimpressione nei primi 2 secondi (corto, anche con emoji, niente
hashtag), "motivo" una frase semplice. Non mettere clip sovrapposte. Se un tipo di momento non c'è, non inventarlo."""

FIND_SCHEMA = {
    "type": "OBJECT",
    "properties": {"clips": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "start": {"type": "NUMBER"}, "end": {"type": "NUMBER"}, "categoria": {"type": "STRING"}, "score": {"type": "INTEGER"},
        "titolo": {"type": "STRING"}, "hook": {"type": "STRING"}, "motivo": {"type": "STRING"}},
        "required": ["start", "end", "score"],
        "propertyOrdering": ["start", "end", "score", "categoria", "motivo", "hook", "titolo"]}}},
    "required": ["clips"],
}


def find(segs, marks, opts, max_clips, min_len, max_len, dur, log=print):
    """Gemini legge tutta la trascrizione e trova le scene chieste (anche lunghe e più tipi insieme)."""
    key = opts["gemini_key"].strip()
    want = (opts.get("clip_prompt") or "").strip()
    lines = []
    mk = sorted(marks, key=lambda m: m["t"])
    j = 0
    for sg in segs:
        while j < len(mk) and mk[j]["t"] <= sg["s"]:
            lines.append(f"⚡ [{mk[j]['t']:.0f}] picco di voce (forza {mk[j]['z']})")
            j += 1
        t = (sg.get("text") or " ".join(w["w"] for w in sg.get("words", []))).strip()
        if t:
            lines.append(f"[{sg['s']:.1f}-{sg['e']:.1f}] {t}")
    while j < len(mk):
        lines.append(f"⚡ [{mk[j]['t']:.0f}] picco di voce (forza {mk[j]['z']})")
        j += 1
    n = max(int(max_clips), 6)
    text = (f"RICHIESTA DI MRJAKE: {want}\n"
            f"Clip al massimo: {min(40, n * 2)} (prendi tutte quelle che corrispondono, anche meno) · "
            f"durata MIN {min_len:.0f} s, MAX {max_len:.0f} s (scene intere fino a 240 s) · live lunga {dur:.0f} s\n\n"
            "TRASCRIZIONE:\n" + "\n".join(lines))
    body = {"system_instruction": {"parts": [{"text": FIND + _stile("clips")}]},
            "contents": [{"role": "user", "parts": [{"text": text}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": FIND_SCHEMA, "temperature": 0.3,
                                 "maxOutputTokens": 32768}}
    res, last = None, None
    for m in ai_edit.best_models(key)[:6]:
        try:
            raw, _ = ai_edit._req(f"{ai_edit.API}/v1beta/models/{m}:generateContent", key, json.dumps(body).encode(),
                                  {"Content-Type": "application/json"}, "POST", timeout=900)
            d = json.loads(raw)
            res, broken = parse("".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"]), ["score"])
            log(f"Gemini ({m}) ha letto tutta la live e trovato {len(res.get('clips', []))} momenti" + (" (risposta rotta: recuperata)" if broken else ""))
            break
        except RuntimeError as e:
            last = e
            if any(k in str(e).lower() for k in ("not found", "not supported", "no longer available", "deprecated", "not available", "high demand", "overloaded", "unavailable", "try again")):
                continue
            raise
    if res is None:
        raise last or RuntimeError("Gemini non risponde")
    out = []
    for o in res.get("clips", []):
        try:
            st, en = max(0.0, float(o["start"])), min(dur, float(o["end"]))
        except Exception:
            continue
        if en - st < 3:
            continue
        if en - st < min_len:
            en = min(dur, st + min_len)
        en = min(en, st + 240)
        o["start"], o["end"] = st, en
        if o.get("titolo"):
            o["titolo"] = clean_title(o["titolo"])
        if o.get("hook"):
            o["hook"] = clean_title(o["hook"], 50)
        out.append(o)
    return out
