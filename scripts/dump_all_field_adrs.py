#!/usr/bin/env python3
"""
dump_all_field_adrs.py – Live-Abzug der AKTUELLEN FeldID→cc600_adr-Zuordnung.

Zweck: Nach dem Einfügen neuer Felder in VisuRAM BildId 3 (Lüftung, Meldefenster)
hat sich die FeldID-Nummerierung verschoben. Die App holt feld_id→cc600_adr
(TOOLTIPADR) live beim AppDaemon-Start – dieses Tool zeigt denselben Live-Stand
JETZT, plus einen Abgleich gegen cc600_channel_mapping.json (adress-basiert).

Es SCHREIBT nichts – reiner Lese-/Diagnoselauf.

Ausgabe:
  1. Jede FeldID → TOOLTIPADR (cc600_adr) + ob die Adresse eine HA-Entity hat.
  2. KOLLISIONEN: dieselbe cc600_adr aus MEHREREN FeldIDs (⇒ Wert-Scramble).
  3. UNGEMAPPT: TOOLTIPADR ohne Eintrag in cc600_channel_mapping.json (neue Felder).

Aufruf (auf dem Server / einem Rechner mit LAN-Zugriff auf den VisuRAM-PC):
    python3 scripts/dump_all_field_adrs.py [--host 192.168.178.83] [--port 80] [--bild 3]
"""
import argparse
import json
import os
import re
import sys

import requests


def fetch_html(host: str, port: int, bild: int) -> str:
    """Holt VisuRAM.aspx (2-Schritt mit WCFID, wie App/Client)."""
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:138.0) "
                      "Gecko/20100101 Firefox/138.0",
    })
    url    = f"http://{host}:{port}/visuram/VisuRAM.aspx"
    params = {"ClientY": 1080, "ClientX": 1920, "BodyX": 1854, "BildId": bild}
    r1 = session.get(url, params=params, timeout=10)
    r1.raise_for_status()
    m = re.search(r"'&WCFID=(\d+)&BildId=", r1.text)
    if not m:
        raise SystemExit("WCFID nicht im HTML gefunden – Host/Port/BildId prüfen.")
    r2 = session.get(url, params={**params, "WCFID": m.group(1)}, timeout=10)
    r2.raise_for_status()
    return r2.text


def parse_feld_adrs(html: str) -> list[tuple[str, str, str]]:
    """→ Liste (feld_id_ohne_suffix, tooltip_adr, feldart). Feld + Container."""
    out = []
    # InitFeld("FeldXX_Feld", "TOOLTIPADR:...;...", "", "");  -> KEIN ')' nach dem
    # 2. Arg verlangen (es folgen weitere Argumente).
    pat = re.compile(
        r'InitFeld\s*\(\s*"((?:Feld\d+|Container\d+Feld\d+)_Feld)"\s*,\s*"([^"]*)"'
    )
    for m in pat.finditer(html):
        fid    = m.group(1).replace("_Feld", "")
        params = m.group(2)
        ta = re.search(r"TOOLTIPADR:([^;]+)", params)
        fa = re.search(r"FELDART:([^;]+)", params)
        out.append((fid, ta.group(1).strip() if ta else "", fa.group(1).strip() if fa else ""))
    return out


def load_adr_to_label() -> dict[str, str]:
    """cc600_adr → HA-Label aus cc600_channel_mapping.json (adress-basiert)."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(os.path.dirname(script_dir), "data", "cc600_channel_mapping.json"),
                 os.path.join(script_dir, "cc600_channel_mapping.json")):
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                channels = json.load(f)
            return {c["cc600_adr"]: (c.get("ha_label_w1") or c.get("desc") or "")
                    for c in channels if c.get("cc600_adr")}
    return {}


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.178.83")
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--bild", type=int, default=3)
    args = ap.parse_args()

    print(f"Hole VisuRAM.aspx  (host={args.host}:{args.port}, BildId={args.bild}) …")
    html = fetch_html(args.host, args.port, args.bild)
    fields = parse_feld_adrs(html)
    adr2label = load_adr_to_label()
    print(f"{len(html):,} Zeichen HTML, {len(fields)} InitFeld-Felder, "
          f"{len(adr2label)} Adressen im Mapping.\n")

    # Vollständige Zuordnung
    print("=" * 96)
    print(f"{'FeldID':<20} {'TOOLTIPADR':<12} {'Feldart':<14} {'HA-Entity (per Adresse)'}")
    print("=" * 96)
    adr_to_fields: dict[str, list[str]] = {}
    unmapped: list[tuple[str, str, str]] = []
    for fid, adr, feldart in sorted(fields, key=lambda x: x[0]):
        label = adr2label.get(adr, "")
        if adr:
            adr_to_fields.setdefault(adr, []).append(fid)
            if not label:
                unmapped.append((fid, adr, feldart))
        print(f"{fid:<20} {adr or '–':<12} {feldart:<14} {label or ('??? UNGEMAPPT' if adr else '(kein TOOLTIPADR)')}")

    # Kollisionen: gleiche Adresse aus mehreren FeldIDs → Wert-Scramble
    print("\n" + "=" * 96)
    coll = {a: fs for a, fs in adr_to_fields.items() if len(fs) > 1}
    if coll:
        print("KOLLISIONEN (dieselbe cc600_adr aus mehreren FeldIDs → Scramble!):")
        for a, fs in sorted(coll.items()):
            print(f"   {a}  ({adr2label.get(a,'?')})  ← {', '.join(fs)}")
    else:
        print("KEINE Adress-Kollisionen – jede cc600_adr kommt von genau einer FeldID.")

    # Ungemappt: neue Felder ohne Entity
    print("\n" + "=" * 96)
    if unmapped:
        print(f"UNGEMAPPTE Adressen ({len(unmapped)}) – neue Felder, in cc600_channel_mapping.json ergänzen:")
        for fid, adr, feldart in unmapped:
            print(f"   {fid:<18} {adr:<12} {feldart}")
    else:
        print("ALLE TOOLTIPADR-Adressen sind im Mapping vorhanden.")


if __name__ == "__main__":
    sys.exit(main())
