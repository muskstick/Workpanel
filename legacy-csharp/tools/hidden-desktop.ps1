# Runs a test script on a separate, invisible Windows desktop, so that nothing it opens can be seen,
# take the foreground, or grab the keyboard and mouse of the person using the computer.
#
# Every window lives on exactly one desktop. A process started with another desktop named in its
# start-up info puts all its windows there, and so does everything it starts in turn (the app under
# test, its dialogs, the mock servers). UI Automation works there as usual because the test script
# itself runs on that desktop too. Real mouse and keyboard input cannot be sent there - input always
# goes to the desktop the person is looking at - so checks that need a real mouse are skipped.
#
# All of it runs inside a job object: whatever is still running when the script ends is closed with it.
# Keep this file ASCII only.
Add-Type @"
using System; using System.ComponentModel; using System.Runtime.InteropServices; using System.Text;
public static class HiddenDesktop {
  [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
  struct STARTUPINFO {
    public int cb; public string lpReserved; public string lpDesktop; public string lpTitle;
    public int dwX, dwY, dwXSize, dwYSize, dwXCountChars, dwYCountChars, dwFillAttribute, dwFlags;
    public short wShowWindow, cbReserved2; public IntPtr lpReserved2, hStdInput, hStdOutput, hStdError;
  }
  [StructLayout(LayoutKind.Sequential)] struct PROCESS_INFORMATION { public IntPtr hProcess, hThread; public int dwProcessId, dwThreadId; }
  [StructLayout(LayoutKind.Sequential)] struct BASIC_LIMITS {
    public long PerProcessUserTimeLimit, PerJobUserTimeLimit; public uint LimitFlags;
    public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize; public uint ActiveProcessLimit;
    public UIntPtr Affinity; public uint PriorityClass, SchedulingClass;
  }
  [StructLayout(LayoutKind.Sequential)] struct IO_COUNTERS { public ulong a, b, c, d, e, f; }
  [StructLayout(LayoutKind.Sequential)] struct EXTENDED_LIMITS {
    public BASIC_LIMITS Basic; public IO_COUNTERS Io;
    public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
  }
  [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
  static extern IntPtr CreateDesktop(string name, IntPtr device, IntPtr devmode, int flags, uint access, IntPtr security);
  [DllImport("user32.dll")] static extern bool CloseDesktop(IntPtr desktop);
  [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
  static extern bool CreateProcess(string app, StringBuilder commandLine, IntPtr pa, IntPtr ta, bool inherit, uint flags,
    IntPtr environment, string directory, ref STARTUPINFO si, out PROCESS_INFORMATION pi);
  [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr security, string name);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref EXTENDED_LIMITS info, int length);
  [DllImport("kernel32.dll", SetLastError = true)] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
  [DllImport("kernel32.dll")] static extern bool TerminateJobObject(IntPtr job, uint exitCode);
  [DllImport("kernel32.dll")] static extern uint ResumeThread(IntPtr thread);
  [DllImport("kernel32.dll")] static extern uint WaitForSingleObject(IntPtr handle, uint milliseconds);
  [DllImport("kernel32.dll")] static extern bool GetExitCodeProcess(IntPtr process, out int code);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);

  // Returns the exit code of the command, or -2 if it did not finish in time.
  public static int Run(string desktopName, string commandLine, string directory, int timeoutSeconds) {
    IntPtr desktop = CreateDesktop(desktopName, IntPtr.Zero, IntPtr.Zero, 0, 0x10000000 /* GENERIC_ALL */, IntPtr.Zero);
    if (desktop == IntPtr.Zero) throw new Win32Exception(Marshal.GetLastWin32Error(), "could not create a separate desktop");
    IntPtr job = CreateJobObject(IntPtr.Zero, null);
    try {
      var limits = new EXTENDED_LIMITS();
      limits.Basic.LimitFlags = 0x2000;   // kill everything in the job when the job is closed
      SetInformationJobObject(job, 9, ref limits, Marshal.SizeOf(typeof(EXTENDED_LIMITS)));

      var si = new STARTUPINFO();
      si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
      si.lpDesktop = "WinSta0\\" + desktopName;
      PROCESS_INFORMATION pi;
      // started suspended so that it is inside the job before it can start anything itself; no console window
      if (!CreateProcess(null, new StringBuilder(commandLine), IntPtr.Zero, IntPtr.Zero, false, 0x00000004 | 0x08000000,
            IntPtr.Zero, directory, ref si, out pi))
        throw new Win32Exception(Marshal.GetLastWin32Error(), "could not start the test on the separate desktop");
      AssignProcessToJobObject(job, pi.hProcess);
      ResumeThread(pi.hThread);
      int code = -2;
      if (WaitForSingleObject(pi.hProcess, (uint)timeoutSeconds * 1000) == 0) GetExitCodeProcess(pi.hProcess, out code);
      CloseHandle(pi.hThread);
      CloseHandle(pi.hProcess);
      return code;
    }
    finally {
      TerminateJobObject(job, 1);
      CloseHandle(job);
      CloseDesktop(desktop);
    }
  }
}
"@

# Runs "<script> <arguments>" on a separate desktop, prints what it printed, and leaves its exit code
# in $script:HiddenExit (0 = all good, 1 = the script failed, -2 = it did not finish in time).
function Invoke-OnHiddenDesktop($script, $arguments, $timeoutSeconds = 900) {
  $logFile = Join-Path $env:TEMP ('wp-hidden-' + [Guid]::NewGuid().ToString('N') + '.log')
  $inner = "`$global:c = 0; & { try { & '$script' $arguments } catch { (`$_ | Out-String); `$global:c = 1 } } *> '$logFile'; exit `$global:c"
  $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($inner))
  $env:WORKPANEL_TEST_DESKTOP = '1'      # tells the script it is already where it should be
  try {
    $script:HiddenExit = [HiddenDesktop]::Run("WorkpanelTest$PID", "powershell.exe -NoProfile -ExecutionPolicy Bypass -EncodedCommand $encoded",
      (Get-Location).Path, $timeoutSeconds)
  }
  finally { Remove-Item Env:WORKPANEL_TEST_DESKTOP -ErrorAction SilentlyContinue }
  if (Test-Path $logFile) { Get-Content $logFile; Remove-Item $logFile -ErrorAction SilentlyContinue }
  if ($script:HiddenExit -eq -2) { "TIMEOUT: the test did not finish in $timeoutSeconds seconds and was stopped" }
}
