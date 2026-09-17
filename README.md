# VisuRAM Python Client

Python-Client für die RAM GmbH VisuRAM-Gewächshaussteuerung (CC600).  
Reverse-engineered HTTP/JSON-Protokoll für **lokale Netzwerkintegration** – primär als Datenquelle für Home Assistant via MQTT Discovery.

---

## Status (Stand 07.06.2026)

- **Lesen: abgeschlossen & produktiv.** 133 HA-Entitäten (adress-basiert, selbstheilendes
  FeldID→cc600_adr-Mapping aus dem Live-HTML), korrekte Werte/Einheiten/Zeit/Enums (inkl.
  Drehschalter), kuratierte Labels. Die FeldID→cc600_adr-Tabelle wird stündlich
  aufgefrischt, damit Bildänderungen in VisuRAM ohne App-Neustart ankommen.
  148 Tests grün.
- **Schreiben: funktionsfähig & abgesichert (live getestet).** `visuram/set_value` v2:
  Allowlist `zugriff: rw|ro` (Default-Deny, 81 `rw` / 43 `ro`), automatische Kanal-/
  Arbeitswert-Ableitung (W1/W2) mit Erhalt des anderen Werts, **Auswertung der
  CC600-Antwort**: bei Ablehnung (MLDG/Plausibilität) **Persistent Notification** an den
  Nutzer, bei Erfolg **sofortiger Poll** (kein Poll-Lag in der GUI). Erster Schreibtest
  (Trinkwasser-Handstart) + Plausibilitäts-Ablehnung verifiziert. Noch offen: HA-
  Bedienelemente (Buttons/Number/Select). Siehe Notion „Phase 2".
- **Deploy: git-basiert.** Der HA-Server zieht `origin/main` selbst – siehe
  [Deployment auf HA-Server](#deployment-auf-ha-server) / `deploy/ha_pull_deploy.sh`.

---

## Hintergrund

Die Anlage **K2118 „Flora Toskana / Nersingen"** nutzt einen CC600-Steuerungscomputer (Baujahr 2003), der über RS-232 an einen Windows-PC angebunden ist. Auf diesem PC laufen:

- **DataCom45** – liest RS-232-Daten vom CC600
- **RAMService** (IIS/ASP.NET) – Web-Service-Bridge
- **VisuRAM** – Browser-basierte Visualisierung

Dieses Projekt greift über das vollständig reverse-engineerte HTTP/JSON-Protokoll direkt auf den RAMService zu.

---

## Protokoll (Kurzübersicht)

```
Session-Aufbau (3 Schritte):
  1. GET  /visuram/VisuRAM.aspx          → WCFID holen (2-stufig)
  2. POST /visuram/RAMService.asmx/GlobalService  OnGetRechte  → URECHT:2000
  3. POST /visuram/RAMService.asmx/GlobalService  BINITCALL    → BPB:true

Sensordaten (BildId=3, ~147 Werte pro Callback):
  POST /visuram/VisuRAM.aspx?...&WCFID=<n>   __CALLBACKID=__Page
  → sCONTEXT[OnGetAdviseData]ARG[F0{FeldID,Wert Unit}...NF{n}]

Alle 438 Kanäle (Parameterzeile, Branch feature/parameterzeile-polling):
  POST GlobalService  Context="Parameterzeile"  ARG="ID:x;adr0:CC600_ADR;..."
```

Detaillierte Protokolldokumentation: siehe Kommentare in `scripts/visuram_client.py`.

### Zwei Feld-Typen mit Werten (wichtig!)

Der GlobalCallback liefert **zwei** Arten von Feldern, die einen CC600-Wert tragen:

- `FeldXX_Feld` – reguläre Datenfelder/Schalter
- `ContainerXFeldY_Feld` – Datenfelder innerhalb eines Containers (u.a. **alle
  Raumtemperaturen**, Mitteltemperaturen, Schirm-/Lüftungs-Stellungen).
  Nur `ContainerXFeld1` trägt den Wert; `ContainerXFeld2` ist ein Analog-Balken
  (Füllstand-%) und wird ignoriert.

`parse_sensors` matcht beide: `(?:Feld\d+|Container\d+Feld\d+)_Feld`.

### cc600_adr-Struktur

`01` + `ZZ`(Zone, 2-stellig) + `KKKKK`(Kanal, 5-stellig) + `P`(1=W1, 2=W2).  
Beispiel `0102100011` → Zone 02, Kanal 10001, W1 (Raumtemp-Nord). Zone+Kanal sind
eindeutig, daher ist die cc600_adr auch aus dem Tooltip „ZZ Name KKKKK …" herleitbar.
Jeder JSON-Eintrag hält `feld_id_w1` UND `feld_id_w2`.

### Einheit „oC" → „°C" (HA-Gotcha)

VisuRAM liefert Temperaturen mit Einheit `oC` (Buchstabe o + C). Mit
`device_class=temperature` **lehnt Home Assistant** die MQTT-Discovery-Config
mit `oC` still ab → die Entity wird gar nicht angelegt. `visuRAM_app.py`
normalisiert daher `oC` → `°C` (`_UNIT_TO_HA`).

### Zeitwerte (Dauer vs. Uhrzeit)

VisuRAM liefert Zeitwerte als String mit Einheit `min:s` oder `h:min`. Die
Einheit sagt aber **nicht**, ob es eine Dauer oder eine Tageszeit ist (z.B.
„Gießdauer" kommt als `h:min`, ist aber eine Dauer). Klassifizierung in
`visuRAM_app.py`:

- **Dauer** → `device_class=duration`, Wert in **Sekunden** (+ `unit s`),
  Originalwert „15:00" als Attribut `anzeige`.
- **Uhrzeit** → reiner Text „10:15", genau wie vom CC600 geliefert. **Keine**
  Zeitzonen-/DST-Anpassung – der CC600 liefert bereits lokal. (`device_class=
  timestamp` würde in HA nach UTC wandeln → scheinbarer 2h-Versatz.)

Erkennung: optionales Feld **`wertart`** pro Kanal in
`cc600_channel_mapping.json` (`"dauer"` | `"uhrzeit"`) als Override; sonst
Heuristik (`min:s`→Dauer; Label enthält „dauer/laufzeit/anzahl/…"→Dauer;
sonst Uhrzeit). Nur Ausnahmen müssen via `wertart` gepflegt werden.

---

## Installation

```bash
pip install -r requirements.txt         # Laufzeit
pip install -r requirements-dev.txt     # Entwicklung + Tests
```

**Voraussetzung:** Python 3.10+, Netzwerkzugang zum VisuRAM-PC (192.168.178.83).

---

## Projektstruktur

```
visuram_python_client/
├── scripts/
│   ├── visuram_client.py         # CC600-Client: Session, Polling, Parsing, Mapping
│   └── apply_area_mapping.py     # HA-Script: Floors/Areas/Labels zuweisen (lokal ausführen)
├── appdaemon/
│   ├── visuRAM_app.py            # AppDaemon-App für Home Assistant (MQTT Discovery)
│   ├── area_mapping_app.py       # AppDaemon-App: Floors/Areas/Labels automatisch zuweisen
│   ├── apps.yaml                 # AppDaemon-App-Konfiguration beider Apps
│   └── appdaemon.yaml            # AppDaemon-Hauptkonfig (Referenz; liegt am Server im Add-on-Root)
├── agent/                        # HTTP-Agent FUER DEN VISURAM-PC (Windows)
│   ├── ramservice-agent.ps1      # RAMService neu starten / USB-Reset / PC-Neustart
│   ├── install-ramservice-agent.ps1  # Einrichtung als geplante Aufgabe (SYSTEM)
│   └── README.md                 # Installation, Absicherung, Pruefen
├── data/
│   ├── cc600_channel_mapping.json  # 486 CC600-Kanäle (438 Parameterzeile + 48 HTML) mit FeldID-Mapping
│   ├── all_cc600_channels.json     # Rohdaten aus HAR-Analyse
│   ├── field_mapping.json          # FeldID → CC600-Adresse Mapping
│   └── zone_area_mapping.json      # Zonen → HA Floors/Areas/Labels (ausfüllen!)
├── tests/
│   ├── test_visuram_client.py      # Unit-Tests für visuram_client.py
│   ├── test_apply_area_mapping.py  # Unit-Tests für apply_area_mapping.py
│   └── test_visuram_app.py         # Unit-Tests für visuRAM_app.py (HTML-Analyse + Warnungs-Logik)
├── requirements.txt
├── requirements-dev.txt
└── README.md
```

---

## Home Assistant Integration

### Architektur

```
CC600 ──RS-232──► VisuRAM-PC (Windows)
                       │  HTTP/JSON
                       ▼
                  AppDaemon (N150)
                       │  MQTT Discovery
                       ▼
                  Home Assistant (N150)
                  Gerät „CC600", Entities sensor.cc600_*
```

### Entity-Schema

| | Wert |
|---|---|
| **unique_id** | `cc600_{cc600_adr}` (W1) bzw. `cc600_{cc600_adr}_w2` (W2, nur wenn beschriftet) |
| **entity_id** | `sensor.cc600_<name-slug>`, z.B. `sensor.cc600_01_raumtemperatur` |
| **Gerät** | „CC600" (HA erzwingt `has_entity_name`-Verhalten → Entities erscheinen unter dem Gerät mit ihrem Kurznamen) |

**Naming (friendly):** `{zone}-{w1_label}` für W1, `{zone}-{desc}` für W2  
**Felder ohne Mapping** werden NICHT als Entity angelegt. Eine `WARNING` wird nur
dann geloggt, wenn die zugrunde liegende cc600_adr (W1/W2) noch gar nicht gemappt
bzw. als Entity vorhanden ist – also ein **echter neuer Sensor**. Still bleiben:
Analogsymbole (`ContainerXFeld2`, ohne TOOLTIPADR) und Duplikate (mehrere FeldIDs
auf derselben cc600_adr). Dazu lädt `visuRAM_app.py` beim Start per
`_fetch_html_feld_adrs()` die TOOLTIPADR-Map (FeldID → cc600_adr) aus VisuRAM.aspx
und gleicht sie gegen die bereits gemappten Adressen ab (Sicherheitsnetz ohne
Fehlalarme durch Balken/Duplikate).

**Auffrischen der Feldtabelle (stündlich).** Wird die VisuRAM-Seite im Betrieb
erweitert oder werden die FeldIDs umnummeriert, liefe die App sonst bis zum
nächsten Neustart auf dem alten Bildstand – Messwerte landeten an der falschen
Entity und `set_value` bräche mit „Anderer Arbeitswert nicht lesbar" ab. Daher
liest `_refresh_html_map()` die Tabelle turnusmäßig neu ein (Intervall
`html_map_interval` in `apps.yaml`, Default 3600 s, `0` = aus). Übernommen wird
nur ein **nicht leeres** Ergebnis: eine kurzzeitig nicht erreichbare VisuRAM darf
die laufende Zuordnung nicht abräumen. Das gilt auch für die Schalter-Enums.

### Deployment auf HA-Server

Verzeichnis auf dem HA-Server: `/addon_configs/a0d7b954_appdaemon/apps/visuRAM`

**Variante A – SSH/scp (bevorzugt, kein GitHub-Token nötig):**

Setzt SSH-Zugang voraus (Add-on *Terminal & SSH* → Konfiguration → Netzwerk →
Host-Port für `22/tcp` setzen, z.B. **2222**; sonst „Connection refused" trotz
hinterlegtem Key). Dann lokale Dateien direkt hochladen:

```bash
VDIR="/addon_configs/a0d7b954_appdaemon/apps/visuRAM"
scp -P 2222 appdaemon/visuRAM_app.py      root@192.168.178.102:"$VDIR/"
scp -P 2222 appdaemon/area_mapping_app.py root@192.168.178.102:"$VDIR/"
scp -P 2222 scripts/visuram_client.py     root@192.168.178.102:"$VDIR/"
scp -P 2222 data/cc600_channel_mapping.json root@192.168.178.102:"$VDIR/"
# Verifikation: sha256sum lokal == remote
```

**Variante B – curl aus GitHub (`main`):**

```bash
TOKEN="ghp_..."   # GitHub PAT (repo read)
BASE="https://api.github.com/repos/Overlander22/visuram-python-client/contents"
VDIR="/addon_configs/a0d7b954_appdaemon/apps/visuRAM"

for f in "appdaemon/visuRAM_app.py:$VDIR/visuRAM_app.py" \
         "appdaemon/area_mapping_app.py:$VDIR/area_mapping_app.py" \
         "scripts/visuram_client.py:$VDIR/visuram_client.py" \
         "scripts/apply_area_mapping.py:$VDIR/apply_area_mapping.py" \
         "data/cc600_channel_mapping.json:$VDIR/cc600_channel_mapping.json"; do
  src="${f%%:*}"; dst="${f##*:}"
  curl -fsSL -H "Authorization: token $TOKEN" -H "Accept: application/vnd.github.v3.raw" \
       -o "$dst" "$BASE/$src" && echo "OK $dst"
done
```

Danach **AppDaemon komplett neu starten** (Add-on-Restart, NICHT auf den
Hot-Reload verlassen – der lädt Hilfsmodule/JSON unzuverlässig nach):

```bash
ha apps restart a0d7b954_appdaemon
```

**Voraussetzung einmalig:** `websocket-client` als python_package im AppDaemon
(für `area_mapping_app`).

### AppDaemon-Hauptkonfig (`appdaemon.yaml`)

Server-seitig unter `/addon_configs/a0d7b954_appdaemon/appdaemon.yaml` (NICHT in
`apps/`). Relevante, nicht-default Einstellung:

```yaml
appdaemon:
  # ...
  thread_duration_warning_threshold: 30   # Default 10s. Der erste _poll pusht
                                          # alle MQTT-Discovery-Configs (~12–17s)
                                          # → ohne Anhebung kosmetische WARNING.
```

**Migration bei Prefix-/Geräte-Umbenennung:** Alte MQTT-Entities verschwinden
nur, wenn ihre retained Discovery-Topics geleert werden
(`homeassistant/sensor/<alte_unique_id>/config` mit leerem retained Payload).

### Neue Felder von BildID 3 aufnehmen (zusätzliche Entities)

Wenn auf VisuRAM-Seite zusätzliche Felder in die Visualisierung **BildID 3**
aufgenommen werden, entstehen daraus **nicht automatisch** HA-Entities.
`load_field_lookup()` keyt ausschließlich über `feld_id_w1`/`feld_id_w2` aus
`cc600_channel_mapping.json` – ohne passenden Mapping-Eintrag erzeugt der Poll
**keine Entity** (höchstens eine WARNING). Das Hinzufügen auf BildID 3 ist also
*notwendig, aber nicht hinreichend*.

| Szenario | Ergebnis |
|---|---|
| Laufender Betrieb, nichts geändert | Wert wird gepollt, aber **keine Entity** (auch keine Warnung – `_html_adr_map` wird nur beim Start geladen) |
| AppDaemon-Neustart **ohne** JSON-Update | Weiter keine Entity, aber Log zeigt `Unbekannter Sensor: FeldXX (cc600_adr=…, Wert=…)` → **Discovery-Signal** |
| AppDaemon-Neustart **mit** aktualisierter `cc600_channel_mapping.json` | ✅ Entity wird angelegt |

**Ablauf:**

1. **VisuRAM-Seite:** Felder auf BildID 3 aufnehmen (jedes mit `TOOLTIPADR:<cc600_adr>`).
2. **Frisches HTML ziehen** und `FeldID → cc600_adr` extrahieren
   (`_fetch_html_feld_adrs()` bzw. `scripts/analyze_container_fields.py`).
3. **`cc600_channel_mapping.json` ergänzen:** je neue cc600_adr `feld_id_w1`/
   `feld_id_w2` setzen **und** Label pflegen (`ha_label_w1`/`w2_label`/`desc`/`zone`).
   Viele Kanäle existieren ggf. schon aus dem 438er-Parameterzeilen-Import → dann
   nur den FeldID-Link nachtragen.
4. **Deploy** der JSON (scp) + **AppDaemon-Neustart** (Hot-Reload ist unzuverlässig).
5. Entities erscheinen; `area_mapping_app` weist 60 s nach Start Areas/Labels zu.

> **⚠️ Stolperstein – FeldID-Umnummerierung:** Beim Umbau von BildID 3 kann
> VisuRAM **bestehende** FeldIDs neu vergeben. Die Entity-IDs sind zwar
> adr-basiert (stabil), aber die `feld_id_w1/w2`-Links in der JSON sind es **nicht**
> – verschieben sie sich, landen Poll-Werte falsch oder fallen raus. Daher nach
> einer BildID-3-Änderung den **kompletten** `FeldID → cc600_adr`-Abgleich aus dem
> HTML neu fahren, nicht nur neue Zeilen anhängen.

### Floors / Areas / Labels zuweisen

1. `data/zone_area_mapping.json` öffnen und `ha_floor`, `ha_area`, `ha_labels` pro Zone ausfüllen
2. Lokal ausführen:
   ```bash
   python3 scripts/apply_area_mapping.py
   python3 scripts/apply_area_mapping.py --dry-run   # Vorschau
   ```

Das Script ist **idempotent**, aber nicht rein additiv:
- **Floors/Areas/Labels** werden nur angelegt, wenn sie fehlen.
- **Labels an Entities** werden nur **gemergt** (hinzugefügt, nie entfernt).
- **Area-Zuordnung** wird dagegen **überschrieben**, sobald die aktuelle Area
  einer Entity von der zone-konfigurierten abweicht (`area_id` wird zurückgesetzt).
  → Siehe nächster Abschnitt.

Dieselbe Logik (`assign_entity`) läuft auch automatisch via `area_mapping_app`
**60 s nach jedem AppDaemon-Start** – ein Neustart triggert die Area-Zuweisung also mit.

### Was überlebt ein Update? (manuelle HA-Anpassungen)

Ein „Update" (Re-Deploy + AppDaemon-Neustart) stößt **zwei** Mechanismen an, die
sich unterschiedlich verhalten:

1. **MQTT-Discovery (`visuRAM_app.py`)** re-publiziert die Config mit **stabiler
   unique_id** (`cc600_<adr>`). HA wertet das als *Update*, nicht als Neuanlage →
   Registry-Overrides des Users gewinnen über die Discovery-Defaults.
2. **`area_mapping_app`** (60 s nach Start) normalisiert Entity-IDs und weist
   Areas/Labels zu – teils **überschreibend**.

| Manuelle Änderung in HA | Überlebt? | Grund |
|---|---|---|
| **Anzeigename** (friendly name) | ✅ ja | Registry-Override schlägt Discovery-`original_name`; Area-Script fasst Namen nicht an |
| **Nachkommastellen** (display precision) | ✅✅ ja | Steht in keiner Discovery-Config, reine HA-Registry-Option |
| **Einheit / device_class** (Override) | ✅ ja | Registry-Override gewinnt |
| **Bereichszuordnung** (Area) | ⚠️ **nein**, wenn abweichend | `area_mapping_app` setzt die Area beim nächsten Start auf die **Zone-Area** zurück |
| **Technische `entity_id`** (umbenannt) | ⚠️ **nein** | Wird auf `sensor.cc600_<adr>` zurück-normalisiert |

**Universeller Killer:** Solange die **unique_id gleich bleibt**, geht nichts
verloren. Wird eine Entity **gelöscht und neu angelegt** (cc600_adr ändert sich,
retained Discovery-Topic geleert, MQTT-Integration zurückgesetzt), sind **alle**
Anpassungen für diese unique_id weg. Normale Updates lösen das **nicht** aus.

**Praktischer Rat:**
- **Namen und Nachkommastellen** ruhig in der HA-UI pflegen – robust.
- **Areas/Labels** zentral in `data/zone_area_mapping.json` pflegen (pro Zone),
  nicht pro-Entity in der UI – sonst werden Area-Änderungen beim nächsten
  Neustart überschrieben. Areas sind zonen-, nicht entity-granular.
- **`entity_id`** nicht manuell umbenennen – das adr-Schema wird erzwungen.

### Service: CC600-Kanal schreiben

**Aufruf über das HA-Event `visuram_set_value`** (NICHT als HA-Service — `register_service`
ist nur AppDaemon-intern und in HA nicht sichtbar). Die App lauscht auf das Event; Kanal-Basis
und Arbeitswert-Slot (W1/W2) werden aus der letzten Stelle der Adresse abgeleitet, der jeweils
andere Arbeitswert wird automatisch erhalten.

In einer HA-Automation / einem Skript:
```yaml
action: event
event_type: visuram_set_value
event_data:
  cc600_adr: "0102510112"   # Ziel-Punkt (= Entity-Adresse), hier: Handstart
  value: "2"                # CC600-Format: 0=Aus,1=Auto,2=Ein bzw. "15:00", "25,0", …
```

Per REST: `POST /api/events/visuram_set_value` mit JSON-Body `{"cc600_adr": "...", "value": "..."}`.
Alternativ `feld_id` statt `cc600_adr` (wird live aufgelöst). **Expertenmodus:** explizite
`w1`/`w2` (dann ist `cc600_adr` die Kanal-Basis) überschreiben `value`. Für Dashboard-Buttons
das Event in einem HA-Skript kapseln.

**Geschwister-Arbeitswert.** Ein CC600-Kanal wird immer mit beiden Arbeitswerten
geschrieben, der jeweils andere muss also vorher gelesen und unverändert
mitgesendet werden. Fehlt er im BINITCALL-Snapshot (DataCom45 liefert bei
`BPB:false` noch nichts), pollt `_current_raw_value()` bis zu drei Mal nach; ist
die Adresse gar nicht in der Feldtabelle, wird diese einmalig sofort aufgefrischt.
Erst wenn der Wert dann immer noch fehlt, bricht die App ab (Persistent
Notification **mit Grund**) – lieber nicht schalten als den Nachbarwert mit einem
leeren Wert überschreiben.

Dieser Abbruch griff bis 17.09.2026 nur, wenn die Partneradresse **im Mapping**
stand (`cc600_adr_w2` gepflegt). Ein Kanal, dessen W2 dort fehlt, rutschte daran
vorbei und bekam `w2=""` – der zweite Arbeitswert wäre stillschweigend geleert
worden. Geprüft werden jetzt **beide** Hinweise auf ein vorhandenes W2: der
Mapping-Eintrag **oder** ein Feld auf dem VisuRAM-Bild.

Gegen den Rest-Fall – die CC600 führt ein W2, das weder Bild noch Mapping kennt –
gibt es einen Wächter **nach** dem Schreiben: Wurde `w2` leer gesendet, meldet die
CC600 in `ROWINFO` aber einen Wert zurück, dann ist unser Bild dieses Kanals
unvollständig. Die App meldet das einmal je Adresse als `WARNING` + Persistent
Notification mit der Bitte, `cc600_adr_w2` nachzutragen. Passiert ist in dem
Moment nichts (die CC600 hat den Wert behalten), aber es bleibt nicht unbemerkt.

**Schreib-Freigabe (Allowlist, Default-Deny):** geschrieben wird **nur**, wenn der Ziel-Punkt
im Mapping `"zugriff": "rw"` hat (`_is_writable()` gegen `load_adr_lookup()`, Default `ro`).
Sonst Ablehnung + `WARNING` + Persistent Notification. Freigabe HP-kuratiert
(`docs/access_review_20260605.json`).

**Rückmeldung an den Nutzer:**
- **Ablehnung durch CC600** (Plausibilität → Feld `MLDG` in der Antwort; kommt als HTTP 200!)
  → `WARNING` + **Persistent Notification** „VisuRAM: Schreiben abgelehnt …", Wert NICHT übernommen.
- **Erfolg** → sofortiger Poll, damit der bestätigte neue Wert ohne Poll-Lag in HA erscheint.

Doppelter Schutz: unsere Allowlist **und** die CC600-eigene Plausibilitätsprüfung.

### Sammelstörung: `sensor.cc600_stoercss` (STOERCSS)

Der globale Störtaste-/Sammelstörungs-Status der Anlage (das Alarm-Symbol oben
rechts in VisuRAM) steckt im Poll-Status-Feld **`STOERCSS`** (kommt in der
`OnCycleTimer`-/BINITCALL-Antwort, `parse_status`). `_capture_status()` merkt ihn
in `self.last_stoercss`; **aufgerufen in `connect()` UND `poll()`**.

> **Wichtig:** STOERCSS wird als **Delta** übertragen und liegt **nicht in jedem
> `poll()`-Tick**, aber zuverlässig in der **BINITCALL-Antwort beim `connect()`**.
> Da `visuRAM_app` jeden Zyklus neu verbindet, füllt die connect()-Erfassung
> `last_stoercss` verlässlich. `visuRAM_app._push_stoercss_mqtt()` veröffentlicht ihn
> als Text-Sensor **`sensor.cc600_stoercss`** (`Stoertaste_0_…` = keine Störung, sonst
> aktiv) und loggt Änderungen auf INFO. Alarm-Auswertung + Benachrichtigung liegen in
> HA (`packages/sammelstoerung_alarm.yaml`, Repo *WWW_HA_Automatisierungen*).

### Verbindungs-Diagnose: Datenstand, Pollstatus, CC600-Uhr

Verliert der VisuRAM-PC die RS-232-Verbindung zum CC600, zeigt VisuRAM **überall
`??`** – die Felder tragen dann den Wert `?`, den `parse_sensors()` überspringt.
Das Polling selbst läuft dabei ungestört weiter (VisuRAM antwortet ja), und die
MQTT-Sensoren behalten wegen `retain` ihren letzten Wert. In HA sieht die Anlage
dann völlig normal aus, nur eingefroren.

`_push_diag_mqtt()` veröffentlicht deshalb vier Diagnose-Entities
(`entity_category: diagnostic`):

| Entity | Inhalt | Fortschreibung |
| --- | --- | --- |
| `sensor.cc600_letzter_poll` | Zeitstempel des letzten Poll-**Versuchs** | jeder Zyklus, auch bei Fehler |
| `sensor.cc600_datenstand` | Zeitstempel des letzten Polls **mit Feldwerten** | nur bei echten Werten |
| `sensor.cc600_pollstatus` | `ok` \| `keine_daten` \| `fehler` (Attribute `felder`, `fehler`) | jeder Zyklus |
| `sensor.cc600_uhr` | CC600-Uhrzeit `CCZEIT` (Minutenauflösung, via `_capture_status()` in `last_cczeit`) | wenn geliefert |
| `sensor.cc600_felder` | Anzahl Feldwerte im Zyklus (0 bei `??`) | jeder Zyklus |

Aus **Datenstand alt + Poll frisch** folgt eindeutig „CC600 liefert nichts"
(→ RAMService neu starten); steht auch der Poll still, liegt es an
AppDaemon/HA. Alarm und Auswertung liegen in HA
(`packages/visuram_verbindung.yaml`, Repo *WWW_HA_Automatisierungen*).

Der Datenstand wird bewusst **nur** bei echten Feldwerten fortgeschrieben – er
ist die Alterungsuhr des Alarms. Gleiches gilt für `CCZEIT`: ohne frischen Wert
bleibt der letzte stehen, statt auf `unknown` zu springen.

---

## Tests

```bash
pytest tests/ -v
pytest tests/ -v --cov=scripts --cov-report=term-missing
```

148 Tests (Stand 02.09.2026).

---

## Branches

| Branch | Inhalt |
|---|---|
| `main` | BildId=3 Polling (Feld- + Container-Felder), MQTT Discovery, set_value-Service |
| `feature/parameterzeile-polling` | Alle 438 Kanäle via Parameterzeile-API (60s Intervall) |

---

## Lizenz

Privates Projekt – kein öffentlicher Einsatz vorgesehen.
