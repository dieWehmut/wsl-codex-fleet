import ctypes
import sys
from types import TracebackType
from typing import NoReturn


class UnsupportedPlatformError(RuntimeError):
    pass


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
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


def _raise_last_error() -> NoReturn:
    raise ctypes.WinError(ctypes.get_last_error())


class _Kernel32:
    def __init__(self) -> None:
        self._dll = ctypes.WinDLL("kernel32", use_last_error=True)
        self._dll.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        self._dll.CreateJobObjectW.restype = ctypes.c_void_p
        self._dll.SetInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32
        ]
        self._dll.SetInformationJobObject.restype = ctypes.c_int
        self._dll.OpenProcess.argtypes = [
            ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32
        ]
        self._dll.OpenProcess.restype = ctypes.c_void_p
        self._dll.AssignProcessToJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p
        ]
        self._dll.AssignProcessToJobObject.restype = ctypes.c_int
        self._dll.CloseHandle.argtypes = [ctypes.c_void_p]
        self._dll.CloseHandle.restype = ctypes.c_int

    def create_job(self) -> int:
        handle = self._dll.CreateJobObjectW(None, None)
        if not handle:
            _raise_last_error()
        return handle

    def set_kill_on_close(self, job: int) -> None:
        info = _ExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = 0x2000
        result = self._dll.SetInformationJobObject(
            job, 9, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not result:
            _raise_last_error()

    def open_process(self, pid: int) -> int:
        handle = self._dll.OpenProcess(0x0100 | 0x0001, False, pid)
        if not handle:
            _raise_last_error()
        return handle

    def assign(self, job: int, process: int) -> None:
        if not self._dll.AssignProcessToJobObject(job, process):
            _raise_last_error()

    def close_handle(self, handle: int) -> None:
        if not self._dll.CloseHandle(handle):
            _raise_last_error()


class WindowsJob:
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise UnsupportedPlatformError("Windows Job Objects require Windows")
        self._api = _Kernel32()
        self._job: int | None = self._api.create_job()
        self._attached = False
        try:
            self._api.set_kill_on_close(self._job)
        except BaseException:
            try:
                self.close()
            except Exception:
                pass
            raise

    def attach(self, pid: int) -> None:
        if type(pid) is not int:
            raise TypeError("pid must be an int")
        if not 0 < pid <= 0xFFFFFFFF:
            raise ValueError("pid must be a positive 32-bit process ID")
        if self._job is None:
            raise RuntimeError("job is closed")
        if self._attached:
            raise RuntimeError("a process is already attached")
        process = self._api.open_process(pid)
        try:
            self._api.assign(self._job, process)
            self._attached = True
        finally:
            self._api.close_handle(process)

    def close(self) -> None:
        if self._job is None:
            return
        self._api.close_handle(self._job)
        self._job = None
        self._attached = False

    def __enter__(self) -> "WindowsJob":
        if self._job is None:
            raise RuntimeError("job is closed")
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass
