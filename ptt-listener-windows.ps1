<#
.SYNOPSIS
    Windows push-to-talk listener for VoiceMode Local: WSL2 relay or native.

.DESCRIPTION
    Watches for the talk key: -TalkKey, else VOICEMODE_PTT_KEY, else Ctrl+Space
    (names as patches/hotkeys.py reads them: ctrl+space, ctrl+shift+f9, f9; an
    invalid one is Ctrl+Space and the log says why). The modifiers held must be
    exactly the key's: Ctrl+Shift+Space or Ctrl+Alt+Space (dictation's default)
    are not Ctrl+Space (2026-12-07). The rule is the same on every platform (Robert,
    2026-11-07): key down sends hold_start at once -- the reply is cut and the
    mic opens; key up after $TapMaxMs (800 ms) sends hold_release -- the
    recording is transcribed and answered; key up sooner sends short_press, a
    tap, which the control client turns into a full stop (back to text mode,
    the partial recording dropped).

    Two modes, chosen by -SenderExe:

    Relay mode (no -SenderExe; WSL2): forwards each action to the WSL-side
    relay (patches/ptt_relay.py), which hands them to voice-mode's control
    socket. Each connection starts with "token <hex>", the shared secret the
    relay writes to ~/.voicemode/ptt-relay.token in WSL; this script reads it
    over the WSL share (-TokenPath). The relay closes a connection without it.

    Native mode (-SenderExe; voice-mode runs on Windows, no WSL): hands each
    action to a sender process, `python -m voice_mode.ptt_control_client
    --stdin`, one line in and one outcome line back. The sender is started
    and warmed (a `warm` line loads its modules) when this script starts, so
    the first press is as fast as later ones. It maps each action (hold_start,
    hold_end, a tap is stop), names the
    control pipe from the same settings voice-mode reads, checks the pipe's
    owner and server before writing (patches/control_transport.py), and writes
    the control channel's JSON line. This script never opens the pipe itself:
    a version that did, with the token checks beside the key polling, was
    quarantined by Windows Defender as malicious (2026-11-07). No pipe means
    no voice turn is running: the key does nothing, and that is logged once.
    scripts/windows/voicemode_native.py starts it in this mode.

    Why PowerShell rather than the Python companion: a WSL terminal is a
    *Windows* window, so an X11 listener inside the guest never sees the key.
    Capture has to happen on the Windows side -- and PowerShell is already on
    every Windows box, where Python may not be.

    Why polling rather than a low-level keyboard hook: a hook needs a message
    pump and marshals every keystroke in the system through this process. A
    ~50ms poll of GetAsyncKeyState is far less invasive, sees only the keys it
    asks about (the talk key, Ctrl, Alt, Shift and the Windows keys), and is
    plenty responsive for hold-to-talk.

.PARAMETER Port
    The WSL relay's port. Default 8765 (VOICEMODE_PTT_PORT on the WSL side).

.PARAMETER RelayHost
    Where the relay listens. Default 127.0.0.1, which works when the relay is
    bound to 0.0.0.0 inside WSL and reached through localhostForwarding.

.PARAMETER TokenPath
    Relay mode: the relay's token file. Default: the WSL user's
    ~/.voicemode/ptt-relay.token, read over \\wsl.localhost. The relay creates
    it on its first start. Read once, at the first send that finds it.

.PARAMETER HoldThresholdMs
    No longer used (the hold starts on key-down since 2026-11-07); still
    accepted so an old shortcut that passes it keeps starting.

.PARAMETER SenderExe
    Native mode: the Python that runs the sender (the native runtime's).
    Cannot be combined with -Port or -RelayHost.

.PARAMETER SenderArgs
    Native mode: the sender's arguments, one Windows command line. Default
    "-m voice_mode.ptt_control_client --stdin".

.PARAMETER LogPath
    The log file. Default in relay mode: the WSL user's
    ~/.voicemode/logs/ptt-listener.log, as before. Native mode without it logs
    to the console only.

.PARAMETER SendAction
    Diagnosis and tests: send these actions (short_press, hold_start,
    hold_release, press; comma-separated or repeated) through the same send
    function the keys use, log each, then exit 0. Reads no keys.

.PARAMETER ReplayKeys
    Diagnosis and tests: key events as "<ms>:down" / "<ms>:up" (the talk key
    pressed and let go), or "<ms>:held:<keys>" (these keys are down from then on,
    e.g. "0:held:ctrl+shift+space,1200:held:"; empty = none), comma-separated,
    run through the same rule and the same key test the key loop uses and sent;
    each is logged as "replay <action> sent=...". Reads no keys.

.PARAMETER TalkKey
    The push-to-talk key, e.g. ctrl+space, ctrl+shift+f9 or f9. Default: the
    VOICEMODE_PTT_KEY environment variable, else VOICEMODE_PTT_KEY in -SettingsPath,
    else ctrl+space.

.PARAMETER SettingsPath
    A voicemode.env to read VOICEMODE_PTT_KEY from when neither -TalkKey nor the
    environment sets it. Relay mode default: ~/.voicemode/voicemode.env in WSL, the file
    the Pill reads (the Startup folder's voicemode-ptt.cmd passes no -TalkKey and the
    Windows environment does not carry WSL settings). Native mode: none (the launcher
    puts the setting in the environment).

.EXAMPLE
    .\ptt-listener-windows.ps1
    .\ptt-listener-windows.ps1 -RelayHost 172.24.32.135
    .\ptt-listener-windows.ps1 -SenderExe <runtime>\.venv\Scripts\python.exe -SendAction short_press

.NOTES
    Ctrl+C to stop. Nothing is installed and nothing persists.
#>
[CmdletBinding()]
param(
    [int]$Port = 8765,
    [string]$RelayHost = "127.0.0.1",
    [string]$TokenPath = "",
    [int]$HoldThresholdMs = 0,
    [string]$SenderExe = "",
    [string]$SenderArgs = "-m voice_mode.ptt_control_client --stdin",
    [string]$LogPath = "",
    [string[]]$SendAction = @(),
    [string]$ReplayKeys = "",
    [string]$TalkKey = $env:VOICEMODE_PTT_KEY,
    [string]$SettingsPath = "",
    # Foreground processes that count as "the voice window". FELIX passes '^github$'
    # (the Copilot app is github.exe). Default: terminals and VS Code.
    [string]$FocusPattern = 'WindowsTerminal|powershell|pwsh|wsl|conhost|cmd|alacritty|wezterm|Code'
)

# -- PSModulePath for Windows PowerShell 5.1 (begin)
# PowerShell 7 puts its own module folders first in PSModulePath, and a powershell.exe (5.1)
# started from a pwsh 7 terminal inherits them: 5.1 then loads 7's Microsoft.PowerShell.Utility
# and knows no Get-FileHash (a VM run from pwsh 7.7, 2026-12-04). Rebuilt here as 5.1 builds it
# at a clean start: the user's and Program Files' WindowsPowerShell\Modules, the User and Machine
# values, $PSHOME\Modules. Every module command then autoloads from 5.1's own folders, in this
# script and in the PowerShell it starts; importing named modules from $PSHOME instead would
# fix only the modules listed. Only .NET and the language run here, before the path is right.
# The same text in every .ps1 that runs on 5.1 (tests/test_ps1_module_path.py).
if ($PSVersionTable.PSEdition -ne 'Core') {
    $vmlModuleSeen = @{}
    $vmlModulePaths = @()
    $vmlModuleCandidates = @(
        [IO.Path]::Combine([Environment]::GetFolderPath('MyDocuments'), 'WindowsPowerShell\Modules'),
        [IO.Path]::Combine([string]$env:ProgramFiles, 'WindowsPowerShell\Modules')) +
        ([string][Environment]::GetEnvironmentVariable('PSModulePath', 'User')).Split(';') +
        ([string][Environment]::GetEnvironmentVariable('PSModulePath', 'Machine')).Split(';') +
        @([IO.Path]::Combine($PSHOME, 'Modules'))
    foreach ($vmlModulePath in $vmlModuleCandidates) {
        $vmlModuleKey = ([string]$vmlModulePath).Trim().TrimEnd('\').ToLowerInvariant()
        if ($vmlModuleKey -and -not $vmlModuleSeen.ContainsKey($vmlModuleKey)) {
            $vmlModuleSeen[$vmlModuleKey] = $true
            $vmlModulePaths += ([string]$vmlModulePath).Trim()
        }
    }
    $env:PSModulePath = [string]::Join(';', $vmlModulePaths)
}
# -- PSModulePath for Windows PowerShell 5.1 (end)

# A release sooner than this is a tap: a full stop, back to text mode. Later is a
# hold: the recording is transcribed. Robert's number (2026-11-07); a deliberate
# tap measured 0.66 s. The same value as patches/ptt_core.py TAP_MAX_S.
[int]$TapMaxMs = 800

$ErrorActionPreference = "Stop"

$Native = [bool]$SenderExe
if (($Native -and ($PSBoundParameters.ContainsKey("Port") -or $PSBoundParameters.ContainsKey("RelayHost") -or $PSBoundParameters.ContainsKey("TokenPath"))) -or
    (-not $Native -and $PSBoundParameters.ContainsKey("SenderArgs"))) {
    Write-Host "  -SenderExe (native) cannot be combined with -Port, -RelayHost or -TokenPath (the WSL relay), and -SenderArgs needs -SenderExe."
    exit 2
}

# Always log to a fixed file as well as the console. However this script gets
# launched -- Startup folder, Start-Process, a job, a plain window -- the log is
# readable from WSL, so a silent failure can never look identical to "no keys
# pressed" again.
# Native mode has no fixed file: the launcher passes -LogPath.
# Relay mode: the WSL home of the default distro, as a Windows path, asked once.
# Bounded: a stalled WSL must not hang the listener (stdout read asynchronously).
function Get-WslHome {
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "wsl.exe"
        $psi.Arguments = '-e sh -c "wslpath -w \"$HOME\""'
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.CreateNoWindow = $true
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8   # wslpath prints UTF-8
        $p = [System.Diagnostics.Process]::Start($psi)
        $out = $p.StandardOutput.ReadToEndAsync()
        if (-not $p.WaitForExit(10000)) { try { $p.Kill() } catch { }; return "" }
        if (-not $out.Wait(2000)) { return "" }   # a child still holding stdout
        $found = $out.Result.Trim()
        if ($p.ExitCode -eq 0 -and $found.StartsWith("\\")) { return $found }
    } catch { }
    return ""
}
$WslHome = ""
if (-not $Native -and (-not $LogPath -or -not $TokenPath -or
        (-not $SettingsPath -and -not ([string]$TalkKey).Trim()))) { $WslHome = Get-WslHome }
if ($LogPath) {
    $LogFile = $LogPath
} elseif ($Native -or -not $WslHome) {
    $LogFile = ""
} else {
    $LogFile = Join-Path $WslHome ".voicemode\logs\ptt-listener.log"
}
# The relay's shared secret (patches/ptt_relay.py writes it in WSL), in the same WSL
# home. Without it the relay refuses every action; -TokenPath names it explicitly.
if (-not $TokenPath -and $WslHome) {
    $TokenPath = Join-Path $WslHome ".voicemode\ptt-relay.token"
}
function Log {
    param([string]$Text, [string]$Colour = "Gray")
    $line = "{0}  {1}" -f (Get-Date -Format "HH:mm:ss.fff"), $Text
    Write-Host "  $line" -ForegroundColor $Colour
    if ($LogFile) { try { $line | Out-File -Append -FilePath $LogFile -Encoding utf8 } catch { } }
}

# -- the talk key (2026-12-07): read as patches/hotkeys.py reads it ---------------
# Names: ctrl, alt, shift, cmd (also control, option, command, win, super); one key:
# space, a-z, 0-9, f1-f24. A letter, digit or space needs ctrl, alt or cmd with it.
$TalkDefault = "ctrl+space"
$ModifierNames = @("ctrl", "alt", "shift", "cmd")
$ModifierVks = @{ ctrl = @(0x11); alt = @(0x12); shift = @(0x10); cmd = @(0x5B, 0x5C) }
$ModifierLabels = @{ ctrl = "Ctrl"; alt = "Alt"; shift = "Shift"; cmd = "Win" }
$KeySynonyms = @{ control = "ctrl"; option = "alt"; command = "cmd"; win = "cmd"; super = "cmd" }

function Get-KeyVk {
    param([string]$Name)
    if ($Name -ceq "space") { return 0x20 }
    if ($Name -cmatch '^[a-z0-9]$') { return [int][char]$Name.ToUpperInvariant() }
    if ($Name -cmatch '^f([1-9]|1[0-9]|2[0-4])$') { return 0x6F + [int]$Matches[1] }
    return $null
}

# The raw setting as quoted in a log line: at most 40 characters, "..." when cut (hotkeys._q).
function Get-Quoted {
    param([string]$Text)
    $t = $Text.Trim()
    if ($t.Length -le 40) { return $t }
    return $t.Substring(0, 40) + "..."
}

# The key as @{ Mods; Vk; Label }, or a throw with the reason (hotkeys.parse's words).
function ConvertTo-TalkKey {
    param([string]$Text)
    $whole = Get-Quoted $Text
    $mods = @()
    $key = $null
    foreach ($raw in $Text.Split([char]'+')) {
        $part = $raw.Trim().ToLowerInvariant()
        if (-not $part) { throw ("The shortcut '" + $whole + "' has an empty part. Write it like ctrl+alt+space.") }
        if ($KeySynonyms.ContainsKey($part)) { $part = $KeySynonyms[$part] }
        if ($ModifierNames -contains $part) {
            if ($mods -contains $part) { throw ("'" + $part + "' is named twice in '" + $whole + "'.") }
            $mods += $part
        } elseif ($null -ne (Get-KeyVk $part)) {
            if ($null -ne $key) {
                throw ("'" + $whole + "' names two keys, '" + $key + "' and '" + (Get-Quoted $part) + "'. Use one key and any modifiers.")
            }
            $key = $part
        } else {
            throw ("'" + (Get-Quoted $raw) + "' is not a key name. Use space, a-z, 0-9, f1-f24, or ctrl, alt, shift, cmd.")
        }
    }
    if ($null -eq $key) { throw ("'" + $whole + "' has no key, only modifiers. Add a key, such as space.") }
    $isF = $key -cmatch '^f\d+$'
    if (-not $isF -and -not (($mods -contains "ctrl") -or ($mods -contains "alt") -or ($mods -contains "cmd"))) {
        throw ("'" + $whole + "' needs ctrl, alt or cmd with '" + $key + "', or typing would start it. An F key may stand alone.")
    }
    $labels = @()
    foreach ($name in $ModifierNames) { if ($mods -contains $name) { $labels += $ModifierLabels[$name] } }
    if ($key -eq "space") { $labels += "Space" } else { $labels += $key.ToUpperInvariant() }
    return @{ Mods = $mods; Vk = (Get-KeyVk $key); Label = ($labels -join "+") }
}

# -TalkKey (VOICEMODE_PTT_KEY): unset is Ctrl+Space; invalid is Ctrl+Space, said once.
function Resolve-TalkKey {
    param([string]$Text)
    $default = ConvertTo-TalkKey $TalkDefault
    $word = ([string]$Text).Trim().Trim([char[]]@([char]34, [char]39)).Trim()
    if (-not $word) { return $default }
    try {
        return ConvertTo-TalkKey $word
    } catch {
        Log ("VOICEMODE_PTT_KEY: " + $_.Exception.Message.Trim().TrimEnd(".") + "; using " + $default.Label) "Yellow"
        return $default
    }
}

# The one key test, for the key loop and -ReplayKeys. $IsDown answers for one virtual key.
# Starting a press: the key, and exactly its modifiers. While held ($Held): the key and its
# modifiers still down; another modifier pressed meanwhile does not end the hold.
# The key seen down, not held, with any wrong modifier set (one too many, as Ctrl+Alt+Space,
# or one missing, as Alt+Space or Space alone) blocks it until the key goes up: letting go of
# Alt or pressing Ctrl afterwards is not a press of Ctrl+Space; a press needs a fresh key-down.
# This is the Linux and macOS listeners' rule.
$script:TalkBlocked = $false
function Test-TalkKeyDown {
    param([scriptblock]$IsDown, [bool]$Held)
    if (-not (& $IsDown $Talk.Vk)) { $script:TalkBlocked = $false; return $false }
    if ($script:TalkBlocked -and -not $Held) { return $false }
    $missing = $false
    $extra = $false
    foreach ($name in $ModifierNames) {
        $has = $false
        foreach ($vk in $ModifierVks[$name]) { if (& $IsDown $vk) { $has = $true; break } }
        $want = $Talk.Mods -contains $name
        if ($want -and -not $has) { $missing = $true }
        if ($has -and -not $want) { $extra = $true }
    }
    if ($Held) { return (-not $missing) }   # an extra modifier during a hold does not end it
    if ($missing -or $extra) { $script:TalkBlocked = $true; return $false }
    return $true
}

# voicemode.env as voice_pill_state._parse_env reads it: BOM, CRLF, comments and "export"
# allowed, surrounding quotes dropped, the last assignment wins. "" when absent or unreadable.
function Get-FileSetting {
    param([string]$Path, [string]$Name)
    if (-not $Path) { return "" }
    $value = ""
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return "" }
        foreach ($line in [System.IO.File]::ReadAllLines($Path, [System.Text.Encoding]::UTF8)) {
            $line = $line.Trim()
            if (-not $line -or $line.StartsWith("#") -or -not $line.Contains("=")) { continue }
            $at = $line.IndexOf("=")
            $key = $line.Substring(0, $at).Trim()
            if ($key.StartsWith("export ")) { $key = $key.Substring(7).Trim() }
            if ($key -cne $Name) { continue }
            $v = $line.Substring($at + 1).Trim()
            if ($v.Length -ge 2 -and $v[0] -eq $v[$v.Length - 1] -and ($v[0] -eq [char]34 -or $v[0] -eq [char]39)) {
                $v = $v.Substring(1, $v.Length - 2)
            }
            $value = $v
        }
    } catch { return "" }
    return $value
}

# Which voicemode.env holds the settings: -SettingsPath, else in relay mode the WSL one.
function Resolve-SettingsPath {
    if ($SettingsPath) { return $SettingsPath }
    if (-not $Native -and $WslHome) {
        $file = Join-Path $WslHome ".voicemode\voicemode.env"
        if (Test-Path -LiteralPath $file -PathType Leaf) { return $file }
        return (Join-Path $WslHome ".voicemode\.voicemode.env")   # upstream's old name
    }
    return ""
}

if (-not ([string]$TalkKey).Trim()) { $TalkKey = Get-FileSetting (Resolve-SettingsPath) "VOICEMODE_PTT_KEY" }
$Talk = Resolve-TalkKey $TalkKey
Log ("talk key " + $Talk.Label) "DarkGray"

Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class VmlKey {
    [DllImport("user32.dll")] public static extern short GetAsyncKeyState(int vKey);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr hWnd);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr hWnd, System.Text.StringBuilder s, int n);
    [DllImport("user32.dll")] public static extern int GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    public static uint ForegroundPid() { uint pid; GetWindowThreadProcessId(GetForegroundWindow(), out pid); return pid; }
    public static bool Down(int vKey) { return (GetAsyncKeyState(vKey) & 0x8000) != 0; }
    public static string ForegroundTitle() {
        IntPtr h = GetForegroundWindow();
        int len = GetWindowTextLength(h);
        if (len <= 0) return "";
        var sb = new System.Text.StringBuilder(len + 1);
        GetWindowText(h, sb, sb.Capacity);
        return sb.ToString();
    }
}
"@

$VK_CONTROL = 0x11

try {
    [void][VmlKey]::Down($VK_CONTROL)
    [void][VmlKey]::ForegroundPid()
} catch {
    Log ("FATAL: key interop unavailable -- " + $_.Exception.Message) "Red"
    exit 1
}

# Only fire while a terminal has focus, so the talk key in another app (where Ctrl+Space
# is often "next input method") cannot grab the microphone.
#
# Match the foreground PROCESS, not the window title. Titles are whatever the
# app sets -- Claude Code puts the session name there, so this box shows
# "Voicemode", which no sane title pattern would have matched. Process names are
# stable.
# The pattern is the -FocusPattern parameter.

function Test-TerminalFocused {
    try {
        $p = Get-Process -Id ([VmlKey]::ForegroundPid()) -ErrorAction Stop
        return $p.ProcessName -match $FocusPattern
    } catch { return $false }
}

$script:RelayToken = ""
$script:TokenProblemLogged = $false

# Read the token once and keep it. Until the file can be read, nothing is sent,
# and that is logged once, not on every key.
function Get-RelayToken {
    if ($script:RelayToken) { return $script:RelayToken }
    # No WSL home at start (a cold WSL boot can outlast the 10 s): look again, at most
    # every 30 s, so push-to-talk starts working once WSL is up.
    if (-not $script:TokenPath -and ((-not $script:WslHomeTried) -or
            ((Get-Date) - $script:WslHomeTried).TotalSeconds -ge 30)) {
        $script:WslHomeTried = Get-Date
        $found = Get-WslHome
        if ($found) {
            $script:WslHome = $found
            $script:TokenPath = Join-Path $found ".voicemode\ptt-relay.token"
            if (-not $LogPath) { $script:LogFile = Join-Path $found ".voicemode\logs\ptt-listener.log" }
        }
    }
    if (-not $script:TokenPath) { return "" }
    try {
        $text = ([System.IO.File]::ReadAllText($TokenPath)).Trim()
        if ($text -notmatch '^[0-9a-f]{64}$') { throw "it does not hold a token" }
        $script:RelayToken = $text
        return $text
    } catch {
        if (-not $script:TokenProblemLogged) {
            Log ("relay token not readable at " + $TokenPath + " (" + $_.Exception.Message + "). " +
                 "Start the relay in WSL once (it creates the file) or pass -TokenPath; push-to-talk sends nothing until then.") "Yellow"
            $script:TokenProblemLogged = $true
        }
        return ""
    }
}

function Send-RelayAction {
    param([string]$Action)
    $token = Get-RelayToken
    if (-not $token) { return $false }
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $iar = $client.BeginConnect($RelayHost, $Port, $null, $null)
        if (-not $iar.AsyncWaitHandle.WaitOne(500)) { $client.Close(); return $false }
        $client.EndConnect($iar)
        $stream = $client.GetStream()
        $bytes  = [System.Text.Encoding]::UTF8.GetBytes(("token " + $token + "`n") + ('{"action": "' + $Action + '"}' + "`n"))
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush()
        $client.Close()
        return $true
    } catch {
        # Relay down or restarting -- PTT is simply inert, never noisy.
        return $false
    }
}

# --- native mode: the sender ------------------------------------------------
$script:Sender = $null
$script:SenderStarts = 0
$script:Outcome = ""
# A reply not read yet. hold_start does not wait for its reply, so the key loop
# keeps polling and a tap released meanwhile is still timed as a tap (a cold
# sender took 0.97 s to answer). The reply is collected before the next write.
$script:Pending = $null

function Start-Sender {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $SenderExe
    $info.Arguments = $SenderArgs
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.StandardOutputEncoding = New-Object System.Text.UTF8Encoding($false)
    $info.EnvironmentVariables["PYTHONUNBUFFERED"] = "1"
    $script:Sender = [System.Diagnostics.Process]::Start($info)
    $script:Sender.StandardInput.AutoFlush = $true
    $script:SenderStarts += 1
}

function Stop-Sender {
    $script:Pending = $null
    if ($script:Sender) {
        try { $script:Sender.StandardInput.Close() } catch { }
        try { if (-not $script:Sender.WaitForExit(2000)) { $script:Sender.Kill() } } catch { }
        $script:Sender = $null
    }
}

# Wait for one reply line from the sender.
function Receive-SenderReply {
    param($Reply)
    try {
        # The sender gives up on the pipe after 0.5 s; 5 s covers a cold start.
        if (-not $Reply.Wait(5000)) {
            Stop-Sender
            return "failed: the sender did not answer within 5 s"
        }
        if ($null -eq $Reply.Result) { Stop-Sender; return "failed: the sender ended" }
        return $Reply.Result.Trim()
    } catch {
        Stop-Sender
        return "failed: " + $_.Exception.Message
    }
}

# One action in, one outcome line back (patches/ptt_control_client.py --stdin).
# -NoWait writes the action and returns "pending"; its reply is collected (and
# its outcome noted) before the next write.
function Invoke-Sender {
    param([string]$Action, [switch]$NoWait)
    if ($script:Pending) {
        $earlier = Receive-SenderReply $script:Pending
        $script:Pending = $null
        [void](Note-Outcome $earlier)
    }
    try {
        if (-not $script:Sender -or $script:Sender.HasExited) {
            if ($script:Sender) { Log "sender ended; starting it again" "Yellow" }
            Start-Sender
        }
        $script:Sender.StandardInput.WriteLine($Action)
        $reply = $script:Sender.StandardOutput.ReadLineAsync()
    } catch {
        Stop-Sender
        return "failed: " + $_.Exception.Message
    }
    if ($NoWait) {
        $script:Pending = $reply
        return "pending"
    }
    return Receive-SenderReply $reply
}

# Log why push-to-talk is inert once, not on every key: only when it changes.
function Note-Outcome {
    param([string]$result)
    if ($result -eq "none") { return $null }
    if ($result -ne $script:Outcome) {
        switch -Wildcard ($result) {
            "sent"       { if ($script:Outcome) { Log "control channel reachable" "Green" } }
            "no-channel" { Log "no control pipe: no voice turn is running, so push-to-talk does nothing until one is" "DarkGray" }
            "busy"       { Log "control pipe busy; command dropped" "Yellow" }
            default      { Log ("control pipe " + $result) "Yellow" }
        }
        $script:Outcome = $result
    }
    return ($result -eq "sent")
}

function Send-SenderAction {
    param([string]$Action, [switch]$NoWait)
    $result = Invoke-Sender $Action -NoWait:$NoWait
    if ($result -eq "pending") { return "pending" }
    return Note-Outcome $result
}

# -NoWait (native only): do not wait for the reply. The relay send never waits
# for a reply; its connect is bounded at 500 ms.
function Send-Action {
    param([string]$Action, [switch]$NoWait)
    if ($Native) { return Send-SenderAction $Action -NoWait:$NoWait }
    return Send-RelayAction $Action
}

# The release rule, one place: the key loop and -ReplayKeys both use it.
function Get-ReleaseAction {
    param([double]$HeldMs)
    if ($HeldMs -ge $TapMaxMs) { return "hold_release" }
    return "short_press"
}

if ($ReplayKeys) {
    try {
        $downAt = $null
        $script:ReplayHeld = @()
        foreach ($item in ($ReplayKeys -split ",")) {
            $parts = $item.Trim() -split ":"
            $ms = [double]$parts[0]
            $event = $parts[1]
            if ($event -eq "held") {
                # These keys are down now; the key loop's own test says whether that is the talk key.
                $script:ReplayHeld = @()
                foreach ($name in ([string]$parts[2]).Split([char]'+')) {
                    $name = $name.Trim().ToLowerInvariant()
                    if (-not $name) { continue }
                    if ($KeySynonyms.ContainsKey($name)) { $name = $KeySynonyms[$name] }
                    if ($ModifierNames -contains $name) { $script:ReplayHeld += $ModifierVks[$name][0] }
                    else { $script:ReplayHeld += (Get-KeyVk $name) }
                }
                $isDown = Test-TalkKeyDown { param($vk) $script:ReplayHeld -contains $vk } ($null -ne $downAt)
                $event = if ($isDown) { "down" } else { "up" }
            }
            if ($event -eq "down" -and $null -eq $downAt) {
                $downAt = $ms
                $action = "hold_start"
            } elseif ($event -eq "up" -and $null -ne $downAt) {
                $action = Get-ReleaseAction ($ms - $downAt)
                $downAt = $null
            } else { continue }
            $ok = Send-Action $action
            Log ("replay {0} sent={1}" -f $action, $ok)
        }
    } finally {
        Stop-Sender
    }
    exit 0
}

if ($SendAction.Count -gt 0) {
    try {
        foreach ($item in $SendAction) {
            foreach ($action in ($item -split ",")) {
                $action = $action.Trim()
                if (-not $action) { continue }
                $ok = Send-Action $action
                if ($null -ne $ok) { Log ("{0} sent={1}" -f $action, $ok) }
            }
        }
    } finally {
        Stop-Sender
    }
    exit 0
}

if ($Native) {
    try {
        Start-Sender
    } catch {
        Log ("FATAL: cannot start the sender " + $SenderExe + " -- " + $_.Exception.Message) "Red"
        exit 1
    }
    # Warm it now: Python's start-up and the module loads would otherwise land on the
    # first press (0.97 s measured, against ~0.05 s for later ones, 2026-11-07).
    $warmStart = Get-Date
    $warm = Invoke-Sender "warm"
    Log ("sender {0} in {1:N0} ms" -f $warm, ((Get-Date) - $warmStart).TotalMilliseconds) "DarkGray"
}

Write-Host ""
Write-Host "  VoiceMode push-to-talk listener" -ForegroundColor Cyan
if ($Native) {
Write-Host "  sender       : $SenderExe $SenderArgs"
} else {
Write-Host "  relay        : $RelayHost`:$Port"
}
Write-Host ("  hotkey       : " + $Talk.Label)
Write-Host "  tap (<${TapMaxMs}ms) : stop, back to text"
Write-Host "  hold         : talk (the mic opens on key-down)"
Write-Host "  active while : a terminal process has focus"
Write-Host "  Ctrl+C to stop." -ForegroundColor DarkGray
Write-Host ""

# The relay is always up, so probe it. The control pipe exists only during a
# voice turn, so there is nothing to probe natively.
if (-not $Native) {
if (Send-Action "press") {
    Log ("relay reachable; watching for " + $Talk.Label) "Green"
} else {
    if (-not $script:RelayToken) {
        Write-Host "  relay token not found yet (see the message above); push-to-talk sends nothing until it is" -ForegroundColor Yellow
    } else {
    Write-Host "  relay NOT reachable at $RelayHost`:$Port" -ForegroundColor Yellow
    Write-Host "  In WSL run:  VOICEMODE_PTT_HOST=0.0.0.0 ~/git/voicemode-local/.venv/bin/python -m voice_mode.ptt_relay" -ForegroundColor Yellow
    }
}
} else {
    Log ("native: sending through " + $SenderExe + "; watching for " + $Talk.Label) "Green"
}

$down        = $false
$pressedAt   = $null
$lastSeen    = $false

try {
    while ($true) {
        Start-Sleep -Milliseconds 50
        $isDown = Test-TalkKeyDown { param($vk) [VmlKey]::Down($vk) } $down
        if ($isDown -ne $lastSeen) { Log ("keys " + $Talk.Label + " = " + $isDown) "DarkGray"; $lastSeen = $isDown }

        if ($isDown -and -not $down) {
            if (-not (Test-TerminalFocused)) {
                Log "ignored: foreground is not a terminal" "Yellow"
                continue
            }
            $down      = $true
            $pressedAt = Get-Date
            $ok = Send-Action "hold_start" -NoWait
            Log ("hold_start  (mic open)  sent=" + $ok) "Green"
        }
        elseif (-not $isDown -and $down) {
            $down = $false
            $heldMs = ((Get-Date) - $pressedAt).TotalMilliseconds
            $action = Get-ReleaseAction $heldMs
            $ok = Send-Action $action
            if ($action -eq "hold_release") {
                Log ("hold_end    (sending, {0:N0} ms)  sent={1}" -f $heldMs, $ok) "Green"
            } else {
                Log ("tap -> stop ({0:N0} ms)  sent={1}" -f $heldMs, $ok) "DarkCyan"
            }
        }
    }
} finally {
    if ($down) { [void](Send-Action "hold_release") }
    if ($Native) { Stop-Sender }
    Write-Host "`n  listener stopped." -ForegroundColor DarkGray
}
