# Opens a Claude Code cloud session from a hidden console and prints its link.
# "claude --cloud <task>" needs an interactive terminal; a hidden console is one.
# Keep this file ASCII: Windows PowerShell 5.1 misreads UTF-8 without BOM.
param(
    [Parameter(Mandatory)][string]$Name,
    [Parameter(Mandatory)][string]$Message,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
if ("$Name$Message" -match "['""`r`n]") { throw 'Name and Message must not contain quotes or line breaks.' }
$repo = (Resolve-Path "$PSScriptRoot\..\..\..\..").Path

Add-Type -TypeDefinition @"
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
"@

$run = "claude --cloud '$Message' -n '$Name' --ref develop --model claude-opus-5-6 --effort high --permission-mode acceptEdits"
if ($DryRun) { $run = 'claude --version' }
$p = Start-Process powershell -WindowStyle Hidden -WorkingDirectory $repo -PassThru -ArgumentList '-NoProfile', '-NoExit', '-Command', "mode con cols=160 lines=60; $run; 'EXIT=' + `$LASTEXITCODE"
$screen = ''
try {
    for ($n = 0; $n -lt 30; $n++) {
        Start-Sleep 2
        $screen = [HiddenConsole]::Read([uint32]$p.Id)
        if ($screen -match 'EXIT=\d') { break }
    }
} finally {
    Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
}
[Console]::Out.WriteLine($screen)
if ($DryRun) { if ($screen -match 'EXIT=0') { exit 0 } else { exit 1 } }
if ($screen -match 'session_\w+') { [Console]::Out.WriteLine("SESSION_ID=$($Matches[0])"); exit 0 }
[Console]::Out.WriteLine('NO_SESSION_ID: check claude.ai/code before retrying; a session may exist.')
exit 1
