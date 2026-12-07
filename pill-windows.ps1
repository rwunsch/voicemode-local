<#
.SYNOPSIS
    Windows window for the voice pill: a small always-on-top WebView2 page.

.DESCRIPTION
    Hosts ui/pill in a borderless window and runs patches/voice_pill.py inside WSL
    as a child of wsl.exe, speaking JSON lines over stdin/stdout. No network port.

    Native mode (no WSL) starts the backend directly instead: -BackendExe and
    -BackendArgs, the files in -DataDir, and a mutex and stop event named after a hash
    of -DataDir, so each install has its own pill. It is chosen when -BackendExe is
    given, or when there is no -Distro and this script is not on a \\wsl path (then
    -BackendExe is required: native mode never starts WSL).
    scripts/windows/voicemode_native.py starts it so, and derives the same names.

    The window never takes focus: push-to-talk only fires while a terminal has it.
    Everything is C# through Add-Type because stdout arrives on a background thread,
    and a PowerShell delegate has no runspace there. An idle wrapper runs no timers.

    First run downloads Microsoft.Web.WebView2 from nuget.org, checks the pinned
    SHA-256, and unpacks two DLLs into <data folder>\webview2: -DataDir natively,
    %LOCALAPPDATA%\voicemode-local in WSL mode.
    Nothing is installed machine-wide. The WebView2 Runtime must already exist.

.PARAMETER Distro
    WSL distro. Default: taken from this script's \\wsl.localhost\<distro>\ path.
.PARAMETER Repo
    The repo's Linux path. Default: taken from this script's path.
.PARAMETER BackendCommand
    Command line run through wsl.exe --exec. Default: the repo's voice_pill.py.
.PARAMETER BackendExe
    Native mode: the backend program, started directly (no wsl.exe, no python3 lookup).
.PARAMETER BackendArgs
    Native mode: the backend's arguments, one Windows command line, quoted as CreateProcess expects.
.PARAMETER DataDir
    The folder for the log, position, page copy and WebView2 files. Required natively.
    Default in WSL mode: %LOCALAPPDATA%\voicemode-local.
.PARAMETER PrintNames
    Print the mutex and stop-event names this start would use, then exit.
.PARAMETER CompileOnly
    Compile the real native window helper with warnings treated as errors, then exit.
.PARAMETER Takeover
    When another pill window runs, replace it if its backend says nobody uses it. Passed by
    voice-mode only (a voice turn, or "show the pill"), never by a login start, so two installs
    cannot close each other's pills in a loop.
.PARAMETER Force
    Run even if VOICEMODE_PILL is not true.
.PARAMETER InstallAutostart
    Write voicemode-pill.cmd to the Startup folder, then exit.
.PARAMETER RemoveAutostart
    Delete that file, then exit.
.PARAMETER StartupDir
    Use this folder instead of the real Startup folder.

.EXAMPLE
    powershell.exe -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\me\git\voicemode-local\pill-windows.ps1 -InstallAutostart
#>
[CmdletBinding()]
param(
    [string]$Distro = "",
    [string]$Repo = "",
    [string]$BackendCommand = "",
    [string]$BackendExe = "",
    [string]$BackendArgs = "",
    [string]$DataDir = "",
    [switch]$PrintNames,
    [switch]$CompileOnly,
    [switch]$Takeover,
    [switch]$Force,
    [switch]$InstallAutostart,
    [switch]$RemoveAutostart,
    [string]$StartupDir = ""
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

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$WebView2Version = "1.0.4314.35"
# nuget.org's catalog SHA-512 for this package matched the bytes this hash came from.
$WebView2Sha256 = "90778DEB1B77E36292828B4B5833C9255C27533F40E0DDD55891AE718944EDC4"

$ScriptPath = $MyInvocation.MyCommand.Path
$ScriptDir = Split-Path -Parent $ScriptPath
$OnWsl = $ScriptDir -match '^\\\\wsl(?:\.localhost|\$)\\'
# Native: no WSL. Today's WSL starts never pass -BackendExe, so they stay WSL.
$Native = [bool]$BackendExe -or (-not $Distro -and -not $OnWsl)

# Local on purpose: writing to \\wsl.localhost would boot a terminated distro.
# A folder's 8.3 short names expanded: the longest prefix that exists goes through
# GetLongPathNameW, the rest stays as written. GetFullPath alone expands only some of them,
# depending on what exists. voicemode_native.windows_full_path does the same.
function Get-LongPath {
    param([string]$Full)
    $Full = $Full.TrimEnd('\', '/')
    if ($Full -notmatch '~') { return $Full }
    Add-Type -Namespace VmlPath -Name Native -MemberDefinition '[DllImport("kernel32.dll", CharSet = CharSet.Unicode)] public static extern uint GetLongPathNameW(string s, System.Text.StringBuilder b, uint n);'
    $head = $Full; $rest = @()
    while ($true) {
        $buf = New-Object Text.StringBuilder 32768
        if ([VmlPath.Native]::GetLongPathNameW($head, $buf, 32768) -gt 0) {
            $out = $buf.ToString()
            foreach ($r in $rest) { $out = [IO.Path]::Combine($out, $r) }
            return $out
        }
        $parent = [IO.Path]::GetDirectoryName($head); $name = [IO.Path]::GetFileName($head)
        if (-not $name -or -not $parent -or $parent -eq $head) { return $Full }
        $rest = @($name) + $rest; $head = $parent
    }
}
if ($DataDir) { $Local = Get-LongPath ([IO.Path]::GetFullPath($DataDir)) } else { $Local = Join-Path $env:LOCALAPPDATA "voicemode-local" }
$LogFile = [IO.Path]::Combine($Local, "pill-window.log")  # Join-Path fails on a missing drive
function Log {
    param([string]$Text)
    $line = "{0}  {1}" -f (Get-Date -Format "HH:mm:ss.fff"), $Text
    Write-Host "  $line"
    try { $line | Out-File -Append -FilePath $LogFile -Encoding utf8 } catch { }
}
# A refused start goes to stderr, and to the log when -DataDir names a folder. Without
# -DataDir it would be the WSL pill's log, which is not this start's.
function Refuse {
    param([string]$Text)
    if ($DataDir) {
        try { [void](New-Item -ItemType Directory -Force -Path $Local) } catch { }
        Log "FATAL: $Text"
    }
    [Console]::Error.WriteLine($Text)
    exit 1
}
# One argument, quoted as powershell.exe splits its command line (CommandLineToArgvW):
# a quote inside becomes \", and the backslashes before it, or before the closing quote, double.
function Format-Argument {
    param([string]$Value)
    '"' + (($Value -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
}
# The same line made safe for cmd.exe, which reads it first: % expands even inside quotes,
# and & | < > ^ act wherever cmd's own quote count says it is outside quotes (it knows no \").
function Protect-CmdLine {
    param([string]$Line)
    $sb = New-Object Text.StringBuilder
    $quoted = $false
    foreach ($ch in $Line.ToCharArray()) {
        if ($ch -eq [char]'"') { $quoted = -not $quoted }
        elseif ($ch -eq [char]'%') { [void]$sb.Append('%') }
        elseif (-not $quoted -and '&|<>^'.IndexOf($ch) -ge 0) { [void]$sb.Append('^') }
        [void]$sb.Append($ch)
    }
    $sb.ToString()
}
if ($Native -and $Distro) { Refuse "pass -Distro (WSL) or -BackendExe (native), not both" }
if ($Native -and -not $DataDir) { Refuse "native mode needs -DataDir" }
# Run decides native by a non-empty -BackendExe: without one it would start wsl.exe with no
# distro, the opposite of the mode chosen here.
if ($Native -and -not $BackendExe -and -not $CompileOnly) { Refuse "native mode needs -BackendExe (or pass -Distro for WSL)" }
if ($Native) {
    # One pill per install: the names carry a hash of the folder. voicemode_native.pill_names
    # computes the same: SHA-256 of the full long path, trailing slashes dropped, lowercased, UTF-8.
    $sha = [Security.Cryptography.SHA256]::Create()
    $bytes = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Local.TrimEnd('\', '/').ToLowerInvariant()))
    $tag = -join ($bytes[0..5] | ForEach-Object { $_.ToString("x2") })
    $MutexName = "Local\VoiceModePillWindow-$tag"
    $StopName = "Local\VoiceModePillStop-$tag"
} else {
    # voicemode-switch signals this stop event by name.
    $MutexName = "Local\VoiceModePillWindow"
    $StopName = "Local\VoiceModePillStop"
}
if ($PrintNames) { Write-Output $MutexName; Write-Output $StopName; exit 0 }

[void](New-Item -ItemType Directory -Force -Path $Local)

if ($InstallAutostart -or $RemoveAutostart) {
    if (-not $StartupDir) { $StartupDir = [Environment]::GetFolderPath("Startup") }
    $entry = Join-Path $StartupDir "voicemode-pill.cmd"
    if ($RemoveAutostart) {
        Remove-Item -Force -ErrorAction SilentlyContinue $entry
        Log "autostart removed: $entry"
    } else {
        # The start this was asked from, again at login: every argument passed, except the
        # ones about autostart itself. -DataDir as resolved here, so a relative one still works.
        $pass = foreach ($k in $PSBoundParameters.Keys) {
            if (@("InstallAutostart", "RemoveAutostart", "StartupDir", "PrintNames", "Takeover") -contains $k) { continue }
            $v = $PSBoundParameters[$k]
            if ($v -is [Management.Automation.SwitchParameter]) { if ($v.IsPresent) { "-$k" } }
            elseif ($k -eq "DataDir") { "-$k"; Format-Argument $Local }
            else { "-$k"; Format-Argument ([string]$v) }
        }
        $cmd = "@start `"`" /min powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File " +
            ((@(Format-Argument $ScriptPath) + @($pass)) -join " ")
        # UTF-8 without a BOM, after chcp 65001: cmd reads a batch file a line at a time in the
        # current code page, so every line after chcp is UTF-8 and any path survives. The OEM
        # code page cannot hold every character (a Cyrillic name on a Western machine), and a
        # BOM would make cmd run it as part of the first command.
        $text = "@chcp 65001>nul`r`n" + (Protect-CmdLine $cmd) + "`r`n"
        [IO.File]::WriteAllText($entry, $text, (New-Object Text.UTF8Encoding($false)))
        Log "autostart installed: $entry"
    }
    exit 0
}

function Get-WebView2 {
    $dir = Join-Path (Join-Path $Local "webview2") $WebView2Version
    if (Test-Path (Join-Path $dir "WebView2Loader.dll")) { return $dir }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $url = "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$WebView2Version/microsoft.web.webview2.$WebView2Version.nupkg"
    $pkg = Join-Path $Local "webview2.nupkg.download"
    Log "fetching $url"
    # A timeout, so a stalled download fails: the start then logs FATAL and releases the
    # mutex, instead of holding it with no window and blocking every later start.
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $pkg -TimeoutSec 120
    $hash = (Get-FileHash -Algorithm SHA256 -Path $pkg).Hash
    if ($hash -ne $WebView2Sha256) {
        Remove-Item -Force $pkg
        throw "WebView2 package failed its checksum: got $hash"
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "x64" }
    $tmp = "$dir.tmp"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    [void](New-Item -ItemType Directory -Force -Path $tmp)
    $zip = [IO.Compression.ZipFile]::OpenRead($pkg)
    try {
        foreach ($want in @("lib/net462/Microsoft.Web.WebView2.Core.dll", "runtimes/win-$arch/native/WebView2Loader.dll")) {
            $e = $zip.GetEntry($want)
            [IO.Compression.ZipFileExtensions]::ExtractToFile($e, (Join-Path $tmp $e.Name))
        }
    } finally { $zip.Dispose() }
    Move-Item $tmp $dir  # last, so a half-finished unpack never looks installed
    Remove-Item -Force $pkg
    return $dir
}

# True when this process now holds the mutex. A holder that died without releasing it counts.
function Wait-Mutex {
    param($Mutex, [int]$Ms)
    try { return $Mutex.WaitOne($Ms) }
    catch {
        if ($_.Exception.GetBaseException() -is [Threading.AbandonedMutexException]) { return $true }
        throw
    }
}
# Ask this install's backend whether the pill window now running may be replaced
# (voice_pill.py --may-replace): its answer, or $null when it gave none in time. It reads, from
# stdin, the lines of the window log that name the running backend. Everything that waits for the
# child, the write included, has the one limit; then the child is ended with what it started.
# Killing wsl.exe leaves the Linux process, so `timeout` ends that one.
function Get-Verdict {
    param([int]$Ms = 20000)
    $seconds = [int][Math]::Ceiling($Ms / 1000)
    if ($Native) { $exe = $BackendExe; $line = $BackendArgs } else { $exe = "wsl.exe"; $line = "-d $Distro --exec timeout -k 1 $seconds $BackendCommand" }
    if ($line -notmatch '--stdio\s*$') { return $null }
    $line = $line -replace '--stdio\s*$', '--may-replace'
    $known = @()
    try {
        $known = @([IO.File]::ReadAllLines($LogFile) | Where-Object { $_ -match 'pill window (starting|stopped)|voice_pill: started pid=' } | Select-Object -Last 40)
    } catch { Log "the window log could not be read; nothing is known about the running pill" }
    $psi = New-Object Diagnostics.ProcessStartInfo($exe, $line)
    $psi.UseShellExecute = $false; $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true; $psi.RedirectStandardOutput = $true
    $psi.WorkingDirectory = $Local
    $psi.StandardOutputEncoding = New-Object Text.UTF8Encoding($false)
    if ($Native) { $psi.EnvironmentVariables["PYTHONUTF8"] = "1" }
    $p = $null
    try {
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $p = [Diagnostics.Process]::Start($psi)
        $bytes = [Text.Encoding]::UTF8.GetBytes(($known -join "`n") + "`n")
        $read = $p.StandardOutput.ReadToEndAsync()
        # Bytes: the text writer uses the console's code page, which can lose characters of a path.
        $write = $p.StandardInput.BaseStream.WriteAsync($bytes, 0, $bytes.Length)
        if (-not $write.Wait([Math]::Max(0, $Ms - [int]$clock.ElapsedMilliseconds))) { return $null }
        $p.StandardInput.Close()
        if (-not $p.WaitForExit([Math]::Max(0, $Ms - [int]$clock.ElapsedMilliseconds))) { return $null }
        if (-not $read.Wait(2000)) { return $null }
        return ($read.Result.Trim() | ConvertFrom-Json)
    } catch { Log ("could not ask about the running pill: " + $_.Exception.Message); return $null }
    finally {
        if ($p -and -not $p.HasExited) {
            Log "no answer in time; ending the question"
            try { & (Join-Path $env:SystemRoot "System32\taskkill.exe") /T /F /PID $p.Id 2>&1 | Out-Null } catch { }
            try { $p.Kill() } catch { }
        }
    }
}
# Replace the running pill window if it is not in use. True when this process holds the mutex.
function Invoke-Takeover {
    # A pill that was just hidden or quit is still closing: that needs no question.
    if (Wait-Mutex $mutex 3000) { return $true }
    # One takeover at a time: a second one must not stop the window the first is opening.
    $turn = New-Object Threading.Mutex($false, "$MutexName-takeover")
    if (-not (Wait-Mutex $turn 0)) { Log "another start is replacing the running pill"; $turn.Dispose(); return $false }
    try {
        $verdict = Get-Verdict
        if (-not $verdict) { Log "no answer about the running pill; leaving it"; return $false }
        if ($verdict.replace -ne $true) { Log $verdict.reason; return $false }
        if (Wait-Mutex $mutex 0) { return $true }   # it ended meanwhile
        $stop = $null
        if (-not [Threading.EventWaitHandle]::TryOpenExisting($StopName, [ref]$stop)) { Log "the running pill has no stop event; leaving it"; return $false }
        Log "replacing the unused pill (backend pid $($verdict.pid))"
        [void]$stop.Set()
        $stop.Dispose()   # before our own window makes the event again
        if (Wait-Mutex $mutex 10000) { return $true }
        Log "the running pill did not close in 10 s"
        return $false
    } finally { $turn.ReleaseMutex(); $turn.Dispose() }
}

$mutex = $null
$owned = $false
try {
    if ([Threading.Thread]::CurrentThread.ApartmentState -ne "STA") { throw "needs an STA thread: run with powershell.exe" }
    if (-not $Native -and -not $CompileOnly) {
        if ($ScriptDir -match '^\\\\wsl(?:\.localhost|\$)\\([^\\]+)(\\.*)$') {
            if (-not $Distro) { $Distro = $Matches[1] }
            if (-not $Repo) { $Repo = $Matches[2] -replace '\\', '/' }
        }
        if (-not $Distro -or (-not $Repo -and -not $BackendCommand)) { throw "pass -Distro and -Repo when not run from a \\wsl.localhost path" }
        if (-not $BackendCommand) { $BackendCommand = "`"$Repo/.venv/bin/python`" `"$Repo/patches/voice_pill.py`" --stdio" }
    }

    $mutex = New-Object Threading.Mutex($false, $MutexName)
    $owned = Wait-Mutex $mutex 0
    if (-not $owned -and $Takeover) { $owned = Invoke-Takeover }
    if (-not $owned) { Log "another pill window is running; exiting"; exit 0 }

    # A local copy: the page must keep working while the distro is down.
    $ui = Join-Path $Local "ui"
    if (Test-Path $ui) { Remove-Item -Recurse -Force $ui }
    Copy-Item -Recurse (Join-Path $ScriptDir "ui\pill") $ui

    $wv2 = Get-WebView2
    $core = Join-Path $wv2 "Microsoft.Web.WebView2.Core.dll"
    Set-Location $Local  # the C# compiler cannot start in a UNC directory
    Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase, System.Web.Extensions, System.Drawing, System.Windows.Forms
    Add-Type -Path $core
    Add-Type -ReferencedAssemblies @("PresentationFramework", "PresentationCore", "WindowsBase", "System.Xaml", "System.Windows.Forms",
        "System.Web.Extensions", "System.Drawing", $core) -WarningAction Stop -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Threading;
using Microsoft.Web.WebView2.Core;

public class VmlPill {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int left, top, right, bottom; }
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int x, y; }
    [StructLayout(LayoutKind.Sequential)] public struct MONITORINFO { public int cbSize; public RECT rcMonitor, rcWork; public int dwFlags; }
    [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
    [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr h, int i, int v);
    [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int ht, uint f);
    [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int c);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern int SetWindowRgn(IntPtr h, IntPtr r, bool redraw);
    [DllImport("gdi32.dll")] static extern IntPtr CreateRoundRectRgn(int a, int b, int c, int d, int e, int f);
    [DllImport("user32.dll")] static extern uint GetDpiForWindow(IntPtr h);
    [DllImport("user32.dll")] static extern bool GetCursorPos(out POINT p);
    [DllImport("user32.dll")] static extern short GetAsyncKeyState(int k);
    [StructLayout(LayoutKind.Sequential)] struct MARGINS { public int l, r, t, b; }
    [DllImport("dwmapi.dll")] static extern int DwmExtendFrameIntoClientArea(IntPtr hwnd, ref MARGINS m);
    [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(POINT p, uint f);
    [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr m, ref MONITORINFO i);

    [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr h, uint f);
    [DllImport("user32.dll")] static extern bool SetLayeredWindowAttributes(IntPtr h, uint key, byte alpha, uint flags);

    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);

    const uint NOACTIVATE = 0x10, NOSIZE = 0x1, NOZORDER = 0x4;
    const int WIDTH = 350, DEFAULT_H = 68;
    const int MIN_WIDTH = 320, MAX_WIDTH = 640;
    const int TAB_W = 22, TAB_H = 64, RAIL_W = 76;
    // The Orb's surfaces in CSS px, as ui/pill/orb-pill.css draws them: each shape fills its
    // window, so the window is the shape and nothing transparent takes a click.
    const int ORB_ROW = 56, ORB_OPEN_WIDTH = 328, ORB_DOCK_MARGIN = 14;
    const int ORB_STRIP_H = 90, ORB_MENU_H = 340, ORB_SETTINGS_H = 650;
    const int ORB_DICTATION_H = 140;  // the bubble beside the Orb while dictated words show there
    // The dictation box (look B): the same page in a second window, at the bottom centre of the
    // screen with the active window, while the pill is not on screen as a pill. Its height
    // follows the page (the bridge's ResizeObserver), within BOX_MIN_H..BOX_MAX_H.
    const int BOX_W = 640, BOX_H = 72, BOX_MIN_H = 40, BOX_MAX_H = 240, BOX_MARGIN = 24;
    static readonly IntPtr TOPMOST = new IntPtr(-1);
    const string HOST = "pill.voicemode.example";
    const string BRIDGE = @"
window.pillTransport={send:function(j){window.chrome.webview.postMessage(j)}};
window.chrome.webview.addEventListener('message',function(e){if(window.pillReceive)window.pillReceive(e.data)});
document.addEventListener('DOMContentLoaded',function(){
  document.documentElement.classList.add('windows');
  var c=document.getElementById('card');
  new ResizeObserver(function(){if(c.offsetHeight&&!document.body.hasAttribute('data-orb-layout'))window.chrome.webview.postMessage(JSON.stringify({window:{height:c.offsetHeight}}))}).observe(c);
});";

    string distro, command, local, posFile, logFile, exe, args, stopName; bool force, native;
    Window win; IntPtr hwnd; CoreWebView2Controller ctl; Dispatcher ui;
    StreamWriter stdin; Process proc; DateTime startedAt;
    JavaScriptSerializer json = new JavaScriptSerializer();
    double backoff = 1; bool closing, started, hadOutput, refused; int exitCode;
    bool snapshotVisible, dismissed; string mode = "pill", side = "right"; int cssHeight = DEFAULT_H;
    string orbSurface = "compact"; bool orbAbove, hasRegion;
    IntPtr keyboardPrevious;
    bool hasPos, hasDock; int posX, posY, dockCy, cssWidth = WIDTH;
    bool hasDockMonitor; int dockMonitorX, dockMonitorY;
    DispatcherTimer slideTimer;
    DispatcherTimer orbMenuTimer;
    System.Windows.Forms.NotifyIcon tray; string phase = "";
    Dictionary<string, System.Drawing.Icon> trayIcons = new Dictionary<string, System.Drawing.Icon>();
    DispatcherTimer dragTimer; int dragDx, dragDy; bool moved;
    Window box; IntPtr boxHwnd; CoreWebView2Controller boxCtl; bool boxWanted, boxShown; int boxCssHeight = BOX_H; RECT boxArea;

    void Log(string s) {
        try { File.AppendAllText(logFile, DateTime.Now.ToString("HH:mm:ss.fff") + "  " + s + Environment.NewLine); } catch (IOException) { }
    }

    // 1 on, 0 off, -1 could not tell (wsl failed). Blocks: never call on the UI thread.
    // The lines that name VOICEMODE_PILL, from voicemode.env, else its old name .voicemode.env
    // (as voice_pill_state), then read by the native rules. A distro that does not answer in
    // 60 s counts as "could not tell", and the pill starts anyway.
    public static int PillEnabled(string distro) {
        string o = Output("wsl.exe", "-d " + distro + " --exec bash -c \"if [ -e ~/.voicemode/voicemode.env ]; then grep -s VOICEMODE_PILL ~/.voicemode/voicemode.env; else grep -s VOICEMODE_PILL ~/.voicemode/.voicemode.env; fi; true\"", 60000);
        return o == null ? -1 : WslPillSetting(o);
    }

    public static int WslPillSetting(string o) { return PillSettingIn(o); }

    // A program's stdout, or null when it fails or outlasts timeoutMs (then it is killed).
    // Read on a task: ReadToEnd waits for the pipe to close, which a stuck wsl.exe, or any
    // child still holding the pipe, never does, so the timeout would never apply.
    public static string Output(string file, string arguments, int timeoutMs) {
        try {
            var psi = new ProcessStartInfo(file, arguments);
            psi.UseShellExecute = false; psi.RedirectStandardOutput = true; psi.CreateNoWindow = true;
            psi.StandardOutputEncoding = new UTF8Encoding(false);
            var clock = Stopwatch.StartNew();
            using (var p = Process.Start(psi)) {
                var read = p.StandardOutput.ReadToEndAsync();
                if (!p.WaitForExit(timeoutMs)) {
                    try { p.Kill(); } catch (Exception) { }
                    return null;
                }
                if (!read.Wait(Math.Max(0, timeoutMs - (int)clock.ElapsedMilliseconds))) return null;
                return p.ExitCode == 0 ? read.Result : null;
            }
        } catch (Exception) { return null; }
    }

    // Native mode: VOICEMODE_PILL from the process environment, else voicemode.env in
    // %USERPROFILE%\.voicemode (its old name .voicemode.env when only that exists), the same
    // order and file as patches/voice_pill_state.setting. Read here, as UTF-8, CRLF tolerated.
    public static int NativePillEnabled() {
        string v = Environment.GetEnvironmentVariable("VOICEMODE_PILL");
        if (v == null) {
            string home = Environment.GetEnvironmentVariable("USERPROFILE");
            if (string.IsNullOrEmpty(home)) home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            string dir = Path.Combine(home, ".voicemode"), path = Path.Combine(dir, "voicemode.env");
            string old = Path.Combine(dir, ".voicemode.env");
            if (!File.Exists(path) && File.Exists(old)) path = old;
            if (!File.Exists(path)) return 0;
            string text;
            try { text = File.ReadAllText(path, new UTF8Encoding(false)); } catch (Exception) { return -1; }
            return PillSettingIn(text);
        }
        return string.Equals(v.Trim(), "true", StringComparison.OrdinalIgnoreCase) ? 1 : 0;
    }

    // 1 when the last VOICEMODE_PILL in this env-file text is "true", by the rules of
    // patches/voice_pill_state._parse_env: BOM, CRLF, "export " and surrounding quotes
    // allowed. An inline comment stays in the value there, so "true # on" is off here too.
    public static int PillSettingIn(string text) {
        string v = "";
        foreach (string raw in text.TrimStart((char)0xFEFF).Split('\n')) {
            string line = raw.Trim();
            if (line.Length == 0 || line.StartsWith("#") || line.IndexOf('=') < 0) continue;
            int eq = line.IndexOf('=');
            string key = line.Substring(0, eq).Trim(), value = line.Substring(eq + 1).Trim();
            if (key.StartsWith("export ")) key = key.Substring(7).Trim();
            if (value.Length >= 2 && value[0] == value[value.Length - 1] && (value[0] == '"' || value[0] == '\''))
                value = value.Substring(1, value.Length - 2);
            if (key == "VOICEMODE_PILL") v = value;  // the last one wins
        }
        return string.Equals(v.Trim(), "true", StringComparison.OrdinalIgnoreCase) ? 1 : 0;
    }

    int Enabled() { return native ? NativePillEnabled() : PillEnabled(distro); }

    public static int Run(string distro, string command, string exe, string args, string local, string loader,
                          string stopName, bool force) {
        return new VmlPill().Main(distro, command, exe, args, local, loader, stopName, force);
    }

    int Main(string d, string c, string x, string a, string l, string loader, string stop, bool f) {
        distro = d; command = c; exe = x; args = a; local = l; stopName = stop; force = f;
        native = !string.IsNullOrEmpty(exe);
        posFile = Path.Combine(local, "pill-position.txt"); logFile = Path.Combine(local, "pill-window.log");
        LoadPosition();
        CoreWebView2Environment.SetLoaderDllFolderPath(loader);
        win = new Window { Title = "Voice pill", WindowStyle = WindowStyle.None, ResizeMode = ResizeMode.NoResize,
            ShowInTaskbar = false, ShowActivated = false, Topmost = true, Width = WIDTH, Height = DEFAULT_H };
        hwnd = new WindowInteropHelper(win).EnsureHandle();  // an HWND without ever showing it
        SetWindowLong(hwnd, -20, GetWindowLong(hwnd, -20) | 0x08000000 | 0x80);  // NOACTIVATE | TOOLWINDOW
        HwndSource.FromHwnd(hwnd).AddHook(WndProc);
        // Per-pixel transparency through DWM, not a 1-bit window region, which cannot
        // anti-alias (PR #8: a white ring and jagged edges on the VM). The Orb's modes use no
        // region at all; the classic pill keeps its rounded region (ApplyRegion).
        // AllowsTransparency stays false: a layered window is where WebView2 renders badly.
        win.Background = System.Windows.Media.Brushes.Transparent;
        HwndSource.FromHwnd(hwnd).CompositionTarget.BackgroundColor = System.Windows.Media.Colors.Transparent;
        MARGINS glass = new MARGINS { l = -1, r = -1, t = -1, b = -1 };
        int glassResult = DwmExtendFrameIntoClientArea(hwnd, ref glass);
        if (glassResult != 0) Log("DwmExtendFrameIntoClientArea failed: 0x" + glassResult.ToString("x8"));
        ui = Dispatcher.CurrentDispatcher;
        ui.UnhandledException += (s, e) => { Log("FATAL: " + e.Exception); e.Handled = true; exitCode = 2; Shutdown(); };
        Console.CancelKeyPress += (s, e) => { e.Cancel = true; Post(Shutdown); };
        win.Closed += (s, e) => { if (!closing) Shutdown(); };
        // `voicemode-switch pill off` sets this (WSL), or the native switch: the one stop
        // path that needs no backend. Named per install natively.
        var stopEvent = new EventWaitHandle(false, EventResetMode.AutoReset, stopName);
        Background(() => { stopEvent.WaitOne(); Log("stop requested"); Post(Shutdown); });
        Post(Init);
        Dispatcher.Run();
        return exitCode;
    }

    void Post(Action a) { ui.BeginInvoke(a); }

    async void Init() {
        try {
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(local, "webview2-data"));
            ctl = await env.CreateCoreWebView2ControllerAsync(hwnd);
            ctl.IsVisible = false;
            ctl.DefaultBackgroundColor = System.Drawing.Color.Transparent;
            var web = ctl.CoreWebView2;
            var st = web.Settings;
            st.AreDevToolsEnabled = false; st.AreDefaultContextMenusEnabled = false; st.IsStatusBarEnabled = false;
            st.AreBrowserAcceleratorKeysEnabled = false; st.IsZoomControlEnabled = false; st.IsPinchZoomEnabled = false;
            web.SetVirtualHostNameToFolderMapping(HOST, Path.Combine(local, "ui"), CoreWebView2HostResourceAccessKind.Deny);
            web.NavigationStarting += (s, e) => { if (!e.Uri.StartsWith("https://" + HOST + "/")) e.Cancel = true; };
            web.NewWindowRequested += (s, e) => { e.Handled = true; };
            web.PermissionRequested += (s, e) => { e.State = CoreWebView2PermissionState.Deny; };  // never the mic
            web.ProcessFailed += (s, e) => { Log("webview process failed: " + e.ProcessFailedKind); if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) web.Reload(); };
            web.WebMessageReceived += OnPageMessage;
            await web.AddScriptToExecuteOnDocumentCreatedAsync(BRIDGE);
            web.NavigationCompleted += (s, e) => { if (!started) { started = true; StartBackend(); } };
            web.Navigate("https://" + HOST + "/index.html");
            InitBox(env);
        } catch (Exception e) { Log("FATAL: webview: " + e); exitCode = 2; Shutdown(); }
    }

    // -- the dictation box (look B) --------------------------------------------
    // A second window of this process with the same page (?view=dictation), shown only when the
    // main page says so ({"window":{"dictation":"box"}}): the pill is closed, minimized, slid out
    // of view or the narrow strip. Never active, not in Alt+Tab, and click-through: a layered
    // window with WS_EX_TRANSPARENT lets every click fall to the window below. It gets the
    // backend's snapshot lines in memory, as the main page does; it logs when, never what.
    async void InitBox(CoreWebView2Environment env) {
        try {
            box = new Window { Title = "Voice pill dictation", WindowStyle = WindowStyle.None, ResizeMode = ResizeMode.NoResize,
                ShowInTaskbar = false, ShowActivated = false, Topmost = true, Width = BOX_W, Height = BOX_H };
            boxHwnd = new WindowInteropHelper(box).EnsureHandle();
            // NOACTIVATE | TOOLWINDOW | TRANSPARENT | LAYERED
            SetWindowLong(boxHwnd, -20, GetWindowLong(boxHwnd, -20) | 0x08000000 | 0x80 | 0x20 | 0x80000);
            SetLayeredWindowAttributes(boxHwnd, 0, 255, 2);  // LWA_ALPHA, opaque: layered only for the click-through
            HwndSource.FromHwnd(boxHwnd).AddHook(WndProc);
            var ctl2 = await env.CreateCoreWebView2ControllerAsync(boxHwnd);
            ctl2.IsVisible = false;
            var web = ctl2.CoreWebView2;
            var st = web.Settings;
            st.AreDevToolsEnabled = false; st.AreDefaultContextMenusEnabled = false; st.IsStatusBarEnabled = false;
            st.AreBrowserAcceleratorKeysEnabled = false; st.IsZoomControlEnabled = false; st.IsPinchZoomEnabled = false;
            web.SetVirtualHostNameToFolderMapping(HOST, Path.Combine(local, "ui"), CoreWebView2HostResourceAccessKind.Deny);
            web.NavigationStarting += (s, e) => { if (!e.Uri.StartsWith("https://" + HOST + "/")) e.Cancel = true; };
            web.NewWindowRequested += (s, e) => { e.Handled = true; };
            web.PermissionRequested += (s, e) => { e.State = CoreWebView2PermissionState.Deny; };  // never the mic
            web.ProcessFailed += (s, e) => { Log("dictation box: webview process failed: " + e.ProcessFailedKind); if (e.ProcessFailedKind == CoreWebView2ProcessFailedKind.RenderProcessExited) web.Reload(); };
            web.WebMessageReceived += OnBoxMessage;
            await web.AddScriptToExecuteOnDocumentCreatedAsync(BRIDGE);
            web.Navigate("https://" + HOST + "/index.html?view=dictation");
            boxCtl = ctl2;
            if (boxWanted) ShowBox(true);
        } catch (Exception e) { Log("dictation box: could not start: " + e.GetType().Name); }
    }

    // The box page sends only its height; nothing from it reaches the backend.
    void OnBoxMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        Dictionary<string, object> m;
        try { m = json.DeserializeObject(e.TryGetWebMessageAsString()) as Dictionary<string, object>; } catch (ArgumentException) { return; }
        object v;
        if (m == null || !m.TryGetValue("window", out v)) return;
        var w = v as Dictionary<string, object>;
        if (w == null || !w.TryGetValue("height", out v) || !(v is int)) return;
        boxCssHeight = Math.Max(BOX_MIN_H, Math.Min(BOX_MAX_H, (int)v));
        if (boxShown) PlaceBox();
    }

    void ShowBox(bool want) {
        boxWanted = want;
        if (closing || boxCtl == null) return;
        if (!want) {
            if (!boxShown) return;
            ShowWindow(boxHwnd, 0);
            boxCtl.IsVisible = false;
            boxShown = false;
            Log("dictation box hidden");
            return;
        }
        if (!boxShown) Log("dictation box shown");
        PlaceBox();
    }

    void PlaceBox() {
        if (!boxShown) {  // the screen with the active window, as the box comes up; it stays there
            var i = new MONITORINFO { cbSize = Marshal.SizeOf(typeof(MONITORINFO)) };
            GetMonitorInfo(MonitorFromWindow(GetForegroundWindow(), 2), ref i);  // nearest; no window: the primary
            boxArea = i.rcWork;
        }
        var a = boxArea;
        int w = Math.Min(Scale(BOX_W, boxHwnd), a.right - a.left), h = Scale(boxCssHeight, boxHwnd);
        int x = a.left + (a.right - a.left - w) / 2, y = a.bottom - h - Scale(BOX_MARGIN, boxHwnd);
        SetWindowPos(boxHwnd, TOPMOST, x, y, w, h, NOACTIVATE);
        boxCtl.Bounds = new System.Drawing.Rectangle(0, 0, w, h);
        int round = Scale(16, boxHwnd);
        SetWindowRgn(boxHwnd, CreateRoundRectRgn(0, 0, w + 1, h + 1, round, round), true);  // the OS owns the region
        if (!boxShown) { ShowWindow(boxHwnd, 4); boxCtl.IsVisible = true; boxShown = true; }  // SW_SHOWNOACTIVATE
    }

    IntPtr WndProc(IntPtr h, int msg, IntPtr w, IntPtr l, ref bool handled) {
        if (msg == 0x21) { handled = true; return new IntPtr(3); }  // WM_MOUSEACTIVATE: MA_NOACTIVATE
        if (msg == 0x7E) Apply();                                   // WM_DISPLAYCHANGE
        return IntPtr.Zero;
    }

    // -- backend -------------------------------------------------------------
    void StartBackend() {
        if (closing) return;
        ProcessStartInfo psi;
        if (native) {
            psi = new ProcessStartInfo(exe, args);
            // Not the caller's folder: voice-mode reads .voicemode.env files walking up from it.
            psi.WorkingDirectory = local;
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";  // our reader is UTF-8
        } else {
            psi = new ProcessStartInfo("wsl.exe", "-d " + distro + " --exec " + command);
        }
        psi.UseShellExecute = false; psi.CreateNoWindow = true;
        psi.RedirectStandardInput = psi.RedirectStandardOutput = psi.RedirectStandardError = true;
        psi.StandardOutputEncoding = psi.StandardErrorEncoding = Encoding.UTF8;
        // Process.Start writes this encoding's BOM into the child's stdin at once.
        try { Console.InputEncoding = new UTF8Encoding(false); } catch (IOException) { }
        try {
            proc = Process.Start(psi);
        } catch (Exception e) { Log("backend failed to start: " + e.Message); proc = null; Retry(); return; }
        stdin = new StreamWriter(proc.StandardInput.BaseStream, new UTF8Encoding(false));
        stdin.AutoFlush = true;
        startedAt = DateTime.UtcNow;
        Log("backend started: pid " + proc.Id);
        var p = proc;
        Background(() => { string e; while ((e = p.StandardError.ReadLine()) != null) Log("backend: " + e); });
        Background(() => {
            int lines = 0;
            while (true) {
                string line = p.StandardOutput.ReadLine();
                if (line == null) break;
                lines++;
                Post(() => OnLine(line));
            }
            p.WaitForExit();
            int code = p.ExitCode, n = lines;
            bool off = !force && !closing && Enabled() == 0;
            Post(() => OnExit(code, n, off));
        });
    }

    static void Background(ThreadStart f) { var t = new Thread(f); t.IsBackground = true; t.Start(); }

    void OnExit(int code, int lines, bool off) {
        stdin = null; proc = null;
        if (closing) return;
        Log("backend exited: code " + code + ", " + lines + " lines");
        if (off) { Log("VOICEMODE_PILL is off; exiting"); Shutdown(); return; }
        // voice_pill.EXIT_DONE: the last voice session has left. Close, and do not restart.
        if (code == 3) { Log("no voice session left; closing"); Shutdown(); return; }
        // A second instance exits 1 before printing anything, and so does a failed
        // import: retrying helps neither. Exit 1 after real output is a crash, or the
        // distro going down, and those are what the restart is for.
        if (code == 1 && lines == 0) {
            if (!hadOutput) {
                // Probably a broken venv. A window that never worked must not sit hidden
                // holding the mutex: exit, so the next `pill on` can start cleanly.
                Log("backend refused to start (exit 1) and has never run; exiting");
                exitCode = 1; Shutdown(); return;
            }
            Log("backend refused to start (exit 1); not restarting");  // the page goes Disconnected
            refused = true;
            return;
        }
        if ((DateTime.UtcNow - startedAt).TotalSeconds >= 30) backoff = 1;
        Retry();
    }

    void Retry() {
        Log("restarting backend in " + backoff + " s");
        var t = new DispatcherTimer { Interval = TimeSpan.FromSeconds(backoff) };
        backoff = Math.Min(backoff * 2, 30);
        t.Tick += (s, e) => {
            t.Stop();
            Background(() => {
                bool off = !force && !closing && Enabled() == 0;
                Post(() => { if (off) { Log("VOICEMODE_PILL is off; exiting"); Shutdown(); } else StartBackend(); });
            });
        };
        t.Start();
    }

    void OnLine(string line) {
        hadOutput = true;
        if (closing || ctl == null) return;
        Dictionary<string, object> m;
        try { m = json.DeserializeObject(line) as Dictionary<string, object>; } catch (ArgumentException) { return; }
        if (m == null) return;
        object v;
        if (m.TryGetValue("visible", out v) && v is bool && (bool)v != snapshotVisible) { snapshotVisible = (bool)v; Apply(); }
        ctl.CoreWebView2.PostWebMessageAsString(line);
        if (boxCtl != null) boxCtl.CoreWebView2.PostWebMessageAsString(line);  // the dictation box's words
    }

    void OnPageMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e) {
        string text = e.TryGetWebMessageAsString();
        Dictionary<string, object> m;
        try { m = json.DeserializeObject(text) as Dictionary<string, object>; } catch (ArgumentException) { return; }
        if (m == null) return;
        object v;
        if (m.TryGetValue("window", out v)) { var w = v as Dictionary<string, object>; if (w != null) OnWindowMessage(w); return; }
        // A command the backend cannot take now (restarting, or its pipe broke) is not kept
        // to replay later, where a Stop could land on a turn it was never meant for: the page
        // hears at once that it went nowhere, and shows itself disconnected.
        if (m.TryGetValue("cmd", out v)) {
            if (Send(stdin, text)) {
                if (Convert.ToString(v) != "save_ui") Log("cmd -> backend: " + v); // save_ui: every drag and resize
            } else {
                Log("command not delivered, no backend: " + v);
                if (!closing && ctl != null) ctl.CoreWebView2.PostWebMessageAsString(Dropped(Convert.ToString(v)));
                // Quit, and no backend to write the close: at least let the window go.
                if (refused && Convert.ToString(v) == "dismiss") Post(Shutdown);
            }
        }
    }

    // False when there is no backend to write to, or the write failed.
    public static bool Send(StreamWriter w, string line) {
        if (w == null) return false;
        try { w.WriteLine(line); return true; } catch (IOException) { } catch (ObjectDisposedException) { }
        return false;
    }

    // {"window":{"dropped":"<cmd>"}}: the window's own message to the page, never a snapshot.
    public static string Dropped(string cmd) {
        var inner = new Dictionary<string, object> { { "dropped", cmd ?? "" } };
        return new JavaScriptSerializer().Serialize(new Dictionary<string, object> { { "window", inner } });
    }

    void OnWindowMessage(Dictionary<string, object> w) {
        object v;
        // The page's own trace (a click, a switch changing on screen): with "cmd -> backend" below,
        // a repeat shows which hop of a click was missing or late (Mac, 2026-11-13; same here).
        if (w.TryGetValue("log", out v) && v is string) { var t = (string)v; Log("page: " + (t.Length > 200 ? t.Substring(0, 200) : t)); return; }
        if (w.TryGetValue("dictation", out v) && v is string) { ShowBox((string)v == "box"); return; }  // a place, never words
        if (w.TryGetValue("orbMenuOpen", out v) && v is bool) { WatchOrbMenu((bool)v); return; }
        if (w.TryGetValue("keyboard", out v) && v is bool) { FocusControls((bool)v); return; }
        if (w.ContainsKey("drag")) {
            StartDrag(mode == "orb-floating" && w.TryGetValue("fromOrb", out v) && v is bool && (bool)v);
            return;
        }
        if (w.ContainsKey("slide")) { SlideOut(); return; }
        if (w.TryGetValue("phase", out v) && v is string) { phase = (string)v; UpdateTray(); return; }
        if (w.ContainsKey("resize")) { StartResize(w["resize"] as string); return; }
        if (w.TryGetValue("height", out v) && v is int) { if (!IsOrbMode()) { cssHeight = (int)v; Apply(); } return; }
        if (w.TryGetValue("mode", out v) && v is string) {
            string next = (string)v;
            dismissed = next == "hidden";
            string prev = mode;
            if (!dismissed) mode = next;
            object sv;
            if (w.TryGetValue("surface", out sv) && sv is string) orbSurface = (string)sv;
            side = w.TryGetValue("side", out sv) && (sv as string) == "left" ? "left" : "right";
            Apply();
            if (prev == "tab" && (mode == "docked" || mode == "rail") && !dismissed) SlideIn();
        }
    }

    // -- window --------------------------------------------------------------
    int Scale(int css) { return Scale(css, hwnd); }
    int Scale(int css, IntPtr h) { return (int)Math.Round(css * GetDpiForWindow(h) / 96.0); }
    bool IsOrbMode() { return mode == "orb-docked" || mode == "orb-floating"; }

    MONITORINFO MonitorAt(int x, int y) {
        var p = new POINT { x = x, y = y };
        var i = new MONITORINFO { cbSize = Marshal.SizeOf(typeof(MONITORINFO)) };
        GetMonitorInfo(MonitorFromPoint(p, 2), ref i);  // nearest, so an unplugged monitor is survivable
        return i;
    }

    // Minimized lives in the notification area. A click there tells the page, which owns the UI state.
    void UpdateTray() {
        if (closing) return;
        bool want = snapshotVisible && !dismissed && mode == "dot";
        if (want && tray == null) {
            tray = new System.Windows.Forms.NotifyIcon();
            tray.MouseUp += (s, e) => {
                if (e.Button == System.Windows.Forms.MouseButtons.Left)
                    ctl.CoreWebView2.PostWebMessageAsString("{\"cmd\":\"restore\"}");
            };
            // Right-click (Robert 2026-11-27): the pill's close button only shrinks it here, so
            // quitting lives in this menu. Quit: the backend writes the close, then exits with code 3, which ends this process; the pill stays away until voice restarts from scratch or it is asked for.
            var menu = new System.Windows.Forms.ContextMenuStrip();
            menu.Items.Add("Show pill", null, (s, e) => ctl.CoreWebView2.PostWebMessageAsString("{\"cmd\":\"restore\"}"));
            menu.Items.Add("Quit pill (say 'show the pill' to get it back)", null,
                (s, e) => ctl.CoreWebView2.PostWebMessageAsString("{\"cmd\":\"quit\"}"));
            tray.ContextMenuStrip = menu;
        }
        if (tray == null) return;
        tray.Icon = TrayIcon();
        tray.Text = "Voice pill: " + phase + ". Right-click: Show or Quit";
        tray.Visible = want;
    }

    System.Drawing.Icon TrayIcon() {
        System.Drawing.Icon icon;
        if (trayIcons.TryGetValue(phase, out icon)) return icon;
        var colour = phase == "speaking" ? System.Drawing.Color.FromArgb(139, 92, 246)
            : phase == "listening" || phase == "holding" ? System.Drawing.Color.FromArgb(13, 148, 136) : System.Drawing.Color.FromArgb(148, 163, 184);
        using (var bmp = new System.Drawing.Bitmap(32, 32))
        using (var g = System.Drawing.Graphics.FromImage(bmp))
        using (var brush = new System.Drawing.SolidBrush(colour)) {
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            g.FillEllipse(brush, 3, 3, 26, 26);
            icon = System.Drawing.Icon.FromHandle(bmp.GetHicon());  // kept for the life of the process
        }
        trayIcons[phase] = icon;
        return icon;
    }

    static bool MouseDown() {
        return (((ushort)GetAsyncKeyState(1) | (ushort)GetAsyncKeyState(2) | (ushort)GetAsyncKeyState(4)) & 0x8000) != 0;
    }

    void WatchOrbMenu(bool watching) {
        if (!watching || closing || !snapshotVisible || dismissed || mode == "dot") {
            if (orbMenuTimer != null) { orbMenuTimer.Stop(); orbMenuTimer = null; }
            return;
        }
        if (orbMenuTimer != null) return;
        bool previous = MouseDown();
        orbMenuTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        orbMenuTimer.Tick += (s, e) => {
            bool down = MouseDown();
            bool pressed = down && !previous;
            previous = down;
            if (!pressed) return;
            POINT p; RECT bounds;
            if (!GetCursorPos(out p) || !GetWindowRect(hwnd, out bounds)) return;
            if (p.x >= bounds.left && p.x < bounds.right && p.y >= bounds.top && p.y < bounds.bottom) return;
            WatchOrbMenu(false);
            if (ctl != null) ctl.CoreWebView2.ExecuteScriptAsync("window.pillOrbDismissMenu?.()");
        };
        orbMenuTimer.Start();
    }

    void FocusControls(bool enabled) {
        if (ctl == null) return;
        if (enabled && snapshotVisible && !dismissed && mode != "dot") {
            IntPtr previous = GetForegroundWindow();
            if (previous != hwnd && SetForegroundWindow(hwnd)) keyboardPrevious = previous;
            if (GetForegroundWindow() == hwnd) {
                // The page opens its keyboard help only now, when focus is really here.
                ctl.MoveFocus(CoreWebView2MoveFocusReason.Programmatic);
                ctl.CoreWebView2.ExecuteScriptAsync("window.pillFocusControls?.()");
            } else {
                // A WS_EX_NOACTIVATE window may be refused the foreground (PR #8 review).
                Log("keyboard controls: Windows refused the foreground; the help stays closed");
                ctl.CoreWebView2.ExecuteScriptAsync("window.pillKeyboardRefused?.()");
            }
        } else if (keyboardPrevious != IntPtr.Zero) {
            if (GetForegroundWindow() == hwnd) SetForegroundWindow(keyboardPrevious);
            keyboardPrevious = IntPtr.Zero;
        }
    }

    void Apply() {
        if (closing || ctl == null) return;
        UpdateTray();
        if (!snapshotVisible || dismissed || mode == "dot") {  // "dot" is minimized: the tray has it
            WatchOrbMenu(false);
            FocusControls(false);
            ShowWindow(hwnd, 0);
            ctl.IsVisible = false;
            return;
        }
        Place();
        ShowWindow(hwnd, 4);  // SW_SHOWNOACTIVATE
        ctl.IsVisible = true;
    }

    void Move(RECT r) {
        int w = r.right - r.left, h = r.bottom - r.top;
        SetWindowPos(hwnd, TOPMOST, r.left, r.top, w, h, NOACTIVATE);
        ctl.Bounds = new System.Drawing.Rectangle(0, 0, w, h);
    }

    void Place() {
        // A slide outlasting the page's timer would otherwise carry the window past the monitor edge.
        if (slideTimer != null) { slideTimer.Stop(); slideTimer = null; }
        bool edge = mode == "docked" || mode == "rail" || mode == "tab";
        int w = Scale(mode == "tab" ? TAB_W : mode == "rail" ? RAIL_W : cssWidth);
        int h = Scale(mode == "tab" ? TAB_H : cssHeight);
        bool dockedOrb = mode == "orb-docked";
        var a = (dockedOrb && hasDockMonitor ? MonitorAt(dockMonitorX, dockMonitorY) :
            hasPos ? MonitorAt(posX, posY) : MonitorAt(0, 0)).rcWork;
        if (dockedOrb && !hasDockMonitor) RememberDockMonitor(a);
        int x = hasPos ? posX : a.right - w - Scale(16), y = hasPos ? posY : a.bottom - Scale(DEFAULT_H) - Scale(16);
        if (IsOrbMode()) {
            int row = Scale(ORB_ROW), widest = Math.Min(Scale(ORB_OPEN_WIDTH), a.right - a.left);
            bool openOrb = orbSurface == "strip" || orbSurface == "menu" || orbSurface == "settings" || orbSurface == "dictation";
            w = openOrb ? widest : Math.Min(a.right - a.left, row);
            h = Scale(orbSurface == "settings" ? ORB_SETTINGS_H : orbSurface == "menu" ? ORB_MENU_H :
                orbSurface == "strip" ? ORB_STRIP_H : orbSurface == "dictation" ? ORB_DICTATION_H : ORB_ROW);
            bool leftSide = side == "left";
            int anchorY = (hasDock ? dockCy : (a.top + a.bottom) / 2) - row / 2;
            int anchorX = leftSide ? a.left : a.right - row;
            if (!dockedOrb) {
                anchorX = hasPos ? posX : anchorX + (leftSide ? Scale(16) : -Scale(16));
                if (hasPos) anchorY = posY;
                int lo = leftSide ? a.left : a.left + widest - row;
                int hi = leftSide ? a.right - widest : a.right - row;
                anchorX = Math.Max(lo, Math.Min(anchorX, hi));
            }
            anchorY = Math.Max(a.top, Math.Min(anchorY, a.bottom - row));
            int belowRoom = a.bottom - anchorY, aboveRoom = anchorY + row - a.top;
            orbAbove = h > belowRoom && aboveRoom > belowRoom;
            h = Math.Min(h, orbAbove ? aboveRoom : belowRoom);
            x = leftSide ? anchorX : anchorX + row - w;
            y = orbAbove ? anchorY + row - h : anchorY;
            if (ctl != null) ctl.CoreWebView2.ExecuteScriptAsync(
                "window.pillOrbAbove && window.pillOrbAbove(" + (orbAbove ? "true" : "false") + ")");
        } else if (edge) {  // floats on the screen edge, at the height it was dragged to, or the middle
            x = side == "left" ? a.left : a.right - w;
            y = (hasDock ? dockCy : (a.top + a.bottom) / 2) - h / 2;
        }
        x = Math.Max(a.left, Math.Min(x, a.right - w));
        y = Math.Max(a.top, Math.Min(y, a.bottom - h));
        Move(new RECT { left = x, top = y, right = x + w, bottom = y + h });
        ApplyRegion();
    }

    void ApplyRegion() {
        if (hwnd == IntPtr.Zero) return;
        RECT r;
        GetWindowRect(hwnd, out r);
        int w = r.right - r.left, h = r.bottom - r.top;
        // The Orb: no region; DWM blends the page's own anti-aliased edge (see Main). A region
        // and the glass do not combine: any region brought the white ring back (PR #8).
        // Switching to the classic look sets its region again here, and back again removes it.
        if (IsOrbMode()) {
            if (!hasRegion) return;
            hasRegion = false;
            SetWindowRgn(hwnd, IntPtr.Zero, true);
            // Every start shows the classic pill first. Once a region was on the window, WebView2
            // draws its transparent pixels white, and dropping the region alone does not undo it:
            // a white square behind the Orb (Robert's laptop, 2026-12-05). Showing the window
            // again does. Only here, on the way out of a region, so the Orb's resizes never flicker.
            if (IsWindowVisible(hwnd)) { ShowWindow(hwnd, 0); ShowWindow(hwnd, 4); }
            return;
        }
        int round = mode == "tab" ? Scale(12) : Scale(32);
        hasRegion = true;
        SetWindowRgn(hwnd, CreateRoundRectRgn(0, 0, w + 1, h + 1, round, round), true); // the OS owns the region
    }

    // Own drag loop: a drag started inside WebView2 has its mouse capture in another
    // process, and the system move loop would activate the window.
    string OrbDropSide(POINT p, RECT bounds) {
        int margin = Scale(ORB_DOCK_MARGIN);
        if (p.y < bounds.top || p.y >= bounds.bottom) return null;
        if (Math.Abs(p.x - bounds.left) <= margin) return "left";
        if (Math.Abs(p.x - (bounds.right - 1)) <= margin) return "right";
        return null;
    }

    void RememberDockMonitor(RECT area) {
        dockMonitorX = area.left + (area.right - area.left) / 2;
        dockMonitorY = area.top + (area.bottom - area.top) / 2;
        hasDockMonitor = true;
    }

    void StartDrag(bool fromOrb) {
        if (dragTimer != null || mode == "tab") return;
        bool vertical = mode == "docked" || mode == "rail" || mode == "orb-docked";
        RECT start; GetWindowRect(hwnd, out start);
        var area = MonitorAt(start.left, start.top).rcWork;
        int height = start.bottom - start.top;
        POINT c; GetCursorPos(out c);
        var r = CurrentOrigin();
        dragDx = c.x - r.x; dragDy = c.y - r.y; moved = false;
        dragTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        dragTimer.Tick += (s, e) => {
            POINT p; GetCursorPos(out p);
            bool pressed = (GetAsyncKeyState(1) & 0x8000) != 0;
            if (fromOrb && !moved && Math.Max(Math.Abs(p.x - c.x), Math.Abs(p.y - c.y)) < Scale(5)) {
                if (!pressed) { dragTimer.Stop(); dragTimer = null; }
                return;
            }
            int nx = vertical ? r.x : p.x - dragDx;
            int ny = vertical ? Math.Max(area.top, Math.Min(p.y - dragDy, area.bottom - height)) : p.y - dragDy;
            if (nx != r.x || ny != r.y) {
                if (fromOrb && !moved && ctl != null)
                    ctl.CoreWebView2.ExecuteScriptAsync("window.pillOrbDragging?.(true)");
                r.x = nx; r.y = ny; moved = true;
                SetWindowPos(hwnd, IntPtr.Zero, r.x, r.y, 0, 0, NOACTIVATE | NOSIZE | NOZORDER);
            }
            if (!pressed) {
                dragTimer.Stop(); dragTimer = null;
                if (moved) {
                    bool orbMode = IsOrbMode();
                    int row = orbMode ? Scale(ORB_ROW) : height;
                    int anchorTop = orbMode && orbAbove ? r.y + height - row : r.y;
                    if (vertical) { dockCy = anchorTop + row / 2; hasDock = true; }
                    else {
                        posX = orbMode && side == "right" ? r.x + start.right - start.left - row : r.x;
                        posY = anchorTop; hasPos = true;
                        if (fromOrb && mode == "orb-floating") {
                            var target = MonitorAt(p.x, p.y);
                            string edge = OrbDropSide(p, target.rcMonitor);
                            if (edge != null) {
                                var work = target.rcWork;
                                posX = Math.Max(work.left, Math.Min(posX, work.right - row));
                                posY = Math.Max(work.top, Math.Min(posY, work.bottom - row));
                                dockCy = posY + row / 2; hasDock = true;
                                RememberDockMonitor(work);
                                side = edge; mode = "orb-docked";
                                if (ctl != null) ctl.CoreWebView2.ExecuteScriptAsync(
                                    "window.pillOrbDocked?.(" + json.Serialize(edge) + ")");
                            }
                        }
                    }
                    SavePosition(); Apply();
                    if (fromOrb && ctl != null)
                        ctl.CoreWebView2.ExecuteScriptAsync("window.pillOrbDragging?.(false)");
                }
            }
        };
        dragTimer.Start();
    }

    // Same loop as a drag, for the same reasons. The opposite edge stays where it is.
    void StartResize(string edge) {
        if (dragTimer != null || mode == "docked" || mode == "rail" || IsOrbMode()) return;
        POINT c; GetCursorPos(out c);
        RECT r0; GetWindowRect(hwnd, out r0);
        var a = MonitorAt(r0.left, r0.top).rcWork;
        int w0 = r0.right - r0.left, last = w0, min = Scale(MIN_WIDTH);
        bool left = edge == "left";
        int max = Math.Max(min, Math.Min(Scale(MAX_WIDTH), left ? r0.right - a.left : a.right - r0.left));
        posX = r0.left; posY = r0.top; hasPos = true;
        dragTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        dragTimer.Tick += (s, e) => {
            POINT p; GetCursorPos(out p);
            int w = Math.Max(min, Math.Min(max, left ? w0 - (p.x - c.x) : w0 + (p.x - c.x)));
            if (w != last) {
                last = w;
                if (left) posX = r0.right - w;
                cssWidth = (int)Math.Round(w * 96.0 / GetDpiForWindow(hwnd));
                Place();
            }
            if ((GetAsyncKeyState(1) & 0x8000) == 0) {
                dragTimer.Stop(); dragTimer = null;
                SavePosition();
            }
        };
        dragTimer.Start();
    }

    void SlideOut() {
        RECT r; GetWindowRect(hwnd, out r);
        var a = MonitorAt(r.left, r.top).rcWork;
        Slide(r.left, side == "left" ? a.left - (r.right - r.left) : a.right, r.top);
    }

    void SlideIn() {
        RECT r; GetWindowRect(hwnd, out r);
        var a = MonitorAt(r.left, r.top).rcWork;
        int from = side == "left" ? a.left - (r.right - r.left) : a.right;
        SetWindowPos(hwnd, IntPtr.Zero, from, r.top, 0, 0, NOACTIVATE | NOSIZE | NOZORDER);
        Slide(from, r.left, r.top);
    }

    void Slide(int from, int to, int y) {
        if (slideTimer != null) slideTimer.Stop();
        int i = 0;
        var t = slideTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(16) };
        t.Tick += (s, e) => {
            i++;
            SetWindowPos(hwnd, IntPtr.Zero, from + (to - from) * i / 10, y, 0, 0, NOACTIVATE | NOSIZE | NOZORDER);
            if (i >= 10) { t.Stop(); if (slideTimer == t) slideTimer = null; }
        };
        t.Start();
    }

    POINT CurrentOrigin() {
        RECT r; GetWindowRect(hwnd, out r);
        return new POINT { x = r.left, y = r.top };
    }
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);

    void LoadPosition() {
        try {
            var p = File.ReadAllText(posFile).Split(' ');
            hasPos = int.TryParse(p[0], out posX) & int.TryParse(p[1], out posY);
            int saved;
            if (p.Length > 2 && int.TryParse(p[2], out saved)) cssWidth = Math.Max(MIN_WIDTH, Math.Min(MAX_WIDTH, saved));
            hasDock = p.Length > 3 && int.TryParse(p[3], out dockCy);
            hasDockMonitor = p.Length > 5 && int.TryParse(p[4], out dockMonitorX) && int.TryParse(p[5], out dockMonitorY);
        } catch (Exception) { hasPos = false; }
    }

    void SavePosition() {
        try {
            File.WriteAllText(posFile, (hasPos ? posX + " " + posY : "- -") + " " + cssWidth + " " +
                (hasDock ? dockCy.ToString() : "-") + (hasDockMonitor ? " " + dockMonitorX + " " + dockMonitorY : ""));
        } catch (IOException e) { Log("position not saved: " + e.Message); }
    }

    void Shutdown() {
        if (closing) return;
        closing = true;
        WatchOrbMenu(false);
        if (tray != null) { tray.Visible = false; tray.Dispose(); }  // or a dead icon stays until hovered
        try { if (stdin != null) stdin.Close(); } catch (IOException) { }  // EOF ends the backend and lifts its Pause
        try { if (proc != null && !proc.WaitForExit(2000)) proc.Kill(); } catch (Exception) { }
        try { if (ctl != null) ctl.Close(); } catch (Exception e) { Log("webview close failed: " + e.Message); }
        try { if (boxCtl != null) boxCtl.Close(); } catch (Exception e) { Log("dictation box: close failed: " + e.GetType().Name); }
        if (box != null) box.Close();
        win.Close();
        ui.InvokeShutdown();
    }
}
'@

    if ($CompileOnly) { Write-Output "Voice Pill C# compiled"; exit 0 }

    if (-not $Force) {
        if ($Native) { $on = [VmlPill]::NativePillEnabled() } else { $on = [VmlPill]::PillEnabled($Distro) }
        if ($on -eq 0) { Log "VOICEMODE_PILL is not true; exiting"; exit 0 }
        if ($on -lt 0) { Log "could not read VOICEMODE_PILL; starting anyway" }
    }
    if ($Native) {
        Log "pill window starting: native backend=$BackendExe $BackendArgs data=$Local"
        $code = [VmlPill]::Run("", "", $BackendExe, $BackendArgs, $Local, $wv2, $StopName, [bool]$Force)
    } else {
        Log "pill window starting: distro=$Distro backend=$BackendCommand"
        $code = [VmlPill]::Run($Distro, $BackendCommand, "", "", $Local, $wv2, $StopName, [bool]$Force)
    }
    Log "pill window stopped: code $code"
    exit $code
} catch {
    Log ("FATAL: " + $_.Exception.Message)
    exit 1
} finally {
    if ($mutex) { if ($owned) { $mutex.ReleaseMutex() }; $mutex.Dispose() }
}
