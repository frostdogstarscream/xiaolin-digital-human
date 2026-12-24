"""Passive, per-connection WLAN timing witness for an isolated 4090 experiment.

Only the fixed ACM notification header is inspected. No profile or scan list
queries, packet capture, identifiers in reports, or changes to adapter state.
"""
import ctypes
import time


WLAN_ACM = 8
NOTICE_MAX = 1024
NOTICE_NAMES = {7: 'scan_complete', 8: 'scan_fail', 9: 'connection_start',
                10: 'connection_complete', 11: 'connection_attempt_fail',
                20: 'disconnecting', 21: 'disconnected', 26: 'scan_list_refresh'}


class NoticeHeader(ctypes.Structure):
    # Exactly the public leading fields. Size and the data pointer follow this
    # prefix in L2_NOTIFICATION_DATA. They are deliberately not exposed here.
    _fields_ = [('source', ctypes.c_uint32), ('code', ctypes.c_uint32),
                ('interface', ctypes.c_ubyte * 16)]


def notice_time():
    return [time.time_ns() // 1000000, time.monotonic_ns() // 1000000]


class RadioWitness:
    def __init__(self):
        self.handle = ctypes.c_void_p()
        self.active = False
        self.failed = False
        self.truncated = False
        self.events = []

    def _notification(self, header, _context):
        try:
            if not self.active or not header:
                return
            data = header.contents
            if data.source != WLAN_ACM or data.code not in NOTICE_NAMES:
                return
            if bytes(data.interface) != self.interface:
                return
            if len(self.events) >= NOTICE_MAX:
                self.truncated = True
                return
            self.events.append([*notice_time(), data.code])
        except Exception:
            self.failed = True

    @staticmethod
    def _require(result):
        if result:
            raise OSError(int(result), "WLAN timing witness unavailable")

    @classmethod
    def start(cls):
        # Bound to the separately verified WLAN route. No enumeration.
        observer = cls()
        dll = ctypes.WinDLL('wlanapi.dll', winmode=0x800)
        ip = ctypes.WinDLL('iphlpapi.dll', winmode=0x800)
        dword, ptr = ctypes.c_uint32, ctypes.c_void_p
        def api(function, *args):
            function.argtypes = list(args)
            function.restype = dword
            return function
        luid = ctypes.c_uint64()
        interface = (ctypes.c_ubyte * 16)()
        observer._require(api(ip.ConvertInterfaceIndexToLuid, dword, ptr)(12, ctypes.byref(luid)))
        observer._require(api(ip.ConvertInterfaceLuidToGuid, ptr, ptr)(ctypes.byref(luid), interface))
        observer.interface = bytes(interface)
        if not any(observer.interface):
            raise ValueError("Missing receiver adapter")
        observer._callback = ctypes.WINFUNCTYPE(None, ctypes.POINTER(NoticeHeader), ptr)(observer._notification)
        observer._register = api(dll.WlanRegisterNotification, ptr, dword, ctypes.c_int, ptr, ptr, ptr, ptr)
        observer._close = api(dll.WlanCloseHandle, ptr, ptr)
        version = dword()
        connect = api(dll.WlanOpenHandle, dword, ptr, ptr, ptr)
        observer._require(connect(2, None, ctypes.byref(version), ctypes.byref(observer.handle)))
        try:
            if version.value != 2:
                raise ValueError("Unexpected wireless API version")
            observer._require(observer._register(observer.handle, WLAN_ACM, 0, observer._callback,
                                                 None, None, None))
            observer.begin = notice_time()
            observer.active = True
            return observer
        except BaseException:
            observer._close(observer.handle, None)
            raise

    def result(self):
        if not self.active:
            raise ValueError("Inactive observer")
        self.active = False
        # Neither unregister nor close from within a notification callback.
        try:
            self._require(self._register(self.handle, 0, 0, None, None, None, None))
        finally:
            self._require(self._close(self.handle, None))
        return dict(begin=self.begin, end=notice_time(), events=list(self.events),
                    overflow=self.truncated, callback_error=self.failed)
