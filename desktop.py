"""Jarvis Clipper come app desktop: server interno + finestra propria (Edge WebView2), niente browser."""
import os, socket, sys, threading, traceback

# Nell'app senza console stdout/stderr non esistono: li mandiamo su un file di log
_data = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "JarvisClipper")
os.makedirs(_data, exist_ok=True)
if getattr(sys, "frozen", False) or sys.stdout is None:
    _log = open(os.path.join(_data, "jarvis.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log

import app as jarvis  # noqa: E402
import webview  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def main():
    port = free_port()
    srv = make_server("127.0.0.1", port, jarvis.app, threaded=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    jarvis.start_learner()
    url = f"http://127.0.0.1:{port}/"
    try:
        win = webview.create_window("Jarvis Clipper", url, width=1440, height=920,
                                    min_size=(1000, 680), background_color="#0b0d10")
        jarvis.WINDOW = win
        webview.start()
        os._exit(0)
    except Exception:
        # la finestra interna non parte (pythonnet/.NET bloccato o rovinato): apro Jarvis in Edge come app
        traceback.print_exc()
        jarvis.WINDOW = None
        browser_fallback(url)
        srv_wait()


def browser_fallback(url):
    import subprocess, webbrowser
    for exe in (os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), r"Microsoft\Edge\Application\msedge.exe"),
                os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), r"Microsoft\Edge\Application\msedge.exe")):
        if os.path.exists(exe):
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1440,920"])
                return
            except Exception:
                pass
    webbrowser.open(url)


def srv_wait():
    import time
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    if "--transcribe" in sys.argv:
        # chiamato da FilmCraft Jarvis per i sottotitoli: niente finestra
        i = sys.argv.index("--transcribe")
        try:
            from core import fc_transcribe
            ok = fc_transcribe.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception:
            traceback.print_exc()
            try:
                with open(sys.argv[i + 2] + ".error", "w", encoding="utf-8") as fh:
                    fh.write(traceback.format_exc()[-2000:])
            except Exception:
                pass
            ok = False
        os._exit(0 if ok else 1)
    if "--fc-track" in sys.argv:
        # chiamato da FilmCraft Jarvis: effetti AI che seguono gli oggetti
        i = sys.argv.index("--fc-track")
        try:
            from core import fc_track
            ok = fc_track.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception as e:
            traceback.print_exc()
            try:
                import json as _j
                _j.dump({"error": str(e)[:400] or traceback.format_exc()[-400:]}, open(sys.argv[i + 2], "w", encoding="utf-8"))
            except Exception:
                pass
            ok = True
        os._exit(0 if ok else 1)
    for flag in ("--fc-assist", "--listen"):
        if flag in sys.argv:
            # chiamato da FilmCraft Jarvis: Gemini sulla timeline / microfono
            i = sys.argv.index(flag)
            try:
                from core import fc_assist
                ok = (fc_assist.run_assist if flag == "--fc-assist" else fc_assist.run_listen)(sys.argv[i + 1], sys.argv[i + 2])
            except Exception:
                traceback.print_exc()
                try:
                    import json as _j
                    _j.dump({"error": traceback.format_exc()[-400:]}, open(sys.argv[i + 2], "w", encoding="utf-8"))
                except Exception:
                    pass
                ok = True
            os._exit(0 if ok else 1)
    if "--layout" in sys.argv:
        # chiamato da FilmCraft Jarvis: dov'è la cam, per "Trasforma in short"
        i = sys.argv.index("--layout")
        try:
            from core import short_layout
            ok = short_layout.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception:
            traceback.print_exc()
            ok = False
        os._exit(0 if ok else 1)
    if "--style-learn" in sys.argv:
        # chiamato da FilmCraft Jarvis: "Copia stile" impara lo stile da un video montato
        i = sys.argv.index("--style-learn")
        try:
            from core import style_copy
            ok = style_copy.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception:
            traceback.print_exc()
            ok = False
        os._exit(0 if ok else 1)
    if "--proxy" in sys.argv:
        # chiamato da FilmCraft Jarvis: copie leggere dei video per la preview
        i = sys.argv.index("--proxy")
        try:
            from core import proxy
            ok = proxy.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception:
            traceback.print_exc()
            ok = False
        os._exit(0 if ok else 1)
    if "--separa" in sys.argv:
        # chiamato da FilmCraft Jarvis: separa voce e musica delle clip selezionate
        i = sys.argv.index("--separa")
        try:
            from core import separa
            ok = separa.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception:
            traceback.print_exc()
            ok = False
        os._exit(0 if ok else 1)
    if "--social" in sys.argv:
        i = sys.argv.index("--social")
        try:
            from core import social
            ok = social.run(sys.argv[i + 1], sys.argv[i + 2])
        except Exception:
            traceback.print_exc()
            ok = False
        os._exit(0 if ok else 1)
    for flag in ("--tiktok-title", "--emoji-setup"):
        if flag in sys.argv:
            # chiamato da FilmCraft Jarvis per i Titoli TikTok: niente finestra
            i = sys.argv.index(flag)
            try:
                from core import titles
                if flag == "--tiktok-title":
                    ok = titles.run_title(sys.argv[i + 1], sys.argv[i + 2])
                else:
                    ok = titles.ensure_emoji(sys.argv[i + 1] if len(sys.argv) > i + 1 else None)
            except Exception:
                traceback.print_exc()
                ok = False
            os._exit(0 if ok else 1)
    if "--selftest" in sys.argv:
        import selftest
        out = sys.argv[sys.argv.index("--selftest") + 1]
        os._exit(0 if selftest.run(out) else 1)
    try:
        main()
    except Exception:
        traceback.print_exc()
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, traceback.format_exc()[-900:], "Jarvis Clipper - errore", 0x10)
        except Exception:
            pass
        raise
