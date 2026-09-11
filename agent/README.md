# RAMService-Agent (VisuRAM-PC, N-150)

Kleiner HTTP-Agent auf dem Windows-PC mit VisuRAM/RAMService, damit Home
Assistant die RS-232-Störung aus der Ferne beheben kann.

**Stand:** 11.09.2026 – auf dem N-150 installiert und produktiv, Stufe 1 live getestet.

Erhobene Werte der Anlage: Dienst `RAMService` (kein eigener DataCom-Dienst),
USB-Adapter Prolific PL2303GT (COM3),
Instanz-ID `USB\VID_067B&PID_23A3\BBAJC143M08`, Rechnername `VISURAM_PC`.
Beim Testneustart meldete der Agent anschließend `laufzeit_s: 2` mit frischer
Prozess-ID – der Dienst wird also wirklich gestoppt und neu gestartet.

---

## Warum überhaupt

Reißt die RS-232-Verbindung zum CC600 ab (VisuRAM zeigt überall `??`, Erkennung
siehe [`visuram_verbindung.yaml`](https://github.com/Overlander22/WWW_HA_Automatisierungen)),
half bisher nur Handarbeit vor Ort: RAMService stoppen und starten, notfalls PC
neu starten. Von außen kommt man an den N-150 gar nicht heran – nur an HA.

Der Agent macht genau diese Handgriffe fernbedienbar. Bewusst **kein** OpenSSH
und **kein** WinRM: Damit läge ein vollwertiger Remote-Shell-Zugang plus
Admin-Zugangsdaten auf dem HA-Server. Der Agent kann dagegen nur vier Dinge,
und es gibt keinen Endpunkt, der beliebige Befehle ausführt. Schlimmstmöglicher
Schaden bei einem gestohlenen Token: Jemand startet diesen einen PC neu.

## Schnittstelle

| Methode | Pfad | Wirkung |
| --- | --- | --- |
| `GET` | `/status` | Zustand von RAMService, USB-Adapter, Windows (JSON) |
| `POST` | `/restart-service` | RAMService stoppen + starten |
| `POST` | `/reset-usb` | USB-Seriell-Adapter neu initialisieren (`pnputil /restart-device`) |
| `POST` | `/reboot` | Windows neu starten (8 s Vorlauf, damit die Antwort noch rausgeht) |

Jede Anfrage – auch `/status` – braucht den Header `X-Auth-Token`. Ohne Token
gibt der Agent nichts preis.

### Absicherung

* **Token** im Header, 24 Zufallsbytes als Hex, beim Installieren erzeugt.
* **Herkunft**: Nur Aufrufer aus dem konfigurierten IP-Präfix (Standard
  `192.168.178.`) werden bedient, zusätzlich zur Firewall-Regel.
* **Sperrzeit** von 60 s **je Aktion**. Fängt Doppelklicks ab, bremst aber das
  Eskalieren von Stufe 1 auf Stufe 2/3 nicht aus – genau dann ist Warten das
  Letzte, was man will.
* `agent-config.json` (enthält den Token) ist per ACL auf SYSTEM und
  Administratoren beschränkt.

### Hängender Dienst

`/restart-service` macht nicht nur `Stop-Service`/`Start-Service`: Bleibt der
Dienst 30 s im Zustand „StopPending" hängen, wird sein Prozess hart beendet.
Genau dieser Fall ist sonst der Grund, warum am Ende doch der PC neu gestartet
werden muss.

## Installation auf dem N-150

1. Den Ordner `agent/` auf den VisuRAM-PC kopieren – z. B. nach `C:\Temp\agent`.
   Wohin ist egal, beide `.ps1` müssen nur im selben Ordner liegen; der
   Installer legt sich selbst nach `C:\ProgramData\RAMServiceAgent`. Am
   bequemsten direkt aus GitHub, PowerShell als Administrator:

   ```powershell
   New-Item -ItemType Directory -Force C:\Temp\agent | Out-Null
   Set-Location C:\Temp\agent
   $b = 'https://raw.githubusercontent.com/Overlander22/visuram-python-client/main/agent/'
   Invoke-WebRequest ($b + 'ramservice-agent.ps1') -OutFile ramservice-agent.ps1
   Invoke-WebRequest ($b + 'install-ramservice-agent.ps1') -OutFile install-ramservice-agent.ps1
   ```

   Beim Kopieren über Netzwerk/Browser markiert Windows die Dateien ggf. als
   „aus dem Internet" – dann einmal `Get-ChildItem *.ps1 | Unblock-File`.
2. **PowerShell als Administrator** öffnen und im Ordner ausführen:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-ramservice-agent.ps1
   ```

Der Installer legt an:

* `C:\ProgramData\RAMServiceAgent\` mit Agent, Konfiguration und Log
* Token (beim erneuten Ausführen bleibt der bestehende erhalten)
* Geplante Aufgabe **RAMService-Agent**: Start beim Systemstart, Konto SYSTEM,
  höchste Rechte, Neustart bei Absturz
* Firewall-Regel für TCP 8099, nur aus `192.168.178.0/24`
* Selbsttest gegen `/status`

Am Ende gibt er die Zeile aus, die in die HA-`secrets.yaml` gehört:

```yaml
ramservice_agent_token: "<48 Hex-Zeichen>"
```

Falls das Fenster schon zu ist: `C:\ProgramData` ist in Windows ein
**versteckter** Ordner und im Explorer nicht sichtbar. Den Token holt man am
einfachsten so (PowerShell als Administrator – die Datei ist per ACL auf
SYSTEM/Administratoren beschränkt):

```powershell
(Get-Content C:\ProgramData\RAMServiceAgent\agent-config.json -Raw | ConvertFrom-Json).token
```

> **Warum eine geplante Aufgabe und kein Windows-Dienst:** Ein PowerShell-Skript
> lässt sich ohne Zusatzwerkzeug (NSSM o. ä.) nicht als echter Dienst
> registrieren – es beantwortet die Dienststeuerungs-Nachrichten nicht. Eine
> Aufgabe „beim Systemstart" unter SYSTEM leistet dasselbe ohne Fremdsoftware.

## Prüfen und bedienen

```powershell
# Von einem anderen Rechner im LAN
curl -H "X-Auth-Token: <token>" http://192.168.178.83:8099/status

# Auf dem N-150
Get-ScheduledTask  -TaskName 'RAMService-Agent'
Stop-ScheduledTask -TaskName 'RAMService-Agent'
Start-ScheduledTask -TaskName 'RAMService-Agent'
Get-Content C:\ProgramData\RAMServiceAgent\agent.log -Tail 30
```

Das Log hält jede Anfrage fest (Quelle, Pfad, Ergebnis) und rotiert bei 1 MB.

## Deinstallieren

```powershell
Stop-ScheduledTask -TaskName 'RAMService-Agent'
Unregister-ScheduledTask -TaskName 'RAMService-Agent' -Confirm:$false
Get-NetFirewallRule -DisplayName 'RAMService-Agent (Home Assistant)' | Remove-NetFirewallRule
Remove-Item C:\ProgramData\RAMServiceAgent -Recurse -Force
```

## Konfiguration

`C:\ProgramData\RAMServiceAgent\agent-config.json`:

| Schlüssel | Bedeutung |
| --- | --- |
| `port` | TCP-Port (Standard 8099) |
| `token` | Geheimnis für `X-Auth-Token` |
| `service` | Zu steuernder Dienst (`RAMService`) |
| `usb_instance_id` | Instanz-ID des USB-Seriell-Adapters, beim Installieren erkannt |
| `allow_prefix` | Erlaubtes IP-Präfix der Aufrufer |
| `min_abstand_s` | Sperrzeit je Aktion in Sekunden |
| `log` | Pfad der Logdatei |
| `prefix` | *optional*, Listener-Präfix. Standard `http://+:<port>/`. Nur zum Testen ohne Adminrechte nötig, z. B. `http://127.0.0.1:18099/` |

Nach jeder Änderung die Aufgabe neu starten.

## Was ist getestet

Lokal auf einem Windows-11-PC (nicht dem N-150) gegen einen absichtlich nicht
existierenden Dienstnamen geprüft, damit nichts geschaltet wird:

* `/status` ohne Token → 401, mit falschem Token → 401, mit Token → 200 mit JSON
* unbekannter Pfad → 404 mit Liste der gültigen Pfade
* `GET` auf eine Aktion → 405
* fehlgeschlagene Aktion → sauberes JSON mit `ok: false`, der Agent läuft weiter
* Sperrzeit: dieselbe Aktion sofort erneut → 429; eine **andere** Aktion sofort
  danach → wird ausgeführt

Auf dem N-150 selbst verifiziert (11.09.2026): `/status` liefert Dienst-, USB-
und Windows-Zustand, und `/restart-service` startet RAMService wirklich neu
(danach `laufzeit_s: 2`, neue Prozess-ID; der CC600 lieferte einen Zyklus lang
nur 79 statt 184 Felder, war 30 s später wieder vollständig).

**Noch ungetestet:** `/reset-usb` und `/reboot` sowie die harte Stufe im
Neustart (Prozess beenden, wenn der Dienst in „StopPending" hängt) – dafür
müsste RAMService erst einmal wirklich klemmen.

## Gegenstücke in Home Assistant

* `packages/visuram_ramservice.yaml` – `rest_command`s, Status-Sensor und die
  vier Stufen als Skripte, Schaltflächen im Dashboard `ww-visuram`
* `packages/visuram_verbindung.yaml` – Erkennung („Werte eingefroren")
