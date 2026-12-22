"""
Lokales Dashboard fuer das Supercell-Freebies-Skript.

Start:  pythonw dashboard.py   (oeffnet http://127.0.0.1:8765 im Browser)
Der Server laeuft nur auf diesem PC und beendet sich von selbst,
wenn die Seite 10 Minuten nicht mehr offen war.
"""

import json
import os
from datetime import datetime, timedelta
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ORDNER = Path(__file__).resolve().parent
SKRIPT = ORDNER / "freebies.py"
VERLAUF = ORDNER / "history.json"
STATUS = ORDNER / "status.json"
PORT = 8765
STORE_URL = "https://store.supercell.com/de"
EINSTELLUNGEN = ORDNER / "settings.json"
SPRACHDATEI = ORDNER / "lang.json"          # Uebersetzungen der Oberflaeche
# Sprachen der Oberflaeche (Teilmenge der Store-Sprachen); der Store wird in derselben Sprache geoeffnet
UI_SPRACHEN = ["de", "en", "es", "fr", "it", "pt", "tr", "ru", "ja"]
STORE_LOGO = ORDNER / "images" / "store_logo.svg"
FAVICON = ORDNER / "images" / "favicon.png"
LEERLAUF_MINUTEN = 10
letzter_zugriff = time.time()


_zuletzt_gelesen = {}


def lesen_json(pfad, standard):
    """Liest eine JSON-Datei. Ist sie gerade gesperrt (Windows, Skript schreibt), gilt der letzte gute Stand."""
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
        _zuletzt_gelesen[str(pfad)] = daten
        return daten
    except FileNotFoundError:
        return standard
    except Exception:
        return _zuletzt_gelesen.get(str(pfad), standard)


_aufgabe_cache = {"zeit": 0, "wert": None}


def aufgabe_info():
    # schtasks nur alle 2 Minuten abfragen (spart Prozessstarts)
    if _aufgabe_cache["wert"] is not None and time.time() - _aufgabe_cache["zeit"] < 120:
        return _aufgabe_cache["wert"]
    _aufgabe_cache["wert"] = _aufgabe_abfragen()
    _aufgabe_cache["zeit"] = time.time()
    return _aufgabe_cache["wert"]


def _aufgabe_abfragen():
    try:
        r = subprocess.run(["schtasks", "/query", "/tn", "Supercell Freebies"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=10)
        return {"vorhanden": r.returncode == 0}
    except Exception:
        return {"vorhanden": False}


def account_liste():
    ids = []
    p = ORDNER / "profiles"
    if p.exists():
        ids += sorted(d.name for d in p.iterdir() if d.is_dir())
    konten = lesen_json(ORDNER / "accounts.json", {})
    rang = {pid: n for n, pid in enumerate(lesen_json(ORDNER / "order.json", []))}
    ids.sort(key=lambda i: rang.get(i, len(rang)))
    return [{"id": i, **konten.get(i, {})} for i in ids]


def profil_pfad(pid):
    return ORDNER / "profiles" / pid


def json_body(handler):
    try:
        laenge = int(handler.headers.get("Content-Length", 0))
        return json.loads(handler.rfile.read(laenge) or b"{}")
    except Exception:
        return {}


def speichern(pfad, daten):
    tmp = pfad.with_suffix(".tmp")
    tmp.write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(pfad)


def daten():
    auto = lesen_json(ORDNER / "automation.json", {})
    return {
        "verlauf": lesen_json(VERLAUF, []),
        "status": lesen_json(STATUS, {"laeuft": False}),
        "aufgabe": aufgabe_info(),
        "accounts": account_liste(),
        "spiele": lesen_json(ORDNER / "games.json", {}),
        "bilder_index": lesen_json(ORDNER / "image_index.json", {}),
        "tagesgeschenke": lesen_json(ORDNER / "daily_gifts.json", {}),
        "codes": lesen_json(ORDNER / "codes.json", [])[-8:],
        "automatik": auto.get("aktiv", True),
        "pausiert": auto.get("aus", []),
        "anmeldung": (ORDNER / "pending").exists() and any((ORDNER / "pending").iterdir()),
        "login": login_status(),
        "sprache": lesen_json(EINSTELLUNGEN, {}).get("sprache", ""),
    }


def lauf_abbrechen():
    """Beendet den laufenden freebies.py-Prozess samt seinem Chrome. Bereits eingesammelte Accounts
    bleiben gespeichert; der Rest wird beim naechsten Lauf nachgeholt."""
    st = lesen_json(STATUS, {})
    pid = st.get("pid")
    if not st.get("laeuft") or not isinstance(pid, int):
        return False
    try:
        if os.name == "nt":
            # nur beenden, wenn hinter der PID wirklich ein Python-Prozess steckt
            info = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                                  text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.lower()
            if "python" in info:
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.kill(pid, 15)
    except Exception:
        pass
    jetzt = datetime.now().isoformat(timespec="seconds")
    speichern(STATUS, {"laeuft": False, "ende": jetzt, "abgebrochen": True})
    try:
        with (ORDNER / "freebies.log").open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  Lauf im Dashboard abgebrochen\n")
    except Exception:
        pass
    return True


def skript_starten(*args):
    pyw = Path(sys.executable).with_name("pythonw.exe")
    exe = str(pyw if pyw.exists() else sys.executable)
    subprocess.Popen([exe, str(SKRIPT), *args], cwd=str(ORDNER),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def senden(self, code, body, typ="application/json; charset=utf-8"):
        daten_bytes = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(daten_bytes)))
        self.end_headers()
        self.wfile.write(daten_bytes)

    def do_GET(self):
        global letzter_zugriff
        letzter_zugriff = time.time()
        if self.path == "/":
            self.senden(200, seite_bauen(), "text/html; charset=utf-8")
        elif self.path == "/api/daten":
            self.senden(200, json.dumps(daten(), ensure_ascii=False))
        elif self.path.startswith("/images/"):
            datei = self.path[len("/images/"):].split("?")[0]
            pfad = ORDNER / "images" / datei
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", datei) or not pfad.is_file():
                self.senden(404, "{}")
                return
            typ = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
                   ".gif": "image/gif", ".avif": "image/avif", ".svg": "image/svg+xml"}.get(pfad.suffix.lower(), "application/octet-stream")
            inhalt = pfad.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", typ)
            self.send_header("Content-Length", str(len(inhalt)))
            self.send_header("Cache-Control", "max-age=604800")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(inhalt)
        else:
            self.senden(404, "{}")

    def do_POST(self):
        global letzter_zugriff
        letzter_zugriff = time.time()
        # Nur Anfragen von der eigenen Seite annehmen
        herkunft = self.headers.get("Origin", "")
        if herkunft and herkunft != f"http://127.0.0.1:{PORT}":
            self.senden(403, "{}")
            return
        if self.path == "/api/jetzt":
            if lesen_json(STATUS, {}).get("laeuft"):
                self.senden(409, json.dumps({"meldung": "Laeuft bereits"}))
                return
            pid = str(json_body(self).get("id", ""))
            if pid and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) and profil_pfad(pid).is_dir():
                skript_starten("--force", "--nur", pid)
            else:
                skript_starten("--force")
            self.senden(200, json.dumps({"meldung": "Lauf gestartet"}))
        elif self.path == "/api/konto/entfernen":
            pid = str(json_body(self).get("id", ""))
            pfad = profil_pfad(pid)
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) or not pfad.is_dir():
                self.senden(400, json.dumps({"meldung": "Account nicht gefunden"}))
                return
            if lesen_json(STATUS, {}).get("laeuft"):
                self.senden(409, json.dumps({"meldung": "Gerade laeuft ein Lauf. Bitte danach erneut versuchen."}))
                return
            try:
                shutil.rmtree(pfad)
            except Exception:
                self.senden(500, json.dumps({"meldung": "Profil konnte nicht geloescht werden. Ist noch ein Chrome-Fenster dieses Accounts offen?"}))
                return
            konten = lesen_json(ORDNER / "accounts.json", {})
            konten.pop(pid, None)
            speichern(ORDNER / "accounts.json", konten)
            speichern(ORDNER / "order.json", [i for i in lesen_json(ORDNER / "order.json", []) if i != pid])
            self.senden(200, json.dumps({"meldung": "Account entfernt"}))
        elif self.path == "/api/automatik":
            # Zwei unabhaengige Einstellungen: der grosse Schalter (aktiv) und die einzeln pausierten Accounts (aus)
            body = json_body(self)
            auto = lesen_json(ORDNER / "automation.json", {})
            auto.setdefault("aktiv", True)
            aus = set(auto.get("aus", []))
            if body.get("id"):
                (aus.discard if body.get("aktiv", True) else aus.add)(str(body["id"]))
            else:
                auto["aktiv"] = bool(body.get("aktiv", True))
            auto["aus"] = sorted(aus)
            speichern(ORDNER / "automation.json", auto)
            self.senden(200, json.dumps(auto))
        elif self.path == "/api/konto/aktualisieren":
            pid = str(json_body(self).get("id", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) or not profil_pfad(pid).is_dir():
                self.senden(400, json.dumps({"meldung": "Account nicht gefunden"}))
                return
            if lesen_json(STATUS, {}).get("laeuft"):
                self.senden(409, json.dumps({"meldung": "Gerade laeuft ein Lauf. Bitte danach erneut versuchen."}))
                return
            skript_starten("--nur-konto", pid)
            self.senden(200, json.dumps({"meldung": "Wird aktualisiert"}))
        elif self.path == "/api/konto/reihenfolge":
            ids = json_body(self).get("ids", [])
            if not isinstance(ids, list) or not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,40}", i) for i in ids):
                self.senden(400, json.dumps({"meldung": "Ungueltig"}))
                return
            speichern(ORDNER / "order.json", ids)
            self.senden(200, json.dumps({"meldung": "OK"}))
        elif self.path == "/api/code":
            body = json_body(self)
            code = str(body.get("code", "")).strip().upper()
            spiel = str(body.get("spiel", ""))
            ids = [str(i) for i in body.get("ids", []) if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", str(i))]
            if not re.fullmatch(r"[A-Z0-9]{12}", code) or not re.fullmatch(r"[a-z0-9-]{1,40}", spiel) or not ids:
                self.senden(400, json.dumps({"meldung": "Bitte Code, Spiel und mindestens einen Account angeben."}))
                return
            if lesen_json(STATUS, {}).get("laeuft"):
                self.senden(409, json.dumps({"meldung": "Gerade wird eingesammelt. Bitte danach erneut versuchen."}))
                return
            skript_starten("--code", spiel, code, "--ids", ",".join(ids))
            self.senden(200, "{}")
        elif self.path == "/api/abbrechen":
            ok = lauf_abbrechen()
            self.senden(200 if ok else 409, json.dumps({"meldung": "" if ok else "Kein laufender Vorgang gefunden"}))
        elif self.path == "/api/codes-pruefen":
            if lesen_json(STATUS, {}).get("laeuft"):
                self.senden(409, json.dumps({"meldung": "Gerade laeuft schon etwas. Bitte danach erneut versuchen."}))
                return
            skript_starten("--codes-pruefen")
            self.senden(200, "{}")
        elif self.path == "/api/store":
            body = json_body(self)
            pid, spiel = str(body.get("id", "")), str(body.get("spiel", ""))
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) or not re.fullmatch(r"[a-z0-9-]{1,40}", spiel):
                self.senden(400, json.dumps({"meldung": "Ungueltig"}))
                return
            if lesen_json(STATUS, {}).get("laeuft"):
                self.senden(409, json.dumps({"meldung": "Gerade wird eingesammelt. Bitte danach erneut versuchen."}))
                return
            skript_starten("--store", pid, spiel)
            self.senden(200, "{}")
        elif self.path == "/api/sprache":
            sprache = str(json_body(self).get("sprache", ""))
            if sprache not in UI_SPRACHEN:
                self.senden(400, json.dumps({"meldung": "Ungueltig"}))
                return
            einst = lesen_json(EINSTELLUNGEN, {})
            einst["sprache"] = sprache
            speichern(EINSTELLUNGEN, einst)
            self.senden(200, json.dumps(einst))
        elif self.path == "/api/login":
            pid = str(json_body(self).get("id", ""))
            if pid and not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid):
                self.senden(400, json.dumps({"meldung": "Ungueltige Profil-ID"}))
                return
            skript_starten("--login", pid) if pid else skript_starten("--login")
            self.senden(200, json.dumps({"meldung": ""}))
        else:
            self.senden(404, "{}")


def seite_bauen():
    """HTML mit eingebetteten Uebersetzungen und der gespeicherten Sprache (kein zusaetzlicher Abruf noetig)."""
    texte = lesen_json(SPRACHDATEI, {})
    sprache = lesen_json(EINSTELLUNGEN, {}).get("sprache", "")
    einbettung = json.dumps({"texte": texte, "sprache": sprache, "sprachen": UI_SPRACHEN}, ensure_ascii=False).replace("</", "<\\/")
    return HTML.replace("/*I18N*/null", einbettung)


def login_status():
    """Laufende Neuanmeldung eines vorhandenen Accounts (von freebies.py geschrieben), sonst None."""
    d = lesen_json(ORDNER / "login.json", None)
    try:
        if d and datetime.now() - datetime.fromisoformat(d["seit"]) < timedelta(minutes=35):
            return d
    except Exception:
        pass
    return None


def marke_laden():
    """Holt Logo und Tab-Symbol bei jedem Dashboard-Start frisch von der Store-Startseite.
    Keine festen Bildadressen: die Adressen werden aus der Seite gelesen. Klappt es nicht,
    bleibt der zuletzt geladene Stand (oder der Text "Supercell Freebies")."""
    import urllib.request
    from urllib.parse import urljoin

    def holen(url, grenze):
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read(grenze)

    try:
        html = holen(STORE_URL, 3_000_000).decode("utf-8", "replace")
    except Exception:
        return
    # Logo: das Bild, das auf die Startseite verlinkt ("Supercell Store - Startseite"), sonst eine SVG mit "store_logo" im Namen
    m = re.search(r'<img[^>]*src="([^"]+\.svg)"[^>]*alt="Supercell Store[^"]*"', html) or \
        re.search(r'"([^"]*store_logo[^"]*\.svg)"', html)
    if m:
        try:
            daten = holen(urljoin(STORE_URL, m.group(1)), 500_000)
            if b"<svg" in daten[:2000]:
                STORE_LOGO.parent.mkdir(exist_ok=True)
                STORE_LOGO.write_bytes(daten)
        except Exception:
            pass
    # Tab-Symbol: das groesste PNG-Icon aus den <link rel="icon">-Angaben
    icons = []
    for tag in re.findall(r'<link[^>]*rel="[^"]*icon[^"]*"[^>]*>', html):
        href = re.search(r'href="([^"]+)"', tag)
        groesse = re.search(r'sizes="(\d+)x\d+"', tag)
        if href and ".png" in href.group(1):
            icons.append((int(groesse.group(1)) if groesse else 0, href.group(1)))
    if icons:
        try:
            daten = holen(urljoin(STORE_URL, max(icons)[1]), 500_000)
            if daten[:8] == b"\x89PNG\r\n\x1a\n":
                FAVICON.parent.mkdir(exist_ok=True)
                FAVICON.write_bytes(daten)
        except Exception:
            pass


def leerlauf_waechter(server):
    while True:
        time.sleep(30)
        if time.time() - letzter_zugriff > LEERLAUF_MINUTEN * 60:
            server.shutdown()
            return


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        except Exception:
            pass
    url = f"http://127.0.0.1:{PORT}"
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", PORT)) == 0:  # laeuft schon
            if "--dauerhaft" not in sys.argv:
                webbrowser.open(url)
            return
    threading.Thread(target=marke_laden, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    if "--dauerhaft" in sys.argv:
        # Im Hintergrund dauerhaft laufen (fuer Autostart), kein Browser oeffnen
        server.serve_forever()
        return
    threading.Thread(target=leerlauf_waechter, args=(server,), daemon=True).start()
    webbrowser.open(url)
    server.serve_forever()


HTML = r"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Supercell Freebies</title>
<link rel="icon" type="image/png" href="/images/favicon.png">
<style>
:root{
  --bg:#0a0c11;--panel:#11141b;--panel2:#171b24;--hover:#1c212c;--line:#1d222d;
  --text:#eef0f4;--muted:#8a90a0;--faint:#5a6070;
  --ok:#34d399;--warn:#fbbf24;--bad:#f87171;--accent:#6d8bff;--r:16px;
}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:15px/1.5 "Segoe UI Variable","Segoe UI",system-ui,sans-serif;-webkit-font-smoothing:antialiased;overflow:hidden}
button{font:inherit;cursor:pointer;border:0;border-radius:10px;padding:9px 16px;font-weight:600;color:var(--text);background:var(--panel2);transition:background .15s,opacity .15s}
button:hover{background:var(--hover)}
button.sekundaer{background:#1c2235;color:#c9d2f5;box-shadow:inset 0 0 0 1px #2c3553}
button.sekundaer:hover{background:#232a42;color:#fff}
button.primaer{background:var(--accent);color:#fff}button.primaer:hover{background:#5a79f0}
button.gefahr{background:#2a1416;color:var(--bad)}button.gefahr:hover{background:#3a1a1d}
button:disabled{opacity:.45;cursor:default}
.app{height:100vh;display:grid;grid-template-rows:auto 1fr;gap:20px;padding:24px 32px;max-width:1600px;margin:0 auto}

/* Kopf */
.kopf{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:12px}
.kopfknoepfe{display:flex;justify-content:flex-end;align-items:center;gap:12px}
/* Sprachwahl oben rechts */
.sprknopf{display:flex;align-items:center;gap:8px;height:40px;padding:0 12px 0 14px;border-radius:99px;background:var(--panel);color:var(--muted);font-size:13.5px;font-weight:600;transition:background .15s,color .15s}
.sprknopf:hover,.sprknopf.an{background:#1d2232;color:var(--text)}
.sprknopf svg{width:17px;height:17px;flex:none}
.sprknopf .pfeil{width:14px;height:14px;opacity:.7;transition:transform .15s}
.sprknopf.an .pfeil{transform:rotate(180deg)}
.sprpop{position:fixed;z-index:60;width:210px;max-height:min(70vh,520px);overflow-y:auto;padding:6px;border-radius:14px;background:var(--panel);border:1px solid #ffffff14;box-shadow:0 18px 50px -12px #000c}
.sprpop:not([hidden]){animation:aufpoppen .18s cubic-bezier(.2,.9,.3,1.1);transform-origin:top right}
.sprpop button{display:flex;align-items:center;justify-content:space-between;width:100%;padding:9px 12px;border-radius:9px;background:none;color:var(--text);font-size:14px;font-weight:500;text-align:left}
.sprpop button:hover{background:#ffffff0c}
.sprpop button.an{background:#18203a;color:#fff}
.flagge{width:22px;height:15px;border-radius:3px;flex:none;display:block;box-shadow:0 0 0 1px #ffffff1f}
.sprknopf .fslot{display:flex}
.sprknopf svg.flagge{width:22px;height:15px}
.sprname{display:flex;align-items:center;gap:10px}
.sprbox{width:min(460px,100%)}
.sprinfo p{margin:8px 0 0;color:var(--muted);font-size:13.5px;line-height:1.5}
.sprinfokopf{display:flex;align-items:center;gap:10px;font-size:16px}
.sprinfo.zweit{margin-top:16px;padding-top:14px;border-top:1px solid var(--line)}
.sprinfo.zweit .sprinfokopf{font-size:13.5px;color:var(--muted)}
.sprinfo.zweit p{font-size:12.5px;color:var(--faint)}
#spr-inhalt .cfuss{margin-top:20px}
.sprpop button em{font-style:normal;font-size:11.5px;color:var(--faint);text-transform:uppercase;letter-spacing:.04em}
.aktionen{display:flex;flex-direction:column;gap:8px;padding:12px}
.aktionen button{display:flex;align-items:center;justify-content:center;gap:9px;white-space:nowrap;min-width:0}
.aktionen button span{overflow:hidden;text-overflow:ellipsis}
/* laufender Vorgang: Button wird rot zum Abbrechen */
.aktionen button.abbruch{background:#3a1820;color:#ff8a8a;box-shadow:inset 0 0 0 1px #ff6b6b55}
.aktionen button.abbruch:hover:not(:disabled){background:#4a1d27;color:#ffb3b3}
.aktionen button.abbruch .ico{display:none}
.aktionen button.abbruch .dreh.lauf-ico{display:block;width:16px;height:16px;border-top-color:#ff8a8a}
.aktionen .ico{width:18px;height:18px;flex:none}
.aktionen button.primaer{box-shadow:0 6px 18px -8px #6d8bffaa}
.codeknopf{padding:11px 14px;font-size:14px}
.mitkreis{display:inline-flex;align-items:center;gap:8px}
.mitkreis .dreh.mini{width:13px;height:13px}
.aktionen button .dreh.lauf-ico{display:none}
.aktreihe{display:flex;gap:8px}
.aktreihe>button{flex:1 1 0;padding:11px 12px;font-size:14px}
@keyframes dreh{to{transform:rotate(360deg)}}
.titel{font-size:19px;font-weight:700;letter-spacing:-.01em;display:flex;flex-direction:column;gap:6px}
.marke{display:flex;align-items:center;gap:12px}
.marke img{height:52px;width:auto;display:block}
.marke span{font-size:20px;font-weight:600;color:var(--muted);padding-left:12px;border-left:1px solid #2a2f3c;line-height:22px}
.marke img+span{}
.marke:not(:has(img)) span{font-size:22px;color:var(--text);padding-left:0;border-left:0}
.status{display:flex;align-items:center;gap:7px;color:var(--muted);font-size:12px;font-weight:500}
.app{transition:opacity .26s ease,filter .26s ease,transform .26s ease}
.mitte{position:relative;display:flex;align-items:center;justify-content:center}
.hinweis{position:absolute;right:calc(100% + 10px);font-size:13px;font-weight:600;padding:8px 14px;border-radius:99px;white-space:nowrap}
.hinweis.warn{color:#f0b86a;background:#3a2c17}
.hinweis.bad{color:#ff8a8a;background:#3a1a1e}
.statuszeile{display:flex;align-items:center;gap:12px;background:var(--panel);border-radius:99px;padding:10px 20px 10px 12px;cursor:pointer;user-select:none;min-width:230px}
.statuszeile:hover{background:var(--hover)}
.statuszeile .status{font-size:15px;font-weight:500;white-space:nowrap}
.schalter.gesperrt{opacity:.3;pointer-events:none}
.eintrag.pausiert .avatar{opacity:.4;filter:grayscale(1)}
.eintrag.pausiert .n b{color:var(--muted)}
/* Fortschritt beim Einsammeln */
/* Laufender Account: ruhiger Rahmen, weich atmender Schein und ein langsamer Lichtstreifen.
   Nur opacity/transform werden animiert (fluessig, GPU). Die Phase haengt an der Uhrzeit (--ph),
   damit ein Neuzeichnen der Liste die Animation nicht neu startet. */
.eintrag.sammelt{position:relative;overflow:hidden;flex-shrink:0;box-shadow:inset 0 0 0 1.5px #3dd68c73}
.eintrag.sammelt::before{content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none;
  box-shadow:inset 0 0 0 1.5px #3dd68cd9,inset 0 0 22px #3dd68c1f;opacity:0;
  animation:atmen 2.4s ease-in-out infinite;animation-delay:var(--ph1,0s)}
.eintrag.sammelt::after{content:"";position:absolute;top:0;bottom:0;left:0;width:60%;pointer-events:none;
  background:linear-gradient(100deg,transparent,#3dd68c1c 50%,transparent);transform:translateX(-100%);
  animation:glanz 2.8s cubic-bezier(.45,0,.55,1) infinite;animation-delay:var(--ph2,0s);will-change:transform}
.eintrag.sammelt .n span em{color:#7fe3b0}
.eintrag.lauf-wartet{opacity:.55}
.liste>.eintrag{flex-shrink:0}
.eintrag.lauf-fertig .haken{color:var(--ok);font-size:14px;font-weight:700}
.eintrag.sammelt:hover .zahn{opacity:0}
.dreh.mini{display:block;width:14px;height:14px;border-width:2px;border-top-color:var(--ok)}
@keyframes atmen{0%,100%{opacity:0}50%{opacity:1}}
@keyframes glanz{from{transform:translateX(-100%)}to{transform:translateX(270%)}}
.eintrag.wartet{cursor:default;opacity:.8}
.eintrag.wartet:hover{background:none}
.eintrag.wartet .n span{white-space:normal}
.dreh{width:18px;height:18px;border:2px solid #3a4254;border-top-color:var(--accent);border-radius:50%;animation:dreh 1s linear infinite}
.schalter.klein{width:34px;height:20px;margin-left:2px}
.schalter.klein span::after{width:14px;height:14px}
.schalter.klein input:checked+span::after{transform:translateX(14px)}
.schalter{position:relative;width:46px;height:26px;flex:none;cursor:pointer}
.schalter input{opacity:0;width:0;height:0;position:absolute}
.schalter span{position:absolute;inset:0;border-radius:99px;background:#2a2f3c;transition:background .2s}
.schalter span::after{content:"";position:absolute;left:3px;top:3px;width:20px;height:20px;border-radius:50%;background:#8a90a0;transition:transform .2s,background .2s}
.schalter input:checked+span{background:#1d5c44}
.schalter input:checked+span::after{transform:translateX(20px);background:var(--ok)}
.icon.zahl{font-size:17px;font-weight:700;font-variant-numeric:tabular-nums}

/* Raster */
.raster{display:grid;grid-template-columns:440px minmax(0,1fr);gap:20px;min-height:0}
.links{display:flex;flex-direction:column;gap:16px;min-height:0;overflow:hidden}
.links>.karte{flex:none}
.links>.karte.scrollt{flex:1 1 auto;min-height:150px;display:flex;flex-direction:column}
.karte.scrollt>.liste{overflow-y:auto;min-height:0;margin-right:-8px;padding-right:6px;scrollbar-gutter:stable}
@supports not selector(::-webkit-scrollbar){*{scrollbar-width:thin;scrollbar-color:#3a4152 transparent}}
::-webkit-scrollbar-button{display:none;width:0;height:0}
::-webkit-scrollbar{width:8px;height:8px}
::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:#3a4254;border-radius:99px;border:2px solid transparent;background-clip:padding-box}
::-webkit-scrollbar-thumb:hover{background:#465068;background-clip:padding-box}
::-webkit-scrollbar-corner{background:transparent}
.karte{background:var(--panel);border-radius:var(--r);padding:16px}
.ktitel{display:flex;align-items:center;justify-content:space-between;font-size:13px;font-weight:600;color:var(--muted);letter-spacing:.03em;margin:0 0 10px 2px}
.ktitel .plus{width:28px;height:28px;padding:0;border-radius:8px;font-size:18px;line-height:28px;font-weight:500;color:var(--muted);background:var(--panel2)}
.ktitel .plus:hover{color:var(--text);background:var(--hover)}
.ktitel button{padding:2px 8px;font-size:11px;font-weight:500;color:var(--muted);background:none}
.ktitel button:hover{color:var(--text);background:var(--hover)}

/* Status */
.karte.heute{background:linear-gradient(135deg,#151b2c,#11141b);padding:24px;position:relative;height:var(--kopfhoehe,100px);box-sizing:border-box;
  display:flex;flex-direction:column;justify-content:center}
.karte.heute .gross{font-size:26px;font-weight:700;display:flex;align-items:center;gap:12px;letter-spacing:-.01em}
.karte.heute .klein{color:var(--muted);font-size:14px;margin-top:8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.karte.heute .icon{width:38px;height:38px;border-radius:50%;display:grid;place-items:center;font-size:16px;flex:none}
.icon.ok{background:#123d2c;color:var(--ok)}.icon.warn{background:#3a2c0e;color:var(--warn)}.icon.info{background:#1a2550;color:var(--accent)}
/* Aktion (z. B. Anmelden) sitzt rechts in der Karte, damit die Karte immer gleich hoch bleibt */
.karte.heute .aktion{position:absolute;right:20px;top:50%;transform:translateY(-50%);display:flex;gap:8px}
.karte.heute .aktion button{padding:9px 16px;font-size:14px}
.karte.heute:has(.aktion) .gross,.heute:has(.aktion) .klein{padding-right:130px}

/* Listen (Spiele, Accounts) */
.liste{display:flex;flex-direction:column;gap:2px}
.eintrag{display:flex;align-items:center;gap:14px;padding:8px 10px;border-radius:11px;cursor:pointer;user-select:none;transition:background .12s,box-shadow .12s}
.eintrag:hover{background:var(--hover)}
.eintrag.gew{background:#18203a;box-shadow:inset 0 0 0 1.5px var(--accent)}
.eintrag .n{flex:1;min-width:0}
.eintrag .n b{display:block;font-weight:600;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.eintrag .n span{display:flex;align-items:center;gap:6px;color:var(--muted);font-size:13px}
/* Zahnrad erscheint beim Drueberfahren an der Stelle der Nummer, so wird nichts verdeckt oder gekuerzt */
.nrslot{width:22px;flex:none;display:grid;place-items:center}
.nrslot .nr{width:auto}
/* Zahnrad rechts in der Zeile, nur beim Drueberfahren sichtbar; Doppelklick auf die Zeile oeffnet ebenfalls */
.eintrag{position:relative}
#konten .eintrag .n{padding-right:30px}
.zahn{position:absolute;right:10px;top:50%;transform:translateY(-50%);background:none;padding:6px;border-radius:8px;color:var(--muted);font-size:17px;line-height:1;opacity:0;transition:opacity .12s}
.eintrag:hover .zahn{opacity:1}
.eintrag .n em.mail{font-style:normal;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.zahn:hover{color:var(--text);background:#262c3a}
.eintrag.zieh{opacity:.4}
.eintrag.drop-oben{box-shadow:inset 0 2px 0 var(--accent)}
.eintrag.drop-unten{box-shadow:inset 0 -2px 0 var(--accent)}
.eintrag[draggable=true]{cursor:grab}
.thumb.l{width:46px;height:46px;border-radius:12px}
.thumb.l img{padding:3px}
.eintrag.grau{opacity:.38;cursor:default}
.eintrag.grau:hover{background:none}
.eintrag.grau .thumb{filter:grayscale(1)}
.matrix th.grau,.matrix td.grau{opacity:.35}
.matrix th.grau .thumb{filter:grayscale(1)}
.matrix td.grau{background:repeating-linear-gradient(135deg,transparent 0 8px,#ffffff05 8px 16px)}
.eintrag.grau:hover{background:none}
.eintrag.grau .thumb{filter:grayscale(1)}
.matrix th.grau,.matrix td.grau{opacity:.35}
.matrix th.grau .thumb{filter:grayscale(1)}
.matrix td.grau{background:repeating-linear-gradient(135deg,transparent 0 8px,#ffffff05 8px 16px)}
.nr{width:20px;flex:none;text-align:center;font-size:12px;font-weight:700;color:var(--faint);font-variant-numeric:tabular-nums}
.eintrag.gew .nr{color:#9fb0ff}
.kt-links{display:flex;align-items:center;gap:10px}
.eintrag .n b .pause{display:inline-block;font-style:normal;margin-left:8px;padding:1px 8px;border-radius:99px;font-size:11px;font-weight:600;
  color:var(--muted);background:#232a3a;vertical-align:2px;line-height:1.5}
.autozeile{display:flex;align-items:center;justify-content:space-between;gap:16px}
.autozeile b{display:block;font-weight:600;font-size:14px}
.autozeile span{color:var(--muted);font-size:12.5px}
.avatar.bild{background:#1a1f2b;overflow:hidden}
/* Abgemeldete Accounts: gelbes Warnsymbol am Profilbild, Hinweis in Gelb */
.avwrap{position:relative;flex:none;line-height:0}
.avwarn{position:absolute;right:-3px;bottom:-3px;width:18px;height:18px;border-radius:50%;background:#f0b86a;color:#231a0b;
  font-size:12px;font-weight:800;line-height:18px;text-align:center;box-shadow:0 0 0 2.5px var(--panel)}
.eintrag.gew .avwarn{box-shadow:0 0 0 2.5px #1b2238}
.avwarn.pause{background:#3a4254;display:grid;place-items:center}
.avwarn.pause svg{width:10px;height:10px;fill:#c9d0de}
.avwarn.play{background:#1f6b4a;display:grid;place-items:center}
.avwarn.play svg{width:11px;height:11px;fill:#bff5da}
.avwarn.play.ruht{background:#3a4254}
.avwarn.play.ruht svg{fill:#8a93a6}
.avatar.bild img{width:100%;height:100%;object-fit:cover;pointer-events:none}
.avatar{width:46px;height:46px;border-radius:50%;display:grid;place-items:center;font-weight:700;font-size:13px;background:#1d2335;color:#9fb0ff;flex:none}

.thumb{width:44px;height:44px;border-radius:11px;background:var(--panel2);display:grid;place-items:center;overflow:hidden;flex:none;font-weight:700;color:var(--muted);font-size:12px}
.thumb img{width:100%;height:100%;object-fit:contain;padding:7px;filter:drop-shadow(0 2px 3px #0006)}
.thumb img.kante{-webkit-mask-image:linear-gradient(to bottom,transparent 0,#000 22%);mask-image:linear-gradient(to bottom,transparent 0,#000 22%)}
.thumb:has(img){overflow:visible;background:radial-gradient(circle at 50% 55%,#2c3347 0%,#1b1f2b 70%)}
/* Spiele-Logos sind fertige App-Icons: ohne Rand, Schatten oder Ausblendung, einfach abgerundet */
.thumb.logo,.thumb.logo:has(img){background:none;overflow:hidden}
.thumb.logo img{border-radius:inherit;padding:0;filter:none;-webkit-mask-image:none;mask-image:none;object-fit:cover}
.matrix th .thumb.m{width:40px;height:40px;border-radius:11px}
.thumb.s{width:38px;height:38px;border-radius:10px;background:#1f2430}
.thumb.m{width:32px;height:32px;border-radius:9px}
.thumb.m img,.thumb.s img{padding:5px}

/* Verlauf */
.rechts{display:flex;flex-direction:column;min-height:0;min-width:0}
.feed{background:var(--panel);border-radius:var(--r);overflow:hidden;flex:1;min-height:0;padding:0 8px 8px;display:flex;flex-direction:column}
.feed>.tagnav{flex:none}
.feedliste{flex:1;min-height:0;overflow-y:auto;overflow-x:hidden;margin-right:-4px;padding-right:4px}
/* Scrollleiste erst unterhalb der stehenden Spiel-Kopfzeile */
.feedliste::-webkit-scrollbar-track{margin-top:var(--kopfh,0px);margin-bottom:6px}
.tagnav{display:flex;align-items:center;gap:8px;padding:14px 8px 12px;border-bottom:1px solid var(--line)}
/* Tagesstreifen: fest die letzten 7 Tage, neueste rechts */
.streifen{display:flex;flex-direction:row-reverse;gap:4px;flex:none}
.streifen.von-links{animation:streifenL .28s ease-out}
.streifen.von-rechts{animation:streifenR .28s ease-out}
@keyframes streifenL{from{opacity:.2;transform:translateX(-24px)}}
@keyframes streifenR{from{opacity:.2;transform:translateX(24px)}}
.streifen .tagchip{flex:none;width:68px;min-width:0;padding-left:0;padding-right:0}
@media (max-width:1500px){.streifen .tagchip{width:50px}.tagtitel .wtag{display:none}}   /* schmale Fenster: etwas enger statt abgeschnitten */
.tagchip{display:flex;flex-direction:column;align-items:center;gap:3px;min-width:66px;padding:8px 10px;border-radius:10px;background:none;color:var(--muted);position:relative}
.tagchip:hover{background:var(--hover);color:var(--text)}
.tagchip .wt{font-size:12.5px;text-transform:capitalize}
/* zu lange Woerter fuer "Heute" (z. B. "Aujourd'hui") zeigen stattdessen den Wochentag; der Chip ist ohnehin blau markiert */
.tagchip b{font-size:15px;font-weight:600;color:var(--text)}
.tagchip i{display:block;font-style:normal;font-size:15px;font-weight:700;line-height:1;margin-top:2px;color:#4a5165}
.tagchip i.voll{color:var(--ok)}
.tagchip.heute .wt{color:#9fb0ff}
.tagchip.an{background:#18203a;box-shadow:inset 0 0 0 1.5px var(--accent)}
.tagchip.an b{color:#fff}
/* "Heute" bleibt immer an seinem Platz (kein Verschieben), ist auf heute nur ausgegraut */
/* "Heute" und Kalender als eine Knopfgruppe */
.tagwerk{display:flex;align-items:center;gap:2px;padding:3px;border-radius:12px;background:var(--panel2);flex:none;margin-left:12px}
.seitenpfeil{width:30px;height:58px;padding:0;font-size:24px;line-height:1;border-radius:10px;background:none;color:var(--muted);flex:none;transition:background .15s,color .15s}
.seitenpfeil:hover:not(:disabled){background:#ffffff0a;color:var(--text)}
.seitenpfeil:disabled{opacity:.2;cursor:default}
.heuteknopf{height:36px;padding:0 12px;border-radius:9px;background:none;color:var(--text);font-size:13.5px;font-weight:600;flex:none;transition:background .15s,opacity .15s}
.heuteknopf:hover:not(:disabled){background:#ffffff0d}
.heuteknopf:disabled{opacity:.35;cursor:default}
.kalknopf{height:36px;border-radius:9px;background:none;flex:none;transition:background .15s,color .15s,opacity .15s}
.kalknopf{width:38px;padding:0;display:flex;align-items:center;justify-content:center;color:var(--muted)}
.kalknopf svg{width:18px;height:18px}
.kalknopf:hover{background:#ffffff0d;color:var(--text)}
.kalknopf.an{background:#18203a;color:#fff;box-shadow:inset 0 0 0 1.5px var(--accent)}
.kalpop:not([hidden]){animation:aufpoppen .18s cubic-bezier(.2,.9,.3,1.1);transform-origin:top left}
.kt{transition:background .12s}
.kalpop{position:fixed;z-index:50;width:318px;padding:14px;border-radius:16px;background:var(--panel);border:1px solid #ffffff14;box-shadow:0 18px 50px -12px #000c}
.kkopf{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px}
.kpf{width:32px;height:32px;padding:0;font-size:20px;border-radius:9px;background:var(--panel2);color:var(--text)}
.kpf:disabled{opacity:.25;cursor:default}
.kgrid{display:grid;grid-template-columns:repeat(7,1fr);gap:3px}
.kgrid em{font-style:normal;font-size:11px;color:var(--faint);text-align:center;padding:2px 0 4px}
.kt{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:1px;height:40px;padding:0;border-radius:9px;background:none;color:var(--text)}
.kt b{font-size:13px;font-weight:600}
.kt i{font-style:normal;font-size:10.5px;font-weight:700;line-height:1;color:#4a5165}
.kt i.voll{color:var(--ok)}
button.kt:hover{background:#ffffff0c}
.kt.heute b{color:#9fb0ff}
.kt.an{background:#18203a;box-shadow:inset 0 0 0 1.5px var(--accent)}
.kt.aus{color:#3a4152;cursor:default}
.kmtitel{background:none;color:var(--text);font-size:15px;font-weight:600;padding:6px 10px;border-radius:9px}
.kmtitel:hover{background:#ffffff0c}
.kmgrid{display:grid;grid-template-columns:repeat(3,1fr);gap:6px;padding-top:4px}
.km{height:46px;border-radius:10px;background:none;color:var(--text);font-size:14px;font-weight:600;display:flex;align-items:center;justify-content:center;text-transform:capitalize}
button.km:hover{background:#ffffff0c}
.km.an{background:#18203a;box-shadow:inset 0 0 0 1.5px var(--accent)}
.km.aus{color:#3a4152}
/* feste Breite: der Tagestitel darf je nach Wochentag/Monat nie den Streifen verschieben */
.tagtitel{flex:0 1 300px;min-width:110px;margin-right:auto;padding:0 12px 0 6px;white-space:nowrap;overflow:hidden}
.tagtitel b,.tagtitel>span{overflow:hidden;text-overflow:ellipsis}
/* Flammen-Anzeige steht fest rechts im Titelbereich, unabhaengig von der Laenge des Wochentags */
.tagtitel b{display:flex!important;align-items:center;gap:10px}
.tagtitel b .tt .wtag{font-style:normal;font-weight:500;color:var(--muted)}
.tagtitel b .tt{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;font-size:inherit;color:inherit}
/* Serie: direkt links neben Heute/Kalender, gleiche Hoehe; haengt nur an der rechten Seite, nie am Titeltext */
/* Serie: Kontur-Flamme mit Zahl. Feste Breite fuer bis zu 4 Stellen: Flamme und Streifen bewegen sich nie */
.flamme{flex:none;width:80px;justify-content:flex-start;display:inline-flex;align-items:center;gap:6px;margin-right:10px;color:#ff9a4d;font-weight:800;font-size:18px;cursor:default;font-variant-numeric:tabular-nums}
.flamme svg{width:24px;height:24px;flex:none}

.tagtitel b{display:block;font-size:22px;font-weight:700}
.tagtitel span{color:var(--faint);font-size:14px}
.matrix.einzeltag tbody td{border-bottom:none;padding-top:20px}
.tag{position:sticky;top:0;background:var(--panel);z-index:1;padding:12px 2px 8px;font-size:12px;font-weight:600;color:var(--faint);display:flex;gap:8px;align-items:baseline}
.tag small{font-weight:500;color:var(--faint);opacity:.7}
.matrix{width:100%;border-collapse:separate;border-spacing:0;table-layout:fixed}
.matrix th{position:sticky;top:0;z-index:2;background:var(--panel);text-align:left;padding:18px 16px 14px;border-bottom:1px solid var(--line);font-weight:600;font-size:14px;white-space:nowrap}
.matrix th .sk{display:flex;align-items:center;gap:10px}
.matrix th .sk i{display:block;width:4px;height:22px;border-radius:2px;flex:none}
.matrix th .sk .thumb{flex:none}
.skt{display:flex;flex-direction:column;min-width:0;gap:1px}
.skt span{line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kstat{font-style:normal;font-weight:500;font-size:11.5px;color:var(--faint);white-space:nowrap}
.kstat.ok{color:#6fd3a0}.kstat.warn{color:#f0b86a}.kstat.bad{color:#ff8a8a}
/* Beim Drueberfahren ersetzt "Zum Store" die Statuszeile, so verschiebt sich nichts */
.kstore{display:none;font-style:normal;font-size:11.5px;font-weight:600;color:#9fb0ff;white-space:nowrap}
.matrix th.klickbar{cursor:pointer}
/* Hover-Flaeche als eigene Ebene: die Zelle selbst bleibt eckig, damit beim Scrollen nichts durch die Ecken blitzt */
.matrix th.klickbar::before{content:"";position:absolute;inset:6px 3px;border-radius:12px;background:transparent;transition:background .15s;z-index:-1}
.matrix th.klickbar:hover::before{background:var(--hover)}
.matrix th:hover .skt.mitlink .kstat{display:none}
.matrix th:hover .skt.mitlink .kstore{display:inline}
.matrix th{white-space:normal!important}
.matrix th .sk span{line-height:1.2;min-width:0;overflow-wrap:break-word}
.matrix td{overflow:hidden}
.matrix.dicht th{padding:16px 8px 12px;font-size:13px}
.matrix.dicht th .sk{gap:8px}
/* Viele Spiele: Farbstreifen weg, kleineres Logo, Texte einzeilig mit Auslassung */
.matrix.dicht th .sk i{display:none}
.matrix.dicht th .thumb.m{width:32px;height:32px;border-radius:9px}
.matrix.dicht th .skt{min-width:0}
.matrix.dicht th .skt span,.matrix.dicht th .skt em{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.matrix.dicht th .skt em{font-size:11px}
.matrix.dicht th .skt em.kstore{display:none}
.matrix.dicht th:hover .skt.mitlink em.kstore{display:block}
.matrix.dicht td{padding:14px 10px}
.matrix.dicht .preis .thumb{width:48px;height:48px;border-radius:12px}
.matrix.dicht .leerzelle{padding-left:14px}
.matrix td{padding:16px;border-bottom:1px solid var(--line);vertical-align:top}
.matrix tr:last-child td{border-bottom:0}
.matrix .leerzelle{color:#2c3240;font-size:20px;line-height:56px;padding-left:20px}
.beute{display:flex;flex-direction:column;gap:16px}
.preis{display:flex;flex-direction:column;align-items:flex-start;gap:8px;min-width:0;max-width:100%}
.preis .thumb{width:56px;height:56px;border-radius:14px;flex:none}
.preis .thumb img{padding:5px}
.preis>div{min-width:0;width:100%}
.preis b{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-weight:600;font-size:14px;height:19px;line-height:19px}
.preis span{display:block;color:var(--faint);font-size:12px;margin-top:2px}
.codetag{font-style:normal;display:inline-flex;align-items:center;gap:4px;color:#b9a6ff;background:#8b7bff1f;border-radius:5px;padding:0 6px 0 5px;line-height:17px}
.codetag svg{width:12px;height:12px}
.leer{color:var(--muted);padding:40px 18px;text-align:center}

/* Dialoge */
.modal{position:fixed;inset:0;background:#000a;display:none;place-items:center;padding:24px;z-index:10}
.modal.offen{display:grid;animation:blende .18s ease-out}
.modal.offen .box{animation:aufpoppen .22s cubic-bezier(.2,.9,.3,1.1)}
@keyframes blende{from{opacity:0}}
@keyframes aufpoppen{from{opacity:0;transform:translateY(8px) scale(.97)}}
/* Tageswechsel: Inhalt gleitet weich herein */
.matrix tbody.wechsel{animation:hereingleiten .28s ease-out}
@keyframes hereingleiten{from{opacity:0;transform:translateY(6px)}}
.tagchip{transition:background .15s,color .15s,transform .15s}
.tagchip:hover:not(.an){background:#ffffff08}
.tagchip:active:not(:disabled){transform:scale(.96)}
.tagchip.tagleer{opacity:.35;cursor:default}
.tagchip.tagleer:hover{background:none}
.box{background:var(--panel);border-radius:var(--r);width:min(520px,100%);max-height:85vh;display:flex;flex-direction:column;box-shadow:0 20px 60px #000a}
.boxkopf{display:flex;justify-content:space-between;align-items:center;padding:16px 20px;border-bottom:1px solid var(--line);font-weight:600}
.boxkopf button{padding:5px 10px;font-weight:500;background:none;color:var(--muted)}
.boxinhalt{padding:18px 20px;overflow:auto}
.boxinhalt pre{margin:0;font:12px/1.6 Consolas,monospace;color:#c7cbd6;white-space:pre-wrap}
.gruppe{margin-bottom:18px}
.codebox{position:relative;display:block;cursor:text}
.codebox input{position:absolute;inset:0;width:100%;height:100%;opacity:0;border:0;font-size:16px;cursor:text}
.zellen{display:flex;align-items:center;gap:6px}
.zelle{flex:1;height:52px;display:flex;align-items:center;justify-content:center;border-radius:10px;background:var(--feld,#151a24);border:1px solid #ffffff14;
  font:600 22px Consolas,ui-monospace,monospace;color:var(--text);transition:border-color .15s,background .15s}
.zelle.voll{background:#1b2130;border-color:#ffffff22}
.zelle.cur{border-color:var(--accent,#7b8cff);box-shadow:0 0 0 3px #7b8cff2e}
.zelle.cur:empty::after{content:"";width:2px;height:22px;background:var(--accent,#7b8cff);animation:blink 1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
.trenn{width:6px;flex:none}
.codebox.ok .zelle.voll{border-color:#3dd68c66}
.codeinfo{display:flex;justify-content:space-between;align-items:center;margin-top:8px;font-size:12.5px;color:var(--faint)}
.codeinfo .gut{color:var(--ok,#3dd68c);font-weight:600}
.codeinfo .link{background:none;border:0;color:var(--muted);font-size:12.5px;padding:2px 4px;cursor:pointer}
.codeinfo .link:hover{color:var(--text)}
.cacc{display:grid;grid-template-columns:1fr 1fr;gap:6px 14px}
.cacc label{display:flex;align-items:center;gap:8px;font-size:14px;cursor:pointer}
.cacc label.aus{color:var(--faint);cursor:default}
.cacc label{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;height:24px}
/* Accountliste im Code-Dialog: waechst mit, ab 6 Zeilen (12 Accounts) scrollt nur diese Liste */
.cacc{max-height:calc(6*24px + 5*6px);overflow-y:auto;overscroll-behavior:contain;margin-right:-10px;padding-right:6px;scrollbar-gutter:stable;align-content:start}
/* Einheitliche Scrollbereiche: weiche Kante oben/unten, sobald dort noch Inhalt ist */
.weich{--k:26px}
.weich.unten{-webkit-mask:linear-gradient(#000 calc(100% - var(--k)),transparent);mask:linear-gradient(#000 calc(100% - var(--k)),transparent)}
.weich.oben{-webkit-mask:linear-gradient(transparent,#000 var(--k));mask:linear-gradient(transparent,#000 var(--k))}
.weich.oben.unten{-webkit-mask:linear-gradient(transparent,#000 var(--k) calc(100% - var(--k)),transparent);mask:linear-gradient(transparent,#000 var(--k) calc(100% - var(--k)),transparent)}
.cacc.weich{--k:16px}
/* Verlauf: Kopfzeile bleibt stehen, daher oben Schatten statt Ausblenden */
.feedliste.weich.oben{-webkit-mask:none;mask:none}
.feedliste.weich.oben.unten{-webkit-mask:linear-gradient(#000 calc(100% - var(--k)),transparent);mask:linear-gradient(#000 calc(100% - var(--k)),transparent)}
.feedliste.oben .matrix th{box-shadow:0 10px 14px -10px #000c}
.cacc em{font-style:normal;font-size:12px;color:var(--faint)}
.chinweis{color:var(--faint);font-size:12.5px;margin:14px 0 0}
.codezeile{padding:12px 0;border-top:1px solid var(--line)}
.codezeile .ck{display:flex;align-items:center;gap:10px;margin-bottom:8px}
.codezeile .ck .thumb{width:26px;height:26px;border-radius:7px}
.codezeile .ck b{font-family:Consolas,monospace;letter-spacing:.06em;font-size:14px}
.codezeile .ck span{font-size:12px;color:var(--muted)}
.codezeile .ck em{margin-left:auto;font-style:normal;font-size:12px;font-weight:600;color:var(--faint)}
.codezeile .ck em.gut{color:#7fe3b0}
.cerg{display:flex;flex-direction:column;gap:4px}
.cres{display:grid;grid-template-columns:20px 110px 1fr;align-items:start;gap:8px;font-size:13px;padding:5px 8px;border-radius:8px;background:#ffffff06}
.cres i{font-style:normal;font-weight:700;text-align:center;display:flex;justify-content:center;padding-top:1px}
.cres b{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cres span{color:var(--muted);line-height:1.35}
.cres.ok i{color:#3dd68c}
.cres.abgelehnt i,.cres.fehler i{color:#ff8080}
.cres.abgelehnt span,.cres.fehler span{color:#ffb3b3}
.cres.abgemeldet i,.cres.belegt i{color:#f0b86a}
/* Spielauswahl: bis 64px je Kachel, bei vielen Spielen schrumpfen sie, bleiben aber in einer Zeile (ab 10 Spielen zweite Zeile) */
.spielwahl{display:grid;grid-template-columns:repeat(auto-fill,minmax(42px,64px));gap:10px}
.spielwahl:has(.sw:nth-child(7)){grid-template-columns:repeat(var(--n,8),minmax(42px,1fr));gap:8px}
.sw{display:block;padding:0;border-radius:16px;overflow:hidden;background:#ffffff08;border:1px solid #ffffff12;color:var(--muted);cursor:pointer;transition:all .15s}
.sw .thumb{width:100%;height:auto;aspect-ratio:1;border-radius:0;display:flex;align-items:center;justify-content:center;transition:opacity .15s,filter .15s,transform .2s}
.sw .thumb img{width:100%;height:100%;object-fit:cover;display:block}
.sw:hover .thumb{transform:scale(1.06);opacity:1;filter:none}
.h3zeile{display:flex;align-items:center;justify-content:space-between}
.pruefen{display:flex;align-items:center;gap:6px;background:none;color:var(--muted);font-size:12px;font-weight:500;padding:3px 6px;margin:-4px -6px -4px 0;letter-spacing:0;text-transform:none}
.pruefen svg{width:13px;height:13px}
.pruefen:hover:not(:disabled){color:var(--text);background:#ffffff08}
.pruefen .dreh.mini{width:12px;height:12px}
.h3wert{text-transform:none;letter-spacing:0;color:var(--text);font-weight:600;margin-left:6px}
.cfuss{display:flex;align-items:center;gap:12px;margin-top:4px}
.zuletzt{margin-left:auto;background:none;color:var(--muted);font-weight:500;font-size:13px;padding:6px 8px;display:flex;align-items:center;gap:6px}
.zuletzt:hover{color:var(--text);background:#ffffff08}
.zuletzt em{font-style:normal;font-weight:600;color:var(--faint)}.zuletzt em.gut{color:#7fe3b0}
.zuletzt b{font-size:16px;line-height:1}
.zurueck{background:none;color:var(--muted);padding:4px 8px 4px 2px;font-weight:500;font-size:13.5px;margin:-6px 0 6px}
.zurueck:hover{color:var(--text);background:none}
.cstapel{display:grid}
.lkopf{display:flex;align-items:center;gap:12px;margin-bottom:12px}
.lkopf .thumb{width:40px;height:40px;border-radius:10px}
.lkopf b{display:block;font-family:Consolas,monospace;letter-spacing:.08em;font-size:17px}
.lkopf span{font-size:12.5px;color:var(--muted)}
.lkopf em{margin-left:auto;font-style:normal;font-size:13px;color:var(--muted);display:flex;align-items:center;gap:8px;white-space:nowrap}
.lkopf em.gut{color:#7fe3b0;font-weight:600}
.fbalken{height:4px;border-radius:99px;background:#ffffff0d;overflow:hidden;margin-bottom:14px}
.fbalken i{display:block;height:100%;background:var(--accent);border-radius:99px;transition:width .5s ease}
.lliste{margin-bottom:14px}
.cres.wartet i,.cres.wartet b,.cres.wartet span{color:var(--faint)}
.cstapel>.cansicht{grid-area:1/1;visibility:hidden;min-width:0}
/* Nur die Hauptansicht bestimmt die Fenstergroesse; Fortschritt und Verlauf passen sich ein und scrollen bei Bedarf selbst */
.cstapel{position:relative}
.cstapel>.cansicht:not(:first-child){position:absolute;inset:0;overflow-y:auto;overscroll-behavior:contain;padding-right:4px}
.cstapel>.cansicht.an{visibility:visible}
.vtitel{font-size:12px;color:var(--muted);font-weight:600;margin:0 0 4px;letter-spacing:.03em}
.cres.fertig i{color:#3dd68c}.cres.jetzt{background:#3dd68c12}.cres.jetzt span{color:#7fe3b0}
.cres .dreh.mini,.zuletzt .dreh.mini,.ck .dreh.mini{width:12px;height:12px}
.sw:hover{background:#ffffff10;color:var(--text)}
.sw.an{border-color:transparent;box-shadow:0 0 0 2px var(--panel),0 0 0 4px var(--accent)}
.sw:not(.an) .thumb{opacity:.45;filter:saturate(.5)}
.sw.ohne{cursor:not-allowed;position:relative}
.sw.ohne .thumb,.sw.ohne:hover .thumb{opacity:.18;filter:grayscale(1);transform:none}
.sw.ohne::after{content:"";position:absolute;left:50%;top:50%;width:70%;height:2px;background:#ffffff40;border-radius:2px;transform:translate(-50%,-50%) rotate(-45deg)}
.sw.ohne:disabled{opacity:1}
.cleer{grid-column:1/-1;font-size:13px;color:var(--faint)}
.gruppe h3{font-size:12px;color:var(--muted);font-weight:600;margin:0 0 8px;letter-spacing:.03em}
.werte{display:flex;flex-direction:column;gap:2px}
.wert{display:flex;align-items:center;gap:10px;padding:6px 0}
.wert .wn{flex:1;font-weight:600;font-size:13px}
.wert .wn .sp{display:block;font-weight:400;font-size:12px;color:var(--muted)}
.wert .wv{color:var(--muted);font-size:12px;text-align:right}
.gefahrzone{border-top:1px solid var(--line);padding-top:16px;margin-top:6px}
.gefahrzone p{color:var(--muted);font-size:12px;margin:0 0 10px}
</style></head><body><div class="app">

<div class="kopf">
  <div class="titel"><div class="marke"><img src="/images/store_logo.svg" alt="" onerror="this.nextElementSibling.textContent='Supercell Freebies';this.remove()"><span>Freebies</span></div></div>
  <div class="mitte"><div class="hinweis" id="hinweis" style="display:none"></div>
  <label class="statuszeile" data-tt="autoAlle" title=""><span class="schalter"><input type="checkbox" id="auto"><span></span></span><span class="status" id="status">…</span></label></div>
  <div class="kopfknoepfe"><button class="sprknopf" id="b-sprache" aria-haspopup="listbox"><span id="b-sprache-f" class="fslot"></span><span id="b-sprache-t"></span><svg class="pfeil" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg></button></div>
</div>

<div class="raster">
  <div class="links">
    <div class="karte heute"><div class="gross" id="h-gross">&nbsp;</div><div class="klein" id="h-klein"></div><div id="h-mehr"></div></div>
    <div class="karte scrollt"><div class="ktitel"><span class="kt-links"><span data-t="accounts"></span><button class="plus" id="b-plus" data-tt="accHinzu" title="">+</button></span></div><div class="liste" id="konten"></div></div>
    <div class="karte aktionen">
      <button class="sekundaer codeknopf" id="b-code"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M14 6v2M14 11v2M14 16v2"/></svg><span data-t="code"></span></button>
      <div class="aktreihe">
        <button class="sekundaer" id="b-jetzt"><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/><path d="M8 4l4 4 4-4"/><path d="M8 9l4 4 4-4"/></svg><span class="dreh mini lauf-ico"></span><span id="b-jetzt-t"></span></button>
        <button class="primaer" id="b-einzeln" style="display:none"><span class="dreh mini lauf-ico"></span><svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 14v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/><path d="M12 4v10"/><path d="M8 10l4 4 4-4"/></svg><span id="b-einzeln-t"></span></button>
      </div>
    </div>
  </div>
  <div class="rechts">
    <div class="feed" id="feed"></div>
  </div>
</div>
</div>

<div class="modal" id="codemodal"><div class="box"><div class="boxkopf"><span data-t="code"></span><button data-zu data-t="schliessen"></button></div><div class="boxinhalt" id="cm-inhalt"></div></div></div>
<div class="kalpop" id="kalpop" hidden></div>
<div class="modal" id="sprmodal"><div class="box sprbox"><div class="boxinhalt" id="spr-inhalt"></div></div></div>
<div class="sprpop" id="sprpop" role="listbox" hidden></div>
<div class="modal" id="kontomodal"><div class="box"><div class="boxkopf"><span id="km-titel">Account</span><button data-zu data-t="schliessen"></button></div><div class="boxinhalt" id="km-inhalt"></div></div></div>

<script>
// ---- Sprache: Oberflaeche in der gewaehlten Sprache, Datumsformate ueber Intl, Store in derselben Sprache
const I18N=/*I18N*/null||{texte:{},sprache:"",sprachen:["de"]};
const SPRACHNAMEN={de:"Deutsch",en:"English",es:"Español",fr:"Français",it:"Italiano",pt:"Português",tr:"Türkçe",ru:"Русский",ja:"日本語"};
const LOCS={de:"de-DE",en:"en-US",es:"es-ES",fr:"fr-FR",it:"it-IT",pt:"pt-BR",tr:"tr-TR",ru:"ru-RU",ja:"ja-JP"};
// Flaggen als kleine SVGs direkt im Code (Windows zeigt Flaggen-Emojis nicht an)
const FLAGGEN={"de": "<rect width=\"30\" height=\"20\" fill=\"#FFCE00\"/><rect width=\"30\" height=\"13.33\" fill=\"#DD0000\"/><rect width=\"30\" height=\"6.67\" fill=\"#000\"/>", "en": "<rect width=\"30\" height=\"20\" fill=\"#012169\"/><path d=\"M0,0L30,20M30,0L0,20\" stroke=\"#fff\" stroke-width=\"4\"/><path d=\"M0,0L30,20M30,0L0,20\" stroke=\"#C8102E\" stroke-width=\"1.6\"/><path d=\"M15,0V20M0,10H30\" stroke=\"#fff\" stroke-width=\"6\"/><path d=\"M15,0V20M0,10H30\" stroke=\"#C8102E\" stroke-width=\"3.4\"/>", "es": "<rect width=\"30\" height=\"20\" fill=\"#AA151B\"/><rect y=\"5\" width=\"30\" height=\"10\" fill=\"#F1BF00\"/>", "fr": "<rect width=\"30\" height=\"20\" fill=\"#EF4135\"/><rect width=\"20\" height=\"20\" fill=\"#fff\"/><rect width=\"10\" height=\"20\" fill=\"#0055A4\"/>", "it": "<rect width=\"30\" height=\"20\" fill=\"#CE2B37\"/><rect width=\"20\" height=\"20\" fill=\"#fff\"/><rect width=\"10\" height=\"20\" fill=\"#009246\"/>", "pt": "<rect width=\"30\" height=\"20\" fill=\"#DA291C\"/><rect width=\"12\" height=\"20\" fill=\"#046A38\"/><circle cx=\"12\" cy=\"10\" r=\"4.2\" fill=\"#FFE000\"/><rect x=\"10.3\" y=\"7.6\" width=\"3.4\" height=\"4.4\" rx=\"1\" fill=\"#fff\" stroke=\"#DA291C\" stroke-width=\"1\"/>", "tr": "<rect width=\"30\" height=\"20\" fill=\"#E30A17\"/><circle cx=\"11.5\" cy=\"10\" r=\"5\" fill=\"#fff\"/><circle cx=\"12.8\" cy=\"10\" r=\"4\" fill=\"#E30A17\"/><polygon points=\"14.70,10.00 16.39,9.41 16.43,7.62 17.51,9.05 19.22,8.53 18.20,10.00 19.22,11.47 17.51,10.95 16.43,12.38 16.39,10.59\" fill=\"#fff\"/>", "ru": "<rect width=\"30\" height=\"20\" fill=\"#D52B1E\"/><rect width=\"30\" height=\"13.33\" fill=\"#0039A6\"/><rect width=\"30\" height=\"6.67\" fill=\"#fff\"/>", "ja": "<rect width=\"30\" height=\"20\" fill=\"#fff\"/><circle cx=\"15\" cy=\"10\" r=\"6\" fill=\"#BC002D\"/>"};
const flagge=c=>`<svg class="flagge" viewBox="0 0 30 20" preserveAspectRatio="none" aria-hidden="true">${FLAGGEN[c]||""}</svg>`;
function spracheRaten(){for(const l of navigator.languages||[navigator.language||""]){const x=String(l).toLowerCase();
    const b=x.split("-")[0];if(I18N.sprachen.includes(b))return b;}return "en";}
let SPR=I18N.sprachen.includes(I18N.sprache)?I18N.sprache:spracheRaten(),LOC="de-DE";
function locSetzen(){LOC=(navigator.languages||[]).find(l=>l.toLowerCase().split("-")[0]===SPR)||LOCS[SPR]||"en-US";
  document.documentElement.lang=SPR;}
locSetzen();
// Uebersetzung: Schluessel ist der deutsche Text; fehlt er in einer Sprache, gilt Englisch, dann Deutsch
function txIn(l,s,v){let r=s;if(l!=="de"){const d=I18N.texte[l]||{},e=I18N.texte.en||{};r=d[s]||e[s]||s;}
  if(v)r=r.replace(/\{(\w+)\}/g,(m,k)=>k in v?v[k]:m);return r;}
const tx=(s,v)=>txIn(SPR,s,v);
const TX={autoAlle:"Automatik für alle Accounts an oder aus",accHinzu:"Account hinzufügen",schliessen:"Schließen",code:"Code einlösen",sprache:"Sprache",accounts:"ACCOUNTS"};
function statisch(){
  document.querySelectorAll("[data-t]").forEach(e=>e.textContent=tx(TX[e.dataset.t]));
  document.querySelectorAll("[data-tt]").forEach(e=>e.title=tx(TX[e.dataset.tt]));
  $("b-sprache-f").innerHTML=flagge(SPR);$("b-sprache-t").textContent=SPR.toUpperCase();$("b-sprache").title=tx("Sprache");}
// Sprachwahl oben rechts
function sprAuf(){const pop=$("sprpop"),k=$("b-sprache");
  pop.innerHTML=I18N.sprachen.map(c=>`<button role="option" data-spr="${c}" class="${c===SPR?"an":""}"><span class="sprname">${flagge(c)}${SPRACHNAMEN[c]||c}</span><em>${c}</em></button>`).join("");
  pop.hidden=false;k.classList.add("an");const r=k.getBoundingClientRect();pop.style.top=(r.bottom+8)+"px";pop.style.left=Math.max(12,r.right-pop.offsetWidth)+"px";
  pop.querySelectorAll("[data-spr]").forEach(b=>b.onclick=e=>{e.stopPropagation();sprZu();if(b.dataset.spr!==SPR)sprFragen(b.dataset.spr);});}
// Vor dem Wechsel kurz erklaeren, was sich aendert: in der neuen Sprache und zur Sicherheit darunter auf Englisch
// (ist die neue Sprache Englisch, steht darunter die bisherige Sprache)
function sprFragen(c){const zweit=c==="en"?SPR:"en";
  const teil=(l,gross)=>`<div class="sprinfo ${gross?"":"zweit"}"><div class="sprinfokopf">${flagge(l)}<b>${esc(txIn(l,"Sprache wechseln?"))}</b></div>
    <p>${esc(txIn(l,"Dashboard und Store werden auf {sprache} umgestellt.",{sprache:SPRACHNAMEN[c]}))}</p>
    <p>${esc(txIn(l,"Jede Belohnung wird in der Sprache gespeichert, die beim Einsammeln eingestellt war. Bereits eingesammelte Belohnungen behalten ihre bisherige Sprache."))}</p></div>`;
  $("spr-inhalt").innerHTML=teil(c,true)+(zweit!==c?teil(zweit,false):"")+
    `<div class="cfuss"><button class="primaer" id="spr-ok">${esc(txIn(c,"Wechseln"))}${zweit!==c?" · "+esc(txIn(zweit,"Wechseln")):""}</button>
     <button id="spr-nein">${esc(txIn(c,"Abbrechen"))}${zweit!==c?" · "+esc(txIn(zweit,"Abbrechen")):""}</button></div>`;
  $("sprmodal").classList.add("offen");
  $("spr-ok").onclick=()=>{schliessen("sprmodal");spracheWaehlen(c);};$("spr-nein").onclick=()=>schliessen("sprmodal");
  setTimeout(()=>$("spr-ok").focus(),30);}
function sprZu(){$("sprpop").hidden=true;$("b-sprache").classList.remove("an");}
function spracheWaehlen(c){if(c===SPR)return;SPR=c;locSetzen();statisch();
  letzteKontenHtml="";codeSig="";kontoSig="";post("/api/sprache",{sprache:c});if(D)render();}
const FARBEN={brawlstars:"#ffcc1f",clashofclans:"#e8862a",clashroyale:"#3d7fff",hayday:"#8dc63f",boombeach:"#2fb8d6",squadbusters:"#b366ff"};
const farbe=s=>FARBEN[s]||`hsl(${[...s].reduce((a,c)=>a+c.charCodeAt(0),0)*47%360} 65% 60%)`;
const STATUS=()=>({eingefordert:[tx("Eingesammelt"),"ok",tx("Beim letzten Lauf wurde hier etwas eingesammelt")],nichts:[tx("Nichts Neues"),"ok",tx("Beim letzten Lauf gab es hier nichts einzusammeln")],offline:[tx("Store offline"),"bad"],fehler:[tx("Fehler"),"bad"],abgemeldet:[tx("Abgemeldet"),"warn"],nicht_verbunden:[tx("Nicht verknüpft"),""],offen:[tx("Ungeprüft"),""]});
let tagWahl=null,tagListe=[],tagIndex=0,letzterLaufAcc="",abgListe=[];
// Wandert der Streifen, gleitet er kurz in die passende Richtung (nur bei echtem Wechsel, nicht bei jeder Abfrage)
let fensterAlt="";
function fensterRichtung(neu){const alt=fensterAlt;fensterAlt=neu||"";if(!alt||!neu||alt===neu)return "";return neu<alt?"von-links":"von-rechts";}
let ersterLauf="",letzterTagAnim="",letzteKontenHtml="",D=null,auswahl="",kontoOffen=null,kontoSig="",zieht=false;
const filter=new Set();
const $=id=>document.getElementById(id);
const esc=t=>String(t??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const heute=()=>new Date().toLocaleDateString("sv-SE");
const tag=iso=>iso.slice(0,10);
const accRoh=r=>r.profil||r.account||"";
const acc=r=>{const id=accRoh(r);if(!D||D.accounts.some(k=>k.id===id))return id;
  // Eintraege eines entfernten Profils: zuerst ueber die feste Konto-ID, sonst ueber den Namen zuordnen
  if(r.konto_id){const k=D.accounts.find(k=>k.konto_id===r.konto_id);if(k)return k.id;}
  const n=String(r.account||"").toLowerCase();const k=n&&D.accounts.find(k=>String(k.name||"").toLowerCase()===n);return k?k.id:id;};
const normTxt=t=>String(t||"").toLowerCase().replace(/^(storebonus|community):\s*/,"").replace(/\bjetzt\b/g," ").replace(/\s+/g," ").trim();
function schoen(t){t=String(t||"").replace(/\b(jetzt|eingefordert|einfordern|abholen|abgeholt|eingesammelt)\b/gi," ").replace(/^\s*\d+\s?%\s*$/,"");let teile=t.split(/,\s*/).map(x=>x.trim()).filter(Boolean);
  if(teile.length===2&&/^[x\d .]+$/.test(teile[1])&&!/\d/.test(teile[0]))teile=[teile[1].replace(/^x/,""),teile[0]];
  return teile.join(" ").replace(/\b([A-ZÄÖÜ]{3,})\b/g,w=>w[0]+w.slice(1).toLowerCase()).replace(/\s+/g," ").trim();}
const item=i=>{const o=typeof i==="string"?{text:i,bild:""}:{...i};let t=String(o.text||"");
  if(!o.kategorie){const m=t.match(/^(storebonus|community):\s*/i);
    if(m){o.kategorie=/store/i.test(m[1])?"Storebonus":"Community";t=t.slice(m[0].length);}
    else if(/^gratisgeschenk$/i.test(t.trim())){o.kategorie="Tägliches Geschenk";t="";}
    else o.kategorie="Tägliches Geschenk";}
  o.text=schoen(t)||"Belohnung";
  return o;};
// Bild aus dem Katalog suchen, bevorzugt fuer das passende Spiel
function bildFuer(o,s){if(o.bild||!D||!D.bilder_index)return o;const I=D.bilder_index,k=normTxt(o.text);
  const r=k.replace(/[+x×]?\d[\d .,]*/g," ").replace(/\s+/g," ").trim();
  const aehnlich=Object.keys(I).find(y=>y.startsWith(s+"|")&&y.endsWith(" "+k));
  const b=I[s+"|"+k]||(aehnlich&&I[aehnlich])||(r&&I["~"+s+"|"+r])||I[k]||(r&&I["~"+r])||"";
  return b?{...o,bild:b}:o;}
function uhr(iso){return new Date(iso).toLocaleTimeString(LOC,{hour:"2-digit",minute:"2-digit"});}
// Anzeigetext einer Belohnung (interne Platzhalter "Belohnung"/"Geschenk" uebersetzt)
const itxt=i=>{const x=item(i).text;return x==="Belohnung"||x==="Geschenk"?tx(x):x;};
// Titel ueber dem Datum: "Heute", "Gestern" oder der Wochentag
function tagTxt(key){const g=new Date();g.setDate(g.getDate()-1);
  if(key===heute())return tx("Heute");if(key===g.toLocaleDateString("sv-SE"))return tx("Gestern");
  return new Date(key+"T12:00").toLocaleDateString(LOC,{weekday:"long"});}
function spielName(s){const e=(D.spiele||{})[s];return typeof e==="string"?e:(e&&e.name)||s.charAt(0).toUpperCase()+s.slice(1);}
function spielLogo(s,kl="m"){const e=(D.spiele||{})[s];const logo=e&&typeof e==="object"&&e.logo;
  return logo?`<div class="thumb ${kl} logo"><img src="/images/${encodeURIComponent(logo)}" alt=""></div>`
    :`<div class="thumb ${kl}" style="background:${farbe(s)}22;color:${farbe(s)}">${esc(spielName(s).split(" ").filter(w=>w.length>2).map(w=>w[0]).join("").slice(0,2).toUpperCase())}</div>`;}
function itemThumb(i,s,kl=""){i=bildFuer(i,s);return i.bild?`<div class="thumb ${kl}" title="${esc(i.text)}"><img src="/images/${encodeURIComponent(i.bild)}" alt=""></div>`:spielLogo(s,kl);}
function werteTxt(w){return String(w).replace(/Erfahrungslevel:\s*/i,"Level ").replace(/Rathaus-Level:\s*/i,"Rathaus ").replace(/Farmlevel:\s*/i,"Farmlevel ")
  .replace(/Hauptquartier:\s*/i,"Hauptquartier ").replace(/Arena:\s*/i,"").replace(/Trophäen:\s*(\d+)/i,(m,n)=>(+n).toLocaleString(LOC)+" Trophäen")
  .replace(/(^|·\s*)([^:·]{2,30}):\s*/g,"$1$2 ");}   // andere Sprachen: "Level: 12" -> "Level 12"

function render(){
  // Namen der Accounts
  const namen={};for(const k of D.accounts)namen[k.id]=k.name||k.email||tx("Neuer Account");
  for(const r of D.verlauf)if(!namen[acc(r)])namen[acc(r)]=r.account||acc(r);
  if(!D.accounts.some(k=>k.id===auswahl))auswahl=D.accounts.length?D.accounts[0].id:"alle";
  const v=auswahl==="alle"?D.verlauf:D.verlauf.filter(r=>acc(r)===auswahl);
  const laeuft=D.status&&D.status.laeuft;

  // Abgemeldete Accounts (letzter Lauf)
  const letzte={};for(const r of D.verlauf)letzte[acc(r)]=r;
  const abg=Object.entries(letzte).filter(([i,r])=>Object.values(r.spiele).some(e=>e.status==="abgemeldet")).map(([i])=>i).filter(i=>D.accounts.some(k=>k.id===i));
  abgListe=abg;

  // Kopfzeile
  // Ladekreis nur auf dem Button, der zum laufenden Vorgang passt: Einzellauf -> "Einsammeln", sonst "Alle einsammeln"
  {const st=D.status||{};const einzeln=!!laeuft&&!!st.nur;const alle=!!laeuft&&!st.nur&&!st.code&&!st.pruefung;
   // Der laufende Button wird zum roten "Abbrechen" (aktiv, sobald der Lauf wirklich gestartet ist)
   const stopp=!!st.pid;
   $("b-jetzt").disabled=!!laeuft&&!(alle&&stopp);$("b-jetzt").classList.toggle("abbruch",alle);
   $("b-jetzt-t").textContent=alle?tx("Abbrechen"):(D.accounts.length>1?tx("Alle einsammeln"):tx("Jetzt einsammeln"));
   $("b-einzeln").classList.toggle("abbruch",einzeln);$("b-einzeln").dataset.laeuft=einzeln?(stopp?"stopp":"1"):"";}
  // Waehrend eines Einsammel-Laufs ist Code einloesen gesperrt (ein Code-Lauf selbst bleibt zum Mitverfolgen offen)
  {const bc=$("b-code");const sammelt=!!laeuft&&!(D.status&&(D.status.code||D.status.pruefung));bc.disabled=sammelt;
    bc.title=sammelt?tx("Geht wieder, sobald der laufende Durchlauf fertig ist"):"";}
  const be=$("b-einzeln");be.style.display=D.accounts.length>1&&namen[auswahl]?"":"none";
  {const nurAlle=be.style.display==="none";$("b-jetzt").classList.toggle("primaer",nurAlle);$("b-jetzt").classList.toggle("sekundaer",!nurAlle);}be.disabled=!!laeuft;
  const beAbg=abg.includes(auswahl);be.dataset.id=auswahl;
  be.title=beAbg?tx("{name} ist abgemeldet. Bitte zuerst oben anmelden.",{name:namen[auswahl]||""}):tx("Nur {name} einsammeln",{name:namen[auswahl]||""});
  $("b-einzeln-t").textContent=be.dataset.laeuft?tx("Abbrechen"):tx("Einsammeln");
  if(be.dataset.laeuft==="stopp")be.disabled=false;
  if(beAbg)be.disabled=true;   // abgemeldet: Anmelden geht ueber die Statuskarte
  // Der Schalter zeigt nur den Zustand der Automatik; Warnungen stehen separat links daneben
  $("status").textContent=D.automatik?tx("Automatik aktiv"):tx("Automatik pausiert");
  hinweisZeigen(D.aufgabe.vorhanden?"":tx("Automatik nicht eingerichtet"),"warn");
  if(!autoKlick)$("auto").checked=!!D.automatik;

  // Status-Karte
  const hm=d=>d.toLocaleTimeString(LOC,{hour:"2-digit",minute:"2-digit"});
  // Statuskarte: Ergebnis des letzten Laufs dieses Accounts
  const vLauf=v.filter(r=>r.quelle!=="code");
  const letzterLauf=vLauf.length?vLauf[vLauf.length-1]:null;
  const letzteItems=letzterLauf?Object.values(letzterLauf.spiele).flatMap(e=>e.status==="eingefordert"?e.items:[]):[];
  const wann=z=>{const tt=z.toLocaleDateString("sv-SE");
    const hm2=hm(z);if(tt===heute())return tx("heute um {zeit} Uhr",{zeit:hm2});
    const g=new Date();g.setDate(g.getDate()-1);if(tt===g.toLocaleDateString("sv-SE"))return tx("gestern um {zeit} Uhr",{zeit:hm2});
    return tx("{datum} um {zeit} Uhr",{datum:z.toLocaleDateString(LOC,{day:"numeric",month:"long"}),zeit:hm2});};
  const abgHier=abg.filter(i=>auswahl==="alle"||i===auswahl);
  let icon,ik,titel,unter="",mehr="";
  const lg=loginAktiv();const lgHier=lg&&lg.phase!=="aktualisieren"&&(auswahl==="alle"||lg.id===auswahl);
  if(laeuft&&!(lgHier&&!(D.status&&D.status.aktuell===lg.id))){icon="&#8635;";ik="info";titel=tx("Sammelt gerade ein");unter=tx("Etwa eine Minute pro Account.");}
  else if(lgHier){icon=`<span class="dreh"></span>`;ik="info";
    titel=tx({fenster:"Anmeldung läuft",pruefen:"Anmeldung wird geprüft",startet:"Angemeldet"}[lg.phase]||"Anmeldung läuft");
    unter=tx({fenster:"Bitte im geöffneten Fenster anmelden.",pruefen:"Einen Moment, die Anmeldung wird bestätigt …",startet:"Einsammeln startet gleich …"}[lg.phase]||"");}
  else if(abgHier.length){icon="!";ik="warn";titel=tx("Login nötig");unter=tx("{namen} ist abgemeldet.",{namen:abgHier.map(i=>esc(namen[i])).join(", ")});
    mehr=`<div class="aktion"><button class="primaer" data-login="${esc(abgHier[0])}" title="${esc(tx("{name} neu anmelden",{name:namen[abgHier[0]]}))}">${tx("Anmelden")}</button></div>`;}
  else if(letzterLauf){
    const n=letzteItems.length, z=new Date(letzterLauf.zeit);
    unter=isNaN(z)?"":tx("Zuletzt ausgeführt {wann}",{wann:wann(z)});
    icon=n?String(n):"&#10003;";ik=n?"ok zahl":"ok";
    titel=n?(n===1?tx("Belohnung abgeholt"):tx("Belohnungen abgeholt")):tx("Nichts Neues");}
  else if(!D.accounts.length){icon="+";ik="info";titel=tx("Noch kein Account");unter=tx("Füge über das Plus bei Accounts einen hinzu.");}
  else{icon="&#8230;";ik="info";titel=tx("Noch nie eingesammelt");unter=tx("Der nächste automatische Lauf holt alles ab");}
  $("h-gross").innerHTML=`<span class="icon ${ik}">${icon}</span>${esc(titel)}`;
  $("h-klein").innerHTML=unter;$("h-klein").style.display=unter?"":"none";
  $("h-mehr").innerHTML=mehr;

  // Spiele (Filter)
  const sp=D.spiele||{};
  const alleSpiele=[...new Set([...Object.keys(sp),...v.flatMap(r=>Object.keys(r.spiele))])];
  const aktiv=s=>{const e=sp[s];return !e||typeof e==="string"||e.aktiv!==false;};
  for(const x of [...filter])if(!alleSpiele.includes(x))filter.delete(x);
  const kAkt=D.accounts.find(k=>k.id===auswahl);
  const kSp=(kAkt&&kAkt.spiele)||{};
  const bekannt=Object.keys(kSp).length>0;
  const verkn=s=>!bekannt||(kSp[s]&&kSp[s].verknuepft!==false);
  for(const x of [...filter])if(!verkn(x))filter.delete(x);
  const archivSpiele=alleSpiele.filter(s=>!aktiv(s)&&v.some(r=>r.spiele[s]&&r.spiele[s].status==="eingefordert"));
  // Status je Spiel fuer den Tabellenkopf (ersetzt die fruehere Spieleliste)
  const selAbg=abg.includes(auswahl);
  const spielStatus=x=>{
    if(!verkn(x))return [tx("Nicht verknüpft"),""];
    if(!aktiv(x))return [tx("Archiviert"),""];
    if(selAbg)return [tx("Wartet auf Anmeldung"),""];
    const stat=letzterLauf&&letzterLauf.spiele[x]?letzterLauf.spiele[x].status:"offen";
    return STATUS()[stat]||[stat,""];};

  // Accounts (Filter) mit Zahnrad
  let kontenHtml=D.accounts.length?D.accounts.map((k,i)=>{const a=abg.includes(k.id);
    const anfang=(k.name||"?").trim().charAt(0).toUpperCase();
    const av=k.avatar?`<div class="avatar bild"><img src="/images/${encodeURIComponent(k.avatar)}" alt=""></div>`:`<div class="avatar">${esc(anfang)}</div>`;
    const eigenAus=(D.pausiert||[]).includes(k.id);
    // Fortschritt waehrend des Einsammelns: aktueller Account animiert, fertige mit Haken
    const st=D.status||{};const jetzt=laeuft&&st.aktuell===k.id;
    const lg=loginAktiv();const meldetAn=!jetzt&&lg&&lg.id===k.id;
    // Abgemeldete und pausierte Accounts werden uebersprungen: gleich dargestellt (gedimmt, Nummer statt Haken)
    const fertig=laeuft&&!a&&(st.fertig||[]).includes(k.id);
    const lz=laeuft&&!st.pruefung?(jetzt?"sammelt":fertig?"lauf-fertig":"lauf-wartet"):"";
    const nrInhalt=jetzt||meldetAn?`<span class="dreh mini"></span>`:fertig?`<span class="haken">&#10003;</span>`:`${i+1}`;
    return `<div class="eintrag ${auswahl===k.id?"gew":""} ${a&&!meldetAn?"abgemeldet":""} ${meldetAn?"sammelt":lz}" data-acc="${esc(k.id)}" draggable="true" title="${esc(tx("Wird als {n}. eingesammelt",{n:i+1}))}"><span class="nrslot"><span class="nr">${nrInhalt}</span></span><div class="avwrap">${av}${a&&!(meldetAn&&lg.phase!=="aktualisieren")?`<span class="avwarn" title="${tx("Abgemeldet")}">!</span>`:eigenAus?`<span class="avwarn pause" title="${tx("Automatik für diesen Account aus")}"><svg viewBox="0 0 10 10"><rect x="2" y="2" width="2.2" height="6" rx=".6"/><rect x="5.8" y="2" width="2.2" height="6" rx=".6"/></svg></span>`
      :`<span class="avwarn play ${D.automatik?"":"ruht"}" title="${D.automatik?tx("Wird automatisch eingesammelt"):tx("Automatik ist oben insgesamt pausiert")}"><svg viewBox="0 0 10 10"><path d="M3.3 2.2v5.6a.5.5 0 0 0 .76.43l4.4-2.8a.5.5 0 0 0 0-.86l-4.4-2.8a.5.5 0 0 0-.76.43z"/></svg></span>`}</div>
      <div class="n"><b>${esc(k.name||tx("Neuer Account"))}</b><span><em class="mail">${meldetAn?tx({fenster:"Anmeldung läuft …",pruefen:"Anmeldung wird geprüft …",startet:"Angemeldet, startet …",aktualisieren:"Wird aktualisiert …"}[lg.phase]||"Anmeldung läuft …"):jetzt?(st.code?tx("Löst Code ein"):tx("Sammelt ein"))+(st.spiel?" · "+esc(spielName(st.spiel)):" …"):esc(k.email||tx("Name folgt beim nächsten Lauf"))}</em></span></div><button class="zahn" data-zahn="${esc(k.id)}" title="${tx("Einstellungen (oder Doppelklick)")}">&#9881;</button>
</div>`;}).join("")
    :(D.anmeldung?"":`<div class="leer" style="padding:16px">${tx("Noch keine Accounts.")}</div>`);
  if(D.anmeldung)kontenHtml+=`<div class="eintrag wartet"><span class="nr">+</span><div class="avatar"><span class="dreh"></span></div>
    <div class="n"><b>${tx("Neuer Account")}</b><span>${tx("Im Anmeldefenster einloggen. Es schließt sich danach von selbst.")}</span></div></div>`;
  // Liste nur bei echter Aenderung neu schreiben. Neue Elemente starten ihre Animation dann
  // an derselben Stelle wie die alten (Phase an der Uhr ausgerichtet), es springt also nichts.
  if(kontenHtml!==letzteKontenHtml){letzteKontenHtml=kontenHtml;const k=$("konten"),t=performance.now();
    k.style.setProperty("--ph1",`-${(t%2400)/1000}s`);k.style.setProperty("--ph2",`-${(t%2800)/1000}s`);k.innerHTML=kontenHtml;}

  const lauftJetzt=document.querySelector("#konten .eintrag.sammelt");
  if(lauftJetzt&&lauftJetzt.dataset.acc!==letzterLaufAcc){letzterLaufAcc=lauftJetzt.dataset.acc;lauftJetzt.scrollIntoView({block:"nearest",behavior:"smooth"});}
  if(!laeuft)letzterLaufAcc="";
  // Verlauf, nach Tagen gruppiert
  // Unbekannte taegliche Geschenke: am selben Tag ist das Geschenk fuer alle gleich -> von anderem Account uebernehmen
  // pro Tag+Spiel: welcher Account hatte welches bekannte taegliche Geschenk
  const bekanntTag={};
  for(const r of D.verlauf)for(const [sp,e] of Object.entries(r.spiele))if(e.status==="eingefordert")for(const i of e.items){const o=item(i);
    if(o.kategorie==="Tägliches Geschenk"&&o.text!=="Belohnung"){const k=tag(r.zeit)+"|"+sp;(bekanntTag[k]=bekanntTag[k]||[]).push({a:acc(r),o});}}
  const feed=[];
  for(const r of [...v].reverse())for(const [s,e] of Object.entries(r.spiele))if(e.status==="eingefordert")for(const i of e.items){
    let o=item(i);
    if(o.text==="Belohnung"&&o.kategorie==="Tägliches Geschenk"){
      // nur von ANDEREN Accounts uebernehmen, deren Geschenk dieser Account nicht schon hat
      const eigene=new Set(e.items.map(x=>normTxt(item(x).text)));
      const tg=(D.tagesgeschenke||{})[tag(r.zeit)+"|"+s];
      const b=(bekanntTag[tag(r.zeit)+"|"+s]||[]).find(x=>x.a!==acc(r)&&!eigene.has(normTxt(x.o.text)));
      if(tg&&!eigene.has(normTxt(tg.text)))o=item({text:tg.text,kategorie:o.kategorie,bild:o.bild||tg.bild||""});
      else if(b)o={...o,text:b.o.text,bild:o.bild||b.o.bild};}
    feed.push({...o,s,zeit:r.zeit,a:acc(r),anzeige:o.text==="Belohnung"||o.text==="Geschenk"?tx(o.text):o.text,code:r.quelle==="code"?(r.code||""):null});}
  const gefiltert=filter.size?feed.filter(f=>filter.has(f.s)):feed;
  // Lueckenloser Kalender: jeder Tag vom ersten Lauf bis heute, auch Tage ohne Belohnungen
  const proTag={};
  for(const f of gefiltert){const l=(proTag[tag(f.zeit)]??=[]);
    if(!l.some(x=>x.s===f.s&&x.zeit!==f.zeit&&x.code===f.code&&normTxt(x.text)===normTxt(f.text)))l.push(f);}   // gleiche Belohnung aus einem anderen Lauf nur einmal
  const tage=[];
  // immer mindestens 7 Tage, auch vor dem ersten Lauf (dann einfach ohne Belohnungen, wie ausgelassene Tage)
  ersterLauf="";
  if(v.length){const erster=v.map(r=>tag(r.zeit)).filter(Boolean).sort()[0]||heute();ersterLauf=erster;const d=new Date(heute()+"T12:00");
    while(tage.length<3660){const t=d.toLocaleDateString("sv-SE");tage.push({t,l:proTag[t]||[]});if(t<=erster&&tage.length%7===0)break;d.setDate(d.getDate()-1);}}
  // Spalten: verknuepfte Spiele des Accounts (bzw. der Filter), Zeilen: Tage
  const KURZ={"Tägliches Geschenk":tx("Täglich"),"Wochengeschenk":tx("Wöchentlich"),"Gratisangebot":tx("Gratisangebot"),"Storebonus":tx("Storebonus"),"Community":tx("Community")};
  const spalten=alleSpiele.filter(x=>(aktiv(x)||archivSpiele.includes(x))&&(!filter.size||filter.has(x)));
  // Ein Tag auf einmal, Wechsel per Pfeilen, Tagesstreifen oder Pfeiltasten
  // Waehlbar sind nur heute und Tage mit Belohnungen; leere oder ausgelassene Tage werden uebersprungen
  for(const x of tage)x.ok=x.t===heute()||x.l.length>0;
  let idx=tagWahl?tage.findIndex(x=>x.t===tagWahl&&x.ok):0;if(idx<0){idx=0;tagWahl=null;}
  const leerTxt=filter.size?tx("Für diese Spiele wurde noch nichts eingesammelt."):tx("Für diesen Account wurde noch nichts eingesammelt.");
  const kurzDatum=t=>new Date(t+"T12:00").toLocaleDateString(LOC,{day:"2-digit",month:"2-digit"});
  const wtag=t=>new Date(t+"T12:00").toLocaleDateString(LOC,{weekday:"short"}).replace(".","");
  // Streifen: Erste Seite = heute und die 6 Tage davor. Alles davor in Kalenderwochen, Montag links.
  // Pfeile blaettern ganze Seiten (Wochen), Mausrad/Pfeiltasten tageweise. Neueste Tage rechts.
  const proT=Object.fromEntries(tage.map(x=>[x.t,x]));
  const plus=(t,n)=>{const d=new Date(t+"T12:00");d.setDate(d.getDate()+n);return d.toLocaleDateString("sv-SE");};
  const ersteSeiteAb=plus(heute(),-6);
  const fensterFuer=t=>{   // 7 Datumswerte, neueste zuerst
    if(t>=ersteSeiteAb)return Array.from({length:7},(_,i)=>plus(heute(),-i));
    const d=new Date(t+"T12:00");const mo=plus(t,-((d.getDay()+6)%7));
    return Array.from({length:7},(_,i)=>plus(mo,6-i));};
  const tagObj=t=>proT[t]||{t,l:[],ok:false};
  const fensterT=fensterFuer((tage[idx]||{t:heute()}).t),fenster=fensterT.map(tagObj);
  const ersteSeite=fensterT[0]===heute();
  const aeltester=tage.length?tage[tage.length-1].t:heute();
  // Ziel der Pfeile: derselbe Wochentag eine Woche frueher/spaeter. Ist der leer, der naechstgelegene
  // waehlbare Tag dieser Seite; gibt es dort keinen, eine weitere Woche weiter.
  const sel=(tage[idx]||{t:heute()}).t;
  const aeltesterOk=(tage.slice().reverse().find(x=>x.ok)||{t:heute()}).t;
  const abstand=(a,b)=>Math.abs(new Date(a+"T12:00")-new Date(b+"T12:00"));
  const zielSeite=richtung=>{let t=plus(sel,7*richtung);
    for(let n=0;n<600;n++){
      if(richtung>0&&t>heute())t=heute();
      const f=fensterFuer(t);if(richtung<0&&f[0]<aeltester)return null;
      const kand=f.map(tagObj).filter(x=>x.ok&&(richtung<0?x.t<fensterT[6]:x.t>fensterT[0]));   // nur ausserhalb der jetzigen Seite
      if(kand.length)return kand.sort((a,b)=>abstand(a.t,t)-abstand(b.t,t))[0].t;
      if(richtung>0&&t===heute())return null;t=plus(t,7*richtung);}return null;};
  // Auf der letzten Seite springt ein weiterer Klick ganz ans Ende: links zum aeltesten Tag, rechts auf heute
  let aelter=zielSeite(-1);if(!aelter&&sel!==aeltesterOk)aelter=aeltesterOk;
  const neuer=ersteSeite?(sel!==heute()?heute():null):zielSeite(1);
  // Tage in Folge, an denen fuer diesen Account eingesammelt wurde (auch ohne Belohnung; heute zaehlt mit, sonst ab gestern)
  const mitBeute=new Set(v.map(r=>tag(r.zeit)));
  let serie=0;{const d=new Date(heute()+"T12:00");if(!mitBeute.has(heute()))d.setDate(d.getDate()-1);
    while(mitBeute.has(d.toLocaleDateString("sv-SE"))){serie++;d.setDate(d.getDate()-1);}}
  const tg=tage[idx];
  const nav=tage.length?`<div class="tagnav">
      <div class="tagtitel"><b><span class="tt">${esc(tagTxt(tg.t))}${[tx("Heute"),tx("Gestern")].includes(tagTxt(tg.t))?`<i class="wtag"> · ${new Date(tg.t+"T12:00").toLocaleDateString(LOC,{weekday:"long"})}</i>`:""}</span></b><span>${new Date(tg.t+"T12:00").toLocaleDateString(LOC,{day:"numeric",month:"long",year:"numeric"})}</span></div>
      ${serie>1?`<span class="flamme" id="serie-nav" title="${esc(tx("{n} Tage in Folge eingesammelt",{n:serie}))}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.07-2.14-.22-4.05 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg><b>${serie}</b></span>`:""}
      <button class="seitenpfeil" data-seite="${aelter||""}" ${aelter?"":"disabled"} title="${tx("Frühere Tage")}">&#8249;</button>
      <div class="streifen ${fensterRichtung(fenster[0]&&fenster[0].t)}">${fenster.map(x=>`<button class="tagchip ${x.t===tg.t?"an":""} ${x.t===heute()?"heute":""} ${x.ok?"":"tagleer"}" data-tag="${x.t}" ${x.ok?"":"disabled"} title="${x.l.length?tx("{n} Belohnungen",{n:x.l.length}):tx("Keine Belohnungen")}">
        <span class="wt">${x.t===heute()&&tx("Heute").length<=6?tx("Heute"):esc(wtag(x.t))}</span><b>${kurzDatum(x.t)}</b><i class="${x.l.length?"voll":""}">${x.l.length||"&ndash;"}</i></button>`).join("")}</div>
      <button class="seitenpfeil" data-seite="${neuer||""}" ${neuer?"":"disabled"} title="${tx("Spätere Tage")}">&#8250;</button>
      <div class="tagwerk"><button class="heuteknopf" id="heute-knopf" ${sel===heute()?"disabled":""} title="${tx("Zu heute springen")}">${tx("Heute")}</button>
      <button class="kalknopf ${kalOffen?"an":""}" id="kal-knopf" title="${tx("Kalender öffnen")}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="16" rx="3"/><path d="M3 10h18M8 3v4M16 3v4"/></svg></button></div></div>`:"";
  const html=spalten.length?nav+`<div class="feedliste"><table class="matrix einzeltag${spalten.length>5?" dicht":""}"><thead><tr>${spalten.map(x=>
      {const [st,kl,erkl]=spielStatus(x);const link=verkn(x)&&aktiv(x)&&!selAbg;
      return `<th class="${verkn(x)||archivSpiele.includes(x)?"":"grau"} ${link?"klickbar":""}" ${link?`data-store="${esc(x)}" title="${esc(spielName(x))}: ${tx("Store mit diesem Account öffnen")}${erkl?"&#10;"+esc(erkl):""}"`:`title="${esc(spielName(x))}${erkl?"&#10;"+esc(erkl):""}"`}><div class="sk"><i style="background:${farbe(x)}"></i>${spielLogo(x,"m")}
        <div class="skt ${link?"mitlink":""}"><span>${esc(spielName(x))}</span><em class="kstat ${kl}" ${erkl?`title="${esc(erkl)}"`:""}>${st}</em>
        ${link?`<em class="kstore">${tx("Zum Store")} ›</em>`:""}</div></div></th>`;}).join("")}</tr></thead><tbody>${
    !tg?`<tr><td colspan="${spalten.length}" style="color:var(--muted);padding:30px 16px">${leerTxt}</td></tr>`:
      `<tr>${spalten.map(x=>{
        const its=tg.l.filter(f=>f.s===x);
        return its.length?`<td><div class="beute">${its.map(f=>`<div class="preis" title="${esc(f.anzeige)} · ${esc(tx("{zeit} Uhr",{zeit:uhr(f.zeit)}))}">${itemThumb(f,f.s)}<div><b>${esc(f.anzeige).replace(/^(\d[\d.,]*) /,"$1&nbsp;")}</b><span>${f.code!==null?`<em class="codetag" title="${tx("Per Store-Code freigeschaltet")}${f.code?": "+esc(f.code):""}">${CODE_SVG}Code</em>`:esc(KURZ[f.kategorie]||f.kategorie||"")}</span></div></div>`).join("")}</div></td>`
          :(verkn(x)||archivSpiele.includes(x)?`<td><div class="leerzelle">–</div></td>`:`<td class="grau"></td>`);}).join("")}</tr>`}</tbody></table></div>`:"";
  $("feed").innerHTML=html||`<div class="leer">${leerTxt}</div>`;
  {const neuerTag=(tg?tg.t:"")+"|"+auswahl;   // nur bei echtem Tages- oder Accountwechsel animieren, nicht bei jeder Abfrage
   if(neuerTag!==letzterTagAnim){const tb=$("feed").querySelector(".matrix tbody");if(tb&&letzterTagAnim)tb.classList.add("wechsel");letzterTagAnim=neuerTag;}}
  $("feed").querySelectorAll("[data-tag]").forEach(b=>b.onclick=()=>{tagWahl=b.dataset.tag===tage[0].t?null:b.dataset.tag;render();});
  tagListe=tage;tagIndex=idx;

  {const hk=$("heute-knopf");if(hk)hk.onclick=()=>{tagWahl=null;kalZu();render();};}
  // Seitenpfeile: neueste waehlbare Tag der Zielseite wird gewaehlt
  $("feed").querySelectorAll("[data-seite]").forEach(b=>b.onclick=()=>{const z=b.dataset.seite;if(!z)return;
    tagWahl=z===heute()?null:z;render();});
  {const kk=$("kal-knopf");if(kk)kk.onclick=e=>{e.stopPropagation();kalOffen?kalZu():kalAuf(tg.t);};}
  if(kalOffen)kalZeichnen();
  weich($("konten"));{const fl=$("feed").querySelector(".feedliste"),th=fl&&fl.querySelector("thead");
    if(fl){weich(fl);if(th)fl.style.setProperty("--kopfh",th.offsetHeight+"px");}}
  if(codeOffen)codeDialog(true);
  if(kontoOffen)kontoEinstellungen(kontoOffen,true);
  hoeheAngleichen();{navBeob.disconnect();for(const n of document.querySelectorAll(".tagnav,.matrix thead"))navBeob.observe(n);}

  textEinpassen();requestAnimationFrame(textEinpassen);


  // Ereignisse
  document.querySelectorAll("[data-acc]").forEach(el=>el.onclick=e=>{if(e.target.closest("button"))return;
    auswahl=el.dataset.acc;filter.clear();render();});
  document.querySelectorAll("[data-acc]").forEach(el=>el.ondblclick=e=>{if(e.target.closest("button"))return;kontoEinstellungen(el.dataset.acc);});
  let ziehId=null;
  document.querySelectorAll("[data-acc]").forEach(el=>{
    el.ondragstart=e=>{ziehId=el.dataset.acc;zieht=true;el.classList.add("zieh");e.dataTransfer.effectAllowed="move";};
    el.ondragend=()=>{zieht=false;document.querySelectorAll("[data-acc]").forEach(x=>x.classList.remove("zieh","drop-oben","drop-unten"));};
    el.ondragover=e=>{e.preventDefault();const r=el.getBoundingClientRect();const oben=e.clientY<r.top+r.height/2;
      el.classList.toggle("drop-oben",oben);el.classList.toggle("drop-unten",!oben);};
    el.ondragleave=()=>el.classList.remove("drop-oben","drop-unten");
    el.ondrop=e=>{e.preventDefault();const ziel=el.dataset.acc;const oben=el.classList.contains("drop-oben");zieht=false;
      if(!ziehId||ziehId===ziel)return render();
      const ids=D.accounts.map(k=>k.id).filter(i=>i!==ziehId);let pos=ids.indexOf(ziel)+(oben?0:1);ids.splice(pos,0,ziehId);
      D.accounts.sort((a,b)=>ids.indexOf(a.id)-ids.indexOf(b.id));render();post("/api/konto/reihenfolge",{ids});};});
  document.querySelectorAll("[data-zahn]").forEach(b=>b.onclick=()=>kontoEinstellungen(b.dataset.zahn));
  document.querySelectorAll("[data-store]").forEach(a=>a.onclick=e=>{e.preventDefault();e.stopPropagation();
    if(D.accounts.some(k=>k.id===auswahl))post("/api/store",{id:auswahl,spiel:a.dataset.store});
    else window.open("https://store.supercell.com/"+SPR+"/"+a.dataset.store,"_blank","noopener");});
  document.querySelectorAll(".schalter.klein").forEach(l=>{l.onclick=e=>e.stopPropagation();l.onmousedown=e=>e.stopPropagation();});

  document.querySelectorAll("[data-einzeln]").forEach(b=>b.onclick=()=>{b.disabled=true;b.textContent=tx("Läuft …");post("/api/jetzt",{id:b.dataset.einzeln});});
  document.querySelectorAll("#h-mehr [data-login]").forEach(b=>b.onclick=()=>anmelden(b.dataset.login));


  }

function kontoEinstellungen(id,nurAktualisieren){
  const k=D.accounts.find(x=>x.id===id);if(!k){schliessen("kontomodal");return;}
  kontoOffen=id;
  const ids=D.accounts.map(x=>x.id),pos=ids.indexOf(id);
  const spiele=Object.entries(k.spiele||{});
  let letzter=null;for(const r of D.verlauf)if(acc(r)===id)letzter=r;
  const istAbg=!!letzter&&Object.values(letzter.spiele).some(e=>e.status==="abgemeldet");
  const lg=loginAktiv();const akt=!!lg&&lg.id===id&&lg.phase==="aktualisieren";const meldetAn=!!lg&&lg.id===id&&!akt;
  // beim Neuzeichnen (jede Abfrage) nur aufbauen, wenn sich fuer diesen Dialog etwas geaendert hat
  const sig=JSON.stringify([id,k,akt,istAbg,D.automatik,(D.pausiert||[]).includes(id),!!lg&&lg.id===id&&lg.phase]);
  if(nurAktualisieren&&sig===kontoSig)return;kontoSig=sig;
  $("km-titel").textContent=k.name||tx("Neuer Account");
  $("km-inhalt").innerHTML=`
    <div class="gruppe"><h3>${tx("KONTO")}</h3><div style="display:flex;align-items:center;gap:14px">
      ${k.avatar?`<div class="avatar bild" style="width:52px;height:52px"><img src="/images/${encodeURIComponent(k.avatar)}" alt=""></div>`:""}
      <div style="flex:1"><div style="color:var(--muted);font-size:13px">${esc(k.email||tx("Name und E-Mail folgen beim nächsten Lauf"))}</div>
      ${istAbg?`<div style="color:var(--warn);font-size:12px">${tx("Abgemeldet")}</div>`:k.aktualisiert?`<div style="color:var(--faint);font-size:12px">${tx("Kontodaten vom {datum}",{datum:new Date(k.aktualisiert).toLocaleDateString(LOC)})}</div>`:""}</div>
      ${meldetAn?`<button class="primaer mitkreis" disabled><span class="dreh mini"></span>${tx("Anmeldung läuft")}</button>`
        :istAbg?`<button class="primaer" data-km="login">${tx("Anmelden")}</button>`
        :akt?`<button data-km="aktualisieren" disabled class="mitkreis"><span class="dreh mini"></span>${tx("Wird aktualisiert")}</button>`:`<button data-km="aktualisieren">${tx("Aktualisieren")}</button>`}</div></div>
    <div class="gruppe autozeile"><div><b>${tx("Automatisch einsammeln")}</b>
      <span>${!D.automatik?tx("Gilt, sobald die Automatik oben wieder aktiv ist"):tx("Täglich zusammen mit den anderen Accounts")}</span></div>
      <label class="schalter"><input type="checkbox" data-kauto ${!(D.pausiert||[]).includes(id)?"checked":""}><span></span></label></div>
    ${spiele.length?`<div class="gruppe"><h3>${tx("SPIELE")}</h3><div class="werte">${spiele.map(([s,i])=>`<div class="wert">${spielLogo(s)}<div class="wn">${esc(spielName(s))}${i.verknuepft!==false&&(i.spieler||i.name)?`<span class="sp">${esc(i.spieler||i.name)}</span>`:""}</div>
      <div class="wv">${i.verknuepft===false?tx("Nicht verknüpft"):esc(werteTxt(i.werte||tx("Verknüpft"))).replace(" · ","<br>")}</div></div>`).join("")}</div></div>`:""}

    <div class="gefahrzone"><p>${tx("Entfernt die gespeicherte Anmeldung. Für diesen Account wird danach nicht mehr eingesammelt.")}</p>
      <button class="gefahr" data-km="weg">${tx("Account entfernen")}</button></div>`;
  const tausch=(a,b)=>{const n=[...ids];[n[a],n[b]]=[n[b],n[a]];post("/api/konto/reihenfolge",{ids:n});};
  $("km-inhalt").querySelectorAll("[data-km]").forEach(b=>b.onclick=()=>{const a=b.dataset.km;
    if(a==="hoch")tausch(pos,pos-1);
    if(a==="runter")tausch(pos,pos+1);
    if(a==="login")anmelden(id);
    if(a==="einzeln"){b.disabled=true;b.textContent=tx("Läuft …");post("/api/jetzt",{id});}
    if(a==="aktualisieren"){loginVorab={id,phase:"aktualisieren",bis:Date.now()+20000};schnell(20000);render();post("/api/konto/aktualisieren",{id});}
    if(a==="weg"&&confirm(tx("Account „{name}“ wirklich entfernen?",{name:k.name||tx("Neuer Account")})+"\n\n"+tx("Fügst du ihn später wieder hinzu, erscheint der bisherige Verlauf wieder."))){post("/api/konto/entfernen",{id});schliessen("kontomodal");}});
  $("km-inhalt").querySelector("[data-kauto]").onchange=async e=>{await post("/api/automatik",{id,aktiv:e.target.checked});await laden();kontoEinstellungen(id,true);};
  if(!nurAktualisieren)$("kontomodal").classList.add("offen");
}
// Statuskarte links genau so hoch wie die Tagesleiste rechts (bis zur Linie ueber den Spielen)
// Monatskalender zum schnellen Springen: Tage mit Anzahl der Belohnungen, nur Tage seit dem ersten Lauf waehlbar
let kalOffen=false,kalMonat="";
function kalAuf(t){kalOffen=true;kalMonat=t.slice(0,7);kalAnsicht="tage";$("kal-knopf").classList.add("an");kalZeichnen();}
function kalZu(){kalOffen=false;$("kalpop").hidden=true;const k=$("kal-knopf");if(k)k.classList.remove("an");}
let kalAnsicht="tage";   // "tage" oder "monate" (Klick auf den Monatstitel)
function kalZeichnen(){
  const pop=$("kalpop"),knopf=$("kal-knopf");if(!knopf||!tagListe.length){kalZu();return;}
  const anz=Object.fromEntries(tagListe.map(x=>[x.t,x.l.length]));
  // Waehlbar: ab dem ersten echten Lauf, bis heute, und nur heute oder Tage mit Belohnungen
  const erster=ersterLauf||tagListe[tagListe.length-1].t,letzter=tagListe[0].t,gewaehlt=tagListe[tagIndex].t;
  const okTag=t=>t>=erster&&t<=letzter&&((anz[t]||0)>0||t===heute());
  const pad=n=>String(n).padStart(2,"0");
  const okMonat=ym=>{const [y,mo]=ym.split("-").map(Number);const n=new Date(y,mo,0).getDate();
    for(let d=1;d<=n;d++)if(okTag(`${ym}-${pad(d)}`))return true;return false;};
  const verschiebe=(ym,schritt)=>{let [y,mo]=ym.split("-").map(Number);   // naechster Monat mit waehlbaren Tagen
    for(let i=0;i<240;i++){mo+=schritt;if(mo<1){mo=12;y--;}if(mo>12){mo=1;y++;}const k=`${y}-${pad(mo)}`;
      if(k<erster.slice(0,7)||k>letzter.slice(0,7))return null;if(okMonat(k))return k;}return null;};
  const [j,m]=kalMonat.split("-").map(Number);
  let kopf,inhalt;
  if(kalAnsicht==="monate"){
    const ersterJ=+erster.slice(0,4),letzterJ=+letzter.slice(0,4);
    const monate=Array.from({length:12},(_,i)=>{const k=`${j}-${pad(i+1)}`;const name=new Date(j,i,1).toLocaleDateString(LOC,{month:"short"}).replace(".","");
      return okMonat(k)?`<button class="km ${k===kalMonat?"an":""}" data-kmo="${k}">${name}</button>`:`<span class="km aus">${name}</span>`;}).join("");
    kopf=`<button class="kpf" data-kj="-1" ${j<=ersterJ?"disabled":""}>&#8249;</button><button class="kmtitel" data-kansicht="tage">${j}</button>
      <button class="kpf" data-kj="1" ${j>=letzterJ?"disabled":""}>&#8250;</button>`;
    inhalt=`<div class="kmgrid">${monate}</div>`;
  }else{
    const tageImMonat=new Date(j,m,0).getDate(),versatz=(new Date(j,m-1,1).getDay()+6)%7;   // Montag zuerst
    let zellen="";for(let i=0;i<versatz;i++)zellen+="<span></span>";
    for(let d=1;d<=tageImMonat;d++){const t=`${j}-${pad(m)}-${pad(d)}`;const n=anz[t]||0;
      zellen+=okTag(t)?`<button class="kt ${t===gewaehlt?"an":""} ${t===heute()?"heute":""}" data-kt="${t}" title="${n?tx("{n} Belohnungen",{n}):tx("Keine Belohnungen")}"><b>${d}</b><i class="${n?"voll":""}">${n||"&ndash;"}</i></button>`
        :`<span class="kt aus"><b>${d}</b></span>`;}
    const titel=new Date(j,m-1,1).toLocaleDateString(LOC,{month:"long",year:"numeric"});
    kopf=`<button class="kpf" data-km2="-1" ${verschiebe(kalMonat,-1)?"":"disabled"}>&#8249;</button><button class="kmtitel" data-kansicht="monate" title="${tx("Monat oder Jahr wählen")}">${titel}</button>
      <button class="kpf" data-km2="1" ${verschiebe(kalMonat,1)?"":"disabled"}>&#8250;</button>`;
    // Wochentage in der gewaehlten Sprache, Montag zuerst (1.1.2024 war ein Montag)
    const wt=Array.from({length:7},(_,i)=>new Date(2024,0,1+i).toLocaleDateString(LOC,{weekday:"short"}).replace(".",""));
    inhalt=`<div class="kgrid">${wt.map(w=>`<em>${esc(w)}</em>`).join("")}${zellen}</div>`;
  }
  pop.innerHTML=`<div class="kkopf">${kopf}</div>${inhalt}`;
  pop.hidden=false;
  const r=knopf.getBoundingClientRect();pop.style.top=(r.bottom+8)+"px";
  pop.style.left=Math.max(12,r.right-pop.offsetWidth)+"px";   // rechtsbuendig unter dem Kalender-Knopf
  pop.querySelectorAll("[data-km2]").forEach(b=>b.onclick=e=>{e.stopPropagation();const k=verschiebe(kalMonat,+b.dataset.km2);if(k){kalMonat=k;kalZeichnen();}});
  pop.querySelectorAll("[data-kj]").forEach(b=>b.onclick=e=>{e.stopPropagation();kalMonat=`${j+(+b.dataset.kj)}-${pad(m)}`;kalZeichnen();});
  pop.querySelectorAll("[data-kansicht]").forEach(b=>b.onclick=e=>{e.stopPropagation();kalAnsicht=b.dataset.kansicht;kalZeichnen();});
  pop.querySelectorAll("[data-kmo]").forEach(b=>b.onclick=e=>{e.stopPropagation();kalMonat=b.dataset.kmo;kalAnsicht="tage";kalZeichnen();});
  pop.querySelectorAll("[data-kt]").forEach(b=>b.onclick=()=>{tagWahl=b.dataset.kt===letzter?null:b.dataset.kt;kalZu();render();});}
document.addEventListener("click",e=>{if(kalOffen&&!e.target.closest("#kalpop,#kal-knopf"))kalZu();});
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&kalOffen)kalZu();});
window.addEventListener("resize",()=>{if(kalOffen)kalZeichnen();});
function hoeheAngleichen(){const kopf=document.querySelector(".matrix thead")||document.querySelector(".tagnav"),feed=$("feed");if(!kopf||!feed)return;
  const h=Math.round(kopf.getBoundingClientRect().bottom-feed.getBoundingClientRect().top);   // bis zur Linie unter den Spielen
  // Die Oberkante der Account-Karte liegt genau auf der Linie unter den Spielen
  const luecke=parseFloat(getComputedStyle(document.querySelector(".links")).rowGap)||16;
  if(h>60)document.documentElement.style.setProperty("--kopfhoehe",Math.round(h-luecke)+"px");}
const navBeob=new ResizeObserver(()=>hoeheAngleichen());   // passt sich an, sobald Schrift/Inhalt fertig geladen sind
addEventListener("resize",()=>hoeheAngleichen());
// Lange Namen einzeilig halten: Schrift verkleinern, bis sie passt (14px bis 10.5px)
function textEinpassen(){document.querySelectorAll(".preis b").forEach(b=>{let g=14;b.style.fontSize="";
  while(b.scrollWidth>b.clientWidth&&g>11){g-=.5;b.style.fontSize=g+"px";}});}
if(document.fonts)document.fonts.ready.then(()=>textEinpassen());
// Pfeiltasten: links = frueherer Tag, rechts = spaeterer Tag
addEventListener("keydown",e=>{if(document.querySelector(".modal.offen")||/INPUT|TEXTAREA/.test(document.activeElement.tagName))return;
  let r;if(e.key==="ArrowLeft")r=1;else if(e.key==="ArrowRight")r=-1;else return;
  if(tagSchritt(r))e.preventDefault();});
// Einen waehlbaren Tag weiter: r=1 frueher, r=-1 spaeter (leere Tage werden uebersprungen)
function tagSchritt(r){let i=tagIndex;do i+=r;while(tagListe[i]&&!tagListe[i].ok);
  if(!tagListe[i])return false;tagWahl=i===0?null:tagListe[i].t;render();return true;}
// Mausrad/Touchpad ueber dem Tagesstreifen: hoch/links = frueher, runter/rechts = spaeter
let radSumme=0,radZeit=0;
$("feed").addEventListener("wheel",e=>{if(!e.target.closest(".tagnav"))return;e.preventDefault();
  const d=Math.abs(e.deltaX)>Math.abs(e.deltaY)?e.deltaX:e.deltaY;const jetzt=performance.now();
  if(jetzt-radZeit>400)radSumme=0;radZeit=jetzt;radSumme+=d;
  if(Math.abs(radSumme)>=60){tagSchritt(radSumme<0?1:-1);radSumme=0;}},{passive:false});
let groesseTimer;addEventListener("resize",()=>{clearTimeout(groesseTimer);groesseTimer=setTimeout(textEinpassen,150);});
function schliessen(id){$(id).classList.remove("offen");if(id==="kontomodal")kontoOffen=null;if(id==="codemodal")codeOffen=false;}

// Waehrend eines Updates (setup.ps1) ist der Server kurz weg: leise neu verbinden und danach die Seite
// automatisch neu laden, damit gleich die neue Version angezeigt wird.
let offline=0;
// Sofortige Rueckmeldung nach einem Klick: bis das Skript wirklich laeuft (ein paar Sekunden Startzeit),
// zeigt das Dashboard schon "Sammelt ein" und sperrt die Buttons. Echter Status ersetzt das automatisch.
let vorLauf=null;
function vorabStarten(extra){const ids=(extra&&extra.ids)||D.accounts.map(k=>k.id).filter(i=>!abgListe.includes(i)&&!(D.pausiert||[]).includes(i));
  vorLauf={start:Date.now(),bis:Date.now()+30000,st:{laeuft:true,vorab:true,aktuell:ids[0]||null,spiel:null,fertig:[],...(extra||{})}};
  schnell(30000);vorabAnwenden();render();}
function vorabAnwenden(){if(!vorLauf||!D)return;const st=D.status||{};
  const seit=Math.max(st.seit?new Date(st.seit).getTime():0,st.ende?new Date(st.ende).getTime():0);
  if(st.laeuft||Date.now()>vorLauf.bis||seit>=vorLauf.start-3000){vorLauf=null;return;}   // echter Lauf da oder schon vorbei
  D.status={...st,...vorLauf.st};}
// Neuanmeldung eines abgemeldeten Accounts: sofort Ladeanzeige, danach Phasen aus login.json
let loginVorab=null;
function loginAktiv(){if(D&&D.login){loginVorab=null;return D.login;}
  if(loginVorab&&Date.now()<loginVorab.bis)return loginVorab;return null;}
function anmelden(id){loginVorab={id,phase:"fenster",bis:Date.now()+20000};schnell(20000);render();post("/api/login",{id});}
async function laden(){if(zieht)return;try{const r=await fetch("/api/daten",{cache:"no-store"});if(!r.ok)throw 0;
  const neu=await r.json();if(offline){location.reload();return;}D=neu;vorabAnwenden();if(!zieht)render();}
  catch(e){offline++;if(offline>=2)hinweisZeigen(tx("Verbindung wird wiederhergestellt …"),"warn");}}
function hinweisZeigen(text,art){const h=$("hinweis");h.textContent=text?"\u26A0 "+text:"";h.className="hinweis "+(art||"");h.style.display=text?"":"none";}
async function post(p,body){try{const r=await fetch(p,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body||{})});const j=await r.json();if(j.meldung&&!r.ok)alert(tx(j.meldung));}catch(e){}laden();}
// ---- Store-Codes einloesen ----
let codeAuswahl=null,codeOffen=false,codeAnsicht="haupt",codeLauf=null,schnellBis=0;
const accName=id=>{const k=(D.accounts||[]).find(x=>x.id===id);return (k&&(k.name||k.email))||id;};
const CODE_SVG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8a2 2 0 0 0 2-2h14a2 2 0 0 0 2 2v2a2 2 0 0 0 0 4v2a2 2 0 0 0-2 2H5a2 2 0 0 0-2-2v-2a2 2 0 0 0 0-4z"/><path d="M14 6v2M14 11v2M14 16v2"/></svg>';
// Weiche Kanten fuer Scrollbereiche (Accountliste, Verlauf, Code-Dialog)
function weich(el){if(!el)return;el.classList.add("weich");
  const p=()=>{el.classList.toggle("oben",el.scrollTop>2);el.classList.toggle("unten",el.scrollTop+el.clientHeight<el.scrollHeight-2);};
  if(!el._weich){el._weich=1;el.addEventListener("scroll",p,{passive:true});new ResizeObserver(p).observe(el);}
  requestAnimationFrame(p);}
// Fortschritt genau dieses Codes: sofort sichtbar, live pro Account, danach Endergebnis
function laufAnsicht(){
  if(!codeLauf)return "";
  const st=D.status||{};const live=st.laeuft&&st.code===codeLauf.code;
  const fertigEintrag=!live&&(D.codes||[]).slice().reverse().find(c=>c.code===codeLauf.code&&new Date(c.zeit).getTime()>=codeLauf.start-120000);
  const erg=live?(st.code_erg||{}):fertigEintrag?(fertigEintrag.ergebnisse||{}):{};
  const ids=live&&st.code_ids?st.code_ids:codeLauf.ids;
  const symbol={ok:"&#10003;",abgelehnt:"&#10007;",fehler:"!",abgemeldet:"!",belegt:"&#8987;"};
  const MELD={ok:tx("Eingefordert"),abgemeldet:tx("Abgemeldet"),belegt:tx("Store-Fenster war offen, nicht versucht")};
  const fertig=!!fertigEintrag;
  const nFertig=ids.filter(i=>erg[i]).length;
  const zeilen=ids.map(pid=>{const e=erg[pid];
    if(e){const txt=e.status==="ok"?(e.items&&e.items.length?e.items.map(itxt).join(", "):MELD.ok):(e.meldung?tx(e.meldung):MELD[e.status]||e.status);
      return `<div class="cres ${e.status}"><i>${symbol[e.status]||"?"}</i><b>${esc(accName(pid)||pid)}</b><span>${esc(txt)}</span></div>`;}
    if(live&&st.aktuell===pid)return `<div class="cres jetzt"><i><span class="dreh mini"></span></i><b>${esc(accName(pid)||pid)}</b><span>${tx("Wird eingelöst …")}</span></div>`;
    return `<div class="cres wartet"><i>&middot;</i><b>${esc(accName(pid)||pid)}</b><span>${tx("Wartet")}</span></div>`;}).join("");
  const kopf=fertig?tx("Fertig"):live&&!st.vorab?tx("{n} von {m} erledigt",{n:nFertig,m:ids.length}):tx("Wird gestartet …");
  return `<div class="lkopf">${spielLogo(codeLauf.spiel,"s")}<div><b>${esc(codeLauf.code)}</b><span>${esc(spielName(codeLauf.spiel))}</span></div>
      <em class="${fertig?"gut":""}">${fertig?"":`<span class="dreh mini"></span>`}${kopf}</em></div>
    <div class="fbalken"><i style="width:${fertig?100:Math.round(nFertig/Math.max(ids.length,1)*100)}%"></i></div>
    <div class="cerg lliste">${zeilen}</div>
    <div class="cfuss">${fertig?`<button class="primaer" data-ansicht="haupt" data-neu="1">${tx("Weiteren Code einlösen")}</button>`
      :`<button class="gefahr" data-codestopp ${st.pid?"":"disabled"}>${tx("Abbrechen")}</button><span class="chinweis" style="margin:0">${tx("Läuft im Hintergrund weiter, auch wenn du das Fenster schließt.")}</span>`}</div>`;}
let codeSig="";
function codeDialog(nurAktualisieren){
  codeOffen=true;
  // Nur neu aufbauen, wenn sich fuer den Dialog wirklich etwas geaendert hat. Sonst wuerde er bei jeder
  // Abfrage (waehrend eines Laufs jede Sekunde) komplett neu gezeichnet: Buttons blitzen, Ladekreise springen.
  {const st=D.status||{};
   const sig=JSON.stringify([SPR,codeAnsicht,codeLauf,abgListe,D.codes,D.spiele,D.accounts.map(k=>[k.id,k.name,k.email,k.spiele]),
     st.laeuft,st.code,st.pruefung,st.geprueft,st.aktuell,st.fertig,st.code_erg,st.code_ids,st.vorab]);
   if(nurAktualisieren&&sig===codeSig&&$("cm-inhalt").firstChild)return;codeSig=sig;}
  const alt=$("cm-inhalt").querySelector("#cm-code");const alterCode=alt?alt.value:"";
  const alterScroll=($("cm-inhalt").querySelector("#cm-acc")||{}).scrollTop||0;
  const altesSpiel=($("cm-inhalt").querySelector("#cm-spiel")||{}).value;
  const abgIds=new Set(abgListe);
  const spiele=Object.entries(D.spiele||{}).filter(([k,e])=>typeof e!=="object"||e.aktiv!==false).map(([k])=>k);
  // Stores ohne Code-Eingabe (vom Skript nebenbei erkannt) sind sichtbar, aber nicht waehlbar
  const ohneCodes=new Set(spiele.filter(x=>{const e=(D.spiele||{})[x];return e&&typeof e==="object"&&e.codes===false;}));
  const codeSpiele=spiele.filter(x=>!ohneCodes.has(x));
  const laeuftCode=D.status&&D.status.laeuft&&D.status.code;
  const symbol={ok:"&#10003;",abgelehnt:"&#10007;",fehler:"!",abgemeldet:"!",belegt:"&#8987;"};
  const MELD={ok:tx("Eingefordert"),abgemeldet:tx("Abgemeldet"),belegt:tx("Store-Fenster war offen, nicht versucht")};
  const st=D.status||{};
  const laufHtml=laeuftCode?`<div class="codezeile lauf"><div class="ck">${spielLogo(st.spiel,"s")}<b>${esc(st.code)}</b><span>${esc(spielName(st.spiel))}</span><em><span class="dreh mini"></span></em></div>
      <div class="cerg">${(st.fertig||[]).map(pid=>`<div class="cres fertig"><i>&#10003;</i><b>${esc(accName(pid)||pid)}</b><span>${tx("Fertig")}</span></div>`).join("")}
      ${st.aktuell?`<div class="cres jetzt"><i><span class="dreh mini"></span></i><b>${esc(accName(st.aktuell)||st.aktuell)}</b><span>${tx("Wird eingelöst …")}</span></div>`:""}</div></div>`:"";
  const codesNeu=(D.codes||[]).slice().reverse();
  const verlaufHtml=codesNeu.slice(0,laeuftCode?2:3).map(c=>{const erg=Object.entries(c.ergebnisse||{});const nOk=erg.filter(([,e])=>e.status==="ok").length;
    return `<div class="codezeile"><div class="ck">${spielLogo(c.spiel,"s")}<b>${esc(c.code)}</b><span>${esc(spielName(c.spiel))} · ${new Date(c.zeit).toLocaleString(LOC,{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"})}</span><em class="${nOk?"gut":""}">${nOk}/${erg.length}</em></div>
      <div class="cerg">${erg.map(([pid,e])=>{const txt=e.status==="ok"?(e.items&&e.items.length?e.items.map(itxt).join(", "):MELD.ok):(e.meldung?tx(e.meldung):MELD[e.status]||e.status);
        return `<div class="cres ${e.status}"><i>${symbol[e.status]||"?"}</i><b>${esc(accName(pid)||pid)}</b><span title="${esc(txt)}">${esc(txt)}</span></div>`;}).join("")}</div></div>`;}).join("");
  const l0=codesNeu[0];
  const pruefLaeuft=D.status&&D.status.laeuft&&D.status.pruefung==="codes";
  const geprueft=spiele.map(x=>(D.spiele||{})[x]).filter(e=>e&&e.codes_geprueft).map(e=>e.codes_geprueft).sort().pop();
  const pruefKnopf=`<button type="button" class="pruefen" id="cm-pruefen" ${D.status&&D.status.laeuft?"disabled":""} title="${tx("Prüft, welche Stores Codes annehmen")} · ${geprueft?tx("Zuletzt geprüft: {datum}",{datum:new Date(geprueft).toLocaleString(LOC,{day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"})}):tx("Noch nie geprüft")}">${pruefLaeuft?`<span class="dreh mini"></span>${tx("Prüft {n}/{m}",{n:(D.status.geprueft||[]).length,m:spiele.length})}`
      :`<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 12a8 8 0 1 1-2.34-5.66"/><path d="M20 4v5h-5"/></svg>${tx("Stores prüfen")}`}</button>`;
  const zuletztKnopf=laeuftCode?`<button type="button" class="zuletzt" data-ansicht="lauf"><span class="dreh mini"></span>${tx("Wird eingelöst")} <b>›</b></button>`
    :l0?`<button type="button" class="zuletzt" data-ansicht="verlauf">${tx("Zuletzt eingelöst")} <b>›</b></button>`:"";
  $("cm-inhalt").innerHTML=`<div class="cstapel"><div class="cansicht ${codeAnsicht==="haupt"?"an":""}">
    <div class="gruppe"><h3>${tx("CODE")}</h3><label class="codebox" id="cm-box"><input id="cm-code" maxlength="40" autocomplete="off" autocapitalize="characters" spellcheck="false" inputmode="text" aria-label="Code"><div class="zellen" id="cm-zellen"></div></label>
      <div class="codeinfo"><span id="cm-info"></span><button type="button" class="link" id="cm-einf">${tx("Einfügen")}</button></div></div>
    <div class="gruppe"><h3 class="h3zeile"><span>${tx("SPIEL")} <span class="h3wert" id="cm-spielname"></span></span>${pruefKnopf}</h3><select id="cm-spiel" hidden>${spiele.map(x=>`<option value="${esc(x)}">${esc(spielName(x))}</option>`).join("")}</select>
      <div class="spielwahl" id="cm-spiele" style="--n:${Math.min(spiele.length,9)}">${spiele.map(x=>`<button type="button" class="sw ${ohneCodes.has(x)?"ohne":""}" data-sw="${esc(x)}" ${ohneCodes.has(x)?"disabled":""} title="${esc(spielName(x))}${ohneCodes.has(x)?": "+tx("Dieser Store hat keine Code-Eingabe"):""}" aria-label="${esc(spielName(x))}">${spielLogo(x,"m")}</button>`).join("")}</div></div>
    <div class="gruppe"><h3 class="h3zeile"><span>${tx("ACCOUNTS")} <span class="h3wert" id="cm-anzahl"></span></span><button type="button" class="pruefen" id="cm-alle"></button></h3><div class="cacc" id="cm-acc"></div></div>
    <div class="cfuss"><button class="primaer" id="cm-los" ${laeuftCode||(D.status&&D.status.laeuft)?'disabled data-sperre="1"':""}>${laeuftCode?tx("Wird eingelöst …"):D.status&&D.status.laeuft?(D.status.pruefung?tx("Wartet auf Prüfung …"):tx("Wartet auf laufenden Durchlauf …")):tx("Für ausgewählte einlösen")}</button>${zuletztKnopf}</div>
  </div>
  <div class="cansicht ${codeAnsicht==="lauf"?"an":""}">${laufAnsicht()}</div>
  <div class="cansicht ${codeAnsicht==="verlauf"?"an":""}">
    <button type="button" class="zurueck" data-ansicht="haupt">&#8249; ${tx("Zurück")}</button>
    <h3 class="vtitel">${tx("ZULETZT EINGELÖST")}</h3>
    ${laufHtml+verlaufHtml||`<div class="cleer">${tx("Noch kein Code eingelöst.")}</div>`}
    <p class="chinweis">${tx("Bei Problemen steht hier genau die Meldung des Stores.")}</p>
  </div></div>`;
  $("cm-pruefen").onclick=()=>{vorabStarten({pruefung:"codes",geprueft:[],aktuell:null,ids:[]});post("/api/codes-pruefen");};
  {const cs=$("cm-inhalt").querySelector("[data-codestopp]");if(cs)cs.onclick=e=>{e.stopPropagation();abbrechen();};}
  $("cm-inhalt").querySelectorAll("[data-ansicht]").forEach(b=>b.onclick=()=>{if(b.dataset.neu)codeLauf=null;codeAnsicht=b.dataset.ansicht;codeDialog(true);if(b.dataset.neu)setTimeout(()=>$("cm-code").focus(),30);});
  const f=$("cm-code");
  // Store-Codes: nur A-Z und 0-9, genau 12 Zeichen. Wie im Store werden Leerzeichen/Bindestriche beim Einfuegen entfernt.
  const sauber=x=>x.toUpperCase().replace(/[^A-Z0-9]/g,"").slice(0,12);
  const gueltig=x=>x.length===12;
  const zeichnen=()=>{const c=f.value,n=12,fokus=document.activeElement===f;
    let h="";for(let i=0;i<n;i++){if(i&&i%4===0)h+=`<i class="trenn"></i>`;
      h+=`<span class="zelle ${i<c.length?"voll":""} ${fokus&&(i===Math.min(c.length,n-1))?"cur":""}">${esc(c[i]||"")}</span>`;}
    $("cm-zellen").innerHTML=h;
    $("cm-box").classList.toggle("ok",gueltig(c));
    $("cm-info").innerHTML=gueltig(c)?`<b class="gut">&#10003; ${tx("Format passt")}</b>`
      :c.length?tx("{n} von 12 Zeichen",{n:c.length}):tx("12 Zeichen, nur Buchstaben und Zahlen");
    const los=$("cm-los");if(los&&!los.dataset.sperre)los.disabled=!gueltig(c)||!!los.dataset.keiner||!gewaehlt().length;
    // Alle/Keine und Zaehler
    const moeglich=[...$("cm-acc").querySelectorAll("[data-cid]:not(:disabled)")],an=gewaehlt().length;
    $("cm-anzahl").textContent=moeglich.length?`${an}/${moeglich.length}`:"";
    const alle=$("cm-alle");alle.hidden=!moeglich.length;alle.textContent=an===moeglich.length?tx("Keine auswählen"):tx("Alle auswählen");};
  const gewaehlt=()=>[...$("cm-acc").querySelectorAll("[data-cid]:checked")].map(c=>c.dataset.cid);
  f.value=sauber(alterCode);
  f.oninput=()=>{f.value=sauber(f.value);zeichnen();};
  f.onfocus=f.onblur=zeichnen;f.onkeyup=zeichnen;f.onclick=()=>{f.setSelectionRange(f.value.length,f.value.length);zeichnen();};
  f.onkeydown=e=>{if(e.key==="Enter"&&gueltig(f.value)&&!$("cm-los").disabled)$("cm-los").click();};
  $("cm-einf").onclick=async()=>{try{f.value=sauber(await navigator.clipboard.readText());}catch(e){}f.focus();zeichnen();};
  $("cm-spiel").value=altesSpiel&&codeSpiele.includes(altesSpiel)?altesSpiel:(codeSpiele[0]||"");
  // Nur Accounts anbieten, die das gewaehlte Spiel verknuepft haben (und angemeldet sind)
  const accListe=()=>{const sp=$("cm-spiel").value;
    const zeile=(k,grund)=>`<label class="${grund?"aus":""}"><input type="checkbox" data-cid="${esc(k.id)}" ${grund?"disabled":(codeAuswahl?(codeAuswahl.has(k.id)?"checked":""):"checked")}> ${esc(k.name||k.email||k.id)}${grund?` <em>${grund}</em>`:""}</label>`;
    const ja=[],nein=[];
    for(const k of D.accounts){const ks=k.spiele||{};const ohne=Object.keys(ks).length&&!(ks[sp]&&ks[sp].verknuepft!==false);
      const grund=abgIds.has(k.id)?tx("abgemeldet"):ohne?tx("nicht verknüpft"):"";(grund?nein:ja).push(zeile(k,grund));}
    // Immer alle Accounts in festen Zeilen: moegliche zuerst, nicht moegliche ausgegraut dahinter -> Fensterhoehe bleibt gleich
    $("cm-acc").innerHTML=ja.join("")+nein.join("");
    weich($("cm-acc"));
    const los=$("cm-los");if(los&&!los.dataset.sperre){los.dataset.keiner=ja.length&&sp?"":"1";
      los.textContent=ja.length?tx("Für ausgewählte einlösen"):tx("Kein Account möglich");}
    $("cm-spiele").querySelectorAll("[data-sw]").forEach(b=>b.classList.toggle("an",b.dataset.sw===sp));
    $("cm-spielname").textContent=spielName(sp);};
  accListe();$("cm-acc").scrollTop=alterScroll;
  $("cm-acc").onchange=()=>{codeAuswahl=new Set(gewaehlt());zeichnen();};
  $("cm-alle").onclick=()=>{const m=[...$("cm-acc").querySelectorAll("[data-cid]:not(:disabled)")];const an=m.every(c=>c.checked);
    m.forEach(c=>c.checked=!an);codeAuswahl=new Set(gewaehlt());zeichnen();};$("cm-spiel").onchange=()=>{codeAuswahl=null;accListe();zeichnen();};
  $("cm-spiele").querySelectorAll("[data-sw]").forEach(b=>b.onclick=()=>{$("cm-spiel").value=b.dataset.sw;codeAuswahl=null;accListe();if(!f.value)f.focus();zeichnen();});
  zeichnen();
  $("cm-los").onclick=async()=>{const code=f.value.trim();const ids=[...$("cm-inhalt").querySelectorAll("[data-cid]:checked")].map(c=>c.dataset.cid);
    if(!gueltig(code)){f.focus();return;}if(!ids.length)return;
        // Sofort umschalten, nicht erst auf das Skript warten
    codeLauf={code,spiel:$("cm-spiel").value,ids,start:Date.now()};codeAnsicht="lauf";f.value="";
    vorabStarten({ids,code,spiel:codeLauf.spiel,code_ids:ids,code_erg:{}});
    await post("/api/code",{code,spiel:codeLauf.spiel,ids});await laden();};
  if(!nurAktualisieren){codeAnsicht=D.status&&D.status.laeuft&&D.status.code&&codeLauf?"lauf":"haupt";codeDialog(true);$("codemodal").classList.add("offen");setTimeout(()=>$("cm-code").focus(),50);}
}
$("b-code").onclick=()=>codeDialog();
async function abbrechen(){await post("/api/abbrechen");vorLauf=null;await laden();}
$("b-jetzt").onclick=()=>{if($("b-jetzt").classList.contains("abbruch")){abbrechen();return;}if(D.status&&D.status.laeuft)return;vorabStarten();post("/api/jetzt");};
let autoKlick=false;
statisch();
$("auto").onchange=async e=>{autoKlick=true;await post("/api/automatik",{aktiv:e.target.checked});autoKlick=false;};
$("b-einzeln").onclick=e=>{const d=e.currentTarget.dataset;if(e.currentTarget.classList.contains("abbruch")){abbrechen();return;}
  if(D.status&&D.status.laeuft)return;vorabStarten({ids:[d.id],nur:d.id});post("/api/jetzt",{id:d.id});};
$("b-plus").onclick=()=>post("/api/login",{});
$("b-sprache").onclick=e=>{e.stopPropagation();$("sprpop").hidden?sprAuf():sprZu();};
document.addEventListener("click",e=>{if(!$("sprpop").hidden&&!e.target.closest("#sprpop,#b-sprache"))sprZu();});
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&!$("sprpop").hidden)sprZu();});
window.addEventListener("resize",()=>{if(!$("sprpop").hidden)sprAuf();});
// Noch keine Sprache gespeichert: die erkannte uebernehmen, damit auch der Store in dieser Sprache laeuft
if(!I18N.sprachen.includes(I18N.sprache))post("/api/sprache",{sprache:SPR});




document.addEventListener("keydown",e=>{if(e.key==="Escape"){schliessen("kontomodal");schliessen("sprmodal");}});



document.querySelectorAll(".modal").forEach(m=>{m.onclick=e=>{if(e.target===m||e.target.hasAttribute("data-zu"))schliessen(m.id);};});
// Bilder, die oben an die Kante stossen (von Supercell knapp zugeschnitten), oben weich ausblenden
const kantenCache={};
function kantePruefen(img){const src=img.getAttribute("src");if(kantenCache[src]!==undefined){img.classList.toggle("kante",kantenCache[src]);return;}
  const go=()=>{try{const w=img.naturalWidth,h=img.naturalHeight,zeilen=Math.max(2,Math.round(h*0.04));
    const c=document.createElement("canvas");c.width=w;c.height=zeilen;const x=c.getContext("2d");x.drawImage(img,0,0);
    const d=x.getImageData(0,0,w,zeilen).data;let maxBreite=0;
    for(let y=0;y<zeilen;y++){let n=0;for(let xx=0;xx<w;xx++)if(d[(y*w+xx)*4+3]>60)n++;maxBreite=Math.max(maxBreite,n);}
    const k=maxBreite>=Math.max(3,w*0.06);kantenCache[src]=k;img.classList.toggle("kante",k);}catch(e){kantenCache[src]=false;}};
  img.complete&&img.naturalWidth?go():img.addEventListener("load",go,{once:true});}
new MutationObserver(()=>document.querySelectorAll('.thumb:not(.logo) img[src^="/images/"]:not([data-k])').forEach(i=>{i.dataset.k=1;kantePruefen(i);})).observe(document.body,{childList:true,subtree:true});
// Fehlende Bilder: leere Kachel statt kaputtem Bildsymbol
document.addEventListener("error",e=>{const t=e.target;if(t.tagName==="IMG"&&t.closest(".thumb"))t.remove();},true);
// Alle 10 s aktualisieren, waehrend des Einsammelns alle 1,5 s (fuer die Fortschrittsanzeige)
// Abfrage-Takt: normal alle 10 s, waehrend etwas laeuft jede Sekunde. Nach einem Klick sofort schneller.
let taktZeit=null;
async function takt(){clearTimeout(taktZeit);if(!document.hidden)await laden();
  taktZeit=setTimeout(takt,offline||(D&&D.status&&D.status.laeuft)||(D&&D.login)||Date.now()<schnellBis?1000:10000);}
function schnell(ms){schnellBis=Date.now()+ms;clearTimeout(taktZeit);taktZeit=setTimeout(takt,700);}
takt();
document.addEventListener("visibilitychange",()=>{if(!document.hidden)laden();});
</script></body></html>"""

if __name__ == "__main__":
    main()
