"""
Supercell Store: holt automatisch alle kostenlosen Geschenke ab.

Aufrufe:
    pythonw freebies.py              automatischer Lauf (nur wenn etwas faellig ist)
    pythonw freebies.py --force      Lauf erzwingen
    python  freebies.py --sichtbar   mit Browserfenster (zum Testen), immer
    python  freebies.py --login      neuen Account hinzufuegen
    python  freebies.py --login ID   vorhandenen Account (Profilordner ID) neu anmelden
    pythonw freebies.py --force --nur ID   nur einen Account einsammeln
    python  freebies.py --aufraeumen    Ordner bereinigen, Profile nach Konto-ID benennen
    pythonw freebies.py --code SPIEL CODE [--ids ID1,ID2]   Store-Code fuer Accounts einloesen
    pythonw freebies.py --codes-pruefen     pruefen, welche Stores Codes annehmen
    pythonw freebies.py --store ID SPIEL    Store-Fenster mit diesem Account oeffnen
    pythonw freebies.py --nur-konto ID      nur die Kontodaten eines Accounts aktualisieren

Das Dashboard (dashboard.py) ruft diese Befehle selbst auf; von Hand braucht man sie normalerweise nicht.

Ablauf:
  * Ein Aufruf, bei dem nichts faellig ist, beendet sich sofort (Millisekunden).
  * Der Store aktualisiert sich einmal taeglich um 08:00 UTC (09:00 Winter-, 10:00 Sommerzeit).
    Automatisch laeuft das Skript hoechstens einmal pro Store-Tag, kurz nach dem Reset
    oder beim naechsten PC-Start danach (neue Accounts ausgenommen).
    Manuelle Laeufe (--force, Dashboard-Button) sind jederzeit moeglich.
  * Gestartet wird nur taeglich kurz nach dem Reset und nach der Windows-Anmeldung.
    Der Lauf ist unsichtbar und mit niedriger Prioritaet, stoert also auch beim Spielen nicht.
  * Neue Supercell-Spiele werden automatisch von der Store-Startseite erkannt.
"""

import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ORDNER = Path(__file__).resolve().parent
PROFIL_ORDNER = ORDNER / "profiles"
NEU_ORDNER = ORDNER / "pending"                           # Profile waehrend der Anmeldung, noch kein Account
LOG = ORDNER / "freebies.log"
VERLAUF = ORDNER / "history.json"
STATUS = ORDNER / "status.json"
LOGIN_STATUS = ORDNER / "login.json"     # laufende Anmeldung/Aktualisierung eines Accounts, fuer die Anzeige im Dashboard
KONTEN = ORDNER / "accounts.json"
PLAN = ORDNER / "plan.json"
SPIELE_DATEI = ORDNER / "games.json"
BILDER = ORDNER / "images"
REIHENFOLGE = ORDNER / "order.json"
BILDER_INDEX = ORDNER / "image_index.json"
TAGESGESCHENKE = ORDNER / "daily_gifts.json"
CODES = ORDNER / "codes.json"                        # eingeloeste Store-Codes und Ergebnisse je Account
AUTOMATIK = ORDNER / "automation.json"              # {"aktiv": bool, "aus": [Konto-IDs]}, Schalter im Dashboard
EINSTELLUNGEN = ORDNER / "settings.json"            # {"sprache": "de"}, Sprachwahl im Dashboard

# Sprachen des Supercell Stores (Pfad store.supercell.com/<code>/...) und das passende Browser-Gebietsschema
STORE_SPRACHEN = {"de": "de-DE", "en": "en-US", "es": "es-ES", "fr": "fr-FR", "it": "it-IT", "pt": "pt-BR", "nl": "nl-NL",
                  "pl": "pl-PL", "tr": "tr-TR", "ru": "ru-RU", "ja": "ja-JP", "ko": "ko-KR", "zh-cn": "zh-CN", "zh-tw": "zh-TW",
                  "id": "id-ID", "ms": "ms-MY", "da": "da-DK", "no": "nb-NO", "fi": "fi-FI", "sv": "sv-SE", "vi": "vi-VN",
                  "he": "he-IL", "ar": "ar-SA", "fa": "fa-IR", "th": "th-TH"}


# Sprachen, die auch das Dashboard anbietet (gleiche Liste wie dort); andere Systemsprachen starten auf Englisch
UI_SPRACHEN = ["de", "en", "es", "fr", "it", "pt", "tr", "ru", "ja"]


def system_sprache():
    """Anzeigesprache von Windows als Store-Sprachcode, sonst Englisch."""
    name = ""
    try:
        import locale
        name = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
    except Exception:
        try:
            import locale
            name = locale.getlocale()[0] or ""
        except Exception:
            name = ""
    name = name.lower().replace("_", "-")
    if name.startswith("zh"):
        return "zh-tw" if any(x in name for x in ("tw", "hk", "hant")) else "zh-cn"
    basis = {"nb": "no", "nn": "no"}.get(name.split("-")[0], name.split("-")[0])
    return basis if basis in UI_SPRACHEN else "en"


def sprache_laden():
    try:
        s = json.loads(EINSTELLUNGEN.read_text(encoding="utf-8")).get("sprache", "")
    except Exception:
        s = ""
    return s if s in STORE_SPRACHEN else system_sprache()

SPRACHE = sprache_laden()                     # pro Lauf einmal gelesen; Wechsel gilt ab dem naechsten Lauf
BASIS = f"https://store.supercell.com/{SPRACHE}"
LOCALE = STORE_SPRACHEN[SPRACHE]
NICHT_SPIELE = {"account", "giftcard"}
RESET_UTC_STUNDE = 8          # Store-Reset taeglich 08:00 UTC (= 09:00 Winterzeit, 10:00 Sommerzeit)
PUFFER_MINUTEN = 3            # nach Reset kurz warten
MAX_LOG_ZEILEN = 3000
MAX_VERLAUF = 5000

CHROME_PFADE = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]

# ---------------------------------------------------------------- JavaScript

# Woerter, an denen Buttons und Hinweise erkannt werden. Kommen aus den Uebersetzungen, die der Store selbst in
# jede Seite einbettet (<noscript id="localization">), dazu die Button-Texte des Tagesgeschenks (#state,
# "ctaButtonText"). So funktioniert die Erkennung in jeder Store-Sprache. Deutsch/Englisch bleiben als Rueckfall.
JS_VOK = r"""
(() => {
  const n = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const esc = s => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const flat = {};
  try {
    const tr = JSON.parse(document.getElementById('localization').dataset.localization).translations || {};
    (function f(o) { for (const k in o) { if (o[k] && typeof o[k] === 'object') f(o[k]); else flat[k] = String(o[k]); } })(tr);
  } catch (e) {}
  const lang = (location.pathname.split('/')[1] || document.documentElement.lang || 'de').toLowerCase();
  const cta = [];
  try {
    (function f(o) {
      if (!o || typeof o !== 'object') return;
      for (const k in o) {
        if (k === 'ctaButtonText' && o[k] && typeof o[k] === 'object') { if (o[k][lang]) cta.push(o[k][lang]); if (o[k].de) cta.push(o[k].de); if (o[k].en) cta.push(o[k].en); }
        else f(o[k]);
      }
    })(JSON.parse(document.getElementById('state').textContent || '{}'));
  } catch (e) {}
  const w = (keys, extra) => [...new Set([...keys.map(k => flat[k]).filter(Boolean), ...extra].map(n))].filter(Boolean);
  const V = {
    claim: w(['free', 'freebie_claim_button_text'], ['einfordern', 'gratis', 'claim', 'free', ...cta]),
    claimed: w(['freebie_claimed_button_text', 'bonus_claimed', 'store_code_claimed', 'chain_claimed_modal_title'], ['eingefordert', 'abgeholt', 'claimed', 'collected']),
    collect: w(['bonus_claim', 'cr_spirit_empress_claim_button'], ['abholen', 'claim', 'collect']),
    claimGift: w(['store_code_claim_gift', 'bonus_claim', 'freebie_claim_button_text'], ['geschenk abholen', 'einfordern', 'abholen', 'claim gift', 'claim', ...cta]),
    gift: w(['pwa_freebie_label'], ['gratisgeschenk', 'free gift']),
    reward: w(['reward'], ['belohnung', 'reward']),
    now: w([], ['jetzt', 'now']),
    bonusTrack: w(['bonus_track'], ['bonuspfad', 'bonus track']),
    open: w(['community_event_milestones_reward_open_to_claim_label'], ['zum abholen \u00f6ffnen', 'open to claim']),
    login: w(['login_to_view_offers', 'log_in_to_claim'], ['anmelden, um angebote zu sehen', 'log in to view offers', 'sign in to see']),
    loginWord: w(['login_title', 'checkout_login'], ['anmelden', 'log in']),
    logout: w(['logout'], ['abmelden', 'log out']),
    notLinked: w(['acc_con_2'], ['nicht verkn\u00fcpft', 'nicht verbunden', 'not connected', 'not linked']),
    noProducts: w(['game_no_products_title'], ['produkte konnten nicht geladen werden', 'unable to load products']),
    myGames: w(['acc_myg'], ['meine spiele', 'my games']),
    gamesNote: w(['acc_games_note'], ['zeigt nur']),
    points: w(['points'], ['pkt.', 'pts']),
  };
  // Countdown wie "15T. 17Std." / "17h 51m" / "15 д. 17 ч."
  const einh = ['hero_pb_time_m_d', 'hero_pb_time_m_h', 'hero_pb_time_m_m', 'hero_pb_time_m_s'].map(k => (flat[k] || '').trim())
    .filter(Boolean).concat(['T.', 'Std.', 'Min.', 'd', 'h', 'm']);
  V.countdown = '\\d+\\s*(' + [...new Set(einh)].map(esc).join('|') + ')(?=\\s|$|\\d)';
  // "{n} verfuegbare Boni" -> Regex mit Zahl
  const vorlage = flat['n_bonuses_to_claim'] || '{n} verf\u00fcgbare Boni';
  V.bonusCount = vorlage.split(/\{n\}|\[n\]/).map(esc).join('(\\d+)');
  // Wochengeschenk: Wochentage und "naechste Woche" in der Seitensprache
  V.weekly = [];
  try {
    for (let i = 0; i < 7; i++) V.weekly.push(n(new Date(2024, 0, 1 + i).toLocaleDateString(lang, {weekday: 'long'})));
    V.weekly.push(n(new Intl.RelativeTimeFormat(lang, {numeric: 'auto'}).format(1, 'week')));
  } catch (e) {}
  V.weekly.push('n\u00e4chste woche', 'next week');
  return V;
})()
"""
JS_VOK_HILFEN = r"""
  const V = __VOK__;
  const vn = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const ist = (liste, t) => liste.includes(vn(t));
  const hat = (liste, t) => { const x = vn(t); return liste.some(w => w && x.includes(w)); };
  const countdown = new RegExp(V.countdown, 'i');
"""


def mit_vok(js):
    """Setzt das Store-Vokabular (V, ist, hat, countdown) an den Anfang einer JS-Funktion '() => {'."""
    kopf, rest = js.split("{", 1)
    return kopf + "{" + JS_VOK_HILFEN.replace("__VOK__", JS_VOK.strip()) + rest


# Klickt alle aktiven "Einfordern"/"Gratis"-Buttons ohne Schloss und merkt sich den Inhalt.
JS_EINFORDERN = mit_vok(r"""
() => {
  const bildVon = el => {
    // Item-Bilder liegen auf images.store.supercell.com; Deko liegt unter /public/
    let best = null, bestA = -1;
    for (const i of el.querySelectorAll('img')) {
      const roh = i.getAttribute('src') || '';
      let u; try { u = new URL(roh, location.href); } catch (e) { continue; }
      if (!/^https?:$/.test(u.protocol)) continue;
      if (u.pathname.startsWith('/public/') || /cdn\.id\.supercell|lock|avatar/i.test(u.href)) continue;
      const r = i.getBoundingClientRect();
      const a = r.width * r.height + (u.host.startsWith('images.store') ? 1e7 : 0);
      if (a > bestA) { bestA = a; best = u.href; }
    }
    return best || '';
  };
  const ergebnis = [];
  const buttons = [...document.querySelectorAll('button')].filter(b => {
    const t = b.textContent.trim().toLowerCase();
    if (!ist(V.claim, t)) return false;
    if (b.disabled || b.getAttribute('aria-disabled') === 'true') return false;
    return ![...b.querySelectorAll('img')].some(i => /lock/i.test(i.src || ''));
  });
  for (const b of buttons) {
    let karte = b;
    for (let i = 0; i < 8 && karte.parentElement; i++) {
      karte = karte.parentElement;
      if ((karte.innerText || '').length > 25) break;
    }
    const filt = el => (el.innerText || '').split('\n').map(z => z.trim()).filter(z =>
      z && z.length <= 40 &&
      !ist(V.claim, z) && !ist(V.claimed, z) &&
      !hat(V.gift, z) &&
      !countdown.test(z) &&
      !V.points.some(p => vn(z).endsWith(p)) && !/\p{Sc}/u.test(z)
    );
    let zeilen = filt(karte);
    for (let i = 0; i < 4 && !zeilen.length && karte.parentElement; i++) { karte = karte.parentElement; zeilen = filt(karte); }
    let bildKarte = karte;
    for (let i = 0; i < 4 && !bildVon(bildKarte) && bildKarte.parentElement; i++) bildKarte = bildKarte.parentElement;
    let bereich = b;
    for (let i = 0; i < 10 && bereich.parentElement; i++) { bereich = bereich.parentElement; if (hat(V.gift, bereich.innerText)) break; }
    const btxt = bereich.innerText || '';
    const kategorie = !hat(V.gift, btxt) ? 'Gratisangebot'
      : hat(V.weekly, btxt) ? 'Wochengeschenk'
      : 'Tägliches Geschenk';
    // Reine Zahlen: nur die erste ist die Menge, weitere sind z. B. Punkte mit Symbol statt Text ("50", "1 300")
    const zahl = z => /^[+x\u00d7]?[\d .,\u00a0\u202f]+$/.test(z);
    let ersteZahl = false;
    zeilen = zeilen.filter(z => !zahl(z) || (!ersteZahl && (ersteZahl = true)));
    // Kein Name im Text (manche Sprachen/Karten zeigen ihn nur im Bild): Bildbeschreibung nehmen
    if (!zeilen.some(z => /\p{L}/u.test(z))) {
      const alt = [...bildKarte.querySelectorAll('img')].map(i => (i.alt || '').trim()).find(x => x.length > 2 && !/lock|avatar|icon/i.test(x));
      if (alt) zeilen = [...zeilen.filter(zahl).slice(0, 1), alt];
    }
    ergebnis.push({text: zeilen.slice(0, 3).join(', '), bild: bildVon(bildKarte), kategorie});
    b.click();
  }
  return ergebnis;
}
""")

# Liest den Countdown des taeglichen Gratisgeschenks (in Minuten), null wenn keiner da ist.
# Klickt den ersten sichtbaren "Abholen"-Button (Bonuspfad, Community-Herausforderungen)
JS_ABHOLEN_EINS = mit_vok(r"""
() => {
  const b = [...document.querySelectorAll('button')].find(b =>
    ist(V.collect, b.innerText) && !b.disabled &&
    b.getClientRects().length &&
    ![...b.querySelectorAll('img')].some(i => /lock/i.test(i.src || '')));
  if (!b) return null;
  let karte = b;
  for (let i = 0; i < 4 && karte.parentElement; i++) {
    karte = karte.parentElement;
    if ((karte.innerText || '').length > 15) break;
  }
  const inhalt = (karte.innerText || '').split('\n').map(z => z.trim()).filter(z =>
    z && z.length <= 30 && !ist(V.collect, z) && !ist(V.reward, z) && !/^\d+$/.test(z)).slice(0, 2)
    .filter(z => !ist(V.now, z)).join(' ').replace(/\s+/g, ' ').trim();
  const bildVon = el => {
    // Item-Bilder liegen auf images.store.supercell.com; Deko liegt unter /public/
    let best = null, bestA = -1;
    for (const i of el.querySelectorAll('img')) {
      const roh = i.getAttribute('src') || '';
      let u; try { u = new URL(roh, location.href); } catch (e) { continue; }
      if (!/^https?:$/.test(u.protocol)) continue;
      if (u.pathname.startsWith('/public/') || /cdn\.id\.supercell|lock|avatar/i.test(u.href)) continue;
      const r = i.getBoundingClientRect();
      const a = r.width * r.height + (u.host.startsWith('images.store') ? 1e7 : 0);
      if (a > bestA) { bestA = a; best = u.href; }
    }
    return best || '';
  };
  // Belohnungskachel mit Bild-Alt-Text suchen (z. B. Community: "Festliche Kiste", "250" + "Goldene Schluessel")
  let kachel = b, altName = '', altBild = '';
  for (let i = 0; i < 3 && kachel.parentElement; i++) {
    kachel = kachel.parentElement;
    if (kachel.querySelectorAll('button').length > 1) break;     // schon die Nachbarkachel erreicht
    const img = [...kachel.querySelectorAll('img')].find(x => (x.alt || '').trim().length > 2);
    if (img) {
      const zeile = (kachel.innerText || '').split('\n').map(z => z.trim())
        .find(z => /^[x\u00d7+]?\d[\d .]*(?!\s?%)/.test(z) && !/%/.test(z));
      const menge = zeile ? (zeile.match(/^[x\u00d7+]?(\d[\d .]*\d|\d)/) || [])[1] : '';
      altName = ((menge ? menge + ' ' : '') + img.alt.trim()).trim();
      altBild = img.currentSrc || img.src || '';
      break;
    }
  }
  let bildKarte = karte;
  for (let i = 0; i < 4 && !bildVon(bildKarte) && bildKarte.parentElement; i++) bildKarte = bildKarte.parentElement;
  const bild = bildVon(bildKarte);
  const dlg = b.closest('[role=dialog]');
  const kategorie = dlg && hat(V.bonusTrack, dlg.innerText) ? 'Storebonus' : 'Community';
  b.click();
  // Kartentext nur nehmen, wenn er mehr als Status/Fortschritt enthaelt ("Eingefordert", "0 %")
  let sauber = inhalt;
  for (const w of [...V.claimed, ...V.claim, ...V.collect, ...V.reward]) sauber = sauber.split(w).join(' ').split(w.toUpperCase()).join(' ');
  sauber = sauber.replace(/(eingefordert|einfordern|abgeholt|abholen|claimed|claim|belohnung)/gi, ' ')
    .replace(/\d+\s?%/g, ' ').replace(/(^|\s)[x\u00d7+]?\d[\d .]*(?=\s|$)/g, ' ').trim();
  return sauber ? {text: inhalt, bild, kategorie} : {text: altName || inhalt, bild: altBild || bild, kategorie};
}
""")

# Sammelt Text und Bild aller Geschenk-/Belohnungskarten (auch bereits abgeholte) fuer den Bilder-Katalog
JS_KATALOG = mit_vok(r"""
() => {
  const aus = [];
  const bildVon = el => {
    // Item-Bilder liegen auf images.store.supercell.com; Deko liegt unter /public/
    let best = null, bestA = -1;
    for (const i of el.querySelectorAll('img')) {
      const roh = i.getAttribute('src') || '';
      let u; try { u = new URL(roh, location.href); } catch (e) { continue; }
      if (!/^https?:$/.test(u.protocol)) continue;
      if (u.pathname.startsWith('/public/') || /cdn\.id\.supercell|lock|avatar/i.test(u.href)) continue;
      const r = i.getBoundingClientRect();
      const a = r.width * r.height + (u.host.startsWith('images.store') ? 1e7 : 0);
      if (a > bestA) { bestA = a; best = u.href; }
    }
    return best || '';
  };
  for (const b of document.querySelectorAll('button')) {
    if (!ist([...V.claim, ...V.claimed, ...V.collect], b.textContent)) continue;
    let karte = b;
    for (let i = 0; i < 8 && karte.parentElement; i++) {
      karte = karte.parentElement;
      if ((karte.innerText || '').length > 25) break;
    }
    const filt = el => (el.innerText || '').split('\n').map(z => z.trim()).filter(z =>
      z && z.length <= 40 &&
      !ist([...V.claim, ...V.claimed, ...V.collect, ...V.reward], z) &&
      !hat(V.gift, z) && !countdown.test(z) && !V.points.some(p => vn(z).endsWith(p)) && !/\p{Sc}/u.test(z));
    let zeilen = filt(karte);
    for (let i = 0; i < 4 && !zeilen.length && karte.parentElement; i++) { karte = karte.parentElement; zeilen = filt(karte); }
    let bildKarte = karte;
    for (let i = 0; i < 4 && !bildVon(bildKarte) && bildKarte.parentElement; i++) bildKarte = bildKarte.parentElement;
    const bild = bildVon(bildKarte);
    if (bild && zeilen.length) aus.push({text: zeilen.slice(0, 3).join(', '), bild});
  }
  // Belohnungen in Dialogen (Bonuspfad, Community), auch bereits eingeforderte
  for (const dlg of document.querySelectorAll('[role=dialog]')) {
    for (const i of dlg.querySelectorAll('img')) {
      let u; try { u = new URL(i.getAttribute('src') || '', location.href); } catch (e) { continue; }
      if (!u.host.startsWith('images.store')) continue;
      let c = i;
      for (let k = 0; k < 6 && c.parentElement; k++) { c = c.parentElement; if ((c.innerText || '').trim().length > 3) break; }
      let text = (c.innerText || '').replace(/\s+/g, ' ').replace(/^.*?pkt\.?\s*bis\s*/i, '');
      for (const w of [...V.claimed, ...V.collect, ...V.reward, ...V.now]) text = text.split(w).join(' ').split(w.toUpperCase()).join(' ');
      text = text.replace(/\s+/g, ' ').trim();
      if (text && text.length <= 40) aus.push({text, bild: u.href});
    }
  }
  return aus;
}
""")

JS_BONUSPFAD = mit_vok(r"""
() => {
  const a = document.querySelector('aside');
  const m = a && ((a.innerText || '').match(new RegExp(V.bonusCount, 'i')) || (a.innerText || '').match(/(\d+)\s*verf\u00fcgbare Boni/i));
  const btn = a && a.querySelector('button');
  if (!m || +m[1] < 1 || !btn) return false;
  btn.click();
  return true;
}
""")

# Alle Angebotskarten: Bild + Ressourcen-Namen (fuer den einmaligen Bilder-Patch)
JS_COMMUNITY_OEFFNEN = mit_vok(r"""
() => {
  const b = [...document.querySelectorAll('button')].find(b => hat(V.open, b.innerText));
  if (!b) return false;
  b.click();
  return true;
}
""")

# Wartet, bis die Produkte geladen sind (oder eine Fehlermeldung da ist)
JS_GELADEN = mit_vok(r"""
() => {
  const m = document.querySelector('main');
  if (!m) return false;
  const t = m.innerText || '';
  return m.querySelectorAll('button').length > 3 || hat([...V.noProducts, ...V.notLinked, ...V.loginWord], t);
}
""")

# Vokabular fuer die Auswertung in Python (Abmeldung, Kontoseite, Codes)
JS_VOKABEL = mit_vok(r"""
() => {
  return {login: V.login, loginWord: V.loginWord, logout: V.logout, notLinked: V.notLinked, noProducts: V.noProducts,
          claimed: V.claimed, claim: V.claim, collect: V.collect, reward: V.reward, now: V.now,
          myGames: V.myGames, gamesNote: V.gamesNote};
}
""")
VOK = {"login": ["anmelden, um angebote zu sehen", "log in to view offers", "sign in to see"],
       "loginWord": ["anmelden", "log in"], "logout": ["abmelden", "log out"],
       "notLinked": ["nicht verkn\u00fcpft", "nicht verbunden", "not connected", "not linked"],
       "noProducts": ["produkte konnten nicht geladen werden", "nicht geladen werden", "unable to load products"],
       "claimed": ["eingefordert", "abgeholt", "claimed"], "claim": ["einfordern", "gratis", "claim", "free"],
       "collect": ["abholen", "claim"], "reward": ["belohnung", "reward"], "now": ["jetzt", "now"],
       "myGames": ["meine spiele", "my games"], "gamesNote": ["zeigt nur"]}


def vokabel_lesen(seite):
    """Uebernimmt die Store-Woerter der aktuellen Sprache (einmal pro Seite genuegt, Rueckfall bleibt erhalten)."""
    try:
        v = seite.evaluate(JS_VOKABEL)
    except Exception:
        return
    for k, liste in (v or {}).items():
        if isinstance(liste, list):
            VOK[k] = list(dict.fromkeys([*liste, *VOK.get(k, [])]))


def vok_suche(art, text):
    t = re.sub(r"\s+", " ", text or "").lower()
    return any(w and w in t for w in VOK.get(art, []))


def vok_gleich(art, text):
    return re.sub(r"\s+", " ", text or "").strip().lower() in VOK.get(art, [])

# ---------------------------------------------------------------- Hilfsfunktionen


def log(text):
    zeile = f"{datetime.now():%Y-%m-%d %H:%M:%S}  {text}"
    print(zeile)
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(zeile + "\n")
        if LOG.stat().st_size > 400_000:  # Log klein halten
            zeilen = LOG.read_text(encoding="utf-8", errors="ignore").splitlines()[-MAX_LOG_ZEILEN:]
            LOG.write_text("\n".join(zeilen) + "\n", encoding="utf-8")
    except Exception:
        pass


def json_laden(pfad, standard):
    try:
        return json.loads(pfad.read_text(encoding="utf-8"))
    except Exception:
        return standard


def json_speichern(pfad, daten):
    tmp = pfad.with_suffix(".tmp")
    tmp.write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
    for versuch in range(10):          # Windows: Ziel kann kurz vom Dashboard geoeffnet sein
        try:
            tmp.replace(pfad)
            return
        except PermissionError:
            time.sleep(0.05)
    tmp.replace(pfad)


_STATUS = {}


def status_setzen(**werte):
    if werte.get("laeuft"):
        werte["pid"] = os.getpid()      # damit das Dashboard den Lauf abbrechen kann
    _STATUS.clear()
    _STATUS.update(werte)
    json_speichern(STATUS, werte)


def fortschritt(**werte):
    """Ergaenzt den laufenden Status (aktueller Account/Spiel) fuer die Anzeige im Dashboard."""
    if _STATUS.get("laeuft"):
        _STATUS.update(werte)
        try:
            json_speichern(STATUS, dict(_STATUS))
        except Exception:
            pass


def bild_speichern(ctx, url, name=None):
    """Speichert ein Bild einmalig lokal und gibt den Dateinamen zurueck."""
    if not url or not url.startswith("http"):
        return ""
    basis = name or hashlib.sha1(url.encode()).hexdigest()[:16]
    if BILDER.exists():
        for vorhanden in BILDER.glob(basis + ".*"):
            return vorhanden.name          # schon gespeichert, nichts laden
    try:
        antwort = ctx.request.get(url, timeout=10000)
        typ = (antwort.headers.get("content-type") or "").split(";")[0].strip().lower()
        endung = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif",
                  "image/avif": ".avif", "image/svg+xml": ".svg"}.get(typ)
        if not endung:
            endung = Path(url.split("?")[0]).suffix.lower() if Path(url.split("?")[0]).suffix.lower() in (
                ".png", ".jpg", ".jpeg", ".webp", ".gif", ".avif", ".svg") else ".png"
        if antwort.ok and len(antwort.body()) < 3_000_000:
            BILDER.mkdir(exist_ok=True)
            datei = basis + endung
            (BILDER / datei).write_bytes(antwort.body())
            return datei
    except Exception:
        pass
    return ""


def niedrige_prioritaet():
    """Prozess (und damit auch Chrome) auf 'Niedriger als normal' setzen."""
    if os.name == "nt":
        try:
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
        except Exception:
            pass


def chrome_pfad():
    for p in CHROME_PFADE:
        if Path(p).exists():
            return p
    return None


def accounts():
    """Alle Accounts als {profil_id: profilpfad}."""
    liste = {}
    if PROFIL_ORDNER.exists():
        for d in sorted(PROFIL_ORDNER.iterdir()):
            if d.is_dir():
                liste[d.name] = d
    reihenfolge = json_laden(REIHENFOLGE, [])
    rang = {pid: i for i, pid in enumerate(reihenfolge)}
    return dict(sorted(liste.items(), key=lambda kv: rang.get(kv[0], len(rang))))


# Anmeldefenster: direkt zur Supercell-ID-Anmeldung, als schlankes App-Fenster ohne Tabs und Adressleiste,
# ohne Willkommens-, Anmelde- oder Suchmaschinen-Dialoge von Chrome
LOGIN_URL = f"https://store.supercell.com/oauth/begin?redirectUri=%2F{SPRACHE}%2Faccount&useStoreExperience=true"
CHROME_RUHIG = ["--no-first-run", "--no-default-browser-check", "--disable-search-engine-choice-screen",
                "--disable-sync", "--disable-features=ChromeWhatsNewUI,SigninInterceptBubble",
                "--window-size=560,860", "--remote-debugging-port=0"]


def nach_vorne(pid, sekunden=15):
    """Holt das Fenster des Prozesses in den Vordergrund. Windows erlaubt das Hintergrundprozessen
    normalerweise nicht; ein kurzer Alt-Tastendruck hebt die Sperre fuer diesen einen Aufruf auf."""
    if os.name != "nt":
        return
    from ctypes import wintypes
    u = ctypes.windll.user32
    ende = time.time() + sekunden
    while time.time() < ende:
        gefunden = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def pruefen(hwnd, _):
            p = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
            if p.value == pid and u.IsWindowVisible(hwnd) and u.GetWindowTextLengthW(hwnd) > 0:
                gefunden.append(hwnd)
            return True

        u.EnumWindows(pruefen, 0)
        if gefunden:
            hwnd = gefunden[0]
            u.ShowWindow(hwnd, 9)                          # SW_RESTORE
            u.keybd_event(0x12, 0, 0, 0)                   # Alt druecken ...
            u.keybd_event(0x12, 0, 2, 0)                   # ... und loslassen
            u.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0003)   # kurz ganz nach oben
            u.SetWindowPos(hwnd, -2, 0, 0, 0, 0, 0x0003)   # danach wieder normal
            u.SetForegroundWindow(hwnd)
            return
        time.sleep(0.3)


def store_oeffnen(pid, spiel):
    """Oeffnet den Store eines Spiels in einem normalen Chrome-Fenster mit dem Profil dieses Accounts."""
    pfad = chrome_pfad()
    profil = accounts().get(pid)
    if not pfad or not profil or not re.fullmatch(r"[a-z0-9-]{1,40}", spiel or ""):
        return
    proc = subprocess.Popen([pfad, *[a for a in CHROME_RUHIG if not a.startswith(("--window-size", "--remote-debugging"))],
                             f"--user-data-dir={profil}", f"{BASIS}/{spiel}"])
    try:
        nach_vorne(proc.pid)
    except Exception:
        pass


def login_fenster(pfad, profil):
    proc = subprocess.Popen([pfad, *CHROME_RUHIG, f"--user-data-dir={profil}", f"--app={LOGIN_URL}"])
    try:
        nach_vorne(proc.pid)
    except Exception:
        pass
    return proc


def _seiten(profil):
    """Offene Seiten des Anmeldefensters ueber den lokalen Debug-Port (nur lesen)."""
    import urllib.request
    try:
        port = (Path(profil) / "DevToolsActivePort").read_text().split()[0]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
            return port, [x for x in json.loads(r.read()) if x.get("type") == "page"]
    except Exception:
        return None, []


def _fenster_schliessen(port, seiten):
    import urllib.request
    for x in seiten:
        for methode in ("PUT", "GET"):
            try:
                urllib.request.urlopen(urllib.request.Request(
                    f"http://127.0.0.1:{port}/json/close/{x['id']}", method=methode), timeout=2)
                break
            except Exception:
                continue


def chrome_warten(proc, profil, max_minuten=30):
    """Wartet, bis die Anmeldung fertig ist, und schliesst das Fenster dann selbst.
    Fertig = nach der Supercell-ID-Seite wieder zurueck im Store. Schliesst der Nutzer selbst, endet es auch."""
    ende = time.time() + max_minuten * 60
    war_bei_id = False
    while time.time() < ende and proc.poll() is None:
        time.sleep(0.4)
        port, seiten = _seiten(profil)
        urls = [x.get("url", "") for x in seiten]
        if any("accounts.supercell.com" in u for u in urls):
            war_bei_id = True
        # Zurueck im Store = fertig. Die Supercell-ID-Seite kann bei bestehender Sitzung so schnell
        # durchlaufen, dass sie nie gesehen wird; die Kontoseite (Ziel des Logins) zaehlt deshalb auch.
        elif any(u.startswith("https://store.supercell.com/") and "/oauth/" not in u
                 and (war_bei_id or "/account" in u) for u in urls):
            time.sleep(1)                      # Anmelde-Cookie ist mit der Weiterleitung schon gesetzt; kurz Luft lassen
            _fenster_schliessen(port, seiten)
            break
    try:
        proc.wait(timeout=30)
    except Exception:
        pass
    sperre = Path(profil) / "lockfile"            # existiert und ist gesperrt, solange Chrome laeuft
    while time.time() < ende and sperre.exists():
        try:
            sperre.unlink()
            break
        except OSError:
            time.sleep(2)
    time.sleep(2)


def konto_pruefen(profil, pid):
    """Liest die Kontoseite des Profils headless. Gibt das Konto zurueck oder None (nicht angemeldet)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(profil), channel="chrome", headless=True, locale=LOCALE,
            ignore_default_args=["--enable-automation", "--no-sandbox"],
            args=["--disable-blink-features=AutomationControlled", "--mute-audio"])
        try:
            ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
            seite = ctx.pages[0] if ctx.pages else ctx.new_page()
            spiele = {k: v["name"] for k, v in spiele_laden().items() if v.get("aktiv", True)}
            konto, abg = konto_aktualisieren(ctx, seite, pid, spiele)
            return None if abg or not konto or not konto.get("email") else konto
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def login_oeffnen(pid=None):
    import shutil
    pfad = chrome_pfad()
    if not pfad:
        print("Chrome wurde nicht gefunden.")
        return
    niedrige_prioritaet()

    if pid is not None:
        # Vorhandenen Account neu anmelden
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", pid) or pid not in accounts():
            print("Ungueltige Profil-ID.")
            return
        # gleiche Logik wie bei neuen Accounts: Anmeldung pruefen, dann sofort einsammeln.
        # Erst dieser Lauf ersetzt das "abgemeldet" im Verlauf; vorher wird der Account uebersprungen.
        profil = accounts()[pid]
        phase = lambda ph: json_speichern(LOGIN_STATUS, {"id": pid, "phase": ph, "seit": datetime.now().isoformat(timespec="seconds")})
        try:
            phase("fenster")
            proc = login_fenster(pfad, profil)
            chrome_warten(proc, profil)
            phase("pruefen")
            konto = None
            try:
                konto = konto_pruefen(profil, pid)
            except Exception as e:
                log(f"[{pid}] Pruefung fehlgeschlagen: {e}")
            if not konto:
                log(f"[{pid}] Neuanmeldung nicht erkannt, Account bleibt abgemeldet")
                return
            log(f"[{pid}] wieder angemeldet")
            phase("startet")
            einzellauf_starten(pid)
            time.sleep(8)                  # Einzellauf uebernimmt die Anzeige, sobald er seinen Status schreibt
        finally:
            LOGIN_STATUS.unlink(missing_ok=True)
        return

    # Neuer Account: erst im Warteordner, nur nach erfolgreicher Anmeldung uebernehmen
    pid = "konto-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    profil = NEU_ORDNER / pid
    profil.mkdir(parents=True, exist_ok=True)
    log(f"[{pid}] Anmeldung gestartet")
    proc = login_fenster(pfad, profil)
    chrome_warten(proc, profil)

    konto = None
    try:
        konto = konto_pruefen(profil, pid)
    except Exception as e:
        log(f"[{pid}] Pruefung fehlgeschlagen: {e}")
    konten = json_laden(KONTEN, {})
    doppelt = konto and konto.get("konto_id") and [k for k, v in konten.items()
                                                      if k != pid and v.get("konto_id") == konto["konto_id"]]
    if not konto or doppelt:
        konten.pop(pid, None)
        json_speichern(KONTEN, konten)
        shutil.rmtree(profil, ignore_errors=True)
        log(f"[{pid}] verworfen: " + ("Account ist schon vorhanden" if doppelt else "nicht angemeldet"))
        return
    PROFIL_ORDNER.mkdir(exist_ok=True)
    shutil.move(str(profil), str(PROFIL_ORDNER / pid))
    reihenfolge = json_laden(REIHENFOLGE, [])
    if pid not in reihenfolge:
        json_speichern(REIHENFOLGE, reihenfolge + [pid])
    profile_umbenennen(ausgabe=log)
    log(f"[{pid}] Account {konto.get('name') or konto.get('email')} hinzugefuegt")
    # Neuen Account sofort einsammeln (Profil heisst nach dem Umbenennen wie die Konto-ID)
    neu_id = konto.get("konto_id") if konto.get("konto_id") in accounts() else pid
    if neu_id in accounts():
        einzellauf_starten(neu_id)


def einzellauf_starten(pid):
    """Startet direkt nach einer Anmeldung einen Einsammel-Lauf nur fuer diesen Account."""
    for _ in range(60):                       # kurz warten, falls gerade ein anderer Lauf aktiv ist
        if not json_laden(STATUS, {}).get("laeuft"):
            break
        time.sleep(10)
    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--force", "--nur", pid],
                     cwd=str(ORDNER), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def letzter_reset():
    """Zeitpunkt des letzten Store-Resets (lokale Zeit, ohne Zeitzone)."""
    jetzt = datetime.now(timezone.utc)
    r = jetzt.replace(hour=RESET_UTC_STUNDE, minute=0, second=0, microsecond=0)
    if r > jetzt:
        r -= timedelta(days=1)
    return r.astimezone().replace(tzinfo=None)


def naechster_reset():
    return letzter_reset() + timedelta(days=1)


def faellig():
    """(bool, grund): Automatisch hoechstens einmal pro Store-Tag (Reset 08:00 UTC)."""
    plan = json_laden(PLAN, {})
    bekannt = set(plan.get("accounts", []))
    if [a for a in accounts() if a not in bekannt]:
        return True, "neuer Account"
    fenster = letzter_reset().isoformat(timespec="minutes")
    if plan.get("letztes_fenster") == fenster:
        return False, "in diesem Store-Tag schon gelaufen"
    if datetime.now() < letzter_reset() + timedelta(minutes=PUFFER_MINUTEN):
        return False, "kurz nach Reset"
    return True, "neuer Store-Tag"


# ---------------------------------------------------------------- Store-Logik


def spiele_laden():
    """spiele.json: {slug: {name, aktiv, zuletzt_gesehen, logo}} (altes Format wird umgewandelt)."""
    roh = json_laden(SPIELE_DATEI, {})
    spiele = {}
    for k, v in roh.items():
        spiele[k] = {"name": v, "aktiv": True} if isinstance(v, str) else {"aktiv": True, **v}
    return spiele


def spiele_ermitteln(ctx, seite):
    """Liest alle Spiele-Stores von der Startseite.
    Neue Spiele kommen automatisch dazu, verschwundene werden archiviert (nicht mehr aufgerufen)."""
    spiele = spiele_laden()
    try:
        seite.goto(BASIS, wait_until="domcontentloaded", timeout=30000)
        seite.wait_for_selector("main a[href]", timeout=15000)
        vokabel_lesen(seite)
        links = seite.eval_on_selector_all("main a[href]", """els => els.map(e => {
            const img = e.querySelector('img');
            let bild = '';
            try { if (img) bild = new URL(img.getAttribute('src'), location.href).href; } catch (x) {}
            return [e.getAttribute('href'), (e.innerText || '').trim(), bild];
        })""")
        gefunden = {}
        for href, text, bild in links:
            teile = [p for p in (href or "").split("?")[0].split("/") if p]
            if len(teile) == 2 and teile[0] == SPRACHE and teile[1].isalnum() and teile[1] not in NICHT_SPIELE:
                name = re.sub(r"[\s-]*(Store|Shop|Boutique|Tienda|Loja|Negozio|Sklep|Ma\u011fazas\u0131|\u041c\u0430\u0433\u0430\u0437\u0438\u043d|\u30b9\u30c8\u30a2|\uc2a4\ud1a0\uc5b4|\u5546\u5e97)\s*$",
                              "", text, flags=re.I).strip() or teile[1]
                gefunden[teile[1]] = (name, bild)
        if gefunden:  # nur auswerten, wenn die Liste wirklich gelesen wurde
            jetzt = datetime.now().isoformat(timespec="seconds")
            for slug, (name, bild) in gefunden.items():
                eintrag = spiele.get(slug, {})
                if not eintrag:
                    log(f"Neues Spiel erkannt: {name}")
                elif not eintrag.get("aktiv", True):
                    log(f"Spiel wieder im Store: {name}")
                eintrag.update({"name": name, "aktiv": True, "zuletzt_gesehen": jetzt})
                if bild and not eintrag.get("logo"):
                    eintrag["logo"] = bild_speichern(ctx, bild, "logo_" + slug)
                spiele[slug] = eintrag
            for slug, eintrag in spiele.items():
                if slug not in gefunden and eintrag.get("aktiv", True):
                    eintrag["aktiv"] = False
                    log(f"Spiel nicht mehr im Store, archiviert: {eintrag.get('name', slug)}")
        json_speichern(SPIELE_DATEI, spiele)
    except Exception as e:
        log(f"Startseite nicht lesbar, nutze bekannte Spiele: {e}")
    return {k: v["name"] for k, v in spiele.items() if v.get("aktiv", True)}


def ist_abgemeldet(seite):
    """Abgemeldet: Weiterleitung zur Login-Seite oder Startseite, oder Hinweis 'Anmelden, um Angebote zu sehen'."""
    url = seite.url.split("?")[0]
    if "accounts.supercell.com" in url:
        return True
    if url.rstrip("/").endswith("/" + SPRACHE) and "/account" not in url:
        return True  # Kontoseite leitet abgemeldet zur Startseite um
    try:
        text = seite.inner_text("main", timeout=3000)
    except Exception:
        text = ""
    return vok_suche("login", text) or bool(re.search(r"anmelden,? um angebote zu sehen|sign in to see", text, re.I))


JS_SPIEL_BADGES = r"""
(namen) => {
  const aus = {};
  for (const name of namen) {
    const el = [...document.querySelectorAll('main *')].find(e => !e.children.length && e.textContent.trim() === name);
    if (!el) continue;
    let c = el;
    for (let i = 0; i < 4 && c.parentElement; i++) { c = c.parentElement; if (c.querySelector('img')) break; }
    const img = c.querySelector('img');
    if (img) { try { aus[name] = new URL(img.getAttribute('src'), location.href).href; } catch (e) {} }
  }
  return aus;
}
"""


# Feste Supercell-ID-Kontonummer (aendert sich nicht bei Namens- oder E-Mail-Wechsel)
JS_KONTO_ID = r"""
() => {
  const a = (window.__global__ && window.__global__.analytics) || [];
  for (const x of a) {
    const id = (x.user && x.user.userId) || x.userId || (x.payload && x.payload.userId) || '';
    if (/^\d+-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id)) return id;
  }
  return '';
}
"""

JS_CODE_EINGEBEN = r"""
(code) => {
  // Store-Code im Feld unten auf der Spielseite eintragen und abschicken
  const box = document.querySelector('#store-codes');
  if (!box) return {ok: false, grund: 'kein_feld'};
  box.scrollIntoView({block: 'center'});
  const feld = box.querySelector('input');
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  setter.call(feld, code);
  feld.dispatchEvent(new Event('input', {bubbles: true}));
  feld.dispatchEvent(new Event('change', {bubbles: true}));
  return {ok: true};
}
"""

JS_CODE_ABSCHICKEN = r"""
() => {
  const b = document.querySelector('#store-codes button');
  if (!b || b.disabled) return false;
  b.click();
  return true;
}
"""

JS_CODE_ANTWORT = r"""
() => {
  // Antwort des Stores nach "Abschicken": Fehlerbox oder Geschenk mit Einfordern-Button im ClaimContainer
  const c = document.querySelector('[class*="ClaimContainer"]');
  if (!c) return null;
  const fehler = [...c.querySelectorAll('[class*="ErrorText"],[class*="Error"]')].map(e => (e.innerText || '').trim()).filter(Boolean);
  const box = c.querySelector('[class*="RewardBox"]') || c;
  const img = box.querySelector('img[alt]');
  // Sichtbarer Text der Geschenk-Box zuerst (in der Store-Sprache), die Bildbeschreibung ist oft englisch
  // erstes Textelement der Box, das nicht zum Konto-Bereich gehoert
  const textEl = [...box.querySelectorAll('p,span,h1,h2,h3,h4,div')].find(e => !e.children.length &&
      (e.textContent || '').trim() && !e.closest('[class*="AccountContainer"],[class*="AccountTitle"],button'));
  let name = textEl ? textEl.textContent.trim() : '';
  if (!name && img) name = (img.getAttribute('alt') || '').trim();
  const btn = [...c.querySelectorAll('button')].find(b => /Button/.test(b.className) || b.closest('[class*="Button"]')) || c.querySelector('button');
  return {fehler: fehler[0] || '', name, bild: img ? img.src : '',
          knopf: !!btn, knopf_aus: btn ? btn.disabled : true, knopf_text: btn ? (btn.innerText || '').trim() : ''};
}
"""

JS_CODE_EINFORDERN = mit_vok(r"""
() => {
  const c = document.querySelector('[class*="ClaimContainer"]');
  if (!c) return false;
  const btn = [...c.querySelectorAll('button')].find(b => !b.disabled && hat(V.claimGift, b.innerText)) ||
              [...c.querySelectorAll('button')].find(b => !b.disabled && /Button/.test(b.className));
  if (!btn) return false;
  btn.click();
  return true;
}
""")

JS_CODE_DIALOG = r"""
() => {
  const d = document.querySelector('[role="dialog"],[class*="Modal"]');
  return d ? (d.innerText || '').trim().slice(0, 200) : '';
}
"""

JS_AVATAR = r"""
() => {
  // Profilbild steckt im Element data-testid="user-avatar-image". Es kann von cdn.id.supercell.com kommen
  // oder ein Spiel-Profilbild sein (z. B. game-assets.squadbustersgame.com/.../profile_pictures/...)
  const alle = [...document.querySelectorAll('img')];
  const img = document.querySelector('[data-testid="user-avatar-image"] img[src^="http"]')
    || alle.find(i => /cdn\.id\.supercell\.com\/assets\/web\/portraits/i.test(i.src || ''))
    || alle.find(i => (i.alt || '').toLowerCase() === 'avatar' && /^https?:/.test(i.src || ''))
    || alle.find(i => /cdn\.id\.supercell\.com/i.test(i.src || ''));
  return img ? img.src : '';
}
"""


def logos_speichern(ctx, seite):
    """Speichert fehlende Spiele-Logos einmalig (von der Kontoseite)."""
    spiele = spiele_laden()
    fehlend = {v["name"]: k for k, v in spiele.items() if not v.get("logo")}
    if not fehlend:
        return
    try:
        badges = seite.evaluate(JS_SPIEL_BADGES, list(fehlend))
    except Exception:
        return
    geaendert = False
    for name, url in badges.items():
        datei = bild_speichern(ctx, url, "logo_" + fehlend[name])
        if datei:
            spiele[fehlend[name]]["logo"] = datei
            geaendert = True
    if geaendert:
        json_speichern(SPIELE_DATEI, spiele)


def konto_lesen(seite, spiele):
    """Liest Supercell-Name, E-Mail und verknuepfte Spiele. None = abgemeldet/unlesbar."""
    seite.goto(f"{BASIS}/account", wait_until="domcontentloaded", timeout=45000)
    try:
        seite.wait_for_function("(w) => { const t = (document.querySelector('main')?.innerText || '').toLowerCase(); "
                                "return t.includes('@') || w.some(x => x && t.includes(x)); }",
                                arg=VOK["loginWord"], timeout=15000)
    except Exception:
        pass
    vokabel_lesen(seite)
    if ist_abgemeldet(seite):
        return None
    namen_zu_slug = {v: k for k, v in spiele.items()}
    zeilen = [z.strip() for z in seite.inner_text("main").splitlines() if z.strip()]
    info = {"name": "", "email": "", "spiele": {}}
    for i, z in enumerate(zeilen):
        if "@" in z and not info["email"]:
            info["email"] = z
            vorher = zeilen[i - 1] if i else ""
            if not vok_suche("logout", vorher) and ":" not in vorher:
                info["name"] = vorher
    start = next((j for j, z in enumerate(zeilen) if vok_gleich("myGames", z)), None)
    if start is not None:
        i = start + 1
        while i < len(zeilen) and not any(zeilen[i].lower().startswith(w[:12]) for w in VOK["gamesNote"] if w):
            slug = namen_zu_slug.get(zeilen[i])
            if not slug:
                i += 1
                continue
            spieler = zeilen[i + 1] if i + 1 < len(zeilen) else ""
            if vok_gleich("notLinked", spieler):
                info["spiele"][slug] = {"verknuepft": False}
                i += 2
                continue
            werte = zeilen[i + 2] if i + 2 < len(zeilen) and ":" in zeilen[i + 2] else ""
            werte = re.sub(r"(\d)([A-Za-z\u00c4\u00d6\u00dc])", "\\1 \u00b7 \\2", werte)
            info["spiele"][slug] = {"verknuepft": True, "spieler": spieler, "werte": werte}
            i += 3 if werte else 2
    return info if (info["name"] or info["email"]) else None


def norm(text):
    text = re.sub(r"^(storebonus|community):\s*", "", (text or "").lower())
    text = re.sub(r"\bjetzt\b", " ", text)
    return re.sub(r"\s+", " ", text).strip()


STOPPWOERTER = {"storebonus", "sonderangebot", "angebote", "pin", "pins", "spray", "spielericon", "neu", "gratis",
                "einfordern", "eingefordert", "abholen", "belohnung", "e-sports", "bonus", "bestseller", "beliebt"}


def ressource(text):
    """'+3 JUWELEN' / '10 Juwelen' / 'x500' -> 'juwelen' (Name ohne Menge)."""
    t = norm(text)
    t = re.sub(r"[+x\u00d7]?\d[\d .,]*", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return "" if (len(t) < 2 or t in STOPPWOERTER or t in VOK["claim"] or t in VOK["claimed"] or len(t.split()) > 3) else t


def katalog_aktualisieren(ctx, eintraege, spiel=""):
    """Merkt sich Text -> Bild, damit auch alte Eintraege ein Bild bekommen.
    Schluessel pro Spiel ("spiel|text", "~spiel|ressource"), da z. B. Juwelen je Spiel anders aussehen."""
    if not eintraege:
        return
    index = json_laden(BILDER_INDEX, {})
    vor = spiel + "|" if spiel else ""
    geaendert = False
    for e in eintraege:
        datei = e.get("datei", "")
        for schluessel in (vor + norm(e.get("text")), ("~" + vor + ressource(e.get("text"))) if ressource(e.get("text")) else ""):
            if not schluessel or schluessel in (vor, "~" + vor) or schluessel in index:
                continue
            datei = datei or bild_speichern(ctx, e.get("bild", ""))
            if datei:
                index[schluessel] = datei
                geaendert = True
    if geaendert:
        json_speichern(BILDER_INDEX, index)


def schoener_text(text):
    """'JUWELEN, 10' -> '10 Juwelen', '150 BLING' -> '150 Bling', ohne 'Jetzt'."""
    text = re.sub(r"\b(jetzt|eingefordert|einfordern|abholen|abgeholt|eingesammelt|claimed|claim|now)\b", " ", text or "", flags=re.I)
    for w in VOK["claimed"] + VOK["claim"] + VOK["collect"] + VOK["now"]:   # dieselben Woerter in der Store-Sprache
        if w and len(w) > 1:
            text = re.sub(r"(?<!\w)" + re.escape(w) + r"(?!\w)", " ", text, flags=re.I)
    if re.fullmatch(r"\s*\d+\s?%\s*", text):               # reine Fortschrittsanzeige wie "0 %"
        text = ""
    teile = [t.strip() for t in re.split(r",\s*", text) if t.strip()]
    if len(teile) == 2 and re.fullmatch(r"[x\d .]+", teile[1]) and not re.search(r"\d", teile[0]):
        teile = [teile[1].lstrip("x"), teile[0]]
    text = " ".join(teile)
    text = re.sub(r"\b([A-Z\u00c4\u00d6\u00dc]{3,})\b", lambda m: m.group(1).capitalize(), text)
    return re.sub(r"\s+", " ", text).strip()


def tagesgeschenke_merken(spiel, items):
    """Merkt sich den Namen des Tagesgeschenks (fuer alle Spieler gleich) bzw. ergaenzt unbekannte Namen."""
    schluessel = datetime.now().strftime("%Y-%m-%d") + "|" + spiel
    liste = json_laden(TAGESGESCHENKE, {})
    for it in items:
        if it.get("kategorie") != "T\u00e4gliches Geschenk":
            continue
        if it["text"] != "Belohnung":
            if schluessel not in liste:
                liste[schluessel] = {"text": it["text"], "bild": it.get("bild", "")}
                json_speichern(TAGESGESCHENKE, liste)
        elif schluessel in liste:
            it["text"] = liste[schluessel]["text"]
            it["bild"] = it.get("bild") or liste[schluessel].get("bild", "")


def items_mit_bildern(ctx, roh):
    return [{"text": schoener_text(i.get("text", "")) or "Belohnung", "kategorie": i.get("kategorie", ""),
             "bild": bild_speichern(ctx, i.get("bild", ""))} for i in roh if i]


def abholen_schleife(seite, max_klicks=15):
    gefunden = []
    for _ in range(max_klicks):
        ergebnis = seite.evaluate(JS_ABHOLEN_EINS)
        if not ergebnis:
            break
        gefunden.append(ergebnis)
        seite.wait_for_timeout(1500)
    return gefunden


def extras_abholen(seite, katalog=None, nur_lesen=False):
    """Bonuspfad (Storebonus) und Community-Herausforderungen."""
    gefunden = []
    try:
        seite.keyboard.press("Escape")
        seite.wait_for_timeout(500)
        if seite.evaluate(JS_BONUSPFAD):
            seite.wait_for_timeout(1500)
            if katalog is not None:
                katalog += seite.evaluate(JS_KATALOG)
            if not nur_lesen:
                gefunden += abholen_schleife(seite)
            seite.keyboard.press("Escape")
            seite.wait_for_timeout(500)
        if seite.evaluate(JS_COMMUNITY_OEFFNEN):
            seite.wait_for_timeout(1500)
            if katalog is not None:
                katalog += seite.evaluate(JS_KATALOG)
            if not nur_lesen:
                gefunden += abholen_schleife(seite)
            seite.keyboard.press("Escape")
    except Exception as e:
        log(f"Extras nicht moeglich: {e}")
    return gefunden


def codes_pruefen():
    """Nur auf Knopfdruck im Dashboard: prueft fuer jedes aktive Spiel, ob der Store eine Code-Eingabe hat.
    Nutzt einen angemeldeten Account, ein Seitenaufruf pro Spiel, sonst nichts."""
    from playwright.sync_api import sync_playwright
    niedrige_prioritaet()
    spiele = {k: v for k, v in spiele_laden().items() if v.get("aktiv", True)}
    abgemeldet = abgemeldete_accounts()
    kandidaten = [(pid, prof) for pid, prof in accounts().items() if pid not in abgemeldet and not profil_belegt(prof)]
    status_setzen(laeuft=True, seit=datetime.now().isoformat(timespec="seconds"), aktuell=None, spiel=None,
                  fertig=[], pruefung="codes", geprueft=[])
    try:
        if not kandidaten:
            log("Code-Pruefung: kein angemeldeter Account frei")
            return
        pid, profil = kandidaten[0]
        ergebnis = {}
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(profil), channel="chrome", headless=True, locale=LOCALE, viewport={"width": 1280, "height": 900},
                ignore_default_args=["--enable-automation", "--no-sandbox"],
                args=["--disable-blink-features=AutomationControlled", "--disable-extensions", "--no-first-run", "--mute-audio"])
            try:
                ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
                seite = ctx.pages[0] if ctx.pages else ctx.new_page()
                for spiel in spiele:
                    fortschritt(spiel=spiel)
                    try:
                        seite.goto(f"{BASIS}/{spiel}", wait_until="domcontentloaded", timeout=45000)
                        try:
                            seite.wait_for_function(JS_GELADEN, timeout=20000)
                        except Exception:
                            pass
                        if ist_abgemeldet(seite):
                            log(f"Code-Pruefung: [{pid}] abgemeldet, abgebrochen")
                            break
                        try:
                            seite.wait_for_selector("#store-codes input", timeout=8000)
                            ergebnis[spiel] = True
                        except Exception:
                            ergebnis[spiel] = False
                    except Exception as e:
                        log(f"Code-Pruefung {spiel}: {e}")
                    fortschritt(geprueft=_STATUS.get("geprueft", []) + [spiel])
            finally:
                ctx.close()
        if ergebnis:
            alle = json_laden(SPIELE_DATEI, {})
            jetzt = datetime.now().isoformat(timespec="seconds")
            for spiel, hat in ergebnis.items():
                if isinstance(alle.get(spiel), dict):
                    alle[spiel]["codes"] = hat
                    alle[spiel]["codes_geprueft"] = jetzt
            json_speichern(SPIELE_DATEI, alle)
            log("Code-Pruefung: " + ", ".join(f"{k}={'ja' if v else 'nein'}" for k, v in ergebnis.items()))
    finally:
        status_setzen(laeuft=False, ende=datetime.now().isoformat(timespec="seconds"))


def spiel_bearbeiten(ctx, seite, spiel):
    """Gibt (eintrag, countdown_minuten) zurueck."""
    seite.goto(f"{BASIS}/{spiel}", wait_until="domcontentloaded", timeout=45000)
    try:
        seite.wait_for_function(JS_GELADEN, timeout=20000)
    except Exception:
        pass
    seite.wait_for_timeout(800)
    if ist_abgemeldet(seite):
        return {"status": "abgemeldet", "items": []}, None
    text = seite.inner_text("main") if seite.query_selector("main") else ""
    vokabel_lesen(seite)
    if vok_suche("noProducts", text):
        return {"status": "offline", "items": []}, None
    if vok_suche("notLinked", text):
        return {"status": "nicht_verbunden", "items": []}, None

    items = seite.evaluate(JS_EINFORDERN)
    if items:
        seite.wait_for_timeout(2000)
    items += extras_abholen(seite)
    items = items_mit_bildern(ctx, items)
    tagesgeschenke_merken(spiel, items)
    katalog_aktualisieren(ctx, [{"text": i["text"], "datei": i["bild"]} for i in items if i.get("bild")], spiel)
    if "accounts.supercell.com" in seite.url:
        return {"status": "abgemeldet", "items": []}, None
    seite.keyboard.press("Escape")
    seite.wait_for_timeout(300)
    return {"status": "eingefordert" if items else "nichts", "items": items}, None


def konto_aktualisieren(ctx, seite, pid, spiele):
    """Liest Name, E-Mail, Profilbild und verknuepfte Spiele. Gibt (konto, abgemeldet) zurueck."""
    konten = json_laden(KONTEN, {})
    try:
        konto = konto_lesen(seite, spiele)
    except Exception as e:
        log(f"[{pid}] Kontoseite nicht lesbar: {e}")
        return konten.get(pid), False
    if konto is None:
        abg = ist_abgemeldet(seite)
        if abg:
            log(f"[{pid}] ist abgemeldet, bitte im Dashboard neu anmelden")
        return konten.get(pid), abg
    logos_speichern(ctx, seite)
    try:
        kid = seite.evaluate(JS_KONTO_ID)
        if kid:
            konto["konto_id"] = kid
            doppelt = [p for p, k in konten.items() if p != pid and k.get("konto_id") == kid]
            if doppelt:
                log(f"[{pid}] Achtung: dieser Supercell-Account ist schon als {doppelt[0]} eingetragen")
    except Exception:
        pass
    try:
        # Das Profilbild laedt oft erst nach dem restlichen Seiteninhalt: kurz darauf warten
        try:
            seite.wait_for_selector('[data-testid="user-avatar-image"] img, img[alt="avatar"]', timeout=8000)
        except Exception:
            pass
        avatar = seite.evaluate(JS_AVATAR)
        if avatar:
            konto["avatar"] = bild_speichern(ctx, avatar)
    except Exception:
        pass
    if not konto.get("avatar") and konten.get(pid, {}).get("avatar"):
        konto["avatar"] = konten[pid]["avatar"]          # bisheriges Bild behalten
    if not konto.get("avatar"):
        konto["avatar_versuch"] = datetime.now().strftime("%Y-%m-%d")
    konto["aktualisiert"] = datetime.now().isoformat(timespec="seconds")
    konten[pid] = konto
    json_speichern(KONTEN, konten)
    return konto, False


def code_pruefen_und_einfordern(ctx, seite):
    """Wertet die Store-Antwort auf einen Code aus und fordert das Geschenk ein.
    Fehlermeldungen werden genau so uebernommen, wie der Store sie anzeigt."""
    antwort = None
    for _ in range(24):                       # bis zu 12 s auf die Antwort warten
        seite.wait_for_timeout(500)
        antwort = seite.evaluate(JS_CODE_ANTWORT)
        if antwort and (antwort["fehler"] or antwort["knopf"]):
            break
    if not antwort:
        return {"status": "fehler", "meldung": "Keine Antwort vom Store", "items": []}
    if antwort["fehler"]:
        return {"status": "abgelehnt", "meldung": antwort["fehler"], "items": []}
    if not antwort["knopf"] or antwort["knopf_aus"]:
        # Button ausgegraut, z. B. "Eingefordert"
        return {"status": "abgelehnt", "meldung": antwort["knopf_text"] or "Nicht einforderbar", "items": []}
    item = {"text": antwort["name"] or "Geschenk", "kategorie": "Gratisangebot", "bild": bild_speichern(ctx, antwort["bild"])}
    # Klick auf "Geschenk abholen". Bei frisch angelegten Profilen ist die Seite manchmal noch nicht ganz
    # bereit und der erste Klick verpufft. Nur wenn sich danach gar nichts tut, wird erneut geklickt.
    for versuch in range(3):
        if not seite.evaluate(JS_CODE_EINFORDERN):
            if versuch == 0:
                return {"status": "fehler", "meldung": "Einfordern-Button nicht klickbar", "items": []}
            break
        reagiert = False
        for _ in range(40):                      # bis zu 20 s auf die Antwort warten
            seite.wait_for_timeout(500)
            nach = seite.evaluate(JS_CODE_ANTWORT)
            if nach and nach["fehler"]:
                return {"status": "abgelehnt", "meldung": nach["fehler"], "items": []}
            if seite.evaluate(JS_CODE_DIALOG) or not nach:
                return {"status": "ok", "meldung": "Eingefordert", "items": [item]}
            if nach["knopf_aus"]:
                reagiert = True                 # Store arbeitet (Ladekreis) oder meldet "Eingefordert"
                if vok_suche("claimed", nach["knopf_text"]) or re.search(r"eingefordert|abgeholt|claimed", nach["knopf_text"], re.I):
                    return {"status": "ok", "meldung": "Eingefordert", "items": [item]}
            elif not reagiert and _ >= 11:
                break                            # 6 s ohne jede Reaktion: Klick ist verpufft
        else:
            break
        if reagiert:
            break
        if versuch < 2:
            log(f"Code: keine Reaktion auf Klick, Versuch {versuch + 2}")
            seite.wait_for_timeout(1500)
    try:   # Bildschirmfoto zur Fehlersuche (wird beim naechsten Fall ueberschrieben)
        seite.screenshot(path=str(ORDNER / "code_fehler.png"))
    except Exception:
        pass
    return {"status": "fehler", "meldung": "Keine Bestaetigung vom Store", "items": []}


def code_einloesen(code, spiel, ids=None):
    """Loest einen Store-Code fuer die gewaehlten Accounts ein: Code eingeben, Geschenk einfordern, Store-Meldung festhalten."""
    from playwright.sync_api import sync_playwright
    code = code.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{12}", code) or not re.fullmatch(r"[a-z0-9-]{1,40}", spiel):
        log("Code-Einloesung: ungueltige Eingabe")
        return
    niedrige_prioritaet()
    eintrag = {"zeit": datetime.now().isoformat(timespec="seconds"), "code": code, "spiel": spiel, "ergebnisse": {}}
    verlauf_neu = []
    status_setzen(laeuft=True, seit=datetime.now().isoformat(timespec="seconds"), aktuell=None, spiel=spiel, fertig=[], code=code,
                  code_ids=[pid for pid in accounts() if not ids or pid in ids], code_erg={})
    try:
        with sync_playwright() as p:
            for pid, profil in accounts().items():
                if ids and pid not in ids:
                    continue
                fortschritt(aktuell=pid, spiel=spiel)
                erg = {"status": "fehler", "meldung": "", "items": []}
                if profil_belegt(profil):
                    erg.update(status="belegt", meldung="Chrome-Fenster dieses Accounts ist offen")
                    eintrag["ergebnisse"][pid] = erg
                    fortschritt(code_erg={**_STATUS.get("code_erg", {}), pid: {"status": erg["status"], "meldung": erg["meldung"], "items": erg["items"]}})
                    fortschritt(fertig=_STATUS.get("fertig", []) + [pid])
                    continue
                ctx = p.chromium.launch_persistent_context(
                    str(profil), channel="chrome", headless=True, locale=LOCALE,
                    viewport={"width": 1280, "height": 900},
                    ignore_default_args=["--enable-automation", "--no-sandbox"],
                    args=["--disable-blink-features=AutomationControlled", "--disable-extensions",
                          "--no-first-run", "--mute-audio"])
                try:
                    ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
                    seite = ctx.pages[0] if ctx.pages else ctx.new_page()
                    seite.goto(f"{BASIS}/{spiel}", wait_until="domcontentloaded", timeout=45000)
                    try:
                        seite.wait_for_function(JS_GELADEN, timeout=20000)
                    except Exception:
                        pass
                    seite.wait_for_timeout(1000)
                    if ist_abgemeldet(seite):
                        erg.update(status="abgemeldet", meldung="Abgemeldet")
                    else:
                        try:
                            seite.wait_for_selector("#store-codes input", timeout=10000)
                        except Exception:
                            pass
                        r = seite.evaluate(JS_CODE_EINGEBEN, code)
                        if not r.get("ok"):
                            erg.update(status="fehler", meldung="Dieser Store hat keine Code-Eingabe")
                        else:
                            seite.wait_for_timeout(500)
                            if not seite.evaluate(JS_CODE_ABSCHICKEN):
                                erg.update(status="fehler", meldung="Abschicken nicht moeglich")
                            else:
                                erg.update(code_pruefen_und_einfordern(ctx, seite))
                                if erg["status"] == "ok":
                                    konten = json_laden(KONTEN, {})
                                    verlauf_neu.append({"zeit": datetime.now().isoformat(timespec="seconds"), "profil": pid,
                                                        "account": konten.get(pid, {}).get("name") or pid,
                                                        "konto_id": konten.get(pid, {}).get("konto_id", ""),
                                                        "quelle": "code", "code": code,
                                                        "spiele": {spiel: {"status": "eingefordert", "items": erg["items"]}}})
                except Exception as e:
                    erg.update(status="fehler", meldung=str(e)[:150])
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
                eintrag["ergebnisse"][pid] = erg
                fortschritt(code_erg={**_STATUS.get("code_erg", {}), pid: {"status": erg["status"], "meldung": erg["meldung"], "items": erg["items"]}})
                log(f"[{pid}] Code {code} ({spiel}): {erg['status']} {erg['meldung']} {len(erg['items'])} Belohnung(en)")
                fortschritt(fertig=_STATUS.get("fertig", []) + [pid])
    finally:
        codes = json_laden(CODES, [])
        codes.append(eintrag)
        json_speichern(CODES, codes[-50:])
        if verlauf_neu:
            verlauf = json_laden(VERLAUF, [])
            json_speichern(VERLAUF, verlauf + verlauf_neu)
        status_setzen(laeuft=False, ende=datetime.now().isoformat(timespec="seconds"))



def nur_konto(pid):
    """Dashboard-Button 'Kontodaten aktualisieren': nur die Kontoseite lesen, nichts einsammeln."""
    from playwright.sync_api import sync_playwright
    profil = accounts().get(pid)
    if not profil:
        return
    niedrige_prioritaet()
    json_speichern(LOGIN_STATUS, {"id": pid, "phase": "aktualisieren", "seit": datetime.now().isoformat(timespec="seconds")})
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(profil), channel="chrome", headless=True, locale=LOCALE,
                ignore_default_args=["--enable-automation", "--no-sandbox"],
                args=["--disable-blink-features=AutomationControlled", "--mute-audio"])
            try:
                ctx.route("**/*", lambda r: r.abort() if r.request.resource_type in ("image", "media", "font") else r.continue_())
                seite = ctx.pages[0] if ctx.pages else ctx.new_page()
                spiele = {k: v["name"] for k, v in spiele_laden().items() if v.get("aktiv", True)}
                konto, abg = konto_aktualisieren(ctx, seite, pid, spiele)
                log(f"[{pid}] Kontodaten " + ("aktualisiert" if konto and not abg else "nicht lesbar (abgemeldet?)"))
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
    finally:
        LOGIN_STATUS.unlink(missing_ok=True)


def profil_belegt(profil):
    """True, wenn gerade ein Chrome-Fenster dieses Profil benutzt (z. B. ueber 'Zum Store' geoeffnet)."""
    sperre = Path(profil) / "lockfile"
    if not sperre.exists():
        return False
    try:
        sperre.unlink()                # loescht nur eine liegengebliebene Sperre
        return False
    except OSError:
        return True


def lauf_account(p, sichtbar, pid, profil, spiele_cache):
    countdowns = []
    konten = json_laden(KONTEN, {})
    name = konten.get(pid, {}).get("name") or pid
    ergebnis = {"zeit": datetime.now().isoformat(timespec="seconds"), "profil": pid, "account": name, "spiele": {}}
    if konten.get(pid, {}).get("konto_id"):
        ergebnis["konto_id"] = konten[pid]["konto_id"]

    ctx = p.chromium.launch_persistent_context(
        str(profil),
        channel="chrome",
        headless=not sichtbar,
        locale=LOCALE,
        viewport={"width": 1280, "height": 900},
        ignore_default_args=["--enable-automation", "--no-sandbox"],
        args=["--disable-blink-features=AutomationControlled", "--disable-extensions",
              "--disable-background-networking", "--no-first-run", "--mute-audio"],
    )
    try:
        # Bilder, Videos und Schriften nicht laden: spart Zeit, Daten und RAM
        ctx.route("**/*", lambda route: route.abort()
                  if route.request.resource_type in ("image", "media", "font") else route.continue_())
        seite = ctx.pages[0] if ctx.pages else ctx.new_page()

        if not spiele_cache:
            spiele_cache.update(spiele_ermitteln(ctx, seite))
        spiele = spiele_cache

        konto = konten.get(pid)
        abgemeldet = False
        ohne_bild = konto and not konto.get("avatar") and konto.get("avatar_versuch") != datetime.now().strftime("%Y-%m-%d")
        if not konto or not konto.get("email") or ohne_bild:
            # Kontodaten nur beim ersten Lauf lesen (danach per Dashboard-Button); fehlt das Profilbild, einmal am Tag erneut
            konto, abgemeldet = konto_aktualisieren(ctx, seite, pid, spiele)
            if konto:
                name = konto["name"] or konto["email"] or pid
                ergebnis["account"] = name
                if konto.get("konto_id"):
                    ergebnis["konto_id"] = konto["konto_id"]

        for spiel in spiele:
            if abgemeldet:
                ergebnis["spiele"][spiel] = {"status": "abgemeldet", "items": []}
                continue
            if konto and konto["spiele"] and not konto["spiele"].get(spiel, {}).get("verknuepft", False):
                ergebnis["spiele"][spiel] = {"status": "nicht_verbunden", "items": []}
                continue
            fortschritt(spiel=spiel)
            try:
                eintrag, cd = spiel_bearbeiten(ctx, seite, spiel)
                if cd:
                    countdowns.append(cd)
                if eintrag["status"] == "abgemeldet":
                    abgemeldet = True
                    log(f"[{name}] ist abgemeldet, bitte im Dashboard neu anmelden")
            except Exception as e:
                eintrag = {"status": "fehler", "items": [], "info": str(e)[:200]}
            ergebnis["spiele"][spiel] = eintrag
            log(f"[{name}] {spiel}: {eintrag['status']} {', '.join(i['kategorie'] + ': ' + i['text'] for i in eintrag['items'])}".rstrip())
    finally:
        try:
            ctx.close()
        except Exception:
            pass

    verlauf = json_laden(VERLAUF, [])
    verlauf.append(ergebnis)
    json_speichern(VERLAUF, verlauf[-MAX_VERLAUF:])
    return countdowns


def profile_umbenennen(ausgabe=print):
    """Benennt Profilordner nach der festen Supercell-Konto-ID um und zieht alle Verweise nach.
    Gibt die Anzahl der Umbenennungen zurueck."""
    import shutil
    konten = json_laden(KONTEN, {})
    verlauf = json_laden(VERLAUF, [])
    reihenfolge = json_laden(REIHENFOLGE, [])
    plan = json_laden(PLAN, {})
    umbenannt = 0
    for pid, pfad in list(accounts().items()):
        kid = konten.get(pid, {}).get("konto_id", "")
        if not kid or pid == kid:
            if not kid:
                ausgabe(f"  {pid}: noch keine Konto-ID (erst nach dem naechsten Lauf bzw. Aktualisieren)")
            continue
        ziel = PROFIL_ORDNER / kid
        if ziel.exists():
            ausgabe(f"  {pid}: Konto-ID {kid} gibt es schon als eigenen Ordner (doppelter Account?), nicht umbenannt")
            continue
        try:
            PROFIL_ORDNER.mkdir(exist_ok=True)
            shutil.move(str(pfad), str(ziel))
        except Exception as e:
            ausgabe(f"  {pid}: Umbenennen nicht moeglich ({e}). Ist noch ein Chrome-Fenster dieses Accounts offen?")
            continue
        konten[kid] = konten.pop(pid)
        for r in verlauf:
            if r.get("profil") == pid:
                r["profil"] = kid
                r["konto_id"] = kid
        reihenfolge = [kid if i == pid else i for i in reihenfolge]
        plan["accounts"] = [kid if i == pid else i for i in plan.get("accounts", [])]
        umbenannt += 1
        ausgabe(f"  {konten[kid].get('name') or pid}: {pid} -> {kid}")
    if umbenannt:
        json_speichern(KONTEN, konten)
        json_speichern(VERLAUF, verlauf)
        json_speichern(REIHENFOLGE, reihenfolge)
        json_speichern(PLAN, plan)
    return umbenannt


def aufraeumen():
    """Bereinigt den Ordner: Profile nach Konto-ID benennen, verwaiste Bilder, alte Sicherungen,
    Temp-Dateien und Altlasten entfernen, Log kuerzen."""
    import shutil
    print("== Aufraeumen ==")
    # Sicherung vorab
    sicherung = ORDNER / ("backup_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    sicherung.mkdir(exist_ok=True)
    for datei in (VERLAUF, KONTEN, PLAN, SPIELE_DATEI, BILDER_INDEX, REIHENFOLGE, TAGESGESCHENKE):
        if datei.exists():
            shutil.copy2(datei, sicherung / datei.name)
    print(f"Sicherung: {sicherung.name}")
    print("Profile nach Konto-ID benennen:")
    n = profile_umbenennen()
    print(f"  {n} umbenannt")

    # Abgebrochene Anmeldungen: Warteordner und Profile, in denen sich nie jemand angemeldet hat
    shutil.rmtree(NEU_ORDNER, ignore_errors=True)
    konten = json_laden(KONTEN, {})
    mit_verlauf = {r.get("profil") for r in json_laden(VERLAUF, [])}
    leer = [pid for pid, pf in accounts().items()
            if not konten.get(pid, {}).get("email")
            and not konten.get(pid, {}).get("konto_id") and pid not in mit_verlauf]
    for pid in leer:
        shutil.rmtree(accounts()[pid], ignore_errors=True)
    print(f"Leere Accounts ohne Anmeldung: {len(leer)} entfernt")

    # Konten ohne Profilordner (entfernte Accounts) aus konten.json streichen, Verlauf bleibt
    konten = json_laden(KONTEN, {})
    vorhanden = set(accounts())
    weg = [k for k in konten if k not in vorhanden]
    for k in weg:
        del konten[k]
    json_speichern(KONTEN, konten)
    json_speichern(REIHENFOLGE, [i for i in json_laden(REIHENFOLGE, []) if i in vorhanden] +
                   [i for i in accounts() if i not in json_laden(REIHENFOLGE, [])])
    print(f"Kontodaten entfernter Accounts: {len(weg)} gestrichen (Verlauf bleibt)")

    # Verwaiste Bilder
    benutzt = {"store_logo.svg", "favicon.png"}
    benutzt |= set(json_laden(BILDER_INDEX, {}).values())
    benutzt |= {k.get("avatar") for k in konten.values() if k.get("avatar")}
    benutzt |= {v.get("logo") for v in spiele_laden().values() if v.get("logo")}
    benutzt |= {v.get("bild") for v in json_laden(TAGESGESCHENKE, {}).values() if v.get("bild")}
    for r in json_laden(VERLAUF, []):
        for e in r.get("spiele", {}).values():
            for it in e.get("items", []):
                if isinstance(it, dict) and it.get("bild"):
                    benutzt.add(it["bild"])
    geloescht = 0
    if BILDER.exists():
        for f in BILDER.iterdir():
            if f.is_file() and f.name not in benutzt:
                f.unlink()
                geloescht += 1
    print(f"Verwaiste Bilder: {geloescht} geloescht")

    # Altlasten und Temp-Dateien
    alt = 0
    for f in ORDNER.glob("*.tmp"):
        if f.exists():
            f.unlink()
            alt += 1
    print(f"Temp-Dateien: {alt} entfernt")

    # Alte Sicherungen loeschen, nur die gerade angelegte bleibt
    backups = sorted(ORDNER.glob("backup_*"), reverse=True)
    for b in backups[1:]:
        shutil.rmtree(b, ignore_errors=True)
    print(f"Alte Sicherungen: {max(0, len(backups) - 1)} geloescht (nur die aktuelle bleibt)")

    # Log kuerzen
    if LOG.exists():
        zeilen = LOG.read_text(encoding="utf-8", errors="ignore").splitlines()[-1000:]
        LOG.write_text("\n".join(zeilen) + "\n", encoding="utf-8")
    status_setzen(laeuft=False, ende=datetime.now().isoformat(timespec="seconds"))
    log("Aufraeumen abgeschlossen")


def main():
    if "--aufraeumen" in sys.argv:
        aufraeumen()
        return
    if "--nur-konto" in sys.argv:
        i = sys.argv.index("--nur-konto")
        if len(sys.argv) > i + 1:
            nur_konto(sys.argv[i + 1])
        return
    if "--codes-pruefen" in sys.argv:
        codes_pruefen()
        return
    if "--code" in sys.argv:
        i = sys.argv.index("--code")
        ids = sys.argv[sys.argv.index("--ids") + 1].split(",") if "--ids" in sys.argv else None
        if len(sys.argv) > i + 2:
            code_einloesen(sys.argv[i + 2], sys.argv[i + 1], ids)
        return
    if "--store" in sys.argv:
        i = sys.argv.index("--store")
        if len(sys.argv) > i + 2:
            store_oeffnen(sys.argv[i + 1], sys.argv[i + 2])
        return
    if "--login" in sys.argv:
        i = sys.argv.index("--login")
        login_oeffnen(sys.argv[i + 1] if len(sys.argv) > i + 1 else None)
        return

    sichtbar = "--sichtbar" in sys.argv
    erzwingen = sichtbar or "--force" in sys.argv

    if not erzwingen:
        if not json_laden(AUTOMATIK, {"aktiv": True}).get("aktiv", True):
            return                      # Automatik im Dashboard pausiert
        ok, _ = faellig()
        if not ok:
            # Kurz vor dem Reset gestartet (z. B. nach der Zeitumstellung): bis zum Reset warten statt aufzugeben
            warten = (naechster_reset() + timedelta(minutes=PUFFER_MINUTEN) - datetime.now()).total_seconds()
            if 0 < warten <= 2 * 3600:
                time.sleep(warten)
                ok, _ = faellig()
        if not ok:
            return                      # nichts zu tun: sofort beenden
    if json_laden(STATUS, {}).get("laeuft"):
        seit = json_laden(STATUS, {}).get("seit", "")
        try:
            if datetime.now() - datetime.fromisoformat(seit) < timedelta(minutes=30):
                return                  # laeuft bereits
        except Exception:
            pass

    einsammeln(erzwingen, sichtbar)


def abgemeldete_accounts():
    """Accounts, deren letzter Lauf 'abgemeldet' ergab. Sie werden beim Einsammeln uebersprungen,
    bis sie im Dashboard neu angemeldet werden (danach laeuft automatisch ein Einzellauf)."""
    letzte = {}
    for r in json_laden(VERLAUF, []):
        if r.get("quelle") == "code":
            continue
        letzte[r.get("profil")] = r
    return {pid for pid, r in letzte.items()
            if any(e.get("status") == "abgemeldet" for e in (r.get("spiele") or {}).values())}


def einsammeln(erzwingen, sichtbar):
    """Ein Durchlauf ueber alle Accounts. Gibt die Accounts zurueck, deren Profil gerade belegt war."""
    niedrige_prioritaet()
    nur_id = sys.argv[sys.argv.index("--nur") + 1] if "--nur" in sys.argv and len(sys.argv) > sys.argv.index("--nur") + 1 else None
    status_setzen(laeuft=True, seit=datetime.now().isoformat(timespec="seconds"), aktuell=None, spiel=None, fertig=[], uebersprungen=[],
                  nur=nur_id)      # nur=ID: Einzellauf, damit das Dashboard den richtigen Button animiert
    start = time.time()
    belegt, erledigt = [], set()
    try:
        from playwright.sync_api import sync_playwright
        spiele_cache = {}
        with sync_playwright() as p:
            nur = sys.argv[sys.argv.index("--nur") + 1] if "--nur" in sys.argv and len(sys.argv) > sys.argv.index("--nur") + 1 else None
            pausiert = set(json_laden(AUTOMATIK, {}).get("aus", []))
            fenster = letzter_reset().isoformat(timespec="minutes")
            erledigt = set(json_laden(PLAN, {}).get("erledigt", {}).get(fenster, [])) if not erzwingen else set()
            abgemeldet = abgemeldete_accounts()
            for pid, profil in accounts().items():
                if nur and pid != nur:
                    continue
                if not nur and pid in pausiert:
                    log(f"[{pid}] pausiert, uebersprungen")
                    continue
                if pid in erledigt:
                    continue
                if not nur and pid in abgemeldet:
                    log(f"[{pid}] abgemeldet, uebersprungen (im Dashboard neu anmelden)")
                    fortschritt(uebersprungen=_STATUS.get("uebersprungen", []) + [pid])
                    continue
                if profil_belegt(profil):
                    log(f"[{pid}] Chrome-Fenster dieses Accounts ist offen, spaeter nochmal")
                    belegt.append(pid)
                    continue
                fortschritt(aktuell=pid, spiel=None)
                try:
                    lauf_account(p, sichtbar, pid, profil, spiele_cache)
                    erledigt.add(pid)
                except Exception as e:
                    log(f"[{pid}] Abbruch: {e}")
                fortschritt(fertig=_STATUS.get("fertig", []) + [pid], spiel=None)
    finally:
        plan = json_laden(PLAN, {})
        naechster = naechster_reset() + timedelta(minutes=PUFFER_MINUTEN)
        plan["quelle"] = "reset"
        plan.update({"naechster_lauf": naechster.isoformat(timespec="seconds"),
                     "accounts": list(accounts()),
                     "letzter_lauf": datetime.now().isoformat(timespec="seconds")})
        if not erzwingen:
            fenster = letzter_reset().isoformat(timespec="minutes")
            plan["erledigt"] = {fenster: sorted(erledigt)}
            if not belegt:            # offenes Chrome-Fenster: dieser Account wird beim naechsten Start nachgeholt
                plan["letztes_fenster"] = fenster
            plan["letzter_auto_tag"] = datetime.now().strftime("%Y-%m-%d")
        json_speichern(PLAN, plan)
        try:
            profile_umbenennen(ausgabe=log)
        except Exception as e:
            log(f"Umbenennen nicht moeglich: {e}")
        status_setzen(laeuft=False, ende=datetime.now().isoformat(timespec="seconds"))
        log(f"Lauf fertig in {time.time() - start:.0f} s, naechster Lauf ab {naechster:%d.%m. %H:%M}")
    return belegt


if __name__ == "__main__":
    main()
