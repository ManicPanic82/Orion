"""Fail-closed Windows Job Object containment for approved child processes.

The job is configured with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`` and a bounded
active-process limit, so closing the job handle terminates the launched process
and every descendant that inherited job membership. Callers must start the
child suspended, assign it to the job, and only then resume it; if assignment
cannot be established the caller must terminate the still-suspended child.

Only Windows is supported. ``WindowsJob()`` raises :class:`WindowsJobError` on
other platforms so callers fail closed rather than silently running unconfined.
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

# Process access rights used to open a launched child for job assignment and
# liveness checks.
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100
PROCESS_SUSPEND_RESUME = 0x0800
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class WindowsJobError(OSError):
    """A process could not be placed in a kill-on-close Windows job."""


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _BasicAccountingInformation(ctypes.Structure):
    _fields_ = [
        ("TotalUserTime", ctypes.c_longlong),
        ("TotalKernelTime", ctypes.c_longlong),
        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
        ("TotalPageFaultCount", wintypes.DWORD),
        ("TotalProcesses", wintypes.DWORD),
        ("ActiveProcesses", wintypes.DWORD),
        ("TotalTerminatedProcesses", wintypes.DWORD),
    ]


class _ThreadEntry32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", ctypes.c_long),
        ("tpDeltaPri", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
    ]


def _kernel32() -> ctypes.WinDLL:
    """Return kernel32 with handle-safe argument/return types applied.

    ``CreateJobObjectW`` and ``CreateToolhelp32Snapshot`` return 64-bit handles.
    Without an explicit ``restype`` ctypes truncates them to a 32-bit int, which
    produces an invalid handle and makes every later call fail. Every handle
    entry point below is therefore typed explicitly.
    """
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.QueryInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k32.QueryInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateJobObject.restype = wintypes.BOOL
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Thread32First.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ThreadEntry32)]
    k32.Thread32First.restype = wintypes.BOOL
    k32.Thread32Next.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ThreadEntry32)]
    k32.Thread32Next.restype = wintypes.BOOL
    k32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenThread.restype = wintypes.HANDLE
    k32.ResumeThread.argtypes = [wintypes.HANDLE]
    k32.ResumeThread.restype = wintypes.DWORD
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


_K32 = None


def _k32() -> ctypes.WinDLL:
    global _K32
    if _K32 is None:
        _K32 = _kernel32()
    return _K32


def open_process_handle(pid: int, access: int) -> int:
    """Open ``pid`` with ``access``; raise :class:`WindowsJobError` on failure."""
    handle = _k32().OpenProcess(access, False, pid)
    if not handle:
        raise WindowsJobError(ctypes.get_last_error(), f"OpenProcess failed for pid {pid}")
    return handle


def close_handle(handle: int) -> None:
    if handle:
        _k32().CloseHandle(handle)


_STILL_ACTIVE = 259


def pid_is_alive(pid: int) -> bool:
    """Return True only while ``pid`` names a process that has not exited.

    A terminated process object can remain openable until every handle to it is
    released, so opening the process is not sufficient evidence of liveness.
    The exit code is authoritative.
    """
    try:
        handle = open_process_handle(pid, PROCESS_QUERY_LIMITED_INFORMATION)
    except WindowsJobError:
        return False
    try:
        exit_code = wintypes.DWORD()
        if not _k32().GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return int(exit_code.value) == _STILL_ACTIVE
    finally:
        close_handle(handle)


class WindowsJob:
    """A kill-on-close Job Object with a bounded descendant process count.

    Processes must be started suspended, assigned, and only then resumed. If
    assignment is unavailable in the host's job hierarchy, callers must fail
    closed and terminate the still-suspended child.
    """

    _JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION = 1
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _TH32CS_SNAPTHREAD = 0x00000004
    _THREAD_SUSPEND_RESUME = 0x0002
    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    def __init__(self, *, max_processes: int = 16) -> None:
        if os.name != "nt":
            raise WindowsJobError("Windows Job Objects are unavailable on this platform")
        if max_processes < 1:
            raise WindowsJobError("max_processes must be >= 1")
        self._max_processes = int(max_processes)
        self._kernel32 = _k32()
        self._handle = self._kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            self._raise_last_error("CreateJobObjectW failed")
        self._configure()

    def _configure(self) -> None:
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = (
            self._JOB_OBJECT_LIMIT_ACTIVE_PROCESS | self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        info.BasicLimitInformation.ActiveProcessLimit = self._max_processes
        if not self._kernel32.SetInformationJobObject(
            self._handle,
            self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            self._raise_last_error("could not apply Job Object process limits")

    @property
    def handle(self) -> int | None:
        return self._handle

    def assign_and_resume(self, process_handle: int, process_id: int) -> None:
        """Assign an already-open process to the job, then resume its main thread."""
        if not self._kernel32.AssignProcessToJobObject(
            self._handle, wintypes.HANDLE(process_handle)
        ):
            self._raise_last_error("process could not be assigned to its Job Object")
        thread = self._open_primary_thread(process_id)
        try:
            if self._kernel32.ResumeThread(thread) == 0xFFFFFFFF:
                self._raise_last_error("suspended process thread could not be resumed")
        finally:
            self._kernel32.CloseHandle(thread)

    def _open_primary_thread(self, process_id: int):
        snapshot = self._kernel32.CreateToolhelp32Snapshot(self._TH32CS_SNAPTHREAD, 0)
        if snapshot == self._INVALID_HANDLE_VALUE:
            self._raise_last_error("could not enumerate the suspended process thread")
        try:
            entry = _ThreadEntry32()
            entry.dwSize = ctypes.sizeof(entry)
            found = self._kernel32.Thread32First(snapshot, ctypes.byref(entry))
            while found:
                if entry.th32OwnerProcessID == process_id:
                    handle = self._kernel32.OpenThread(
                        self._THREAD_SUSPEND_RESUME, False, entry.th32ThreadID
                    )
                    if handle:
                        return handle
                found = self._kernel32.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            self._kernel32.CloseHandle(snapshot)
        raise WindowsJobError("the suspended process primary thread was not found")

    def terminate(self, exit_code: int = 1) -> bool:
        """Terminate every process currently in the job."""
        return bool(self._kernel32.TerminateJobObject(self._handle, exit_code))

    def active_processes(self) -> int | None:
        info = _BasicAccountingInformation()
        if not self._kernel32.QueryInformationJobObject(
            self._handle,
            self._JOB_OBJECT_BASIC_ACCOUNTING_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
            None,
        ):
            return None
        return int(info.ActiveProcesses)

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None

    def _raise_last_error(self, message: str) -> None:
        error = ctypes.get_last_error()
        self.close()
        raise WindowsJobError(error, message)

    def __enter__(self) -> WindowsJob:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()
