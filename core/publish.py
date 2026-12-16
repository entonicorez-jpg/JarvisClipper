"""Coda di pubblicazione: per ogni clip titoli (3 a scelta), testi per TikTok, YouTube Shorts e Instagram Reel
con gli hashtag, e gli orari consigliati. Scrive Gemini se c'è la chiave, se no testi semplici fatti qui."""
import datetime as dt
import json
import re

from . import ai_edit

SYSTEM = """Sei il social media manager di MrJake, streamer italiano (Kick, TikTok, YouTube). Ricevi delle clip
(titolo provvisorio, perché è virale, cosa si dice). Per OGNI clip scrivi, in italiano, stile TikTok italiano
(diretto, curioso, niente frasi da pubblicità, al massimo 1-2 emoji):
- "titoli": 3 titoli DIVERSI tra loro, max 60 caratteri, che fanno venire voglia di guardare (domanda, shock,
  "quando…", POV…). Niente hashtag nei titoli.
- "tiktok": descrizione TikTok corta (max 150 caratteri) + 4-6 hashtag (#perte #fyp + quelli del contenuto).
- "shorts_titolo": titolo YouTube Shorts (max 90 caratteri) che finisce con #shorts.
- "shorts_desc": 1-2 frasi + 3-5 hashtag.
- "reel": testo per Instagram Reel (1-2 frasi, max 200 caratteri) + 5-8 hashtag.
Rispondi SOLO col JSON."""

SCHEMA = {"type": "OBJECT", "properties": {"clip": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
    "id": {"type": "INTEGER"},
    "titoli": {"type": "ARRAY", "items": {"type": "STRING"}},
    "tiktok": {"type": "STRING"}, "shorts_titolo": {"type": "STRING"}, "shorts_desc": {"type": "STRING"},
    "reel": {"type": "STRING"}}, "required": ["id", "titoli", "tiktok", "shorts_titolo", "reel"]}}},
    "required": ["clip"]}

# orari che di solito vanno meglio in Italia (sera dopo scuola/lavoro; pranzo per i Reel)
SLOTS = {"tiktok": ["19:00", "21:30", "13:00"], "shorts": ["18:00", "20:30", "14:00"], "reel": ["20:00", "13:00", "21:30"]}


def _gemini(key, model, prompt):
    body = {"system_instruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": SCHEMA,
                                 "temperature": 0.8, "maxOutputTokens": 8192}}
    last = None
    for m in ([model] if model else []) + ai_edit.best_models(key)[:6]:
        try:
            raw, _ = ai_edit._req(f"{ai_edit.API}/v1beta/models/{m}:generateContent", key, json.dumps(body).encode(),
                                  {"Content-Type": "application/json"}, "POST", timeout=180)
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


def _clean(t):
    t = re.sub(r"#\w+", "", t or "")
    return re.sub(r"\s+", " ", t.split(" | ")[0]).strip(" -–·,")


def _simple(c):
    base = _clean(((c.get("fx") or {}).get("title") or {}).get("text") or c.get("hook") or c.get("title") or "") or "Non ci credo 😱"
    tags = "#perte #fyp #mrjake #live #kick"
    return {"id": c["id"], "titoli": [base, f"POV: {base[0].lower() + base[1:]}" if len(base) > 1 else base, f"{base} 😂"],
            "tiktok": f"{base} {tags}", "shorts_titolo": f"{base} #shorts", "shorts_desc": f"{base}\nLive ogni sera su Kick! {tags}",
            "reel": f"{base} 🔥 Live ogni sera su Kick (link in bio) {tags} #reels"}


def texts(clips, key="", model="", words_of=None, log=print):
    """Testi per ogni clip. words_of(c) -> testo detto nella clip (facoltativo)."""
    if not key:
        return [_simple(c) for c in clips], False
    items = []
    for c in clips:
        said = ""
        try:
            said = (words_of(c) if words_of else "") or ""
        except Exception:
            pass
        items.append({"id": c["id"], "titolo": _clean(((c.get("fx") or {}).get("title") or {}).get("text") or c.get("title") or ""),
                      "hook": c.get("hook", ""), "perche": c.get("why", "") or c.get("reason", ""),
                      "durata_s": round(float(c["end"]) - float(c["start"]), 1), "detto": said[:900]})
    try:
        res = _gemini(key, model, "CLIP:\n" + json.dumps(items, ensure_ascii=False))
        got = {int(x.get("id", -1)): x for x in (res or {}).get("clip", [])}
        out = []
        for c in clips:
            x = got.get(c["id"])
            if not x or not x.get("titoli"):
                out.append(_simple(c)); continue
            x["titoli"] = [_clean(t)[:70] for t in x["titoli"] if _clean(t)][:3] or _simple(c)["titoli"]
            x.setdefault("shorts_desc", x.get("tiktok", ""))
            out.append(x)
        return out, True
    except Exception as e:
        log(f"Gemini non ha scritto i testi ({str(e)[:120]}): uso testi semplici")
        return [_simple(c) for c in clips], False


def schedule(n, per_day=2, start=None):
    """Orari consigliati: per_day clip al giorno da domani, stesso giorno su tutti e tre i social."""
    start = start or (dt.date.today() + dt.timedelta(days=1))
    per_day = max(1, min(3, int(per_day or 2)))
    out = []
    for i in range(n):
        day = start + dt.timedelta(days=i // per_day)
        k = i % per_day
        out.append({"giorno": day.isoformat(), **{s: SLOTS[s][k] for s in SLOTS}})
    return out
