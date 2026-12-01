#!/usr/bin/env python3
"""Aviso de pisos nuevos de inberlinwohnen.de -> notificación push con ntfy.

Hace UNA consulta a la página pública del Wohnungsfinder (los 10 anuncios más
nuevos), busca los que cumplen tus condiciones y te avisa de los que no ha
visto antes. Solo guarda una lista de enlaces ya avisados, no los anuncios.
Pensado para uso personal y pocas consultas (una cada ~10 minutos).
"""
import html
import json
import os
import re
import sys
import urllib.request

URL = "https://www.inberlinwohnen.de/wohnungsfinder"
UA = os.environ.get("USER_AGENT") or "aviso-pisos-personal/1.0 (uso personal, 1 consulta cada ~10 min)"
TOPIC = (os.environ.get("NTFY_TOPIC") or "").strip()

# Códigos postales activos (puedes borrar o añadir los que quieras)
DEFAULT_PLZ = (
    "10243, 10245, 10247, 10249, "              # Friedrichshain
    "10997, 10999, 10967, 10969, 10961, 10965, " # Kreuzberg
    "10317, 10365, 10367, 10369, "              # Lichtenberg / Rummelsburg
    "10178, 10179, "                            # Mitte este
    "12045, 12047, 12043, 12049, 12053"         # Neukölln norte
)
POSTAL_CODES = {
    p.strip()
    for p in (os.environ.get("POSTAL_CODES") or DEFAULT_PLZ).split(",")
    if p.strip()
}

DISTRICT = (os.environ.get("DISTRICT") or "Friedrichshain-Kreuzberg").strip()
MAX_TOTAL = float(os.environ.get("MAX_TOTAL") or "800")
SEEN_FILE = os.environ.get("SEEN_FILE") or "seen.json"
HTML_FILE = os.environ.get("HTML_FILE") or ""  # para probar sin red
DRY_RUN = os.environ.get("DRY_RUN") == "1"
TEST = os.environ.get("TEST") == "1"
MAX_PUSH = 5

LEVELS_RE = re.compile(
    r"WBS[^\d]{0,25}?((?:\b(?:100|140|160|180|220)\b\s*(?:/|,|und|oder|bis|-)?\s*)+)", re.I
)


def num(s):
    m = re.search(r"-?\d+(?:\.\d+)?", (s or "").replace(".", "").replace(",", "."))
    return float(m.group()) if m else float("nan")


def field(text, label):
    m = re.search(label + r":\s*([\d.,]+)", text, re.I)
    return num(m.group(1)) if m else float("nan")


def parse(page):
    hrefs = [
        html.unescape(h)
        for h in re.findall(r'href="([^"]+)"[^>]*?title="Zum Expose der Wohnungsbaugesellschaft"', page)
    ]
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ", page)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text))
    starts = [m.start() for m in re.finditer(r"[\d.,]+ Zimmer, [\d.,]+ m², [\d.,]+ € \|", text)]
    cards = []
    for i, st in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(text)
        seg = text[st:end].split("Eine Wohnung der")[0]
        m = re.search(r"Adresse:\s*(.+?)\s+Zimmeranzahl:", seg)
        address = m.group(1) if m else ""
        cold = field(seg, "Kaltmiete")
        total = field(seg, "Gesamtmiete")
        area = field(seg, "Wohnfläche")
        levels = []
        for lm in LEVELS_RE.finditer(seg):
            levels += [int(x) for x in re.findall(r"\d{3}", lm.group(1))]
        if re.search(r"WBS[^\d]{0,10}bis", seg, re.I):
            levels.append(100)
        href = hrefs[i] if len(hrefs) == len(starts) else URL
        cards.append({
            "key": href if len(hrefs) == len(starts) else f"{address}|{cold}|{area}",
            "href": href,
            "address": address,
            "cold": cold,
            "total": total,
            "area": area,
            "levels": sorted(set(levels)),
            "special": bool(re.search(r"besonder\w*\s+Wohnbedarf", seg, re.I)),
        })
    return cards


def matches(c):
    price = c["total"] if c["total"] == c["total"] else c["cold"]  # NaN-safe
    if POSTAL_CODES:
        m = re.search(r"\b(\d{5})\b", c["address"])
        if not m or m.group(1) not in POSTAL_CODES:
            return False
    elif DISTRICT and DISTRICT not in c["address"]:
        return False
    if not price < MAX_TOTAL:
        return False
    lv = c["levels"]
    if lv and 100 not in lv and 140 not in lv:  # solo WBS 160/180/220
        return False
    if c["special"]:  # "besonderer Wohnbedarf"
        return False
    return True


def read_page():
    if HTML_FILE:
        with open(HTML_FILE, encoding="utf8") as f:
            raw = f.read()
        if raw.lstrip().startswith("{"):
            raw = json.loads(raw)["components"][0]["effects"]["html"]
        return raw
    req = urllib.request.Request(URL, headers={"User-Agent": UA, "Accept-Language": "de,es;q=0.8"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf8", "replace")


def load_seen():
    try:
        with open(SEEN_FILE, encoding="utf8") as f:
            return list(json.load(f))
    except (FileNotFoundError, ValueError):
        return None


def save_seen(keys):
    with open(SEEN_FILE, "w", encoding="utf8") as f:
        json.dump(keys[-1000:], f)


def push(title, message, click=None):
    payload = {"topic": TOPIC, "title": title, "message": message, "priority": 4, "tags": ["house"]}
    if click:
        payload["click"] = click
    if DRY_RUN or not TOPIC:
        print("[sin enviar] ", title, "|", message)
        return
    req = urllib.request.Request(
        "https://ntfy.sh/",
        data=json.dumps(payload).encode("utf8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        if r.status != 200:
            raise RuntimeError(f"ntfy respondió {r.status}")


def describe(c):
    t = "?" if c["total"] != c["total"] else f"{c['total']:.0f}"
    a = "?" if c["area"] != c["area"] else f"{c['area']:.1f}"
    return f"{c['address']} | {a} m2 | {t} EUR total"


def main():
    zona = f"{len(POSTAL_CODES)} códigos postales" if POSTAL_CODES else (DISTRICT or "Berlín")
    if TEST:
        push("[Prueba] Aviso de pisos", f"Funciona. Vigilo {zona} por menos de {MAX_TOTAL:.0f} EUR.")
        print("Aviso de prueba enviado.")
        return 0

    cards = parse(read_page())
    if not cards:
        print("ERROR: no encuentro ningún anuncio (¿bloqueo o cambio en la web?).", file=sys.stderr)
        return 1
    hits = [c for c in cards if matches(c)]
    print(f"{len(cards)} anuncios leídos, {len(hits)} cumplen las condiciones.")

    seen = load_seen()
    if seen is None:  # primera vez: apunta lo que ya hay y no avisa de ello
        save_seen([c["key"] for c in hits])
        push("Aviso activado", f"Vigilando {zona} por menos de {MAX_TOTAL:.0f} EUR. Ahora hay {len(hits)} que cumplen.")
        print("Primera ejecución: anotados, sin avisos de pisos.")
        return 0

    fresh = [c for c in hits if c["key"] not in seen]
    save_seen(seen + [c["key"] for c in fresh])
    for c in fresh[:MAX_PUSH]:
        push("Nuevo piso encontrado", describe(c), c["href"])
    if len(fresh) > MAX_PUSH:
        push("Más pisos nuevos", f"Hay {len(fresh) - MAX_PUSH} más. Mira inberlinwohnen.de", URL)
    print(f"{len(fresh)} nuevos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
