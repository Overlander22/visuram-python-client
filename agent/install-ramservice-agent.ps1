<#
.SYNOPSIS
    Installiert den RAMService-Agenten auf dem VisuRAM-PC (N-150).

.BESCHREIBUNG
    Richtet alles ein, was der Agent braucht, und gibt am Ende die zwei Zeilen
    aus, die in Home Assistant in die secrets.yaml gehoeren:

      1. Programmverzeichnis  C:\ProgramData\RAMServiceAgent
      2. Zufalls-Token + agent-config.json (USB-Adapter wird automatisch erkannt)
      3. Geplante Aufgabe "RAMService-Agent": Start beim Systemstart, Konto
         SYSTEM, hoechste Rechte, automatischer Neustart bei Absturz
      4. Firewall-Regel fuer den Port, nur aus dem eigenen LAN
      5. Start der Aufgabe + Selbsttest gegen /status

    WARUM eine geplante Aufgabe und kein Windows-Dienst: Ein PowerShell-Skript
    laesst sich nicht ohne Zusatzwerkzeug (NSSM o. ae.) als echter Dienst
    registrieren - es beantwortet die Dienststeuerungs-Nachrichten nicht. Eine
    Aufgabe "beim Systemstart" unter SYSTEM leistet dasselbe, ohne Fremdsoftware.

.PARAMETER Port
    TCP-Port des Agenten (Standard 8099).

.PARAMETER ServiceName
    Zu steuernder Dienst (Standard RAMService).

.PARAMETER AllowPrefix
    Nur Aufrufer, deren IP so beginnt, werden bedient (Standard 192.168.178.).

.BEISPIEL
    PowerShell ALS ADMINISTRATOR starten, dann:

      Set-Location C:\Users\<du>\Downloads\agent
      powershell -ExecutionPolicy Bypass -File .\install-ramservice-agent.ps1

.HINWEIS
    Erneutes Ausfuehren ist unschaedlich: bestehende Konfiguration (und damit
    der Token) bleibt erhalten, Aufgabe und Firewall-Regel werden aktualisiert.
    Windows PowerShell 5.1-kompatibel.
#>

[CmdletBinding()]
param(
    [int]$Port           = 8099,
    [string]$ServiceName = 'RAMService',
    [string]$AllowPrefix = '192.168.178.',
    [string]$ZielVerzeichnis = 'C:\ProgramData\RAMServiceAgent',
    [string]$AufgabenName    = 'RAMService-Agent'
)

$ErrorActionPreference = 'Stop'

function Schritt { param([string]$Text) Write-Host "`n=== $Text" -ForegroundColor Cyan }
function Info    { param([string]$Text) Write-Host "    $Text" }
function Warnung { param([string]$Text) Write-Host "    ! $Text" -ForegroundColor Yellow }

# ── 0) Adminrechte pruefen ───────────────────────────────────────────────────
$istAdmin = ([Security.Principal.WindowsPrincipal] `
             [Security.Principal.WindowsIdentity]::GetCurrent()
            ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $istAdmin) {
    throw 'Bitte PowerShell ALS ADMINISTRATOR starten (Rechtsklick -> Als Administrator ausfuehren).'
}

# ── 1) Dateien ablegen ───────────────────────────────────────────────────────
Schritt 'Programmverzeichnis'
if (-not (Test-Path $ZielVerzeichnis)) {
    New-Item -ItemType Directory -Path $ZielVerzeichnis -Force | Out-Null
}
$quelle = Join-Path $PSScriptRoot 'ramservice-agent.ps1'
if (-not (Test-Path $quelle)) {
    throw "ramservice-agent.ps1 nicht gefunden neben diesem Skript ($PSScriptRoot)."
}
Copy-Item -Path $quelle -Destination $ZielVerzeichnis -Force
$agentPfad  = Join-Path $ZielVerzeichnis 'ramservice-agent.ps1'
$configPfad = Join-Path $ZielVerzeichnis 'agent-config.json'
Info "Agent -> $agentPfad"

# ── 2) Dienst pruefen ────────────────────────────────────────────────────────
Schritt "Dienst '$ServiceName'"
$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $svc) {
    Warnung "Dienst '$ServiceName' existiert nicht! Name pruefen mit:"
    Warnung "  Get-Service | Where-Object { `$_.DisplayName -match 'RAM' }"
    throw "Abbruch - ohne gueltigen Dienstnamen ist der Agent nutzlos."
}
Info "gefunden, Status: $($svc.Status)"

# ── 3) USB-Seriell-Adapter suchen ────────────────────────────────────────────
Schritt 'USB-Seriell-Adapter (RS-232 zum CC600)'
$usbId = ''
$ports = @(Get-PnpDevice -Class Ports -ErrorAction SilentlyContinue |
           Where-Object { $_.InstanceId -like 'USB\*' })
if ($ports.Count -eq 1) {
    $usbId = $ports[0].InstanceId
    Info "$($ports[0].FriendlyName)  [$($ports[0].Status)]"
} elseif ($ports.Count -gt 1) {
    Warnung 'Mehrere USB-COM-Ports gefunden - bitte den richtigen in agent-config.json eintragen:'
    $ports | ForEach-Object { Warnung "  $($_.FriendlyName) -> $($_.InstanceId)" }
    $usbId = $ports[0].InstanceId
    Info "vorlaeufig gewaehlt: $usbId"
} else {
    Warnung 'Kein USB-COM-Port gefunden - /reset-usb bleibt ohne Funktion.'
}

# ── 4) Konfiguration schreiben (Token nur EINMAL erzeugen) ───────────────────
Schritt 'Konfiguration'
if (Test-Path $configPfad) {
    $alt   = Get-Content -Path $configPfad -Raw -Encoding UTF8 | ConvertFrom-Json
    $token = [string]$alt.token
    Info 'bestehende Konfiguration gefunden - Token bleibt unveraendert'
} else {
    $bytes = New-Object byte[] 24
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    Info 'neuer Token erzeugt'
}

$cfg = [ordered]@{
    port            = $Port
    token           = $token
    service         = $ServiceName
    usb_instance_id = $usbId
    allow_prefix    = $AllowPrefix
    min_abstand_s   = 60
    log             = (Join-Path $ZielVerzeichnis 'agent.log')
}
$cfg | ConvertTo-Json -Depth 4 | Set-Content -Path $configPfad -Encoding UTF8

# Konfig enthaelt den Token -> nur SYSTEM und Administratoren duerfen lesen.
# Zugriff ueber SIDs statt Kontonamen, damit es auf deutschem wie englischem
# Windows gleich funktioniert (*S-1-5-18 = SYSTEM, *S-1-5-32-544 = Administratoren).
& icacls.exe "$configPfad" /inheritance:r /grant '*S-1-5-18:(R)' /grant '*S-1-5-32-544:(F)' | Out-Null
if ($LASTEXITCODE -ne 0) { Warnung 'Rechte auf agent-config.json konnten nicht gesetzt werden.' }
Info "$configPfad"

# ── 5) Geplante Aufgabe ──────────────────────────────────────────────────────
Schritt "Geplante Aufgabe '$AufgabenName'"
$vorhandene = Get-ScheduledTask -TaskName $AufgabenName -ErrorAction SilentlyContinue
if ($vorhandene) {
    Stop-ScheduledTask  -TaskName $AufgabenName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $AufgabenName -Confirm:$false
    Info 'alte Aufgabe entfernt'
}

$aktion = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument (
    '-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass ' +
    "-File `"$agentPfad`" -ConfigPath `"$configPfad`""
)
$ausloeser = New-ScheduledTaskTrigger -AtStartup
$konto     = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$optionen  = New-ScheduledTaskSettingsSet `
                -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
                -StartWhenAvailable -RestartInterval (New-TimeSpan -Minutes 1) -RestartCount 999 `
                -ExecutionTimeLimit ([TimeSpan]::Zero)      # laeuft dauerhaft
$optionen.MultipleInstances = 'IgnoreNew'

Register-ScheduledTask -TaskName $AufgabenName -Action $aktion -Trigger $ausloeser `
                       -Principal $konto -Settings $optionen `
                       -Description 'HTTP-Agent fuer Home Assistant: RAMService neu starten, USB-Adapter reinitialisieren, PC neu starten.' |
    Out-Null
Info 'registriert (Start beim Systemstart, Konto SYSTEM)'

# ── 6) Firewall ──────────────────────────────────────────────────────────────
Schritt 'Firewall'
$regelName = 'RAMService-Agent (Home Assistant)'
Get-NetFirewallRule -DisplayName $regelName -ErrorAction SilentlyContinue |
    Remove-NetFirewallRule -ErrorAction SilentlyContinue
$netz = ($AllowPrefix.TrimEnd('.')) + '.0/24'
New-NetFirewallRule -DisplayName $regelName -Direction Inbound -Action Allow `
                    -Protocol TCP -LocalPort $Port -Profile Any -RemoteAddress $netz | Out-Null
Info "TCP $Port eingehend erlaubt fuer $netz"

# ── 7) Starten + Selbsttest ──────────────────────────────────────────────────
Schritt 'Start und Selbsttest'
Start-ScheduledTask -TaskName $AufgabenName
Start-Sleep -Seconds 4

$erfolg = $false
try {
    $antwort = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/status" `
                                 -Headers @{ 'X-Auth-Token' = $token } -TimeoutSec 10
    Info "Antwort erhalten - Dienst '$($antwort.dienst.name)': $($antwort.dienst.status)"
    if ($antwort.usb.status) { Info "USB-Adapter: $($antwort.usb.status)" }
    $erfolg = $true
} catch {
    Warnung "Selbsttest fehlgeschlagen: $($_.Exception.Message)"
    Warnung "Log ansehen: Get-Content '$($cfg.log)' -Tail 20"
}

# ── 8) Ausgabe fuer Home Assistant ───────────────────────────────────────────
$ip = (Get-NetIPAddress -AddressFamily IPv4 |
       Where-Object { $_.IPAddress -like "$AllowPrefix*" } |
       Select-Object -First 1).IPAddress

Write-Host ''
Write-Host '════════════════════════════════════════════════════════════════' -ForegroundColor Green
if ($erfolg) {
    Write-Host ' Agent laeuft. Diese zwei Zeilen in die HA-Datei secrets.yaml:' -ForegroundColor Green
} else {
    Write-Host ' Installation abgeschlossen, Selbsttest offen. Zeilen fuer secrets.yaml:' -ForegroundColor Yellow
}
Write-Host '════════════════════════════════════════════════════════════════' -ForegroundColor Green
Write-Host ''
Write-Host "ramservice_agent_url: `"http://$ip`:$Port`""
Write-Host "ramservice_agent_token: `"$token`""
Write-Host ''
Write-Host 'Pruefen von einem anderen Rechner im LAN:' -ForegroundColor Cyan
Write-Host "  curl -H `"X-Auth-Token: $token`" http://$ip`:$Port/status"
Write-Host ''
Write-Host 'Agent anhalten / wieder starten:' -ForegroundColor Cyan
Write-Host "  Stop-ScheduledTask  -TaskName '$AufgabenName'"
Write-Host "  Start-ScheduledTask -TaskName '$AufgabenName'"
Write-Host ''
