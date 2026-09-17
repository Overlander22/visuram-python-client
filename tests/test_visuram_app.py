"""
Unit-Tests für appdaemon/visuRAM_app.py

Die App läuft normalerweise nur in der AppDaemon-Laufzeit (sie importiert
`appdaemon.plugins.hass.hassapi` und erbt von `hass.Hass`). Für die Tests wird
diese Laufzeit durch einen minimalen Stub ersetzt, sodass die reine Logik
isoliert prüfbar ist:

  1. _fetch_html_feld_adrs() – TOOLTIPADR-Map (FeldID → cc600_adr) aus dem
     VisuRAM.aspx-HTML extrahieren (HTTP via `responses` gemockt).
  2. Warnungs-Unterdrückung in _push_sensors_mqtt() – es darf nur dann eine
     WARNING geloggt werden, wenn die cc600_adr eines ungemappten Felds wirklich
     neu ist (nicht für Analogsymbole oder Duplikate).

Ausführen:
    pip install -r requirements-dev.txt
    pytest tests/ -v
"""

import json
import os
import sys
import types

import pytest
import responses as resp_mock


# ── AppDaemon-Laufzeit stubben, BEVOR visuRAM_app importiert wird ─────────────
# visuRAM_app macht `import appdaemon.plugins.hass.hassapi as hass` und erbt von
# hass.Hass. Lokal ist AppDaemon nicht installiert → minimale Fake-Module, damit
# der Import gelingt und die Logik testbar ist.
def _install_appdaemon_stub() -> None:
    if "appdaemon.plugins.hass.hassapi" in sys.modules:
        return
    ad      = types.ModuleType("appdaemon")
    plugins = types.ModuleType("appdaemon.plugins")
    hass    = types.ModuleType("appdaemon.plugins.hass")
    hassapi = types.ModuleType("appdaemon.plugins.hass.hassapi")

    class Hass:  # minimaler Ersatz für die AppDaemon-Basisklasse
        pass

    hassapi.Hass = Hass
    ad.plugins   = plugins
    plugins.hass = hass
    hass.hassapi = hassapi
    sys.modules.update({
        "appdaemon":                       ad,
        "appdaemon.plugins":               plugins,
        "appdaemon.plugins.hass":          hass,
        "appdaemon.plugins.hass.hassapi":  hassapi,
    })


_install_appdaemon_stub()

# scripts/ + appdaemon/ auf den Pfad: visuRAM_app macht `from visuram_client
# import ...` (flacher Modulname, wie auf dem Server) und liegt selbst in appdaemon/.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "scripts"))
sys.path.insert(0, os.path.join(_ROOT, "appdaemon"))

import visuRAM_app  # noqa: E402

# Original-Client merken: TestSetValueGeschwisterwert patcht ihn temporaer.
_ECHTER_CLIENT = visuRAM_app.VisuRAMClient


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_app():
    """
    VisuRAMApp-Instanz ohne AppDaemon-__init__ (per __new__). Alle benötigten
    Attribute werden im jeweiligen Test gesetzt. `log` sammelt (level, message).
    """
    app = visuRAM_app.VisuRAMApp.__new__(visuRAM_app.VisuRAMApp)
    logged: list[tuple[str, str]] = []
    app.log = lambda msg, level="INFO", **kw: logged.append((level, msg))
    app._logged = logged
    return app


def _warnings(app) -> list[str]:
    return [msg for level, msg in app._logged if level == "WARNING"]


_ASPX_URL = "http://testhost:80/visuram/VisuRAM.aspx"

# Realistisches HTML-Fragment mit InitFeld()-Aufrufen (inkl. trailing leerer Args).
_HTML_WITH_FIELDS = '''
<script>
  InitFeld("Feld45_Feld","TOOLTIPADR:0102420101;FELDART:Datenfeld;ART:1","","");
  InitFeld("Container2Feld1_Feld","TOOLTIPADR:0101422101;FELDART:Datenfeld","","");
  InitFeld("Container2Feld2_Feld","FELDART:Analogsymbol;ART:7","","");
</script>
'''


# ─────────────────────────────────────────────────────────────────────────────
# _fetch_html_feld_adrs
# ─────────────────────────────────────────────────────────────────────────────

class TestFetchHtmlFeldAdrs:
    """HTML-Analyse: FeldID → cc600_adr aus TOOLTIPADR."""

    @resp_mock.activate
    def test_extrahiert_tooltipadr_und_ignoriert_analogsymbol(self):
        # 1. Request liefert WCFID, 2. Request das HTML mit InitFeld-Aufrufen
        resp_mock.add(resp_mock.GET, _ASPX_URL,
                      body="var u='page.aspx'&WCFID=12345&BildId=3';", status=200)
        resp_mock.add(resp_mock.GET, _ASPX_URL,
                      body=_HTML_WITH_FIELDS, status=200)

        app = _make_app()
        result = app._fetch_html_feld_adrs("testhost", 80)

        # Datenfelder mit TOOLTIPADR kommen rein, Analogsymbol (ohne) nicht
        assert result == {
            "Feld45":         "0102420101",
            "Container2Feld1": "0101422101",
        }
        assert "Container2Feld2" not in result
        # Erfolgs-Log nennt die Anzahl
        assert any("2 FeldIDs" in m for lvl, m in app._logged)

    @resp_mock.activate
    def test_zwei_requests_abgesetzt(self):
        resp_mock.add(resp_mock.GET, _ASPX_URL,
                      body="'&WCFID=999&BildId=3", status=200)
        resp_mock.add(resp_mock.GET, _ASPX_URL,
                      body=_HTML_WITH_FIELDS, status=200)

        app = _make_app()
        app._fetch_html_feld_adrs("testhost", 80)

        # Schritt 1 (WCFID holen) + Schritt 2 (HTML mit WCFID) = 2 Calls
        assert len(resp_mock.calls) == 2
        assert "WCFID=999" in resp_mock.calls[1].request.url

    @resp_mock.activate
    def test_fehlende_wcfid_gibt_leere_map_und_warnt(self):
        resp_mock.add(resp_mock.GET, _ASPX_URL,
                      body="<html>kein wcfid hier</html>", status=200)

        app = _make_app()
        result = app._fetch_html_feld_adrs("testhost", 80)

        assert result == {}
        assert any("WCFID nicht gefunden" in w for w in _warnings(app))
        # nach fehlender WCFID wird der 2. Request gar nicht erst abgesetzt
        assert len(resp_mock.calls) == 1

    @resp_mock.activate
    def test_http_fehler_gibt_leere_map_und_warnt(self):
        resp_mock.add(resp_mock.GET, _ASPX_URL, body="boom", status=500)

        app = _make_app()
        result = app._fetch_html_feld_adrs("testhost", 80)

        assert result == {}
        assert any("fehlgeschlagen" in w for w in _warnings(app))


# ─────────────────────────────────────────────────────────────────────────────
# Warnungs-Unterdrückung in _push_sensors_mqtt
# ─────────────────────────────────────────────────────────────────────────────

class TestWarnungUnterdrueckung:
    """
    Nur ungemappte Felder werden übergeben → _push_sensors_mqtt durchläuft
    ausschließlich den else-Zweig (die Warnungs-Entscheidung). Der MQTT-Publish-
    Pfad (mapped) wird nicht berührt.
    """

    def _app(self):
        app = _make_app()
        app._adr_lookup      = {}            # keine cc600_adr gemappt → else-Zweig
        app._logged_unknown  = set()
        app._covered_adrs    = {"0102420101"}  # diese adr ist bereits abgedeckt
        app._html_adr_map = {
            "Feld99":          "0109999991",  # neue adr, NICHT abgedeckt
            "Feld45":          "0102420101",  # adr bereits abgedeckt (Duplikat)
            # "Container2Feld2" fehlt → Analogsymbol (kein TOOLTIPADR)
        }
        return app

    def test_neue_cc600_adr_loest_warnung_aus(self):
        app = self._app()
        app._push_sensors_mqtt({
            "Feld99_Feld": {"value": "12.3", "unit": "%"},
        })
        warnings = _warnings(app)
        assert len(warnings) == 1
        assert "Feld99" in warnings[0]
        assert "0109999991" in warnings[0]

    def test_analogsymbol_bleibt_still(self):
        app = self._app()
        app._push_sensors_mqtt({
            "Container2Feld2_Feld": {"value": "50", "unit": "%"},
        })
        assert _warnings(app) == []

    def test_duplikat_bereits_abgedeckter_adr_bleibt_still(self):
        app = self._app()
        app._push_sensors_mqtt({
            "Feld45_Feld": {"value": "5", "unit": ""},
        })
        assert _warnings(app) == []

    def test_gemischt_nur_echter_neuer_sensor_warnt(self):
        app = self._app()
        app._push_sensors_mqtt({
            "Feld99_Feld":          {"value": "12.3", "unit": "%"},   # neu  → warnt
            "Feld45_Feld":          {"value": "5",    "unit": ""},    # dup  → still
            "Container2Feld2_Feld": {"value": "50",   "unit": "%"},   # bar  → still
        })
        warnings = _warnings(app)
        assert len(warnings) == 1
        assert "Feld99" in warnings[0]

    def test_warnung_nur_einmal_ueber_mehrere_polls(self):
        app = self._app()
        sensors = {"Feld99_Feld": {"value": "12.3", "unit": "%"}}
        app._push_sensors_mqtt(sensors)
        app._push_sensors_mqtt(sensors)   # zweiter Poll
        app._push_sensors_mqtt(sensors)   # dritter Poll
        assert len(_warnings(app)) == 1   # Dedup via _logged_unknown

    def test_bereits_geloggtes_feld_warnt_nicht_erneut(self):
        app = self._app()
        app._logged_unknown = {"Feld99_Feld"}   # schon in vorheriger Runde geloggt
        app._push_sensors_mqtt({
            "Feld99_Feld": {"value": "12.3", "unit": "%"},
        })
        assert _warnings(app) == []

    def test_leerer_wert_wird_uebersprungen(self):
        app = self._app()
        app._push_sensors_mqtt({
            "Feld99_Feld": {"value": "", "unit": "%"},   # kein Wert → continue
        })
        assert _warnings(app) == []
        assert "Feld99_Feld" not in app._logged_unknown


# ─────────────────────────────────────────────────────────────────────────────
# Adr-basierte Auflösung (Option B): feld_id → cc600_adr (live HTML) → Entity
# ─────────────────────────────────────────────────────────────────────────────

def _make_full_app(adr_lookup, html_adr_map):
    """App mit MQTT-Recorder + Einheiten-Dicts für den vollständigen Push-Pfad."""
    app = _make_app()
    app._adr_lookup   = adr_lookup
    app._html_adr_map = html_adr_map
    app._covered_adrs = set(adr_lookup)
    app._switch_enums = {}
    app._logged_unknown    = set()
    app._published_discovery = set()
    app._UNIT_TO_CLASS = {"oC": "temperature", "°C": "temperature"}
    app._REAL_UNITS    = {"%", "oC", "°C", "klx", "klxh", "m/s", "K", "K/K", "d"}
    app._UNIT_TO_HA    = {"oC": "°C"}
    published: list[tuple] = []
    app._mqtt_publish = lambda topic, payload, retain=False, qos=1: published.append(
        (topic, payload, retain))
    app._published = published
    return app


def _entry(uid, label, is_w2=False, zone="01"):
    return {"unique_id": uid, "base_adr": uid.replace("cc600_", "").replace("_w2", ""),
            "is_w2": is_w2, "label": label, "zone": zone, "wertart": ""}


class TestAdrResolution:
    """Der Wert einer FeldID landet bei der Entity ihrer cc600_adr (Live-HTML)."""

    def test_w1_wert_landet_bei_richtiger_entity(self):
        app = _make_full_app(
            adr_lookup={"0101123162": _entry("cc600_0101123162", "01-Wind Lee")},
            html_adr_map={"Feld12": "0101123162"},
        )
        app._push_sensors_mqtt({"Feld12_Feld": {"value": "12,0", "unit": "m/s"}})

        states = [p for p in app._published if p[0].endswith("/state")]
        assert ("nersingen/sensor/cc600_0101123162/state", "12.0", True) in states
        # Discovery-Config trägt das adr-basierte Label
        cfgs = [json.loads(p[1]) for p in app._published if p[0].endswith("/config")]
        assert any(c["name"] == "01-Wind Lee"
                   and c["unique_id"] == "cc600_0101123162"
                   and c.get("unit_of_measurement") == "m/s" for c in cfgs)

    def test_drift_immunitaet_andere_feldid_gleiche_adr(self):
        # Selbe cc600_adr, aber VisuRAM hat sie umnummeriert (Feld999 statt Feld12)
        app = _make_full_app(
            adr_lookup={"0101123162": _entry("cc600_0101123162", "01-Wind Lee")},
            html_adr_map={"Feld999": "0101123162"},
        )
        app._push_sensors_mqtt({"Feld999_Feld": {"value": "12,0", "unit": "m/s"}})
        states = [p[0] for p in app._published if p[0].endswith("/state")]
        # Trotz anderer FeldID landet der Wert bei derselben Entity
        assert "nersingen/sensor/cc600_0101123162/state" in states

    def test_w2_entity_wird_aus_w2_adr_erzeugt(self):
        app = _make_full_app(
            adr_lookup={"0101122102": _entry("cc600_0101122101_w2",
                                             "01-D-Lüftg: Stellung-West", is_w2=True)},
            html_adr_map={"FeldX": "0101122102"},
        )
        app._push_sensors_mqtt({"FeldX_Feld": {"value": "0,0", "unit": "%"}})
        states = [p[0] for p in app._published if p[0].endswith("/state")]
        assert "nersingen/sensor/cc600_0101122101_w2/state" in states

    def test_feldid_ohne_html_adr_erzeugt_keine_entity(self):
        # Feld ohne TOOLTIPADR (Analogsymbol) → nicht im html_adr_map → still
        app = _make_full_app(
            adr_lookup={"0101123162": _entry("cc600_0101123162", "01-Wind Lee")},
            html_adr_map={},
        )
        app._push_sensors_mqtt({"Container9Feld2_Feld": {"value": "50", "unit": "%"}})
        assert [p for p in app._published if p[0].endswith("/state")] == []
        assert _warnings(app) == []


# ─────────────────────────────────────────────────────────────────────────────
# Schalter-Enums (Drehschalter): nackte Zahl → "Zahl Text"
# ─────────────────────────────────────────────────────────────────────────────

_HTML_WITH_SWITCHES = '''
<script>
  InitFeld("Feld135_Feld","TOOLTIPADR:0101500212;CSSSTUFEN:Drehschalter3_0*0|Drehschalter3_1*1|Drehschalter3_2*2;FELDART:Schalter","","");
  InitFeld("Feld134_Feld","TOOLTIPADR:0100903011;CSSSTUFEN:Sw_0*0|Sw_1*1;FELDART:Schalter","","");
  InitFeld("Feld10_Feld","TOOLTIPADR:0101100001;FELDART:Datenfeld","","");
</script>
'''


class TestSwitchEnumParsing:
    """_fetch_html_feld_adrs befüllt _switch_enums nach Stufenzahl."""

    @resp_mock.activate
    def test_schalter_enums_aus_html(self):
        resp_mock.add(resp_mock.GET, _ASPX_URL,
                      body="'&WCFID=1&BildId=3", status=200)
        resp_mock.add(resp_mock.GET, _ASPX_URL, body=_HTML_WITH_SWITCHES, status=200)
        app = _make_app()
        app._fetch_html_feld_adrs("testhost", 80)
        # 3-stufig → Aus/Auto/Ein ; 2-stufig → Aus/Ein ; Datenfeld → kein Eintrag
        assert app._switch_enums["0101500212"] == {"0": "Aus", "1": "Auto", "2": "Ein"}
        assert app._switch_enums["0100903011"] == {"0": "Aus", "1": "Ein"}
        assert "0101100001" not in app._switch_enums


class TestSwitchEnumRendering:
    """Schalter-Adresse → state als 'Zahl Text', kein device_class/unit."""

    def _app(self):
        app = _make_full_app(
            adr_lookup={"0101500212": _entry("cc600_0101500212", "01-Bereg 2: Handstart")},
            html_adr_map={"Feld135": "0101500212"},
        )
        app._switch_enums = {"0101500212": {"0": "Aus", "1": "Auto", "2": "Ein"}}
        return app

    def test_stellung_0_wird_aus(self):
        app = self._app()
        app._push_sensors_mqtt({"Feld135_Feld": {"value": "0", "unit": ""}})
        states = [p for p in app._published if p[0].endswith("/state")]
        assert ("nersingen/sensor/cc600_0101500212/state", "0 Aus", True) in states

    def test_stellung_2_wird_ein(self):
        app = self._app()
        app._push_sensors_mqtt({"Feld135_Feld": {"value": "2", "unit": ""}})
        states = [p[1] for p in app._published if p[0].endswith("/state")]
        assert "2 Ein" in states

    def test_kein_device_class_oder_unit(self):
        app = self._app()
        app._push_sensors_mqtt({"Feld135_Feld": {"value": "1", "unit": ""}})
        cfgs = [json.loads(p[1]) for p in app._published if p[0].endswith("/config")]
        assert cfgs and "unit_of_measurement" not in cfgs[0]
        assert "device_class" not in cfgs[0]

    def test_unbekannte_stellung_faellt_auf_zahl_zurueck(self):
        app = self._app()
        app._push_sensors_mqtt({"Feld135_Feld": {"value": "9", "unit": ""}})
        states = [p[1] for p in app._published if p[0].endswith("/state")]
        assert states == ["9"]   # keine Map-Treffer → nackte Zahl


# ─────────────────────────────────────────────────────────────────────────────
# Schreib-Freigabe (Allowlist, Default-Deny) – _is_writable
# ─────────────────────────────────────────────────────────────────────────────

class TestWriteAllowlist:
    def _app(self):
        app = _make_app()
        app._adr_lookup = {
            "0101500212": {"unique_id": "cc600_0101500212", "zugriff": "rw"},
            "0101122101": {"unique_id": "cc600_0101122101", "zugriff": "ro"},
            "0100000031": {"unique_id": "cc600_0100000031"},  # kein zugriff-Feld
        }
        return app

    def test_rw_ist_schreibbar(self):
        assert self._app()._is_writable("0101500212") is True

    def test_ro_ist_gesperrt(self):
        assert self._app()._is_writable("0101122101") is False

    def test_fehlendes_zugriff_default_deny(self):
        assert self._app()._is_writable("0100000031") is False

    def test_unbekannte_adr_gesperrt(self):
        assert self._app()._is_writable("9999999999") is False

    def test_none_gesperrt(self):
        assert self._app()._is_writable(None) is False


# ─────────────────────────────────────────────────────────────────────────────
# OnChangeCCValue-Antwort auswerten (MLDG = Ablehnung, ROWINFO = bestätigte Werte)
# ─────────────────────────────────────────────────────────────────────────────

# Reale Ablehnungs-Antwort (w2=3 ungültig, 07.06.2026): MLDG vorhanden, Wert unverändert
_RESP_REJECT = (
    '{"d":"CONTEXT[OnChangeCCValue]BDONTWAIT[true]ARG['
    'SP6{\\u003cspan \\u003e0\\u003c/span\\u003e}SP8{\\u003cspan \\u003eaus\\u003c/span\\u003e}'
    'ROWINFO{NZ:1;ADR:02.51011;UEBER:false;W1:2:00 min:s;W2:0 aus;EH1:9;}'
    'MLDG{Wert\\u0026nbsp;2:\\u0026nbsp;Eingabe\\u0026nbsp;nicht\\u0026nbsp;plausibel}'
    'ID{Feld141_Feld}CODE{}]"}'
)
# Erfolgs-Antwort: keine (bzw. leere) MLDG
_RESP_OK = (
    '{"d":"CONTEXT[OnChangeCCValue]ARG['
    'ROWINFO{NZ:1;ADR:02.51011;W1:2:00 min:s;W2:2 ein;}MLDG{}ID{Feld141_Feld}]"}'
)


class TestParseChangeResponse:
    def test_ablehnung_mldg_erkannt(self):
        info = _make_app()._parse_change_response(_RESP_REJECT)
        assert info["mldg"] == "Wert 2: Eingabe nicht plausibel"
        assert info["w2"] == "0 aus"   # bestätigter (unveränderter) Wert

    def test_erfolg_keine_mldg(self):
        info = _make_app()._parse_change_response(_RESP_OK)
        assert info["mldg"] is None
        assert info["w1"] == "2:00 min:s"
        assert info["w2"] == "2 ein"

    def test_unescape_bereinigt_tags_und_entities(self):
        assert _make_app()._unescape("\\u003cspan \\u003eHand\\u0026nbsp;ein\\u003c/span\\u003e") \
            == "Hand ein"


class TestNormalizeDecimal:
    """HAs Native-Type-Parsing macht aus "17,0" das Tupel/Liste [17, 0];
    _normalize_decimal setzt die Komma-Dezimale wieder zusammen."""
    def test_liste_wird_komma_dezimale(self):
        assert _make_app()._normalize_decimal([17, 0]) == "17,0"

    def test_tupel_wird_komma_dezimale(self):
        assert _make_app()._normalize_decimal((5, 5)) == "5,5"

    def test_string_bleibt_unveraendert(self):
        assert _make_app()._normalize_decimal("15:00") == "15:00"
        assert _make_app()._normalize_decimal("1") == "1"

    def test_none_bleibt_none(self):
        assert _make_app()._normalize_decimal(None) is None


# ─────────────────────────────────────────────────────────────────────────────
# Feldtabelle turnusmäßig auffrischen (_refresh_html_map)
# ─────────────────────────────────────────────────────────────────────────────

def _refresh_app(html_adr_map, fetch_result):
    """App mit gestubbtem _fetch_html_feld_adrs + aufgezeichneten run_in-Timern."""
    app = _make_app()
    app._host, app._port      = "testhost", 80
    app._html_adr_map         = dict(html_adr_map)
    app._logged_unknown       = {"Feld1"}
    app._html_map_interval    = 3600
    app._timers: list[tuple]  = []
    app.run_in = lambda cb, delay, **kw: app._timers.append((cb, delay))
    if isinstance(fetch_result, Exception):
        def _fetch(host, port):
            raise fetch_result
    else:
        def _fetch(host, port):
            return dict(fetch_result)
    app._fetch_html_feld_adrs = _fetch
    return app


class TestRefreshHtmlMap:
    """Stündliche Auffrischung: übernimmt nur brauchbare Ergebnisse, stellt immer neu."""

    def test_geaenderter_bildstand_wird_uebernommen(self):
        # VisuRAM hat umnummeriert (Feld12→Feld77) und ein Feld ergänzt
        app = _refresh_app({"Feld12": "0101123162"},
                           {"Feld77": "0101123162", "Feld78": "0102500111"})
        app._refresh_html_map()

        assert app._html_adr_map == {"Feld77": "0101123162", "Feld78": "0102500111"}
        # Warn-Dedup zurückgesetzt: neue Felder dürfen wieder einmalig warnen
        assert app._logged_unknown == set()
        assert any("Bildstand geändert" in m for lvl, m in app._logged)

    def test_leeres_ergebnis_laesst_bisherige_map_stehen(self):
        # VisuRAM kurz nicht erreichbar → NICHT die laufende Zuordnung abräumen
        app = _refresh_app({"Feld12": "0101123162"}, {})
        app._refresh_html_map()

        assert app._html_adr_map == {"Feld12": "0101123162"}
        assert app._logged_unknown == {"Feld1"}          # unverändert
        assert any("behalte bisherige" in w for w in _warnings(app))

    def test_unveraenderte_map_setzt_warn_dedup_nicht_zurueck(self):
        app = _refresh_app({"Feld12": "0101123162"}, {"Feld12": "0101123162"})
        app._refresh_html_map()

        assert app._html_adr_map == {"Feld12": "0101123162"}
        assert app._logged_unknown == {"Feld1"}
        assert _warnings(app) == []

    def test_timer_wird_immer_neu_gestellt(self):
        for ergebnis in ({"Feld77": "0101123162"}, {}, RuntimeError("boom")):
            app = _refresh_app({"Feld12": "0101123162"}, ergebnis)
            app._refresh_html_map()
            assert app._timers == [(app._refresh_html_map, 3600)]

    def test_fetch_fehler_wird_gefangen_und_gewarnt(self):
        app = _refresh_app({"Feld12": "0101123162"}, RuntimeError("boom"))
        app._refresh_html_map()

        assert app._html_adr_map == {"Feld12": "0101123162"}
        assert any("Refresh fehlgeschlagen" in w for w in _warnings(app))

    def test_intervall_null_stellt_keinen_timer(self):
        app = _refresh_app({"Feld12": "0101123162"}, {"Feld77": "0101123162"})
        app._html_map_interval = 0
        app._refresh_html_map()
        assert app._timers == []


class TestSwitchEnumsUeberlebenFehlversuch:
    """Ein fehlgeschlagener Refresh darf die Schalter-Texte nicht löschen."""

    @resp_mock.activate
    def test_http_fehler_laesst_switch_enums_stehen(self):
        resp_mock.add(resp_mock.GET, _ASPX_URL, body="boom", status=500)

        app = _make_app()
        app._switch_enums = {"0101500212": {"0": "Aus", "1": "Auto", "2": "Ein"}}
        assert app._fetch_html_feld_adrs("testhost", 80) == {}
        assert app._switch_enums == {"0101500212": {"0": "Aus", "1": "Auto", "2": "Ein"}}

    @resp_mock.activate
    def test_erfolg_ersetzt_switch_enums(self):
        resp_mock.add(resp_mock.GET, _ASPX_URL, body="'&WCFID=1&BildId=3", status=200)
        resp_mock.add(resp_mock.GET, _ASPX_URL, body=_HTML_WITH_SWITCHES, status=200)

        app = _make_app()
        app._switch_enums = {"0999999991": {"0": "Aus", "1": "Ein"}}   # alter Bildstand
        app._fetch_html_feld_adrs("testhost", 80)
        assert "0999999991" not in app._switch_enums
        assert app._switch_enums["0101500212"] == {"0": "Aus", "1": "Auto", "2": "Ein"}


# ─────────────────────────────────────────────────────────────────────────────
# Geschwister-Arbeitswert lesen (_current_raw_value)
# ─────────────────────────────────────────────────────────────────────────────

class _FakeClient:
    """Minimaler VisuRAMClient-Ersatz: Snapshot + vorbereitete Poll-Antworten."""

    def __init__(self, sensors=None, polls=None, antwort=None, **kw):
        self._initial_sensors = dict(sensors or {})
        self._polls           = list(polls or [])
        self.poll_calls       = 0
        self.geschrieben: list[dict] = []
        self._antwort         = antwort or _RESP_OK
        self.last_stoercss    = None

    def connect(self):
        pass

    def poll(self):
        self.poll_calls += 1
        return self._polls.pop(0) if self._polls else {}

    def set_value(self, **kw):
        self.geschrieben.append(kw)
        return self._antwort


def _poll_kracht():
    raise ConnectionError("BRELOAD")


class TestCurrentRawValue:
    def _app(self):
        app = _make_app()
        app._html_adr_map = {"Feld107": "0102500211", "Feld144": "0102500212"}
        return app

    def test_wert_aus_snapshot_ohne_nachpoll(self):
        app    = self._app()
        client = _FakeClient({"Feld107_Feld": {"value": "3:00", "unit": "min:s"}})
        assert app._current_raw_value(client, "0102500211") == "3:00"
        assert client.poll_calls == 0

    def test_fehlender_wert_wird_nachgepollt(self):
        # Snapshot leer (BPB:false beim connect) – der Wert kommt erst im 2. Poll
        app    = self._app()
        client = _FakeClient({}, polls=[{}, {"Feld107_Feld": {"value": "3:00"}}])
        assert app._current_raw_value(client, "0102500211") == "3:00"
        assert client.poll_calls == 2

    def test_dauerhaft_unlesbar_gibt_leer_nach_n_polls(self):
        app    = self._app()
        client = _FakeClient({})
        assert app._current_raw_value(client, "0102500211", nachpolls=3) == ""
        assert client.poll_calls == 3

    def test_unbekannte_adresse_pollt_nicht(self):
        app    = self._app()
        client = _FakeClient({})
        assert app._current_raw_value(client, "0109999991") == ""
        assert client.poll_calls == 0

    def test_poll_fehler_bricht_sauber_ab(self):
        app    = self._app()
        client = _FakeClient({})
        client.poll = _poll_kracht
        assert app._current_raw_value(client, "0102500211") == ""
        assert any("Nachpoll" in w for w in _warnings(app))


# ─────────────────────────────────────────────────────────────────────────────
# Schreiben: Geschwister-Arbeitswert erhalten / Abbruch mit Begründung
# ─────────────────────────────────────────────────────────────────────────────

class TestSetValueGeschwisterwert:
    """
    Ziel 0102500212 (02-Bereg 2 Nord: Handstart) = W2 des Kanals 0102500211.
    W1 (Gießdauer) muss unverändert mitgeschrieben werden.
    """

    def _app(self, html_adr_map, client, fetch_result=None):
        app = _make_app()
        app._host, app._port   = "testhost", 80
        app._client            = types.SimpleNamespace(
            base_url="http://testhost:80/RAMService")
        app._html_adr_map      = dict(html_adr_map)
        app._field_lookup      = {}
        app._logged_unknown    = set()
        app._adr_lookup        = {
            "0102500211": {"unique_id": "cc600_0102500211", "zugriff": "rw"},
            "0102500212": {"unique_id": "cc600_0102500212", "zugriff": "rw"},
        }
        app._notifications: list[tuple] = []
        app._notify_user = lambda title, message, nid=None: app._notifications.append(
            (title, message))
        app.run_in = lambda cb, delay, **kw: None
        app._fetch_html_feld_adrs = lambda host, port: dict(fetch_result or {})
        visuRAM_app.VisuRAMClient = lambda host, port: client
        return app

    def teardown_method(self):
        visuRAM_app.VisuRAMClient = _ECHTER_CLIENT

    def test_w1_wird_erhalten_und_w2_geschrieben(self):
        client = _FakeClient({"Feld107_Feld": {"value": "3:00", "unit": "min:s"}})
        app    = self._app({"Feld107": "0102500211", "Feld144": "0102500212"}, client)

        app._do_set_value({"cc600_adr": "0102500212", "value": "2"})

        assert len(client.geschrieben) == 1
        geschrieben = client.geschrieben[0]
        assert geschrieben["cc600_adr"] == "0102500211"   # Kanal-Basis
        assert geschrieben["w1"] == "3:00"                # unveränderter Geschwisterwert
        assert geschrieben["w2"] == "2"
        assert app._notifications == []

    def test_veraltete_feldtabelle_heilt_sich_und_schreibt(self):
        # Bildstand vom App-Start kennt 0102500211 noch nicht (Bild wurde erweitert);
        # der Refresh beim Schreiben zieht die aktuelle Tabelle nach.
        client = _FakeClient({"Feld107_Feld": {"value": "3:00", "unit": "min:s"}})
        app    = self._app({"Feld113": "0102500212"}, client,
                           fetch_result={"Feld107": "0102500211",
                                         "Feld144": "0102500212"})

        app._do_set_value({"cc600_adr": "0102500212", "value": "2"})

        assert client.geschrieben[0]["w1"] == "3:00"
        assert app._html_adr_map == {"Feld107": "0102500211", "Feld144": "0102500212"}
        assert app._notifications == []

    def test_unlesbarer_geschwisterwert_bricht_ab_und_nennt_grund(self):
        # Snapshot leer und auch Nachpolls liefern nichts → kein Schreiben
        client = _FakeClient({})
        app    = self._app({"Feld107": "0102500211", "Feld144": "0102500212"}, client)

        app._do_set_value({"cc600_adr": "0102500212", "value": "2"})

        assert client.geschrieben == []
        assert len(app._notifications) == 1
        titel, text = app._notifications[0]
        assert titel == "VisuRAM: Schreiben abgebrochen"
        assert "0102500211" in text and "Snapshot leer" in text

    def test_adresse_nicht_auf_dem_bild_nennt_diesen_grund(self):
        # Geschwister-Adresse fehlt in der Tabelle UND der Refresh bringt sie nicht
        client = _FakeClient({"Feld144_Feld": {"value": "0", "unit": ""}})
        app    = self._app({"Feld144": "0102500212"}, client,
                           fetch_result={"Feld144": "0102500212"})

        app._do_set_value({"cc600_adr": "0102500212", "value": "2"})

        assert client.geschrieben == []
        _, text = app._notifications[0]
        assert "steht nicht auf dem VisuRAM-Bild" in text


# ─────────────────────────────────────────────────────────────────────────────
# Diagnose-Entities (_push_diag_mqtt) – Basis des Eingefroren-Alarms
# ─────────────────────────────────────────────────────────────────────────────

def _make_diag_app():
    app = _make_app()
    app._published_discovery = set()
    published: list[tuple] = []
    app._mqtt_publish = lambda topic, payload, retain=False, qos=1: published.append(
        (topic, payload, retain))
    app._published = published
    return app


def _states(app) -> dict[str, str]:
    """topic-Ende → State-Payload der publizierten State-Topics."""
    return {t.split("/")[-2]: p for t, p, _ in app._published if t.endswith("/state")}


class TestDiagnoseEntities:
    def test_ok_schreibt_datenstand_und_uhr_fort(self):
        app = _make_diag_app()
        app._push_diag_mqtt(status="ok", felder=147, cczeit="10.09.26 03:17")

        st = _states(app)
        assert st["cc600_pollstatus"] == "ok"
        assert st["cc600_uhr"] == "10.09.26 03:17"
        # Datenstand und letzter Poll tragen denselben ISO-Zeitstempel (mit TZ)
        assert st["cc600_datenstand"] == st["cc600_letzter_poll"]
        assert "T" in st["cc600_datenstand"]

    def test_keine_daten_laesst_datenstand_altern(self):
        """VisuRAM zeigt '??': Poll laeuft, aber der Datenstand darf NICHT
        fortgeschrieben werden – sonst altert er nie und der Alarm bleibt aus."""
        app = _make_diag_app()
        app._push_diag_mqtt(status="keine_daten", felder=0, cczeit="10.09.26 03:17")

        st = _states(app)
        assert "cc600_datenstand" not in st
        assert st["cc600_letzter_poll"]
        assert st["cc600_pollstatus"] == "keine_daten"
        assert st["cc600_felder"] == "0"     # Beleg im Recorder: wirklich NULL Felder

    def test_fehler_setzt_status_und_attribut(self):
        app = _make_diag_app()
        app._push_diag_mqtt(status="fehler", felder=0,
                            fehler="ConnectionError: RAMService weg")

        st = _states(app)
        assert st["cc600_pollstatus"] == "fehler"
        assert "cc600_datenstand" not in st
        attrs = [json.loads(p) for t, p, _ in app._published
                 if t.endswith("cc600_pollstatus/attributes")]
        assert attrs[-1] == {"felder": 0, "fehler": "ConnectionError: RAMService weg"}

    def test_fehlende_cczeit_ueberschreibt_die_uhr_nicht(self):
        app = _make_diag_app()
        app._push_diag_mqtt(status="keine_daten", felder=0, cczeit=None)
        assert "cc600_uhr" not in _states(app)

    def test_discovery_nur_einmal_states_bei_jedem_poll(self):
        app = _make_diag_app()
        for _ in range(3):
            app._push_diag_mqtt(status="ok", felder=5, cczeit="10.09.26 03:17")

        cfgs = [t for t, _, _ in app._published if t.endswith("/config")]
        assert len(cfgs) == 5                      # 5 Diagnose-Entities, einmalig
        polls = [t for t, _, _ in app._published
                 if t.endswith("cc600_letzter_poll/state")]
        assert len(polls) == 3                     # State bei jedem Poll

    def test_discovery_config_ist_ha_tauglich(self):
        app = _make_diag_app()
        app._push_diag_mqtt(status="ok", felder=1, cczeit="10.09.26 03:17")

        cfg = {json.loads(p)["unique_id"]: json.loads(p)
               for t, p, _ in app._published if t.endswith("/config")}
        assert cfg["cc600_datenstand"]["device_class"] == "timestamp"
        assert "device_class" not in cfg["cc600_uhr"]      # freier Text, kein Zeitstempel
        assert all(c["entity_category"] == "diagnostic" for c in cfg.values())

    def test_statuswechsel_wird_geloggt(self):
        app = _make_diag_app()
        app._push_diag_mqtt(status="ok", felder=7)
        app._push_diag_mqtt(status="ok", felder=7)
        app._push_diag_mqtt(status="keine_daten", felder=0)

        wechsel = [m for lvl, m in app._logged if "Pollstatus" in m]
        assert len(wechsel) == 2                   # nur echte Wechsel, kein Spam
        assert "keine_daten" in wechsel[-1]


# ─────────────────────────────────────────────────────────────────────────────
# Geschwister-Arbeitswert (W2) beim Schreiben nicht stillschweigend leeren
#
# Geschrieben wird immer das Paar W1/W2. Den nicht adressierten Partner liest
# die App vorher und schreibt ihn unverändert zurück. Kennt sie ihn nicht,
# sendet sie ihn leer – und würde ihn damit löschen, falls die CC600 dort doch
# etwas führt. Beide Sicherungen dagegen werden hier geprüft.
# ─────────────────────────────────────────────────────────────────────────────
class TestUnbekanntesW2:
    def _app(self, gemeldet=None):
        app = _make_app()
        app._notifies: list[tuple[str, str, str]] = []
        app._notify_user = lambda t, m, nid="x": app._notifies.append((t, m, nid))
        if gemeldet is not None:
            app._gemeldete_w2 = gemeldet
        return app

    def test_meldet_w2_das_wir_nicht_kennen(self):
        """W2 leer gesendet, CC600 meldet trotzdem einen Wert zurück."""
        app = self._app()
        app._pruefe_unbekanntes_w2("0101420101", "", {"w1": "50,0", "w2": "3"})
        assert len(app._notifies) == 1
        assert "0101420101" in app._notifies[0][1]
        assert "cc600_adr_w2" in app._notifies[0][1]
        assert _warnings(app), "Der Fall gehört zusätzlich ins Log"

    def test_meldet_nur_einmal_je_adresse(self):
        """Sonst käme bei jeder Setzung eine neue Benachrichtigung."""
        app = self._app()
        for _ in range(3):
            app._pruefe_unbekanntes_w2("0101420101", "", {"w1": "50,0", "w2": "3"})
        assert len(app._notifies) == 1

    def test_still_wenn_w2_bewusst_geschrieben_wurde(self):
        app = self._app()
        app._pruefe_unbekanntes_w2("0101420101", "12,0", {"w1": "50,0", "w2": "12,0"})
        assert app._notifies == []

    def test_still_wenn_der_kanal_kein_w2_fuehrt(self):
        """Der Normalfall: einwertiger Kanal, CC600 meldet W2 leer zurück."""
        app = self._app()
        app._pruefe_unbekanntes_w2("0101420101", "", {"w1": "50,0", "w2": ""})
        assert app._notifies == []


class TestGeschwisterwertSchutz:
    """Der Abbruch vor dem Schreiben greift jetzt auch ohne Mapping-Eintrag.

    Vorher zählte nur `other_adr in self._adr_lookup`. Ein Kanal, dessen W2 auf
    dem Bild steht, im Mapping aber fehlt, rutschte daran vorbei und bekam
    w2="" – der zweite Arbeitswert wäre stillschweigend geleert worden.
    """
    def _quelltext(self):
        import inspect
        return inspect.getsource(visuRAM_app.VisuRAMApp._do_set_value)

    def test_abbruch_prueft_auch_die_feldtabelle(self):
        quelle = self._quelltext()
        assert ("if not other and (other_adr in self._adr_lookup"
                in quelle), "Der Schutz hängt nicht mehr allein am Mapping"
        assert "or self._feld_fuer_adr(other_adr))" in quelle

    def test_waechter_wird_nach_erfolg_aufgerufen(self):
        assert "_pruefe_unbekanntes_w2(target, w2, info)" in self._quelltext()
