"""Export XML (FCP7 xmeml) per Premiere Pro: una sequenza 1080x1920 per clip.
V1 = gioco (sorgente originale, ritaglio + scala + posizione)  -> modificabile
V2 = cam   (sorgente originale, ritaglio + scala + posizione)  -> modificabile
V3 = clip verticale già renderizzata (disattivata, come riferimento/backup)
A1/A2 = audio originale
"""
import os
from urllib.parse import quote
from xml.sax.saxutils import escape
from .render import heights, clamp_rect, OUT_W, OUT_H


def path_url(p):
    p = os.path.abspath(p).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p
    return "file://localhost" + quote(p, safe="/:")


def _tkf(when, v, bez=False):
    ip = "<interpolation><name>bezier</name></interpolation>" if bez else ""
    return f"<keyframe><when>{int(when)}</when><value>{v:.3f}</value>{ip}</keyframe>"


def _transform(cx, cy, scale=100.0, skeys="", okeys="", pkeys="", shutter=False):
    """Effetto Trasforma (ancora e posizione nello stesso punto: scala attorno a quel punto)."""
    sc = lambda pid, nm: (f"<parameter><parameterid>{pid}</parameterid><name>{nm}</name><valuemin>0</valuemin>"
                          f"<valuemax>10000</valuemax><value>{scale:.3f}</value>{skeys}</parameter>")
    pt = lambda pid, nm, keys="": (f"<parameter><parameterid>{pid}</parameterid><name>{nm}</name>"
                                   f"<value><horiz>{cx:.2f}</horiz><vert>{cy:.2f}</vert></value>{keys}</parameter>")
    op = (f"<parameter><parameterid>opacity</parameterid><name>Opacity</name><valuemin>0</valuemin><valuemax>100</valuemax>"
          f"<value>100</value>{okeys}</parameter>") if okeys else ""
    sh = ("<parameter><parameterid>shutter_override</parameterid><name>Use Composition's Shutter Angle</name><value>TRUE</value></parameter>"
          "<parameter><parameterid>shutter_angle</parameterid><name>Shutter Angle</name><value>360</value></parameter>") if shutter else ""
    return ("<filter><effect><name>Transform</name><effectid>transform</effectid><effectcategory>Distort</effectcategory>"
            "<effecttype>filter</effecttype><mediatype>video</mediatype>"
            + pt("anchor", "Anchor Point") + pt("position", "Position", pkeys)
            + "<parameter><parameterid>uniform_scale</parameterid><name>Uniform Scale</name><value>TRUE</value></parameter>"
            + sc("scale_height", "Scale Height") + sc("scale_width", "Scale Width") + op + sh + "</effect></filter>")


def _anim_keys(anim, F, cx, cy, d):
    """Keyframe di entrata (e piccola uscita) per titolo/sottotitoli: (scala, opacità, posizione)."""
    f = lambda s_: max(0, min(d, int(round(F(s_)))))
    pk = lambda when, y: f"<keyframe><when>{int(when)}</when><value><horiz>{cx:.2f}</horiz><vert>{y:.2f}</vert></value></keyframe>"
    sk = ok = pp = ""
    if anim in ("pop", "pop_osc", "tremolio", "pop_su"):
        sk = _tkf(0, 50) + _tkf(f(4 / 30), 108, True) + _tkf(f(7 / 30), 98, True) + _tkf(f(9 / 30), 100)
    elif anim == "zoom":
        sk = _tkf(0, 135) + _tkf(f(8 / 30), 100)
    elif anim in ("rimbalzo", "scivola_giu", "scivola_su", "scivola"):
        off = {"rimbalzo": -0.25 * 1920, "scivola_giu": -0.08 * 1920}.get(anim, 0.08 * 1920)
        pp = pk(0, cy + off) + (pk(f(6 / 30), cy + 0.02 * 1920) + pk(f(9 / 30), cy - 0.012 * 1920) + pk(f(12 / 30), cy) if anim == "rimbalzo" else pk(f(8 / 30), cy))
    if anim not in ("nessuna", ""):
        ok = _tkf(0, 0) + _tkf(f(3 / 30) if anim != "dissolvenza" else f(9 / 30), 100)
    return sk, ok, pp


def short_layers(Ly, d, F, rate, flavor, cid):
    """Tracce in più di uno short: sottotitoli (PNG), zoom (livello di regolazione) e titolo TikTok (PNG)."""
    from xml.sax.saxutils import escape as _e
    out = []

    def still(fid, path, ln):
        return (f'<file id="{fid}"><name>{_e(os.path.basename(path))}</name><pathurl>{_e(path_url(path))}</pathurl>{rate}'
                f"<duration>{ln}</duration><media><video><samplecharacteristics>{rate}<width>{OUT_W}</width><height>{OUT_H}</height>"
                "<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio></samplecharacteristics></video></media></file>")
    caps = Ly.get("caps") or []
    if caps:
        out.append("<track>")
        last = 0
        for i, cp in enumerate(caps):
            a = max(last, F(cp["s"]))
            b = min(d, max(a + 1, F(cp["e"])))
            if b <= a:
                continue
            last = b
            ln = b - a
            sk, ok, pp = _anim_keys(cp.get("anim", "nessuna"), F, cp["cx"], cp["cy"], ln)
            out.append(f'<clipitem id="sub{cid}_{i}"><name>SOTTOTITOLI</name><enabled>TRUE</enabled><duration>{ln}</duration>{rate}'
                       f"<start>{a}</start><end>{b}</end><in>0</in><out>{ln}</out>" + still(f"sb{cid}_{i}", cp["png"], ln)
                       + (_transform(cp["cx"], cp["cy"], 100, sk, ok, pp) if (sk or ok or pp) else "") + "</clipitem>")
        out.append("</track>")
    zs = Ly.get("zooms") or []
    if zs and flavor == "filmcraft":
        cx, cy = Ly.get("center") or (OUT_W / 2, OUT_H / 2)
        out.append("<track>")
        for i, z in enumerate(zs):
            a, b = F(z["s"]), min(d, F(z["e"]))
            if b - a < 2:
                continue
            ln = b - a
            big = z["z"] * 100
            tin = max(2, min(F(0.16), ln // 4))
            hold = min(F(0.35), ln // 4)
            keys = _tkf(0, 100) + _tkf(tin, big) + _tkf(tin + hold, big, True) + _tkf(ln, 100)
            if True:  # zoom + dezoom negli ultimi secondi
                o = max(2, min(ln - tin - 1, F(float(z.get("out") or 0.4))))
                keys = _tkf(0, 100) + _tkf(tin, big) + _tkf(ln - o, big * 1.03, True) + _tkf(ln, 100)
            out.append(f'<generatoritem id="zm{cid}_{i}"><name>ZOOM JARVIS</name><enabled>TRUE</enabled><duration>{ln + 1}</duration>{rate}'
                       f"<start>{a}</start><end>{b}</end><in>0</in><out>{ln}</out><effect><name>Livello di regolazione</name>"
                       "<effectid>filmcraft:jarvis.adjustment</effectid><effectcategory>Matte</effectcategory><effecttype>generator</effecttype>"
                       "<mediatype>video</mediatype></effect>" + _transform(cx, cy, big, keys, shutter=True) + "</generatoritem>")
        out.append("</track>")
    t = Ly.get("title")
    if t:
        a, b = F(t["s"]), min(d, F(t["e"]))
        if b > a:
            ln = b - a
            sk, ok, pp = _anim_keys(t.get("anim", "pop"), F, t["cx"], t["cy"], ln)
            out.append(f'<track><clipitem id="tit{cid}"><name>TITOLO TIKTOK</name><enabled>TRUE</enabled><duration>{ln}</duration>{rate}'
                       f"<start>{a}</start><end>{b}</end><in>0</in><out>{ln}</out>" + still(f"ti{cid}", t["png"], ln)
                       + (_transform(t["cx"], t["cy"], 100, sk, ok, pp) if (sk or ok or pp) else "") + "</clipitem></track>")
    return "".join(out)


def build_xml(clips, src, info, layout, rendered, out_xml, folder="Jarvis Clipper", light=None, layers=None, flavor="premiere"):
    """light = {id clip: (file, offset, durata)}: pezzo leggero della VOD (frame rate costante, keyframe
    frequenti) da usare al posto della VOD intera: la preview e l'export di FilmCraft vanno molto più fluidi."""
    from .media import edit_rate
    fps, tb, ntsc = edit_rate(info)
    ntsc = "TRUE" if ntsc else "FALSE"
    F = lambda s: int(round(s * fps))
    rate = f"<rate><timebase>{tb}</timebase><ntsc>{ntsc}</ntsc></rate>"
    sw, sh = info["w"], info["h"]
    src_frames = F(info["dur"])
    src_name = os.path.basename(src)
    cam_h, game_h = heights(layout)
    defined = set()

    def file_el(fid, path, name, frames, w, h, audio=True):
        if fid in defined:
            return f'<file id="{fid}"/>'
        defined.add(fid)
        aud = (f"<audio><samplecharacteristics><depth>16</depth><samplerate>{info['sr']}</samplerate>"
               f"</samplecharacteristics><channelcount>{info['ch']}</channelcount></audio>") if audio else ""
        return (f'<file id="{fid}"><name>{escape(name)}</name><pathurl>{escape(path_url(path))}</pathurl>{rate}'
                f"<duration>{frames}</duration><timecode>{rate}<string>00:00:00:00</string><frame>0</frame>"
                f"<displayformat>NDF</displayformat></timecode><media><video><samplecharacteristics>{rate}"
                f"<width>{w}</width><height>{h}</height><anamorphic>FALSE</anamorphic>"
                f"<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>"
                f"</samplecharacteristics></video>{aud}</media></file>")

    def param(pid, name, val, lo=0, hi=100):
        return (f"<parameter><parameterid>{pid}</parameterid><name>{name}</name><valuemin>{lo}</valuemin>"
                f"<valuemax>{hi}</valuemax><value>{val}</value></parameter>")

    def layer_filters(r, target_cy, fit=None, blur=0):
        r = clamp_rect(r, info)
        scale = OUT_W / r["w"] * 100.0
        if fit:  # (larghezza, altezza, "contain"|"cover") del riquadro dove deve stare
            fw, fh, how = fit
            k = (min if how == "contain" else max)(fw / r["w"], fh / r["h"])
            scale = k * 100.0
        s = scale / 100.0
        dx = r["x"] + r["w"] / 2 - sw / 2
        dy = r["y"] + r["h"] / 2 - sh / 2
        ax = OUT_W / 2 - dx * s
        ay = target_cy - dy * s
        horiz = (ax - OUT_W / 2) / OUT_W
        vert = (ay - OUT_H / 2) / OUT_H
        crop = ("<filter><effect><name>Crop</name><effectid>crop</effectid><effectcategory>motion</effectcategory>"
                "<effecttype>motion</effecttype><mediatype>video</mediatype>"
                + param("left", "left", round(r["x"] / sw * 100, 4))
                + param("right", "right", round((sw - r["x"] - r["w"]) / sw * 100, 4))
                + param("top", "top", round(r["y"] / sh * 100, 4))
                + param("bottom", "bottom", round((sh - r["y"] - r["h"]) / sh * 100, 4))
                + "</effect></filter>")
        motion = ("<filter><effect><name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory>"
                  "<effecttype>motion</effecttype><mediatype>video</mediatype>"
                  + param("scale", "Scale", round(scale, 3), 0, 1000)
                  + "<parameter><parameterid>center</parameterid><name>Center</name>"
                  f"<value><horiz>{horiz:.6f}</horiz><vert>{vert:.6f}</vert></value></parameter>"
                  + "</effect></filter>")
        extra = ""
        if blur:
            extra = ("<filter><effect><name>Gaussian Blur</name><effectid>gaussian_blur</effectid><effectcategory>Blur &amp; Sharpen</effectcategory>"
                     "<effecttype>filter</effecttype><mediatype>video</mediatype>"
                     + param("blurriness", "Blurriness", blur, 0, 1000)
                     + "<parameter><parameterid>repeat_edge</parameterid><name>Repeat Edge Pixels</name><value>TRUE</value></parameter>"
                     + "</effect></filter>"
                     + "<filter><effect><name>Brightness &amp; Contrast</name><effectid>brightness_contrast</effectid>"
                     "<effecttype>filter</effecttype><mediatype>video</mediatype>"
                     + param("brightness", "Brightness", -8, -100, 100) + "</effect></filter>")
        return crop + motion + extra

    x = ['<?xml version="1.0" encoding="UTF-8"?>', "<!DOCTYPE xmeml>", f'<xmeml version="4"><bin><name>{escape(folder)}</name><children>']
    # il video sorgente come master clip: così sta dentro la cartella
    x.append(f'<clip id="mc_src"><name>{escape(src_name)}</name><duration>{src_frames}</duration>{rate}'
             f'<media><video><track><clipitem id="mci_src"><name>{escape(src_name)}</name>'
             + file_el("src", src, src_name, src_frames, sw, sh) + "</clipitem></track></video></media></clip>")
    for c in clips:
        a, b = F(c["start"]), F(c["end"])
        d = b - a
        off0 = 0.0
        csrc, cfid, cname, cframes = src, "src", src_name, src_frames
        if light and c["id"] in light:
            lp, off, ldur = light[c["id"]]
            csrc, cfid, cname, cframes = lp, f"lt{c['id']}", os.path.basename(lp), F(ldur)
            a = F(c["start"] - off); b = a + d
            off0 = off
        # tagli dentro la clip: la clip diventa più pezzi uno dopo l'altro
        segs = [(0, d, a, b)]
        cuts = ((layers or {}).get(c["id"]) or {}).get("cuts") or []
        if not cuts:
            from .shortfx import cut_list
            cuts = [[s0 - c["start"], e0 - c["start"]] for s0, e0 in cut_list(c.get("fx"), c["start"], c["end"])]
        if cuts:
            segs, pos, cur = [], 0, 0.0
            for cs, ce in cuts + [[c["end"] - c["start"], c["end"] - c["start"]]]:
                if cs - cur > 0.03:
                    i0, i1 = a + F(cur), a + F(cs)
                    if i1 > i0:
                        segs.append((pos, pos + (i1 - i0), i0, i1)); pos += i1 - i0
                cur = max(cur, ce)
            d = pos
        # gancio: il momento più forte ripetuto all'inizio, poi la clip da capo
        g = ((layers or {}).get(c["id"]) or {}).get("gancio")
        if not g and (c.get("fx") or {}).get("gancio"):
            gg = c["fx"]["gancio"]; g = [float(gg["s"]) - c["start"], float(gg["e"]) - c["start"]]
        if g and g[1] > g[0]:
            gi0, gi1 = a + F(g[0]), a + F(g[1])
            gl = gi1 - gi0
            segs = [(0, gl, gi0, gi1)] + [(t0 + gl, t1 + gl, i0, i1) for t0, t1, i0, i1 in segs]
            d = segs[-1][1]
        nm = f"Clip {c['id']:02d} - {c['score']} - {c.get('title', '')}"[:80]
        x.append(f"<sequence><name>{escape(nm)}</name>{rate}<duration>{d}</duration>"
                 f"<timecode>{rate}<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>"
                 f"<media><video><format><samplecharacteristics>{rate}<width>{OUT_W}</width><height>{OUT_H}</height>"
                 "<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>"
                 "</samplecharacteristics></format>")

        def vclip(cid, label, filt):
            return ("<track>" + "".join(
                f'<clipitem id="{cid}{"" if k == 0 else "_" + str(k)}"><name>{escape(label)}</name><enabled>TRUE</enabled>'
                f"<duration>{cframes}</duration>{rate}<start>{t0}</start><end>{t1}</end><in>{i0}</in><out>{i1}</out>"
                + file_el(cfid, csrc, cname, cframes, sw, sh) + filt + "</clipitem>"
                for k, (t0, t1, i0, i1) in enumerate(segs)) + "</track>")
        bgmode = cam_h and layout.get("mode") == "bg"
        if bgmode:
            # sfondo: il gioco ingrandito e sfumato dietro la cam (sotto al gioco, che ne copre il resto)
            x.append(vclip(f"s{c['id']}", "SFONDO SFUMATO", layer_filters(layout.get("bg") or layout["game"], cam_h / 2, (OUT_W, cam_h, "cover"), blur=60)))
        x.append(vclip(f"g{c['id']}", "GIOCO", layer_filters(layout["game"], cam_h + game_h / 2)))
        if cam_h:
            m = float(layout.get("margin", 0.05))
            fit = (OUT_W * (1 - 2 * m), cam_h * (1 - 2 * m), "contain") if bgmode else None
            x.append(vclip(f"c{c['id']}", "CAM", layer_filters(layout["cam"], cam_h / 2, fit)))
        Ly = (layers or {}).get(c["id"])
        if Ly:
            x.append(short_layers(Ly, d, F, rate, flavor, c["id"]))
        rp = rendered.get(c["id"]) if rendered else None
        if rp:
            rf = f"r{c['id']}"
            x.append(f'<track><clipitem id="{rf}i"><name>RIFERIMENTO (render)</name><enabled>FALSE</enabled>'
                     f"<duration>{d}</duration>{rate}<start>0</start><end>{d}</end><in>0</in><out>{d}</out>"
                     + file_el(rf, rp, os.path.basename(rp), d, OUT_W, OUT_H) + "</clipitem></track>")
        x.append("</video><audio>")
        if info.get("has_audio", True):
            # una sola traccia stereo (non sinistra/destra separate)
            x.append(('<track premiereTrackType="Stereo">' if info.get("ch", 2) >= 2 else "<track>")
                     + "".join(f'<clipitem id="a{c["id"]}{"" if k == 0 else "_" + str(k)}"><name>{escape(cname)}</name><enabled>TRUE</enabled>'
                               f"<duration>{cframes}</duration>{rate}<start>{t0}</start><end>{t1}</end><in>{i0}</in><out>{i1}</out>"
                               + file_el(cfid, csrc, cname, cframes, sw, sh)
                               + "<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>"
                               "</clipitem>" for k, (t0, t1, i0, i1) in enumerate(segs)) + "</track>")
        x.append("</audio></media></sequence>")
    x.append("</children></bin></xmeml>")
    with open(out_xml, "w", encoding="utf-8") as f:
        f.write("".join(x))
    return out_xml


def build_autoedit_xml(ed, src, info, cam, out_xml, name="Montaggio Jarvis", fx=None, bip=None, flavor="premiere", folder=None):
    """Sequenza orizzontale, tutto modificabile:
    V1 = il video tagliato (clip intere, collegate al loro audio);
    V2 = gli zoom come livello sopra (stessa sorgente con Movimento): si spostano, si allungano, si cancellano;
    V3 = entrate/uscite degli zoom già renderizzate con il motion blur;
    A1 = audio originale in un'unica traccia stereo (buchi sulle parolacce), A2 = suoni di censura."""
    from .autoedit import view, subpieces, build_pieces
    from .media import edit_rate
    fps, tb, ntsc = edit_rate(info)
    ntsc = "TRUE" if ntsc else "FALSE"
    F = lambda s: int(round(s * fps))
    rate = f"<rate><timebase>{tb}</timebase><ntsc>{ntsc}</ntsc></rate>"
    W, H = info["w"], info["h"]
    src_frames = F(info["dur"]); src_name = os.path.basename(src)

    # tagli: ogni pezzo tenuto è una clip intera su V1
    keeps = []
    t = 0
    for a, b in sorted(ed["keep"]):
        i0, i1 = F(a), F(b)
        if i1 > i0:
            keeps.append((t, i0, i1, a, b)); t += i1 - i0
    total = t

    def tl_of(x):
        """posizione in timeline (fotogrammi) di un istante della sorgente"""
        for st, i0, i1, a, b in keeps:
            if a - 1e-6 <= x <= b + 1e-6:
                return st + min(max(F(x), i0), i1) - i0
        return None

    # zoom: uno per pezzo tenuto (spezzato solo dove c'è un taglio), più le entrate/uscite animate
    zclips, fxclips = [], []
    for a, b, lv, kind in subpieces(build_pieces(ed["keep"], ed["zooms"]), ed):
        if not lv:
            continue
        s0, s1 = tl_of(a), tl_of(b)
        if s0 is None or s1 is None or s1 <= s0:
            continue
        i0 = F(a)
        last = zclips[-1] if zclips else None
        if last and last["lv"] == lv and last["end"] == s0 and last["out"] == i0:
            last["end"] = s1; last["out"] = i0 + (s1 - s0)
        else:
            zclips.append({"start": s0, "end": s1, "in": i0, "out": i0 + (s1 - s0), "lv": lv})
        if kind != "static":
            fxclips.append((s0, s1, kind, a, b))

    # FilmCraft: gli zoom sono livelli di regolazione con Trasforma (uno per zoom, anche sopra più tagli)
    adj = []
    if flavor == "filmcraft":
        from .autoedit import T_IN, T_OUT
        for z in sorted(ed["zooms"], key=lambda q: q["s"]):
            ov = [(max(a, z["s"]), min(b, z["e"])) for _, _, _, a, b in keeps if b > z["s"] and a < z["e"]]
            if not ov:
                continue
            s0, s1 = tl_of(ov[0][0]), tl_of(ov[-1][1])
            if s0 is None or s1 is None or s1 - s0 < 2:
                continue
            adj.append({"start": s0, "end": s1, "lv": z.get("lv", 1), "anim": ed.get("blur", True) and z.get("fx", "blur") != "cut"})
        rows = []  # tracce per gli zoom che si sovrappongono
        for z in adj:
            r = next((i for i, e in enumerate(rows) if e <= z["start"]), None)
            if r is None:
                rows.append(0); r = len(rows) - 1
            rows[r] = z["end"]; z["row"] = r
        zclips, fxclips = [], []

    def transform(z):
        x0, y0, w, h, S = view(info, cam, z["lv"], ed["zoom"], ed.get("full", 0.93))
        fxp = S * x0 / (S - 1) if S > 1.0001 else W / 2
        fyp = S * y0 / (S - 1) if S > 1.0001 else H / 2
        d = z["end"] - z["start"]
        kin = min(F(T_IN), int(d * 0.45)) if z["anim"] else 0
        kout = min(F(T_OUT), int(d * 0.3)) if z["anim"] and ed.get("out", "blur") == "blur" else 0
        big = S * 100

        def kf(when, v, bez):
            ip = "<interpolation><name>bezier</name></interpolation>" if bez else ""
            return f"<keyframe><when>{when}</when><value>{v:.3f}</value>{ip}</keyframe>"
        keys = ""
        if kin > 1:
            # entrata veloce; poi il tratto tenuto è lineare (piatto): una curva automatica tra due
            # valori uguali ondeggia, e FilmCraft lo prende come movimento (motion blur a ogni fotogramma)
            keys += kf(0, 100, False) + kf(kin, big, kout <= 1)
        if kout > 1:
            # uscita che parte piano e accelera: bezier -> lineare
            keys += kf(d - kout, big, True) + kf(d, 100, False)
        sc = lambda pid, nm: (f"<parameter><parameterid>{pid}</parameterid><name>{nm}</name><valuemin>0</valuemin>"
                              f"<valuemax>10000</valuemax><value>{big:.3f}</value>{keys}</parameter>")
        pt = lambda pid, nm: (f"<parameter><parameterid>{pid}</parameterid><name>{nm}</name>"
                              f"<value><horiz>{fxp:.2f}</horiz><vert>{fyp:.2f}</vert></value></parameter>")
        return ("<filter><effect><name>Transform</name><effectid>transform</effectid><effectcategory>Distort</effectcategory>"
                "<effecttype>filter</effecttype><mediatype>video</mediatype>"
                + pt("anchor", "Anchor Point") + pt("position", "Position")
                + "<parameter><parameterid>uniform_scale</parameterid><name>Uniform Scale</name><value>TRUE</value></parameter>"
                + sc("scale_height", "Scale Height") + sc("scale_width", "Scale Width")
                + "<parameter><parameterid>shutter_override</parameterid><name>Use Composition's Shutter Angle</name><value>TRUE</value></parameter>"
                + "<parameter><parameterid>shutter_angle</parameterid><name>Shutter Angle</name><value>360</value></parameter>"
                + "</effect></filter>")

    defined = set()

    def file_el(fid, path, nm, frames, audio=True):
        if fid in defined:
            return f'<file id="{fid}"/>'
        defined.add(fid)
        aud = (f"<audio><samplecharacteristics><depth>16</depth><samplerate>{info['sr']}</samplerate>"
               f"</samplecharacteristics><channelcount>{info['ch']}</channelcount></audio>") if audio else ""
        return (f'<file id="{fid}"><name>{escape(nm)}</name><pathurl>{escape(path_url(path))}</pathurl>{rate}'
                f"<duration>{frames}</duration><timecode>{rate}<string>00:00:00:00</string><frame>0</frame>"
                f"<displayformat>NDF</displayformat></timecode><media><video><samplecharacteristics>{rate}"
                f"<width>{W}</width><height>{H}</height><anamorphic>FALSE</anamorphic>"
                f"<pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>"
                f"</samplecharacteristics></video>{aud}</media></file>")

    def motion(lv):
        x0, y0, w, h, s = view(info, cam, lv, ed["zoom"], ed.get("full", 0.93))
        ax = W / 2 + (W / 2 - (x0 + w / 2)) * s
        ay = H / 2 + (H / 2 - (y0 + h / 2)) * s
        return ("<filter><effect><name>Basic Motion</name><effectid>basic</effectid><effectcategory>motion</effectcategory>"
                "<effecttype>motion</effecttype><mediatype>video</mediatype>"
                f"<parameter><parameterid>scale</parameterid><name>Scale</name><valuemin>0</valuemin><valuemax>1000</valuemax>"
                f"<value>{s * 100:.3f}</value></parameter><parameter><parameterid>center</parameterid><name>Center</name>"
                f"<value><horiz>{(ax - W / 2) / W:.6f}</horiz><vert>{(ay - H / 2) / H:.6f}</vert></value></parameter>"
                "</effect></filter>")

    # audio: pezzi di A1 per ogni clip di V1, con i buchi sulle parolacce (il suono va su A2)
    cens = [c for c in (ed.get("censor") or []) if c.get("on", True)]
    has_audio = info.get("has_audio", True)
    apieces, beeps, vlinks = [], [], []
    for k, (st, i0, i1, a, b) in enumerate(keeps):
        mine = []
        if has_audio:
            holes = sorted((max(F(c["s"]), i0), min(F(c["e"]), i1)) for c in cens if F(c["e"]) > i0 and F(c["s"]) < i1)
            cur = i0
            for h0, h1 in holes:
                if h0 > cur:
                    mine.append(len(apieces)); apieces.append((st + cur - i0, cur, h0, k))
                if h1 > h0:
                    beeps.append((st + h0 - i0, h1 - h0))
                cur = max(cur, h1)
            if i1 > cur:
                mine.append(len(apieces)); apieces.append((st + cur - i0, cur, i1, k))
        vlinks.append(mine)

    def link(cid, media, track, idx):
        return (f"<link><linkclipref>{cid}</linkclipref><mediatype>{media}</mediatype>"
                f"<trackindex>{track}</trackindex><clipindex>{idx + 1}</clipindex></link>")

    # swoosh sugli zoom che entrano animati
    swooshes = []
    if ed.get("zoom_sfx", False):  # swoosh sugli zoom: spenti di base
        from . import sfx as _sfx
        starts = [z["start"] for z in adj if z.get("anim")] if flavor == "filmcraft" else [s0 for s0, s1, kind, a, b in fxclips if kind == "in"]
        for k, st in enumerate(starts):
            f = _sfx.pick("swoosh" if k % 3 else "transition", k)
            if f:
                swooshes.append((max(0, st - F(0.08)), f))
    sfiles = {}
    for _, f in swooshes:
        if f not in sfiles:
            from . import sfx as _sfx
            sfiles[f] = (f"sfx{len(sfiles)}", max(1, F(_sfx.duration(f))))

    def sfx_def(f):
        fid, d = sfiles[f]
        return (f'<file id="{fid}"><name>{escape(os.path.basename(f))}</name><pathurl>{escape(path_url(f))}</pathurl>{rate}'
                f"<duration>{d}</duration><media><audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate>"
                f"</samplecharacteristics><channelcount>2</channelcount></audio></media></file>")

    labels = {1: "ZOOM CAM", 2: "CAM PIENA"}
    x = ['<?xml version="1.0" encoding="UTF-8"?>', "<!DOCTYPE xmeml>", '<xmeml version="4">']
    if folder:
        # tutto dentro una cartella del progetto: i file come master clip, poi la sequenza
        x.append(f"<bin><name>{escape(folder)}</name><children>")
        x.append(f'<clip id="mc_src"><name>{escape(src_name)}</name><duration>{src_frames}</duration>{rate}'
                 f'<media><video><track><clipitem id="mci_src"><name>{escape(src_name)}</name>'
                 + file_el("src", src, src_name, src_frames) + "</clipitem></track></video></media></clip>")
        for f, (fid, d) in sfiles.items():
            x.append(f'<clip id="mc_{fid}"><name>{escape(os.path.basename(f))}</name><duration>{d}</duration>{rate}<media><audio><track>'
                     f'<clipitem id="mci_{fid}"><name>{escape(os.path.basename(f))}</name>' + sfx_def(f) + "</clipitem></track></audio></media></clip>")
        if beeps and bip:
            x.append(f'<clip id="mc_bip"><name>censura.wav</name><duration>{F(3.0)}</duration>{rate}<media><audio><track>'
                     f'<clipitem id="mci_bip"><name>censura.wav</name><file id="bip"><name>censura.wav</name>'
                     f"<pathurl>{escape(path_url(bip))}</pathurl>{rate}<duration>{F(3.0)}</duration><media><audio>"
                     "<samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>"
                     "<channelcount>2</channelcount></audio></media></file></clipitem></track></audio></media></clip>")
    x += [f"<sequence><name>{escape(name)}</name>{rate}<duration>{total}</duration>"
         f"<timecode>{rate}<string>00:00:00:00</string><frame>0</frame><displayformat>NDF</displayformat></timecode>"
         f"<media><video><format><samplecharacteristics>{rate}<width>{W}</width><height>{H}</height>"
         "<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio><fielddominance>none</fielddominance>"
         "</samplecharacteristics></format><track>"]
    for k, (st, i0, i1, a, b) in enumerate(keeps):
        links = link(f"v{k}", "video", 1, k) + "".join(link(f"a{j}", "audio", 1, j) for j in vlinks[k])
        x.append(f'<clipitem id="v{k}"><name>{escape(src_name)}</name><enabled>TRUE</enabled>'
                 f"<duration>{src_frames}</duration>{rate}<start>{st}</start><end>{st + i1 - i0}</end>"
                 f"<in>{i0}</in><out>{i1}</out>" + file_el("src", src, src_name, src_frames) + links + "</clipitem>")
    x.append("</track>")
    for r in range(len(rows) if flavor == "filmcraft" else 0):
        x.append("<track>")
        for k, z in enumerate(adj):
            if z["row"] != r:
                continue
            d = z["end"] - z["start"]
            x.append(f'<generatoritem id="j{k}"><name>{labels.get(z["lv"], "ZOOM")}</name><enabled>TRUE</enabled>'
                     f"<duration>{max(total, d) + 1}</duration>{rate}<start>{z['start']}</start><end>{z['end']}</end>"
                     f"<in>0</in><out>{d}</out><effect><name>Livello di regolazione</name><effectid>filmcraft:jarvis.adjustment</effectid>"
                     "<effectcategory>Matte</effectcategory><effecttype>generator</effecttype><mediatype>video</mediatype></effect>"
                     + transform(z) + "</generatoritem>")
        x.append("</track>")
    if zclips:
        x.append("<track>")
    for k, z in enumerate(zclips):
        x.append(f'<clipitem id="z{k}"><name>{labels.get(z["lv"], "ZOOM")}</name><enabled>TRUE</enabled>'
                 f"<duration>{src_frames}</duration>{rate}<start>{z['start']}</start><end>{z['end']}</end>"
                 f"<in>{z['in']}</in><out>{z['out']}</out>" + file_el("src", src, src_name, src_frames) + motion(z["lv"]) + "</clipitem>")
    if zclips:
        x.append("</track>")
    if fx and fxclips:
        x.append("<track>")
        for k, (s0, s1, kind, a, b) in enumerate(fxclips):
            fp = fx.get((round(a, 3), round(b, 3)))
            if not fp:
                continue
            d = s1 - s0
            x.append(f'<clipitem id="fx{k}"><name>{"ZOOM IN" if kind == "in" else "ZOOM OUT"} (motion blur)</name>'
                     f"<enabled>TRUE</enabled><duration>{d}</duration>{rate}<start>{s0}</start><end>{s1}</end>"
                     f"<in>0</in><out>{d}</out>" + file_el(f"fx{k}", fp, os.path.basename(fp), d, audio=False) + "</clipitem>")
        x.append("</track>")
    x.append("</video><audio>")
    if has_audio:
        x.append('<track premiereTrackType="Stereo">' if info.get("ch", 2) >= 2 else "<track>")
        for j, (st, i0, i1, k) in enumerate(apieces):
            links = link(f"v{k}", "video", 1, k) + "".join(link(f"a{m}", "audio", 1, m) for m in vlinks[k])
            x.append(f'<clipitem id="a{j}"><name>{escape(src_name)}</name><enabled>TRUE</enabled>'
                     f"<duration>{src_frames}</duration>{rate}<start>{st}</start><end>{st + i1 - i0}</end>"
                     f'<in>{i0}</in><out>{i1}</out><file id="src"/><sourcetrack><mediatype>audio</mediatype>'
                     f"<trackindex>1</trackindex></sourcetrack>{links}</clipitem>")
        x.append("</track>")
    if beeps and bip:
        bfr = F(3.0)
        x.append("<track>")
        for k, (st, ln) in enumerate(beeps):
            ln = max(1, min(ln, bfr))
            fe = (f'<file id="bip"><name>censura.wav</name><pathurl>{escape(path_url(bip))}</pathurl>{rate}<duration>{bfr}</duration>'
                  f"<media><audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics>"
                  f"<channelcount>2</channelcount></audio></media></file>") if (k == 0 and not folder) else '<file id="bip"/>'
            x.append(f'<clipitem id="bp{k}"><name>CENSURA</name><enabled>TRUE</enabled><duration>{bfr}</duration>{rate}'
                     f"<start>{st}</start><end>{st + ln}</end><in>0</in><out>{ln}</out>{fe}"
                     "<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>")
        x.append("</track>")
    if swooshes:
        x.append("<track>")
        used = set()
        for k, (st, f) in enumerate(swooshes):
            fid, ln = sfiles[f]
            fe = f'<file id="{fid}"/>' if (folder or fid in used) else sfx_def(f)
            used.add(fid)
            x.append(f'<clipitem id="sw{k}"><name>{escape(os.path.basename(f))}</name><enabled>TRUE</enabled><duration>{ln}</duration>{rate}'
                     f"<start>{st}</start><end>{st + ln}</end><in>0</in><out>{ln}</out>{fe}"
                     "<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack></clipitem>")
        x.append("</track>")
    x.append("</audio></media></sequence>")
    if folder:
        x.append("</children></bin>")
    x.append("</xmeml>")
    with open(out_xml, "w", encoding="utf-8") as f:
        f.write("".join(x))
    return out_xml
