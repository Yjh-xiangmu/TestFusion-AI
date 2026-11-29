using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;

public static class TestFusionProcessTree
{
    private const uint SnapshotProcess = 0x00000002;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct ProcessEntry
    {
        public uint Size;
        public uint Usage;
        public int ProcessId;
        public IntPtr DefaultHeap;
        public uint ModuleId;
        public uint Threads;
        public int ParentProcessId;
        public int Priority;
        public uint Flags;

        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
        public string Executable;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint processId);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern bool Process32FirstW(IntPtr snapshot, ref ProcessEntry entry);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern bool Process32NextW(IntPtr snapshot, ref ProcessEntry entry);

    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    public static void Stop(Process root)
    {
        var descendants = new Dictionary<int, List<int>>();
        IntPtr snapshot = CreateToolhelp32Snapshot(SnapshotProcess, 0);
        if (snapshot == new IntPtr(-1))
        {
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }

        DateTime snapshotTime = DateTime.UtcNow;
        try
        {
            var entry = new ProcessEntry();
            entry.Size = (uint)Marshal.SizeOf(typeof(ProcessEntry));
            if (!Process32FirstW(snapshot, ref entry))
            {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            do
            {
                if (entry.ProcessId == entry.ParentProcessId)
                {
                    continue;
                }
                List<int> children;
                if (!descendants.TryGetValue(entry.ParentProcessId, out children))
                {
                    children = new List<int>();
                    descendants.Add(entry.ParentProcessId, children);
                }
                children.Add(entry.ProcessId);
            } while (Process32NextW(snapshot, ref entry));
        }
        finally
        {
            CloseHandle(snapshot);
        }

        StopWithChildren(root, root.StartTime.ToUniversalTime(), snapshotTime, descendants);
    }

    private static void StopWithChildren(Process process, DateTime startTime, DateTime snapshotTime,
        Dictionary<int, List<int>> descendants)
    {
        List<int> children;
        if (descendants.TryGetValue(process.Id, out children))
        {
            foreach (int id in children)
            {
                try
                {
                    using (Process child = Process.GetProcessById(id))
                    {
                        DateTime childStartTime = child.StartTime.ToUniversalTime();
                        if (childStartTime >= startTime && childStartTime <= snapshotTime)
                        {
                            StopWithChildren(child, childStartTime, snapshotTime, descendants);
                        }
                    }
                }
                catch (ArgumentException)
                {
                    // The descendant exited after the snapshot was taken.
                }
            }
        }
        if (!process.HasExited)
        {
            process.Kill();
        }
    }
}
