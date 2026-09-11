<#
.SYNOPSIS
    RAMService-Agent fuer den VisuRAM-PC (N-150) - Fernwartung aus Home Assistant.

.BESCHREIBUNG
    Winziger HTTP-Dienst, der GENAU DREI Aktionen kann und sonst nichts:

        GET  /status           Zustand von RAMService, USB-Seriell-Adapter, Windows
        POST /restart-service  RAMService stoppen und wieder starten
        POST /reset-usb        USB-Seriell-Adapter (PL2303, COM3) neu initialisieren
        POST /reboot           Windows neu starten

    Bewusst KEIN allgemeiner Remote-Zugang (kein SSH/WinRM): Es gibt keinen
    Endpunkt, der beliebige Befehle ausfuehrt. Selbst wenn der Token in falsche
    Haende geraet, ist der maximale Schaden ein Neustart dieses PCs.

    Absicherung:
      * Token im Header  X-Auth-Token  (bei JEDER Anfrage, auch /status)
      * Aufrufer-IP muss zum konfigurierten Praefix passen (Standard: LAN)
      * Mindestabstand zwischen zwei Neustarts (Standard 60 s) -> HTTP 429.
        Schuetzt vor Doppelklicks und spaeter vor einer Automatik, die in eine
        Neustart-Schleife laeuft.

    Laeuft als geplante Aufgabe unter SYSTEM (siehe install-ramservice-agent.ps1).
    SYSTEM darf Dienste steuern, Geraete neu initialisieren und den PC neu
    starten - und die HttpListener-Praefix-Registrierung braucht ohnehin
    erhoehte Rechte.

.PARAMETER ConfigPath
    Pfad zur Konfigurationsdatei (JSON). Standard: agent-config.json neben
    diesem Skript.

.HINWEIS
    Bewusst Windows PowerShell 5.1-kompatibel (kein ternaerer Operator, kein
    ?? / ?., kein -AsHashtable) - auf dem N-150 ist nur die mitgelieferte
    PowerShell 5.1 vorhanden.
#>

[CmdletBinding()]
param(
    [string]$ConfigPath
)

$ErrorActionPreference = 'Stop'
$AgentVersion = '1.0'

# ─────────────────────────────────────────────────────────────────────────────
# Konfiguration
# ─────────────────────────────────────────────────────────────────────────────
if (-not $ConfigPath) {
    $ConfigPath = Join-Path $PSScriptRoot 'agent-config.json'
}
if (-not (Test-Path $ConfigPath)) {
    throw "Konfiguration nicht gefunden: $ConfigPath (install-ramservice-agent.ps1 zuerst ausfuehren)"
}
$cfg = Get-Content -Path $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json

$Port          = [int]$cfg.port
$Token         = [string]$cfg.token
$ServiceName   = [string]$cfg.service
$UsbInstanceId = [string]$cfg.usb_instance_id
$AllowPrefix   = [string]$cfg.allow_prefix
$LogPath       = [string]$cfg.log
$MinAbstandSek = 60
if ($cfg.PSObject.Properties.Name -contains 'min_abstand_s') {
    $MinAbstandSek = [int]$cfg.min_abstand_s
}

# Listener-Praefix. Standard "http://+:<port>/" (alle Adressen) - das verlangt
# erhoehte Rechte, die der Agent als SYSTEM ohnehin hat. Ueberschreibbar, um an
# eine bestimmte Adresse zu binden oder den Agenten ohne Adminrechte zu testen
# (z. B. "http://127.0.0.1:18099/").
$Prefix = "http://+:$Port/"
if ($cfg.PSObject.Properties.Name -contains 'prefix' -and $cfg.prefix) {
    $Prefix = [string]$cfg.prefix
}

if ([string]::IsNullOrWhiteSpace($Token) -or $Token.Length -lt 16) {
    throw 'Token fehlt oder ist zu kurz - agent-config.json pruefen.'
}

# Zeitpunkt der letzten Ausfuehrung JE AKTION. Bewusst nicht global: die Sperre
# soll Doppelklicks auf dieselbe Aktion abfangen, aber das Eskalieren von
# Stufe 1 auf Stufe 2/3 nicht ausbremsen - genau dann ist Warten das Letzte,
# was man will.
$script:LetzteAktion = @{}

# ─────────────────────────────────────────────────────────────────────────────
# Logging (einfache Rotation bei 1 MB - der Agent soll die Platte nie fuellen)
# ─────────────────────────────────────────────────────────────────────────────
function Write-Log {
    param([string]$Text)
    try {
        $verz = Split-Path -Parent $LogPath
        if (-not (Test-Path $verz)) { New-Item -ItemType Directory -Path $verz -Force | Out-Null }
        if ((Test-Path $LogPath) -and ((Get-Item $LogPath).Length -gt 1MB)) {
            Move-Item -Path $LogPath -Destination "$LogPath.alt" -Force
        }
        $zeile = '{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Text
        Add-Content -Path $LogPath -Value $zeile -Encoding UTF8
    } catch {
        # Logging darf den Agenten niemals stoppen
    }
}

# ─────────────────────────────────────────────────────────────────────────────
# Zustand einsammeln
# ─────────────────────────────────────────────────────────────────────────────
function Get-DienstInfo {
    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $svc) {
        return @{ name = $ServiceName; status = 'nicht_vorhanden' }
    }
    $info = @{ name = $ServiceName; status = [string]$svc.Status }
    try {
        $wmi = Get-CimInstance -ClassName Win32_Service -Filter "Name='$ServiceName'" -ErrorAction Stop
        $info.startmodus = [string]$wmi.StartMode
        $svcPid = [int]$wmi.ProcessId      # NICHT $pid - das ist eine reservierte Variable
        $info.prozess_id = $svcPid
        if ($svcPid -gt 0) {
            $proc = Get-Process -Id $svcPid -ErrorAction SilentlyContinue
            if ($proc) {
                $info.laufzeit_s = [int]((Get-Date) - $proc.StartTime).TotalSeconds
            }
        }
    } catch {
        $info.hinweis = 'Prozessdetails nicht lesbar'
    }
    return $info
}

function Get-UsbInfo {
    if ([string]::IsNullOrWhiteSpace($UsbInstanceId)) {
        return @{ konfiguriert = $false }
    }
    try {
        $dev = Get-PnpDevice -InstanceId $UsbInstanceId -ErrorAction Stop
        return @{
            konfiguriert = $true
            name         = [string]$dev.FriendlyName
            status       = [string]$dev.Status      # OK | Error | Unknown | Degraded
            instanz_id   = $UsbInstanceId
        }
    } catch {
        # Geraet nicht gefunden = Adapter abgezogen oder Instanz-ID geaendert.
        # Das ist selbst eine Diagnose und darf /status nicht scheitern lassen.
        return @{ konfiguriert = $true; status = 'nicht_gefunden'; instanz_id = $UsbInstanceId }
    }
}

function Get-WindowsInfo {
    $info = @{ rechnername = $env:COMPUTERNAME }
    try {
        $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
        $info.laufzeit_s   = [int]((Get-Date) - $os.LastBootUpTime).TotalSeconds
        $info.letzter_start = $os.LastBootUpTime.ToString('yyyy-MM-ddTHH:mm:ssK')
    } catch {
        $info.laufzeit_s = -1
    }
    return $info
}

function Get-Status {
    return @{
        ok      = $true
        dienst  = Get-DienstInfo
        usb     = Get-UsbInfo
        windows = Get-WindowsInfo
        agent   = @{
            version = $AgentVersion
            zeit    = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ssK')
        }
    }
}

# ─────────────────────────────────────────────────────────────────────────────
# Aktionen
# ─────────────────────────────────────────────────────────────────────────────
function Invoke-DienstNeustart {
    <#
        Stoppen + Starten (genau HPs bewaehrtes Vorgehen von Hand), mit einer
        zusaetzlichen harten Stufe: bleibt der Dienst nach 30 s im Zustand
        "StopPending" haengen, wird sein Prozess beendet. Genau dieser Fall ist
        der Grund, warum ein haengender RAMService sonst nur per PC-Neustart
        wegzubekommen ist.
    #>
    $beginn   = Get-Date
    $schritte = New-Object System.Collections.ArrayList

    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $svc) {
        return @{ ok = $false; fehler = "Dienst '$ServiceName' existiert nicht" }
    }
    $vorher = [string]$svc.Status
    [void]$schritte.Add("vorher=$vorher")

    if ($svc.Status -ne 'Stopped') {
        try {
            Stop-Service -Name $ServiceName -Force -ErrorAction Stop
            [void]$schritte.Add('stop_gesendet')
        } catch {
            [void]$schritte.Add("stop_fehler=$($_.Exception.Message)")
        }
        try {
            $svc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(30))
            [void]$schritte.Add('gestoppt')
        } catch {
            [void]$schritte.Add('stop_timeout_30s')
        }
        $svc.Refresh()
        if ($svc.Status -ne 'Stopped') {
            try {
                $wmi = Get-CimInstance -ClassName Win32_Service -Filter "Name='$ServiceName'"
                $svcPid = [int]$wmi.ProcessId
                if ($svcPid -gt 0) {
                    Stop-Process -Id $svcPid -Force -ErrorAction Stop
                    [void]$schritte.Add("prozess_hart_beendet_pid=$svcPid")
                    Start-Sleep -Seconds 3
                }
            } catch {
                [void]$schritte.Add("hart_beenden_fehler=$($_.Exception.Message)")
            }
            $svc.Refresh()
        }
    } else {
        [void]$schritte.Add('war_bereits_gestoppt')
    }

    try {
        Start-Service -Name $ServiceName -ErrorAction Stop
        [void]$schritte.Add('start_gesendet')
        $svc.Refresh()
        $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
        [void]$schritte.Add('laeuft')
    } catch {
        [void]$schritte.Add("start_fehler=$($_.Exception.Message)")
    }

    $svc.Refresh()
    $nachher = [string]$svc.Status
    return @{
        ok       = ($nachher -eq 'Running')
        aktion   = 'restart-service'
        vorher   = $vorher
        nachher  = $nachher
        schritte = ($schritte -join ' | ')
        dauer_s  = [int]((Get-Date) - $beginn).TotalSeconds
        dienst   = Get-DienstInfo
    }
}

function Invoke-UsbReset {
    <#
        pnputil /restart-device entspricht "Deaktivieren + Aktivieren" im
        Geraete-Manager. Hilft, wenn der Adapter bzw. sein Treiber haengt und
        ein reiner Dienst-Neustart nichts bringt.
    #>
    if ([string]::IsNullOrWhiteSpace($UsbInstanceId)) {
        return @{ ok = $false; fehler = 'usb_instance_id ist nicht konfiguriert' }
    }
    $beginn = Get-Date
    $ausgabe = & pnputil.exe /restart-device "$UsbInstanceId" 2>&1
    $code = $LASTEXITCODE
    Start-Sleep -Seconds 3
    return @{
        ok       = ($code -eq 0)
        aktion   = 'reset-usb'
        exitcode = $code
        ausgabe  = (($ausgabe | Out-String).Trim())
        dauer_s  = [int]((Get-Date) - $beginn).TotalSeconds
        usb      = Get-UsbInfo
    }
}

function Invoke-Neustart {
    # Antwort geht raus, BEVOR heruntergefahren wird (Verzoegerung 8 s).
    Start-Process -FilePath 'shutdown.exe' `
                  -ArgumentList '/r', '/t', '8', '/c', 'Neustart durch RAMService-Agent (Home Assistant)' `
                  -WindowStyle Hidden
    return @{ ok = $true; aktion = 'reboot'; hinweis = 'Windows startet in 8 Sekunden neu' }
}

# ─────────────────────────────────────────────────────────────────────────────
# HTTP
# ─────────────────────────────────────────────────────────────────────────────
function Send-Json {
    param($Context, [int]$Code, $Objekt)
    $json  = $Objekt | ConvertTo-Json -Depth 6 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    $Context.Response.StatusCode    = $Code
    $Context.Response.ContentType   = 'application/json; charset=utf-8'
    $Context.Response.ContentLength64 = $bytes.Length
    $Context.Response.OutputStream.Write($bytes, 0, $bytes.Length)
    $Context.Response.OutputStream.Close()
}

$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add($Prefix)
$listener.Start()
Write-Log "Agent $AgentVersion gestartet auf $Prefix, Dienst '$ServiceName'"

try {
    while ($listener.IsListening) {
        $ctx = $listener.GetContext()
        $req = $ctx.Request
        $pfad   = $req.Url.AbsolutePath.TrimEnd('/').ToLowerInvariant()
        if ($pfad -eq '') { $pfad = '/' }
        $quelle = $req.RemoteEndPoint.Address.ToString()

        try {
            # 1) Herkunft pruefen
            if ($AllowPrefix -and -not $quelle.StartsWith($AllowPrefix)) {
                Write-Log "ABGELEHNT (Netz) $quelle $pfad"
                Send-Json $ctx 403 @{ ok = $false; fehler = 'Zugriff aus diesem Netz nicht erlaubt' }
                continue
            }

            # 2) Token pruefen (auch fuer /status - der Agent gibt nichts ohne Token preis)
            if ($req.Headers['X-Auth-Token'] -ne $Token) {
                Write-Log "ABGELEHNT (Token) $quelle $pfad"
                Send-Json $ctx 401 @{ ok = $false; fehler = 'Token fehlt oder ist falsch' }
                continue
            }

            switch ($pfad) {

                '/status' {
                    if ($req.HttpMethod -ne 'GET') {
                        Send-Json $ctx 405 @{ ok = $false; fehler = 'GET erwartet' }
                        break
                    }
                    Send-Json $ctx 200 (Get-Status)
                    break
                }

                { $_ -in @('/restart-service', '/reset-usb', '/reboot') } {
                    if ($req.HttpMethod -ne 'POST') {
                        Send-Json $ctx 405 @{ ok = $false; fehler = 'POST erwartet' }
                        break
                    }
                    $zuletzt = [datetime]::MinValue
                    if ($script:LetzteAktion.ContainsKey($pfad)) {
                        $zuletzt = $script:LetzteAktion[$pfad]
                    }
                    $abstand = ((Get-Date) - $zuletzt).TotalSeconds
                    if ($abstand -lt $MinAbstandSek) {
                        $wartezeit = [int]($MinAbstandSek - $abstand)
                        Write-Log "GEBREMST $quelle $pfad (noch $wartezeit s)"
                        Send-Json $ctx 429 @{
                            ok      = $false
                            fehler  = 'Zu kurz nach der letzten Aktion'
                            warten_s = $wartezeit
                        }
                        break
                    }
                    $script:LetzteAktion[$pfad] = Get-Date

                    Write-Log "AKTION   $quelle $pfad"
                    if     ($pfad -eq '/restart-service') { $ergebnis = Invoke-DienstNeustart }
                    elseif ($pfad -eq '/reset-usb')       { $ergebnis = Invoke-UsbReset }
                    else                                  { $ergebnis = Invoke-Neustart }

                    Write-Log ("ERGEBNIS " + ($ergebnis | ConvertTo-Json -Depth 4 -Compress))
                    $statusCode = 200
                    if (-not $ergebnis.ok) { $statusCode = 500 }
                    Send-Json $ctx $statusCode $ergebnis
                    break
                }

                default {
                    Send-Json $ctx 404 @{
                        ok    = $false
                        fehler = 'Unbekannter Pfad'
                        pfade = @('/status', '/restart-service', '/reset-usb', '/reboot')
                    }
                }
            }
        } catch {
            # Ein Fehler in EINER Anfrage darf den Agenten nie beenden - sonst
            # waere ausgerechnet im Stoerfall niemand mehr erreichbar.
            Write-Log "FEHLER   $quelle $pfad : $($_.Exception.Message)"
            try { Send-Json $ctx 500 @{ ok = $false; fehler = $_.Exception.Message } } catch { }
        }
    }
} finally {
    $listener.Stop()
    $listener.Close()
    Write-Log 'Agent beendet'
}
