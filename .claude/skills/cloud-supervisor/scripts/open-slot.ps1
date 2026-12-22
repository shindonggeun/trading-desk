# Opens a Claude Code cloud session from a hidden console and prints its link.
# "claude --cloud <task>" needs an interactive terminal; a hidden console is one.
# Keep this file ASCII: Windows PowerShell 5.1 misreads UTF-8 without BOM.
#
# STATUS=<value> on stdout, "status" in -ResultFile, and the exit code:
#   CREATED        0  session exists; SESSION_ID is the last output line
#   NOT_CREATED    1  claude failed and showed no session link
#   CREATED_NO_ID  2  claude succeeded but no session link could be read
#   UNKNOWN        2  no exit code could be read; a session may exist
#   DRY_RUN_OK / DRY_RUN_FAILED  0 / 1
# -ResultFile holds STARTED until the script finishes; treat a leftover STARTED as UNKNOWN.
param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$Message,
    [string]$ResultFile,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path "$PSScriptRoot\..\..\..\..").Path

$script:resultPath = ''
if ($ResultFile) { $script:resultPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ResultFile) }
function Save-Result([string]$Status, $SessionId, $ExitCode) {
    if (-not $script:resultPath) { return }
    $json = [ordered]@{ name = $Name; status = $Status; sessionId = $SessionId; exitCode = $ExitCode } | ConvertTo-Json
    [IO.File]::WriteAllText($script:resultPath, $json, (New-Object Text.UTF8Encoding $false))
}
# Fail on an unwritable path before a session exists, and drop the previous run's result.
Save-Result 'STARTED' $null $null
if ("$Name$Message" -match "['""`r`n]") {
    Save-Result 'NOT_CREATED' $null $null
    throw 'Name and Message must not contain quotes or line breaks.'
}

$consoleSource = @'
using System; using System.Text; using System.Runtime.InteropServices;
public static class HiddenConsole {
  [DllImport("kernel32.dll")] static extern bool FreeConsole();
  [DllImport("kernel32.dll", SetLastError=true)] static extern bool AttachConsole(uint pid);
  [DllImport("kernel32.dll", SetLastError=true, CharSet=CharSet.Unicode)] static extern IntPtr CreateFileW(string n, uint a, uint s, IntPtr p, uint c, uint f, IntPtr t);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  [StructLayout(LayoutKind.Sequential)] struct COORD { public short X, Y; }
  [StructLayout(LayoutKind.Sequential)] struct RECT { public short L, T, R, B; }
  [StructLayout(LayoutKind.Sequential)] struct INFO { public COORD Size, Cur; public short Attr; public RECT Win; public COORD Max; }
  [DllImport("kernel32.dll")] static extern bool GetConsoleScreenBufferInfo(IntPtr h, out INFO i);
  [DllImport("kernel32.dll", CharSet=CharSet.Unicode)] static extern bool ReadConsoleOutputCharacterW(IntPtr h, [Out] char[] b, uint n, COORD c, out uint r);
  public static string Read(uint pid) {
    FreeConsole();
    if (!AttachConsole(pid)) return "";
    var sb = new StringBuilder();
    IntPtr h = CreateFileW("CONOUT$", 0xC0000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero);
    INFO i;
    if (GetConsoleScreenBufferInfo(h, out i)) {
      for (int y = 0; y <= Math.Max(i.Win.B, i.Cur.Y) && y < i.Size.Y; y++) {
        var b = new char[i.Size.X]; uint r; COORD c; c.X = 0; c.Y = (short)y;
        ReadConsoleOutputCharacterW(h, b, (uint)b.Length, c, out r);
        string s = new string(b, 0, (int)r).TrimEnd();
        if (s.Length > 0) sb.AppendLine(s);
      }
    }
    CloseHandle(h); FreeConsole();
    return sb.ToString();
  }
}
'@
# Compile here too: a machine that blocks Add-Type must fail before a session exists.
try { Add-Type -TypeDefinition $consoleSource } catch { Save-Result 'NOT_CREATED' $null $null; throw }

# FreeConsole/AttachConsole replace the standard handles of the process that calls them, so output
# written afterwards is lost unless the caller redirected it. Only this background job calls them.
$reader = {
    param([uint32]$ConsolePid, [string]$Source)
    Add-Type -TypeDefinition $Source
    $screen = ''
    for ($n = 0; $n -lt 30; $n++) {
        Start-Sleep 2
        $now = [HiddenConsole]::Read($ConsolePid)
        if ($now) { $screen = $now }
        if ($screen -match 'EXIT=-?\d') { break }
    }
    $screen
}

$run = "claude --cloud '$Message' -n '$Name' --ref develop --model claude-opus-5-6 --effort high --permission-mode acceptEdits"
if ($DryRun) { $run = 'claude --version' }
# 127 survives when claude is not found, so that case still reports an exit code.
$p = Start-Process powershell -WindowStyle Hidden -WorkingDirectory $repo -PassThru -ArgumentList '-NoProfile', '-NoExit', '-Command', "mode con cols=160 lines=60; `$LASTEXITCODE = 127; $run; 'EXIT=' + `$LASTEXITCODE"
$screen = ''
$job = $null
try {
    $job = Start-Job -ScriptBlock $reader -ArgumentList ([uint32]$p.Id), $consoleSource
    $null = Wait-Job $job -Timeout 120
    $screen = (Receive-Job $job) -join "`r`n"
} catch {
    Write-Output "READER_ERROR=$_"
} finally {
    Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
    if ($job) { Remove-Job $job -Force -ErrorAction SilentlyContinue }
}

$sessionId = $null
$exitCode = $null
if ($screen -match 'EXIT=(-?\d+)') { $exitCode = [int]$Matches[1] }
if ($DryRun) {
    if ($exitCode -eq 0) { $status = 'DRY_RUN_OK'; $rc = 0 } else { $status = 'DRY_RUN_FAILED'; $rc = 1 }
} elseif ($screen -match 'session_(?=[A-Za-z]*[0-9])[0-9A-Za-z]{10,}') { # needs a digit: not "session_unauthorized"
    $sessionId = $Matches[0]; $status = 'CREATED'; $rc = 0
} elseif ($null -eq $exitCode) {
    $status = 'UNKNOWN'; $rc = 2
} elseif ($exitCode -eq 0) {
    $status = 'CREATED_NO_ID'; $rc = 2
} else {
    $status = 'NOT_CREATED'; $rc = 1
}

# The file comes first so that it survives a caller that stops reading the output.
try { Save-Result $status $sessionId $exitCode } catch { Write-Output "RESULT_FILE_ERROR=$_" }
Write-Output $screen
Write-Output "STATUS=$status"
if ($sessionId) { Write-Output "SESSION_ID=$sessionId" }
if ($rc -eq 2) { Write-Output 'NO_SESSION_ID: check claude.ai/code before retrying; a session may exist.' }
exit $rc
