param($reaper, $ini, $own, $port, $copy, $problem)
Add-Type @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public static class Apart {
    delegate bool Visit(IntPtr window, IntPtr data);
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct Startup {
        public int size; public string reserved, desktop, title; public int x, y, width, height, columns, rows, fill, flags;
        public short show, reserved2; public IntPtr reserved3, input, output, error;
    }
    [StructLayout(LayoutKind.Sequential)]
    struct Started { public IntPtr process, thread; public int processId, threadId; }
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr CreateDesktop(string name, IntPtr device, IntPtr mode, int flags, uint access, IntPtr security);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool CreateProcess(string application, string command, IntPtr process, IntPtr thread, bool inherit,
        uint flags, IntPtr environment, string directory, ref Startup startup, out Started started);
    [DllImport("user32.dll")] static extern bool EnumDesktopWindows(IntPtr desktop, Visit visit, IntPtr data);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr window, Visit visit, IntPtr data);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr window);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr window, uint relation);
    [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr window, out int process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int InternalGetWindowText(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr window, StringBuilder text, int size);

    static string Text(IntPtr window) { var text = new StringBuilder(1000); InternalGetWindowText(window, text, 1000); return text.ToString(); }

    // The dialogs that wait for an answer. They disable the window they belong to, unlike the
    // windows of effects, and the one about REAPER that is always open while it is evaluated.
    static List<IntPtr> Dialogs(IntPtr desktop, int process) {
        const uint Owner = 4;
        var found = new List<IntPtr>();
        EnumDesktopWindows(desktop, (window, data) => {
            int creator; GetWindowThreadProcessId(window, out creator);
            var kind = new StringBuilder(100); GetClassName(window, kind, 100);
            if (creator == process && IsWindowVisible(window) && kind.ToString() == "#32770"
                && !IsWindowEnabled(GetWindow(window, Owner))) found.Add(window);
            return true;
        }, IntPtr.Zero);
        return found;
    }

    static bool IsConnected(int port) {
        return Array.Exists(IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpConnections(),
            connection => connection.LocalEndPoint.Port == port && connection.State == TcpState.Established);
    }

    // Runs REAPER until nobody is connected to it any more, or it waits for an answer nobody can
    // give: a dialog asks for one and it has done next to nothing for a minute. What it says is
    // written to the file problem.
    public static void Run(string command, int port, string problem) {
        var desktop = CreateDesktop("reabridge", IntPtr.Zero, IntPtr.Zero, 0, 0x10000000, IntPtr.Zero);
        if (desktop == IntPtr.Zero) throw new Win32Exception();
        var startup = new Startup { desktop = "reabridge" };
        startup.size = Marshal.SizeOf(startup);
        Started started;
        if (!CreateProcess(null, command, IntPtr.Zero, IntPtr.Zero, false, 0, IntPtr.Zero, null, ref startup, out started)) throw new Win32Exception();
        using (var process = Process.GetProcessById(started.processId)) {
            var alone = Stopwatch.StartNew();
            var idle = Stopwatch.StartNew();
            var worked = TimeSpan.Zero;
            var limit = 90;
            while (!process.WaitForExit(100)) {
                if (IsConnected(port)) { alone.Restart(); limit = 2; }
                if (alone.Elapsed.TotalSeconds > limit) break;
                var dialogs = Dialogs(desktop, process.Id);
                process.Refresh();
                if (dialogs.Count == 0 || (process.TotalProcessorTime - worked).TotalSeconds >= 3) {
                    idle.Restart();
                    worked = process.TotalProcessorTime;
                }
                if (idle.Elapsed.TotalSeconds < 60) continue;
                var texts = new List<string>();
                Visit add = (window, data) => { var text = Text(window); if (text != "" && !texts.Contains(text)) texts.Add(text); return true; };
                foreach (var dialog in dialogs) { add(dialog, IntPtr.Zero); EnumChildWindows(dialog, add, IntPtr.Zero); }
                File.WriteAllText(problem, "it stopped with these windows open: " + string.Join(" | ", texts));
                break;
            }
            if (!process.HasExited) { process.Kill(); process.WaitForExit(); }
        }
    }
}
'@
try {
    $dropped = '(?im)^(audiocloseinactive|midi(ins|outs)\w*|csurf_\w*)=.*\r?\n'
    $text = [IO.File]::ReadAllText($ini) -replace '(?ims)^\[audioconfig\].*?(?=^\[|\z)', '' -replace $dropped, ''
    $text = "[audioconfig]`r`nmode=4`r`ndummy_srate=48000`r`ndummy_blocksize=512`r`n" + $text
    if ($text -notmatch '(?im)^\[reaper\]') { $text += "`r`n[reaper]`r`n" }
    [IO.File]::WriteAllText($own, ([regex]'(?im)^\[reaper\]\r?\n').Replace($text, "[reaper]`r`naudiocloseinactive=0`r`n", 1))
    $listen = if ($env:REABRIDGE_LISTEN) { $env:REABRIDGE_LISTEN } else { '0.0.0.0' }
    $env:REABRIDGE_LISTEN = ($listen -replace ':\d+$', '') + ":$port"
    [Apart]::Run("`"$reaper`" -newinst -nosplash -new -noactivate -ignoreerrors -cfgfile `"$own`"", $port, $problem)
} catch { [IO.File]::WriteAllText($problem, "$_") }
Remove-Item -LiteralPath $own, ($own -replace '\.ini$', '-wndpos.ini'), $copy -ErrorAction SilentlyContinue
