"""Autotest dell'app costruita: crea un video finto, lo analizza, fa anteprima, render e XML,
carica Whisper (modello tiny) e controlla tutte le librerie. Usato dalla build su GitHub."""
import os, sys, tempfile, time, traceback


def run(out_path):
    lines, ok = [], True

    def step(name, fn):
        nonlocal ok
        t = time.time()
        try:
            r = fn()
            lines.append(f"OK   {name} ({time.time() - t:.1f}s) {r if r is not None else ''}")
        except Exception:
            ok = False
            lines.append(f"FAIL {name}\n{traceback.format_exc()}")

    import app as jarvis
    from core import media, analyze, render, premiere, layout
    d = tempfile.mkdtemp()
    vid = os.path.join(d, "test.mp4")
    step("ffmpeg", lambda: media.ffmpeg_exe())
    step("crea video", lambda: media.run([
        "-y", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=60", "-f", "lavfi", "-i",
        "sine=f=500:d=60:r=48000", "-filter_complex",
        "[1:a]volume='if(between(t,30,33),0.9,0.01)':eval=frame,aformat=channel_layouts=stereo[a]",
        "-map", "0:v", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-c:a", "aac", vid]).returncode)
    info = {}
    step("probe", lambda: info.update(media.probe(vid)) or info)
    L = layout.default_layout(info, 0.4)
    clips = []
    step("analisi + whisper tiny", lambda: clips.extend(analyze.analyze(
        vid, info, L, {"max_clips": 3, "model": "tiny"}, lambda f, m: None, lambda m: lines.append("     log: " + m))) or len(clips))
    if any("Whisper non disponibile" in l or "Errore trascrizione" in l for l in lines):
        ok = False
        lines.append("FAIL whisper non si carica (vedi log sopra)")
    step("anteprima", lambda: render.render(vid, info, L, clips[0]["start"], clips[0]["end"], os.path.join(d, "p.mp4"), preview=True))
    step("render 1080x1920", lambda: render.render(vid, info, L, clips[0]["start"], clips[0]["end"], os.path.join(d, "f.mp4")))
    step("xml premiere", lambda: premiere.build_xml(clips, vid, info, L, {clips[0]["id"]: os.path.join(d, "f.mp4")}, os.path.join(d, "x.xml")))
    from core import autoedit
    cam = {"x": 900, "y": 400, "w": 360, "h": 270}
    ed = {}
    step("montaggio: analisi parte 10-50s", lambda: ed.update(autoedit.analyze_edit(vid, info, cam, {"ritmo": "normale", "range": [10, 50]}, log=lambda m: None)) or ed["report"])
    step("montaggio: zoom aggiunto", lambda: ed["zooms"].append({"id": 99, "s": 20.0, "e": 23.0, "lv": 2}) or len(ed["zooms"]))
    fx = {}
    step("montaggio: zoom con motion blur", lambda: fx.update(autoedit.render_fx(vid, info, cam, ed, os.path.join(d, "fx"))) or len(fx))
    step("montaggio: xml", lambda: premiere.build_autoedit_xml(ed, vid, info, cam, os.path.join(d, "ae.xml"), fx=fx))
    from core import kdenlive
    step("montaggio: progetto kdenlive", lambda: kdenlive.build(ed, vid, info, cam, os.path.join(d, "ae.kdenlive"), fx=fx)["clips"])
    step("montaggio: mp4", lambda: media.probe(autoedit.render(vid, info, cam, ed, os.path.join(d, "ae.mp4")))["dur"])
    step("montaggio con trascrizione (spam + parolacce)", lambda: autoedit.analyze_edit(vid, info, cam, {"ritmo": "veloce", "range": [0, 30], "censor": True, "nospam": True, "model": "tiny"}, log=lambda m: None)["report"])
    from core import words as W
    step("filtro parole", lambda: (W.censor_ranges([{"w": "cazzo", "s": 1, "e": 1.4}, {"w": "porco", "s": 2, "e": 2.3}, {"w": "dio", "s": 2.3, "e": 2.6}]),
                                    W.find_spam([{"s": 0, "e": 2, "text": "fate tap tap ragazzi"}]))[0].__len__())
    step("rilevamento voce (VAD)", lambda: len(autoedit.speech_segments(vid, 0, 20, "jumpcut")))
    from core import updater, filmcraft
    step("filmcraft jarvis (modulo)", lambda: filmcraft.DIR)
    step("versione inclusa", lambda: updater.current_version() if updater.current_version() != "dev" else (_ for _ in ()).throw(RuntimeError("version.txt mancante")))
    step("autocam (opencv)", lambda: layout.auto_cam([], info))
    for mod in ("yt_dlp", "curl_cffi", "cv2", "webview", "faster_whisper", "ctranslate2", "flask"):
        step("import " + mod, lambda m=mod: __import__(m) and None)
    step("flask route", lambda: jarvis.app.test_client().get("/api/config").status_code)
    from core import youtube_auto as YA

    def yt_test():
        txt = ("allora ci sono in questo gioco sei in in questo gioco devi lottare per la tua vita perché devi giocare a una "
               "roulette russa con una demone e lei ti offre tre bicchieri e uno è avvelenato oggi si chiama pukey goddess shot "
               "mi raccomando ci vediamo in live alle 17 ciao iscrivetevi unitevi su kick vai tap tap condivisioni a manetta "
               "ragazzi mi raccomando quale facciamo quale facciamo uno due o tre").split()
        ws, t = [], 1.0
        for k, x in enumerate(txt):
            ws.append({"w": x, "s": t, "e": t + 0.25}); t += 0.3 + (3.0 if k in (3, 60) else 0)
        pl = YA.plan(ws, 0, t + 30, None, 0, {"x": 1400, "y": 300, "w": 480, "h": 380}, {"w": 1920, "h": 1080, "dur": t + 30}, log=lambda m: None)
        assert pl["intro"] and pl["sub_t"], "intro non trovata"
        assert pl["spam"], "spam non trovato"
        steps, M, ins = YA.build_steps(vid, {"w": 1920, "h": 1080, "dur": t + 30}, pl, {"cold": 2.0, "cam_fp": (1.0, 0.43)})
        assert steps[0]["id"] == "jarvis.removeRanges"
        return f"{len(steps)} comandi, intro {pl['intro']['s']:.1f}-{pl['intro']['e']:.1f}"
    step("video YouTube in una botta (piano)", yt_test)
    from core import ytupload
    step("caricamento YouTube (modulo)", lambda: ytupload.auth_url("x").startswith("https://accounts.google.com"))
    step("caricamento YouTube (rotta)", lambda: jarvis.app.test_client().get("/api/ytup").status_code)
    step("social iscriviti orizzontale", lambda: os.path.getsize(YA.social_webm("yt_sub", os.path.join(d, "s.webm"), 2.0, 0.15, 0.62)))
    lines.append("RISULTATO: " + ("TUTTO OK" if ok else "CI SONO ERRORI"))
    open(out_path, "w", encoding="utf-8").write("\n".join(lines))
    return ok


if __name__ == "__main__":
    sys.exit(0 if run(sys.argv[1] if len(sys.argv) > 1 else "selftest.txt") else 1)
