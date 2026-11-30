# ==============================================================================
#  ADB Wireless Manager - Windows CLI  v15.3.2
#  connect / reconnect / list / disconnect / pair / watch / doctor /
#  screen-off / screen-on / input / desktop / links
#  Prefers Android 11+ wireless debugging over mDNS; the classic 'adb tcpip'
#  path is a fallback only, because it restarts adbd and switches the phone's
#  Wireless-debugging toggle off.
#  Requires: adb (platform-tools). Optional: scrcpy.
#  Repo    : https://github.com/ALSRKAL/adb-wireless-manager
# ==============================================================================
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('connect', 'reconnect', 'r', 'list', 'l', 'disconnect',
                 'pair', 'watch', 'doctor', 'help', 'screen-off', 'screen-on',
                 'input', 'desktop', 'dex', 'links')]
    [string]$Command = 'connect',

    [Parameter(Position = 1, ValueFromRemainingArguments = $true)]
    [string[]]$Args,

    [int]$Port = 5555,
    [int]$Retries = 3,
    [int]$WatchInterval = 20,
    [switch]$NoScrcpy,
    [bool]$LowLatency = $true,
    [switch]$HidMode,
    [switch]$Otg,
    [ValidateSet('auto', 'usb', 'wifi')]
    [string]$Transport = 'auto',
    [string]$Size = '1920x1080',
    [int]$Dpi = 160,
    [bool]$DexProfile = $true
)

$ErrorActionPreference = 'SilentlyContinue'
$ptDir = Join-Path $env:LOCALAPPDATA 'AWM\platform-tools'
if (Test-Path $ptDir) { $env:PATH = "$ptDir;$env:PATH" }

$script:DataDir = Join-Path $env:APPDATA 'adbconnect'
$script:CacheFile = Join-Path $script:DataDir 'devices.tsv'
$script:SuspendFile = Join-Path $script:DataDir 'suspended.tsv'
$script:LogFile = Join-Path $env:TEMP 'adbconnect.log'

function Write-Log([string]$Level, [string]$Message) {
    $stamp = Get-Date -Format 'HH:mm:ss'
    Add-Content -Path $script:LogFile -Value "[$stamp][$Level] $Message"
    $color = @{ OK = 'Green'; WARN = 'Yellow'; ERR = 'Red';
                INFO = 'Cyan' }[$Level]; if (-not $color) { $color = 'Gray' }
    Write-Host "   [$Level] $Message" -ForegroundColor $color
}

function Test-Adb { return [bool](Get-Command adb -ErrorAction SilentlyContinue) }

function Get-DeviceList {
    $out = adb devices -l 2>$null
    $rows = @()
    foreach ($line in ($out | Select-Object -Skip 1)) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        # A name can hold a space ("adb-SERIAL-xyz (2)._adb-tls-connect._tcp"),
        # so the row is cut at the state word, never at the first blank.
        $m = [regex]::Match($line.TrimEnd(), '^(\S.*?)\s+(device|offline|unauthorized|bootloader|recovery|sideload|rescue|authorizing|connecting|host|unknown|no permissions)(?=\s|$)(.*)$')
        if (-not $m.Success) { continue }
        $serial = $m.Groups[1].Value
        $model = $serial
        foreach ($tok in ($m.Groups[3].Value -split '\s+')) {
            if ($tok -like 'model:*') {
                $model = $tok.Substring(6).Replace('_', ' ')
            }
        }
        $isUsb = ($serial -notmatch ':' -and $serial -notmatch '^adb-')
        $rows += [pscustomobject]@{
            Serial = $serial; State = $m.Groups[2].Value; Model = $model; Usb = $isUsb
        }
    }
    return $rows
}

function Get-CachedTargets {
    $rows = @()
    if (Test-Path $script:CacheFile) {
        foreach ($line in Get-Content $script:CacheFile) {
            $c = $line -split "`t"
            if ($c.Count -ge 4) {
                $rows += , @("$($c[1]):$($c[2])",
                             $c[3].Replace('_', ' '),
                             $c[0].ToUpper())
            }
        }
    }
    return $rows
}

function Add-CacheEntry([string]$Serial, [string]$Ip, [int]$P,
                        [string]$Label) {
    # One row per device. Dropping rows that share the serial (case
    # insensitive) or the address stops a phone whose wireless port rotated
    # from being saved twice.
    New-Item -ItemType Directory -Force -Path $script:DataDir | Out-Null
    $key = $Serial.ToUpper()
    $kept = @()
    if (Test-Path $script:CacheFile) {
        foreach ($line in Get-Content $script:CacheFile) {
            $c = $line -split "`t"
            if ($c.Count -lt 4) { continue }
            if ($key -and $c[0].ToUpper() -eq $key) { continue }
            if ($c[1] -eq $Ip) { continue }
            $kept += $line
        }
    }
    $kept += "$key`t$Ip`t$P`t$Label`t$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
    Set-Content -Path $script:CacheFile -Value $kept -Encoding UTF8
}

function Get-Suspended {
    $list = @()
    if (Test-Path $script:SuspendFile) {
        foreach ($line in Get-Content $script:SuspendFile) {
            $s = ($line -split "`t")[0]
            if ($s) { $list += $s.ToUpper() }
        }
    }
    return $list
}

function Suspend-Device([string]$Serial) {
    if (-not $Serial) { return }
    New-Item -ItemType Directory -Force -Path $script:DataDir | Out-Null
    $keep = @(Get-Suspended | Where-Object { $_ -ne $Serial.ToUpper() })
    $keep += $Serial.ToUpper()
    Set-Content -Path $script:SuspendFile -Value $keep -Encoding UTF8
}

function Resume-Device([string]$Serial) {
    if (-not $Serial -or -not (Test-Path $script:SuspendFile)) { return }
    $keep = @(Get-Suspended | Where-Object { $_ -ne $Serial.ToUpper() })
    Set-Content -Path $script:SuspendFile -Value $keep -Encoding UTF8
}

function Get-MdnsEntries {
    $out = adb mdns services 2>$null
    $rows = @()
    foreach ($line in $out) {
        if ($line -match 'adb-([A-Za-z0-9]+)-[A-Za-z0-9]+\._adb-tls-connect' -and
            $line -match '(\S+:\d+)\s*$') {
            $rows += , @($Matches[1].ToUpper(), $Matches[2])
        }
    }
    return $rows
}

function Get-MdnsTargets {
    return (Get-MdnsEntries | ForEach-Object { $_[1] }) |
        Sort-Object -Unique
}

function Get-PhoneIps([string]$Serial) {
    $out = adb -s $Serial shell ip -o -4 addr show scope global 2>$null
    $wlan = @(); $other = @()
    foreach ($line in $out) {
        if ($line -match 'rmnet|ccmni|tun') { continue }
        if ($line -match 'inet\s+(\d+\.\d+\.\d+\.\d+)/') {
            $ip = $Matches[1]
            if ($wlan -notcontains $ip -and $other -notcontains $ip) {
                if ($line -match 'wlan') { $wlan += $ip } else { $other += $ip }
            }
        }
    }
    return ($wlan + $other)
}

function Test-TargetConnected([string]$Target) {
    $hit = Get-DeviceList | Where-Object {
        $_.Serial -eq $Target -and $_.State -eq 'device' }
    return [bool]$hit
}

function Get-TargetSerial([string]$Target) {
    $out = adb -s $Target shell getprop ro.serialno 2>$null
    return ("$out").Trim().ToUpper()
}

function Get-DeviceSdk([string]$Target) {
    $out = adb -s $Target shell getprop ro.build.version.sdk 2>$null
    $digits = ("$out") -replace '\D', ''
    if ($digits) { return [int]$digits }
    return 0
}

function Test-WirelessDebugging([string]$Target) {
    $out = adb -s $Target shell settings get global adb_wifi_enabled 2>$null
    return (("$out").Trim() -eq '1')
}

function Enable-WirelessDebugging([string]$Target) {
    # The adb shell user holds WRITE_SECURE_SETTINGS, so this also restores a
    # toggle that an earlier adbd restart switched off.
    $null = adb -s $Target shell settings put global adb_wifi_enabled 1 2>$null
}

function Get-MdnsTargetForSerial([string]$Serial) {
    if (-not $Serial) { return '' }
    $key = $Serial.ToUpper()
    foreach ($m in (Get-MdnsEntries)) {
        if ($m[0] -eq $key) { return $m[1] }
    }
    return ''
}

function Wait-MdnsTarget([string]$Serial, [int]$Seconds = 20) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $hit = Get-MdnsTargetForSerial $Serial
        if ($hit) { return $hit }
        Start-Sleep -Seconds 2
    }
    return ''
}

function Repair-Transport([string]$Target) {
    # Host side only: 'adb usb' / 'adb tcpip' would restart adbd on the phone
    # and drop its wireless-debugging session.
    $null = adb disconnect $Target 2>&1
    $null = adb reconnect offline 2>&1
}

function Connect-Target([string]$Target, [int]$Attempts = 3,
                        [string]$ExpectSerial = '') {
    $want = $ExpectSerial.ToUpper()
    for ($i = 1; $i -le $Attempts; $i++) {
        Write-Log 'INFO' "Attempt $i/$Attempts -> $Target"
        $null = adb connect $Target 2>&1
        Start-Sleep -Seconds 1
        if (Test-TargetConnected $Target) {
            $got = Get-TargetSerial $Target
            if ($want -and $got -and $want -ne $got) {
                # A different phone inherited this address; do not adopt it.
                $null = adb disconnect $Target 2>&1
                Write-Log 'ERR' "$Target belongs to a different device ($got)"
                return $false
            }
            Write-Log 'OK' "Connected and verified: $Target"
            return $true
        }
        Repair-Transport $Target
    }
    return $false
}

function Resolve-UsbTarget([string]$Target) {
    # A wireless target with the cable also plugged in mirrors over USB
    # instead: same phone, steadier and faster link.
    if ($Target -notmatch ':') { return $Target }
    $hw = (adb -s $Target shell getprop ro.serialno 2>$null | Out-String).Trim()
    if (-not $hw) { return $Target }
    foreach ($d in (Get-DeviceList | Where-Object { $_.Usb -and $_.State -eq 'device' })) {
        $u = (adb -s $d.Serial shell getprop ro.serialno 2>$null | Out-String).Trim()
        if ($u -eq $hw) { return $d.Serial }
    }
    return $Target
}

# --- Dual transport: one phone, USB and wireless links at once -------------
# The wireless link is never dropped while the cable is up; video goes over
# the link -Transport picks (auto = USB first), the other stays connected.
function Test-NetTransport([string]$Target) {
    return ($Target -match ':' -or $Target -match '_adb-tls-')
}

function Select-Transport([string]$Mode, [string]$Usb, [string]$Wifi) {
    # Pure decision. A forced usb|wifi never falls back silently.
    switch ($Mode) {
        'usb'  { if ($Usb) { return $Usb }; return $null }
        'wifi' { if ($Wifi) { return $Wifi }; return $null }
        default {
            if ($Usb) { return $Usb }
            if ($Wifi) { return $Wifi }
            return $null
        }
    }
}

function Get-DeviceLinks([string]$Target) {
    # Both links of one phone answer with the same ro.serialno; only links
    # in state "device" count (no unplugged cable, no stale offline link).
    $ready = @(Get-DeviceList | Where-Object { $_.State -eq 'device' })
    $links = [pscustomobject]@{ Usb = $null; Wifi = $null }
    if ($ready | Where-Object { $_.Serial -ceq $Target }) {
        if (Test-NetTransport $Target) { $links.Wifi = $Target }
        else { $links.Usb = $Target }
    }
    $hw = (adb -s $Target shell getprop ro.serialno 2>$null | Out-String).Trim()
    if (-not $hw) { return $links }
    foreach ($d in $ready) {
        if ($d.Serial -ceq $Target) { continue }
        $net = Test-NetTransport $d.Serial
        if ($net -and $links.Wifi) { continue }
        if (-not $net -and $links.Usb) { continue }
        $s = (adb -s $d.Serial shell getprop ro.serialno 2>$null | Out-String).Trim()
        if ($s -ne $hw) { continue }
        if ($net) { $links.Wifi = $d.Serial } else { $links.Usb = $d.Serial }
    }
    return $links
}

function Resolve-VideoTarget([string]$Target) {
    # -> @{ Pick; Usb; Wifi } or $null when a forced transport is missing.
    $l = Get-DeviceLinks $Target
    $pick = Select-Transport $Transport $l.Usb $l.Wifi
    if (-not $pick) {
        if ($Transport -ne 'auto') {
            Write-Log 'ERR' ("Forced transport '$Transport' is not available " +
                             "for $Target - check the cable or the wireless link.")
            return $null
        }
        $pick = $Target
    }
    if ($l.Usb -and $pick -eq $l.Usb) {
        if ($l.Wifi) {
            Write-Log 'INFO' ("Video over USB ($pick) - wireless link " +
                              "$($l.Wifi) stays connected as the fallback.")
        } else { Write-Log 'INFO' "Video over USB ($pick)." }
    } else { Write-Log 'INFO' "Video over the wireless link ($pick)." }
    return [pscustomobject]@{ Pick = $pick; Usb = $l.Usb; Wifi = $l.Wifi }
}

function Get-PhoneSessions([object]$Links, [string[]]$Kinds) {
    # Sessions of one PHYSICAL phone (any of its names), by kind:
    # desktop (--new-display), input (--no-video) or mirror. The value
    # after -s is compared exactly, never as a substring.
    $names = @(@($Links.Pick, $Links.Usb, $Links.Wifi) | Where-Object { $_ })
    $out = @()
    foreach ($row in (Get-ScrcpySessions '')) {
        $tok = @($row -split '\s+' | ForEach-Object { $_.Trim('"') })
        $hit = $false
        for ($i = 0; $i -lt $tok.Count - 1; $i++) {
            if ($tok[$i] -ceq '-s' -and $names -ccontains $tok[$i + 1]) {
                $hit = $true; break
            }
        }
        if (-not $hit) { continue }
        $kind = 'mirror'
        if ($tok | Where-Object { $_ -match '^--new-display(=|$)' }) {
            $kind = 'desktop'
        } elseif ($tok -ccontains '--no-video') { $kind = 'input' }
        if ($Kinds -contains $kind) { $out += $row }
    }
    return $out
}

function Test-ScrcpyAtLeast([int]$Major, [int]$Minor) {
    $v = (scrcpy --version 2>$null | Select-Object -First 1)
    if ($v -match 'scrcpy\s+(\d+)\.(\d+)') {
        $maj = [int]$Matches[1]; $min = [int]$Matches[2]
        return (($maj -gt $Major) -or ($maj -eq $Major -and $min -ge $Minor))
    }
    return $true
}

function Get-DisplaySpec([string]$Size, [int]$Dpi) {
    # scrcpy does not validate this itself: 320-7680 px, 72-640 dpi.
    if ($Size -notmatch '^(\d{3,5})x(\d{3,5})$') { return $null }
    $w = [int]$Matches[1]; $h = [int]$Matches[2]
    if ($w -lt 320 -or $w -gt 7680 -or $h -lt 320 -or $h -gt 7680) { return $null }
    if ($Dpi -lt 72 -or $Dpi -gt 640) { return $null }
    return "${w}x${h}/$Dpi"
}

function Get-ScrcpyDisplayIds([string]$Target) {
    $out = adb -s $Target shell cmd display get-displays 2>$null
    $ids = @()
    foreach ($line in $out) {
        if ($line -match '^\s*Display id (\d+): DisplayInfo\{"scrcpy"') {
            $ids += [int]$Matches[1]
        }
    }
    return $ids
}

function Complete-Desktop([string]$Target, [int[]]$Before,
                          [System.Diagnostics.Process]$Proc) {
    # Wait for the new display; report when scrcpy gave up. Samsung starts
    # DeX on it, but in fullscreen windowing mode - freeform (5) makes apps
    # open as resizable windows like DeX on a monitor. Runtime state of this
    # display only, no phone setting is changed.
    $id = $null
    for ($i = 0; $i -lt 24; $i++) {
        $new = @(Get-ScrcpyDisplayIds $Target | Where-Object { $Before -notcontains $_ })
        if ($new.Count -gt 0) { $id = ($new | Measure-Object -Maximum).Maximum; break }
        if ($Proc -and $Proc.HasExited) { break }
        Start-Sleep -Milliseconds 500
    }
    if ($null -eq $id) {
        Write-Log 'ERR' ('The virtual display did not appear - run scrcpy ' +
                         "-s $Target --new-display in a console to see why.")
        return
    }
    if (-not $DexProfile) { return }
    adb -s $Target shell cmd window set-display-windowing-mode -d $id 5 | Out-Null
    $mode = (adb -s $Target shell cmd window get-display-windowing-mode -d $id 2>$null | Out-String)
    if ($mode -match 'freeform') {
        Write-Log 'OK' "DeX ready: apps open in resizable windows (display $id)."
    } else {
        Write-Log 'WARN' "Window mode could not be set for display $id - apps open full screen."
    }
    # One UI 9 starts DeX on any virtual display; older One UI leaves it black
    for ($i = 0; $i -lt 6; $i++) {
        $on = $false
        foreach ($line in (adb -s $Target shell dumpsys activity activities 2>$null)) {
            if ($line -match '^Display #(\d+)') { $on = ([int]$Matches[1] -eq $id) }
            elseif ($on -and $line -match 'dexservice') { return }
        }
        Start-Sleep -Milliseconds 500
    }
    Write-Log 'WARN' ("No DeX on this display: this phone's One UI does not " +
                      'start DeX on virtual displays. Start apps with --start-app.')
}

function Invoke-Desktop([string[]]$Rest) {
    # Virtual display (scrcpy 3.0+ --new-display): a separate screen for
    # phones without Samsung DeX. The phone screen stays as it is.
    if (-not (Get-Command scrcpy -ErrorAction SilentlyContinue)) {
        Write-Log 'ERR' 'scrcpy not found.'; return
    }
    if (-not (Test-ScrcpyAtLeast 3 0)) {
        Write-Log 'ERR' 'The virtual display needs scrcpy 3.0 or newer.'; return
    }
    $want = $null; $sz = $Size; $dp = $Dpi
    foreach ($a in $Rest) {
        if (-not $a) { continue }
        if ($a -match '^(\d+x\d+)(/(\d+))?$') {
            $sz = $Matches[1]
            if ($Matches[3]) { $dp = [int]$Matches[3] }
        } else { $want = $a }
    }
    $spec = Get-DisplaySpec $sz $dp
    if (-not $spec) {
        Write-Log 'ERR' ("Invalid display size '$sz/$dp' - use WxH within " +
                         "320-7680 and a DPI of 72-640, e.g. 1920x1080/160"); return
    }
    if (-not $want) { $want = Resolve-InputTarget $null }
    if (-not $want) {
        Write-Log 'ERR' 'Name a device or keep exactly one connected.'; return
    }
    $links = Resolve-VideoTarget $want
    if (-not $links) { return }
    if ((Get-PhoneSessions $links @('desktop')).Count -gt 0) {
        Write-Log 'INFO' "A virtual display is already open for $($links.Pick)."
        return
    }
    # Samsung DeX takes over a virtual display by itself (verified on One
    # UI 9). Right click reaches the phone (context menus), Shift+right
    # click stays BACK; apps go back to the phone when the window closes
    # (3.1+); the on-screen keyboard opens on the desktop (3.2+).
    $dex = @()
    if ($DexProfile) {
        $dex += '--mouse-bind=++++:bhsn'
        if (Test-ScrcpyAtLeast 3 1) { $dex += '--no-vd-destroy-content' }
        if (Test-ScrcpyAtLeast 3 2) { $dex += '--display-ime-policy=local' }
    }
    Write-Log 'INFO' "Virtual display $spec on $($links.Pick)"
    if ($DexProfile) {
        Write-Log 'INFO' ('On Samsung phones DeX takes over by itself: right ' +
            'click = context menu, Shift+right click = Back.')
    }
    $title = '"AWM desktop (' + $links.Pick + ')"'
    $before = @(Get-ScrcpyDisplayIds $links.Pick)
    $proc = Start-Process -FilePath 'scrcpy' -PassThru -ArgumentList (
        @('-s', $links.Pick, '--window-title', $title) +
        (Get-LowLatencyArgs $links.Pick) + (Get-HidArgs $links.Pick) +
        $dex + @("--new-display=$spec"))
    Complete-Desktop $links.Pick $before $proc
}

function Show-Links {
    $seen = @{}
    foreach ($d in (Get-DeviceList | Where-Object { $_.State -eq 'device' })) {
        $hw = (adb -s $d.Serial shell getprop ro.serialno 2>$null | Out-String).Trim()
        if ($hw -and $seen.ContainsKey($hw)) { continue }
        if ($hw) { $seen[$hw] = $true }
        $l = Get-DeviceLinks $d.Serial
        $pick = Select-Transport $Transport $l.Usb $l.Wifi
        $u = if ($l.Usb) { $l.Usb } else { '-' }
        $w = if ($l.Wifi) { $l.Wifi } else { '-' }
        $p = if ($pick) { $pick } else { '-' }
        Write-Log 'INFO' "$($d.Model)  |  USB: $u  |  Wi-Fi: $w  ->  video: $p ($Transport)"
    }
}

function Get-LowLatencyArgs([string]$Target) {
    # 120 Hz feed overruns the CPU and the mirror drifts; 60 fps plus a
    # trimmed audio buffer and bitrate headroom keeps it real-time.
    if (-not $LowLatency) { return @() }
    $rate = if ($Target -match ':') { '--video-bit-rate=12M' }
            else { '--video-bit-rate=24M' }
    return @('--max-fps=60', '--audio-buffer=20', $rate)
}

function Test-ScrcpyHidSupport {
    $v = (scrcpy --version 2>$null | Select-Object -First 1)
    if (-not $v) { return $true }
    if ($v -match 'scrcpy\s+(\d+)\.(\d+)') {
        $maj = [int]$Matches[1]; $min = [int]$Matches[2]
        return (($maj -gt 2) -or ($maj -eq 2 -and $min -ge 4))
    }
    return $true
}

function Get-HidArgs([string]$Target) {
    # UHID: a real USB keyboard on the phone, exactly like OTG. The mouse
    # is left untouched on purpose: scrcpy's default keeps the pointer
    # free on the computer (never captured) and a click inside the mirror
    # window works like a touch.
    if (-not $HidMode) { return @() }
    if (-not (Test-ScrcpyHidSupport)) {
        Write-Log 'WARN' 'scrcpy 2.4+ is required for a UHID keyboard.'
        return @()
    }
    return @('--keyboard=uhid')
}

function Invoke-Scrcpy([string]$Target, [string]$Label) {
    if ($NoScrcpy) { return }
    if (-not (Get-Command scrcpy -ErrorAction SilentlyContinue)) { return }
    $links = Resolve-VideoTarget $Target
    if (-not $links) { return }
    $Target = $links.Pick
    if ((Get-PhoneSessions $links @('mirror', 'input')).Count -gt 0) {
        Write-Log 'INFO' "scrcpy already running for $Target"; return
    }
    Write-Log 'INFO' "Launching scrcpy..."
    Start-Process -FilePath 'scrcpy' `
        -ArgumentList (@("-s", $Target) + (Get-LowLatencyArgs $Target) + `
            (Get-HidArgs $Target)) |
        Out-Null
}

function Invoke-ScreenOff([string]$Target) {
    if (-not (Get-Command scrcpy -ErrorAction SilentlyContinue)) {
        Write-Log 'ERR' 'scrcpy not found.'; return
    }
    $links = Resolve-VideoTarget $Target
    if (-not $links) { return }
    $Target = $links.Pick
    $match = @(Get-PhoneSessions $links @('mirror'))
    if ($match.Count -gt 0 -and
        ($match | Where-Object { $_ -cmatch '(^|\s)-S(\s|$)|--turn-screen-off' })) {
        Write-Log 'INFO' "Screen already off: $Target"; return
    }
    foreach ($m in $match) {
        $pidText = ($m -split '\s+', 2)[0]
        if ($pidText -match '^\d+$') {
            Stop-Process -Id ([int]$pidText) -Force
        }
    }
    if ($match.Count -gt 0) { Start-Sleep 1 }
    Write-Log 'INFO' "Turning screen off for $Target (laptop only)..."
    Start-Process -FilePath 'scrcpy' `
        -ArgumentList (@("-s", $Target) + (Get-LowLatencyArgs $Target) + `
            (Get-HidArgs $Target) + `
            @("-S", "-w", "--power-off-on-close", "--disable-screensaver")) |
        Out-Null
}

function Invoke-ScreenOn([string]$Target) {
    & adb -s $Target shell input keyevent KEYCODE_WAKEUP | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Log 'ERR' "Could not turn screen on for $Target - check the connection."
        return
    }
    Start-Sleep 1
    & adb -s $Target shell input keyevent 82 | Out-Null
    Write-Log 'OK' "Screen on: $Target"
}

function Invoke-Screen([string]$Mode, [string]$What) {
    if (-not $What -or $What -eq 'all') {
        $targets = @(Get-DeviceList | Where-Object { $_.State -eq 'device' } |
            ForEach-Object { $_.Serial })
        if ($targets.Count -eq 0) {
            Write-Log 'WARN' 'No wireless connections right now.'; return
        }
    } else {
        $targets = @($What)
    }
    foreach ($t in $targets) {
        if ($Mode -eq 'off') { Invoke-ScreenOff $t } else { Invoke-ScreenOn $t }
    }
}

function Get-ScrcpySessions([string]$Pattern) {
    # "$pid $commandline" rows for scrcpy.exe, optionally regex-filtered.
    $rows = @(Get-CimInstance Win32_Process -Filter "Name='scrcpy.exe'" |
        ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" })
    if ($Pattern) {
        return @($rows | Where-Object { $_ -cmatch $Pattern })
    }
    return $rows
}

function Stop-ScrcpySessions([object[]]$Rows) {
    foreach ($m in $Rows) {
        $pidText = ($m -split '\s+', 2)[0]
        if ($pidText -match '^\d+$') {
            Stop-Process -Id ([int]$pidText) -Force
        }
    }
}

function Resolve-InputTarget([string]$What) {
    if ($What -and $What -ne 'auto' -and $What -ne 'all') { return $What }
    $devices = @(Get-DeviceList | Where-Object { $_.State -eq 'device' })
    $wireless = @($devices | Where-Object { -not $_.Usb -and $_.Serial -match ':' })
    if ($wireless.Count -eq 1) { return $wireless[0].Serial }
    $usb = @($devices | Where-Object { $_.Usb })
    if ($usb.Count -eq 1) { return $usb[0].Serial }
    return $null
}

function Invoke-Input([string]$What) {
    # Toggle input-only mode: PC mouse/keyboard as real HID devices on the
    # phone, no mirroring. UHID over adb (wireless included), or --otg over
    # the USB cable when -Otg is given.
    if (-not (Get-Command scrcpy -ErrorAction SilentlyContinue)) {
        Write-Log 'ERR' 'scrcpy not found.'; return
    }
    if ($Otg) {
        $otg = Get-ScrcpySessions '--otg'
        if ($otg.Count -gt 0) {
            Stop-ScrcpySessions $otg
            Write-Log 'OK' 'OTG mode closed.'
            return
        }
        $argv = @('--otg')
        if ($What) { $argv += @('-s', $What) }
        $who = if ($What) { $What } else { 'auto' }
        Write-Log 'INFO' "OTG mode over USB: real keyboard and mouse device ($who)"
        Start-Process -FilePath 'scrcpy' -ArgumentList $argv | Out-Null
        return
    }
    $nv = [regex]::Escape('--no-video')
    if ($What) {
        $What = Resolve-UsbTarget $What
        $running = @(Get-ScrcpySessions $nv |
            Where-Object { $_ -cmatch [regex]::Escape("-s $What") })
        if ($running.Count -gt 0) {
            Stop-ScrcpySessions $running
            Write-Log 'OK' 'Control is back on the computer - input mode closed.'
            return
        }
    } else {
        $running = @(Get-ScrcpySessions $nv)
        if ($running.Count -gt 0) {
            Stop-ScrcpySessions $running
            Write-Log 'OK' 'Control is back on the computer - input mode closed.'
            return
        }
        $What = Resolve-InputTarget $What
        if (-not $What) {
            Write-Log 'ERR' ('Name a device, keep exactly one connected, ' +
                             'or set ADBC_INPUT_TARGET.'); return
        }
        $What = Resolve-UsbTarget $What
    }
    if (-not (Test-ScrcpyHidSupport)) {
        Write-Log 'ERR' 'Input-only mode needs scrcpy 2.4 or newer.'; return
    }
    Write-Log 'INFO' "Input-only mode: mouse and keyboard on the phone, no screen ($What)"
    # the title keeps spaces, so it must reach scrcpy pre-quoted
    $title = '"AWM input (' + $What + ')"'
    Start-Process -FilePath 'scrcpy' -ArgumentList (@(
        '-s', $What, '--no-video', '--no-audio', '--keyboard=uhid',
        '--mouse=uhid', '--window-width=320', '--window-height=120',
        '--always-on-top', '--window-title', $title)) |
        Out-Null
}

function Invoke-ConnectUsb {
    $usb = Get-DeviceList | Where-Object { $_.Usb -and $_.State -eq 'device' }
    if (-not $usb) {
        Write-Log 'WARN' 'No USB devices detected (or authorization denied).'
        return
    }
    foreach ($d in $usb) {
        Write-Host "`nDevice: $($d.Serial) [$($d.Model)]"
        $ident = Get-TargetSerial $d.Serial
        if (-not $ident) { $ident = $d.Serial.ToUpper() }
        $sdk = Get-DeviceSdk $d.Serial
        $done = $false

        # Preferred path on Android 11+: connect to the wireless-debugging
        # service the phone already advertises. No adbd restart, so the
        # Wireless-debugging toggle stays on.
        if ($sdk -ge 30) {
            $target = Get-MdnsTargetForSerial $ident
            if (-not $target) {
                if (-not (Test-WirelessDebugging $d.Serial)) {
                    Write-Log 'INFO' 'Turning wireless debugging on over the cable...'
                    Enable-WirelessDebugging $d.Serial
                }
                Write-Log 'INFO' 'Waiting for the wireless-debugging mDNS advert...'
                $target = Wait-MdnsTarget $ident 20
            }
            if ($target -and (Connect-Target $target $Retries $ident)) {
                $parts = $target -split ':'
                Add-CacheEntry $ident $parts[0] ([int]$parts[1]) $d.Model
                Resume-Device $ident
                Invoke-Scrcpy $target $d.Model
                Write-Log 'OK' 'You can unplug the USB cable now.'
                $done = $true
            }
        }

        if (-not $done) {
            # Fallback. This restarts adbd, which is what switches the
            # Android 11+ wireless-debugging toggle off, so it is restored
            # afterwards when the user had it on.
            $wifiWasOn = Test-WirelessDebugging $d.Serial
            Write-Log 'WARN' 'No wireless debugging available - falling back to tcpip.'
            $null = adb -s $d.Serial tcpip $Port 2>&1
            Start-Sleep -Seconds 3
            foreach ($ip in (Get-PhoneIps $d.Serial)) {
                $target = "$ip`:$Port"
                if (Connect-Target $target $Retries $ident) {
                    Add-CacheEntry $ident $ip $Port $d.Model
                    Resume-Device $ident
                    Invoke-Scrcpy $target $d.Model
                    Write-Log 'OK' 'You can unplug the USB cable now.'
                    $done = $true
                    break
                }
            }
            if ($wifiWasOn) {
                Enable-WirelessDebugging $d.Serial
                Write-Log 'INFO' 'Wireless debugging toggle switched back on.'
            }
        }

        if (-not $done) { Write-Log 'ERR' "All attempts failed for $($d.Model)" }
    }
}

function Get-KnownDevices {
    # One entry per device: @(serial, target, label). A fresh mDNS advert wins
    # over the saved port, since Android rotates the wireless-debugging port
    # on every reboot and Wi-Fi toggle. Merging on the serial here is what
    # keeps the same phone from being visited twice in one pass.
    $seen = @{}
    $rows = @()
    foreach ($m in (Get-MdnsEntries)) {
        $key = $m[0]
        if ($key -and -not $seen.ContainsKey($key)) {
            $seen[$key] = $true
            $rows += , @($key, $m[1], 'mDNS')
        }
    }
    foreach ($entry in (Get-CachedTargets)) {
        $key = $entry[2]
        if (-not $key) { $key = $entry[0] }
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        $rows += , @($entry[2], $entry[0], $entry[1])
    }
    return $rows
}

function Invoke-Reconnect {
    [CmdletBinding()]
    param([switch]$Auto)

    $rows = @(Get-KnownDevices)
    if ($rows.Count -eq 0) {
        Write-Log 'WARN' 'No saved devices. Plug a device via USB and run once.'
        return
    }
    $suspended = @(Get-Suspended)
    foreach ($entry in $rows) {
        $serial = $entry[0]
        $target = $entry[1]
        $label = $entry[2]
        if ($Auto -and $serial -and $suspended -contains $serial.ToUpper()) {
            continue
        }
        if ((Test-TargetConnected $target)) {
            Write-Log 'OK' "Already connected: $target [$label]"
            Resume-Device $serial
            continue
        }
        $candidates = @()
        $fresh = Get-MdnsTargetForSerial $serial
        foreach ($c in @($fresh, $target)) {
            if ($c -and $candidates -notcontains $c) { $candidates += $c }
        }
        $done = $false
        foreach ($c in $candidates) {
            Write-Log 'INFO' "Reconnecting: $c ($label)"
            if (Connect-Target $c $Retries $serial) {
                $parts = $c -split ':'
                Add-CacheEntry $serial $parts[0] ([int]$parts[1]) $label
                Resume-Device $serial
                Invoke-Scrcpy $c $label
                $done = $true
                break
            }
        }
        if (-not $done) { Write-Log 'ERR' "Failed: $target" }
    }
}

function Get-WirelessLinks([string]$Serial, [string]$Extra = '') {
    # Every live wireless link of one phone, like bash drop_links: an
    # adb-<SERIAL>-* mDNS transport name, or an ip:port link whose
    # ro.serialno is the same phone. Dropping only the link named in the
    # menu left the phone connected when it had two.
    $want = ("$Serial").Trim().ToUpper()
    $links = @()
    if ($Extra) { $links += $Extra }
    if (-not $want) { return $links }
    foreach ($d in (Get-DeviceList)) {
        if ($d.State -ne 'device') { continue }
        if (-not (Test-NetTransport $d.Serial)) { continue }
        $nameHit = $d.Serial.ToUpper().StartsWith("ADB-${want}-")
        $serialHit = ((Get-TargetSerial $d.Serial) -eq $want)
        if (($nameHit -or $serialHit) -and ($links -notcontains $d.Serial)) {
            $links += $d.Serial
        }
    }
    return $links
}

function Invoke-KeepPausedOff {
    # adb re-attaches a paired phone by itself after a Wi-Fi rejoin or a
    # reboot; a phone the user disconnected stays off until they reconnect.
    foreach ($serial in (Get-Suspended)) {
        if (-not $serial) { continue }
        foreach ($t in (Get-WirelessLinks $serial)) {
            if (-not $t) { continue }
            $null = adb disconnect $t 2>&1
            Write-Log 'INFO' "Kept paused $serial off ($t)"
        }
    }
}

function Invoke-WatchLoop {
    Write-Log 'INFO' "Watching every ${WatchInterval}s (Ctrl+C to stop)..."
    while ($true) {
        Invoke-KeepPausedOff
        Invoke-Reconnect -Auto
        Start-Sleep -Seconds $WatchInterval
    }
}

function Invoke-Disconnect([string]$What = 'all') {
    # Host side only: the phone keeps its Wireless-debugging toggle as-is.
    if ($What -eq 'all') {
        foreach ($d in (Get-DeviceList)) {
            if ($d.State -eq 'device' -and -not $d.Usb) {
                Suspend-Device (Get-TargetSerial $d.Serial)
            }
        }
        $null = adb disconnect 2>&1
        Write-Log 'OK' 'Disconnected: all (stays off until you reconnect)'
        return
    }
    $serial = Get-TargetSerial $What
    if ((-not $serial) -and ($What -match '^adb-([A-Za-z0-9]+)-')) {
        $serial = $Matches[1].ToUpper()
    }
    if ($serial) {
        Suspend-Device $serial
        foreach ($t in (Get-WirelessLinks $serial $What)) {
            if ($t) { $null = adb disconnect $t 2>&1 }
        }
    } else {
        $null = adb disconnect $What 2>&1
    }
    Write-Log 'OK' "Disconnected: $What (stays off until you reconnect)"
}

function Show-List {
    Write-Host "`n=== Connected devices ==="
    adb devices -l 2>$null | Select-Object -Skip 1 | ForEach-Object {
        if (-not [string]::IsNullOrWhiteSpace($_)) { Write-Host "   $_" }
    }
}

function Invoke-Pair([string]$Target, [string]$Code) {
    if (-not $Target) {
        Write-Log 'INFO' 'Scanning for pairing services (mDNS)...'
        $out = adb mdns services 2>$null
        foreach ($line in $out) {
            if ($line -match '_adb-tls-pairing' -and
                $line -match '(\S+:\d+)\s*$') { $Target = $Matches[1]; break }
        }
        if (-not $Target) {
            Write-Log 'ERR' 'No pairing service found. Open the pairing dialog on the phone.'
            return
        }
        Write-Log 'OK' "Found: $Target"
    }
    if (-not $Code) { $Code = Read-Host 'Enter the 6-digit pairing code' }
    if ($Code -notmatch '^\d{6}$') {
        Write-Log 'ERR' 'The pairing code must be exactly 6 digits.'
        return
    }
    $null = adb pair $Target $Code 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Log 'ERR' 'Pairing failed. Check the code and keep the dialog open.'
        return
    }
    Write-Log 'OK' "Paired with $Target"
    # The connect service uses a different port than pairing and is published
    # a moment later, so wait for the advert instead of racing it.
    Write-Log 'INFO' 'Waiting for the wireless-debugging mDNS advert...'
    $conn = ''
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline -and -not $conn) {
        $conn = Get-MdnsTargets | Select-Object -First 1
        if (-not $conn) { Start-Sleep -Seconds 2 }
    }
    if (-not $conn) {
        Write-Log 'ERR' 'Paired, but the phone never advertised a connect service.'
        return
    }
    if (Connect-Target $conn $Retries) {
        $serial = Get-TargetSerial $conn
        $model = (Get-DeviceList | Where-Object { $_.Serial -eq $conn } |
            Select-Object -First 1).Model
        if (-not $model) { $model = $serial }
        $parts = $conn -split ':'
        if ($serial) {
            Add-CacheEntry $serial $parts[0] ([int]$parts[1]) $model
        }
        Invoke-Scrcpy $conn $model
    }
}

function Invoke-Doctor {
    Write-Host "`n=== Environment diagnostics ==="
    $tools = 'adb', 'scrcpy', 'python'
    foreach ($t in $tools) {
        $cmd = Get-Command $t -ErrorAction SilentlyContinue
        if ($cmd) { Write-Log 'OK' "$t -> $($cmd.Source)" }
        else { Write-Log 'WARN' "$t -> missing" }
    }
    $ver = adb version 2>$null | Select-Object -First 1
    Write-Log 'INFO' "$ver"
    $mdns = (adb mdns check 2>$null | Out-String).Trim()
    Write-Log 'INFO' "mDNS : $mdns"
    if ($mdns -notmatch 'mdns daemon version') {
        Write-Log 'WARN' ('Without mDNS there is no auto-discovery or QR ' +
                          'pairing, and the tool must fall back to tcpip.')
    }
    Write-Log 'INFO' "Cache: $script:CacheFile ($(@(Get-CachedTargets).Count) rows)"
    Write-Log 'INFO' "Known: $(@(Get-KnownDevices).Count) unique devices"
    Write-Log 'INFO' "Log  : $script:LogFile"
    Show-List
}

function Show-Help {
    Write-Host @"
ADB Wireless Manager v15.3.2 (Windows)

Usage: .\scripts\adbconnect.ps1 [command] [-Port N] [-Retries N] [-NoScrcpy]
       [-LowLatency:$false] [-HidMode] [-Otg] [-Transport auto|usb|wifi]
       [-Size WxH] [-Dpi N]

Commands:
  connect      (default) take USB-attached devices wireless and verify
  reconnect|r  reconnect known devices without a cable (mDNS + cache)
  list|l       show current adb devices
  disconnect   drop wireless links on this machine
  pair         Android 11+ wireless pairing (mDNS discovery)
  watch        keep known devices connected (healing loop)
  screen-off [t|all] mirror with the physical screen off (laptop only)
  screen-on [t|all]  wake the physical screen, mirroring continues
  input [t] [-Otg]   mouse+keyboard only on the phone, no screen (toggle)
  desktop|dex [t] [WxH[/DPI]]  virtual display (scrcpy 3.0+); Samsung
               phones run real DeX on it. -DexProfile:$false for plain
  links        each phone's USB and wireless links, and the video link
  doctor       environment diagnostics
  help         this screen

On Android 11 and newer, connect uses the phone's wireless-debugging service
discovered over mDNS. The classic 'adb tcpip' path is only used when that is
unavailable, because it restarts adbd and switches the phone's
Wireless-debugging toggle off.
"@
}

if (-not (Test-Adb)) {
    Write-Log 'ERR' 'adb not found. Install Android platform-tools first.'
    exit 1
}
New-Item -ItemType Directory -Force -Path $script:DataDir | Out-Null

switch ($Command) {
    'connect'    { Invoke-ConnectUsb; Show-List }
    'reconnect'  { Invoke-Reconnect; Show-List }
    'r'          { Invoke-Reconnect; Show-List }
    'list'       { Show-List }
    'l'          { Show-List }
    'disconnect' { Invoke-Disconnect ($Args | Select-Object -First 1) }
    'screen-off' { Invoke-Screen 'off' ($Args | Select-Object -First 1) }
    'screen-on'  { Invoke-Screen 'on' ($Args | Select-Object -First 1) }
    'input'      { Invoke-Input ($Args | Select-Object -First 1) }
    'desktop'    { Invoke-Desktop @($Args) }
    'dex'        { Invoke-Desktop @($Args) }
    'links'      { Show-Links }
    'pair'       { Invoke-Pair ($Args | Select-Object -First 1)
                   ($Args | Select-Object -Skip 1 -First 1) }
    'watch'      { Invoke-WatchLoop }
    'doctor'     { Invoke-Doctor }
    'help'       { Show-Help }
}
