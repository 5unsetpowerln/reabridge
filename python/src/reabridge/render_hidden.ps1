param($reaper, $options, $ini, $copy, $output, $problem)
Add-Type @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

public static class Hidden {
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
    [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr window, out int process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int InternalGetWindowText(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr window, StringBuilder text, int size);

    static string Text(IntPtr window) { var text = new StringBuilder(1000); InternalGetWindowText(window, text, 1000); return text.ToString(); }

    static string Kind(IntPtr window) { var text = new StringBuilder(100); GetClassName(window, text, 100); return text.ToString(); }

    static List<IntPtr> Windows(IntPtr desktop, int process) {
        var found = new List<IntPtr>();
        EnumDesktopWindows(desktop, (window, data) => {
            int owner; GetWindowThreadProcessId(window, out owner);
            if (owner == process && IsWindowVisible(window)) found.Add(window);
            return true;
        }, IntPtr.Zero);
        return found;
    }

    static bool IsWritten(string path) {
        try { using (File.Open(path, FileMode.Open, FileAccess.Read, FileShare.None)) return true; } catch (Exception) { return false; }
    }

    // Returns what kept REAPER from going on, or nothing. REAPER stays for some seconds after it has
    // written the output and closed its window and dialogs, which is not waited for. What else is
    // open then is a picture of REAPER, and what Windows itself adds to the first process of a desktop.
    public static string Run(string command, string output) {
        var desktop = CreateDesktop("reabridge", IntPtr.Zero, IntPtr.Zero, 0, 0x10000000, IntPtr.Zero);
        if (desktop == IntPtr.Zero) throw new Win32Exception();
        var startup = new Startup { desktop = "reabridge" };
        startup.size = Marshal.SizeOf(startup);
        Started started;
        if (!CreateProcess(null, command, IntPtr.Zero, IntPtr.Zero, false, 0, IntPtr.Zero, null, ref startup, out started)) throw new Win32Exception();
        using (var process = Process.GetProcessById(started.processId)) {
            var worked = TimeSpan.Zero;
            var since = Stopwatch.StartNew();
            while (!process.WaitForExit(100)) {
                var windows = Windows(desktop, process.Id);
                if (!windows.Exists(window => Kind(window) == "REAPERwnd" || Kind(window) == "#32770") && IsWritten(output)) return "";
                process.Refresh();
                if (since.Elapsed.TotalSeconds < 60) continue;
                var now = process.TotalProcessorTime;
                if ((now - worked).TotalSeconds < 3) {
                    var texts = new List<string>();
                    Visit add = (window, data) => { var text = Text(window); if (text != "" && !texts.Contains(text)) texts.Add(text); return true; };
                    foreach (var window in windows) { add(window, IntPtr.Zero); if (windows.Count == 1 || !Text(window).Contains(" - REAPER v")) EnumChildWindows(window, add, IntPtr.Zero); }
                    process.Kill();
                    return "it stopped with these windows open: " + string.Join(" | ", texts);
                }
                worked = now;
                since.Restart();
            }
        }
        return "";
    }
}
'@
$env:REABRIDGE_LISTEN = '127.0.0.1:0'
try { $text = [Hidden]::Run("`"$reaper`" $options -cfgfile `"$ini`" -renderproject `"$copy`"", $output) } catch { $text = "$_" }
if ($text) { [IO.File]::WriteAllText($problem, $text) }
Remove-Item -LiteralPath $copy
