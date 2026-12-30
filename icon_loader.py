"""Background loader for per-file icons and thumbnails (J01, A02).

Uses the shell's IShellItemImageFactory through ctypes, which returns the
same picture Explorer shows: thumbnails for images/videos and the real icon
for .exe/.lnk/.ico … at any size. All shell calls run in a worker thread;
only QImage (thread-safe) crosses back to the GUI thread.
"""

import ctypes
import logging
import threading
from collections.abc import Collection
from ctypes import wintypes

from PySide6.QtCore import QCoreApplication, QObject, QThread, QTimer, Signal
from PySide6.QtGui import QImage

log = logging.getLogger(__name__)

SIIGBF_ICONONLY = 0x4

# Waiting requests beyond this are dropped, oldest first; they are requested again
# when next painted. Half the icon cache (file_model), so working through the
# backlog cannot push the thumbnails on screen out of it.
MAX_WAITING = 512

Job = tuple[str, int, bool]  # path, size, icon_only


class _GUID(ctypes.Structure):
    _fields_ = [
        ("d1", wintypes.DWORD),
        ("d2", wintypes.WORD),
        ("d3", wintypes.WORD),
        ("d4", ctypes.c_ubyte * 8),
    ]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", ctypes.c_long),
        ("bmWidth", ctypes.c_long),
        ("bmHeight", ctypes.c_long),
        ("bmWidthBytes", ctypes.c_long),
        ("bmPlanes", wintypes.WORD),
        ("bmBitsPixel", wintypes.WORD),
        ("bmBits", ctypes.c_void_p),
    ]


_ole32 = ctypes.oledll.ole32
_shell32 = ctypes.windll.shell32
_gdi32 = ctypes.windll.gdi32
_shell32.SHCreateItemFromParsingName.argtypes = [
    wintypes.LPCWSTR,
    ctypes.c_void_p,
    ctypes.POINTER(_GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_shell32.SHCreateItemFromParsingName.restype = ctypes.HRESULT
_gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
_gdi32.GetDIBits.argtypes = [
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.UINT,
]
_gdi32.DeleteObject.argtypes = [wintypes.HANDLE]

_GetImage = ctypes.WINFUNCTYPE(
    ctypes.HRESULT, ctypes.c_void_p, _SIZE, ctypes.c_int, ctypes.POINTER(wintypes.HBITMAP)
)
_Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)


def _guid(text: str) -> _GUID:
    g = _GUID()
    _ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    return g


_IID_IShellItemImageFactory = _guid("{bcc18b79-ba16-442f-80c4-8a59c30c463b}")


def _hbitmap_to_qimage(hbm: int) -> QImage:
    """Copy a 32bpp HBITMAP into a QImage, keeping its (premultiplied) alpha.

    QImage.fromHBITMAP drops alpha (Format_RGB32), which turns transparent
    icon corners black, so read the bits ourselves.
    """
    bm = _BITMAP()
    _gdi32.GetObjectW(hbm, ctypes.sizeof(bm), ctypes.byref(bm))
    w, h = bm.bmWidth, bm.bmHeight
    hdr = _BITMAPINFOHEADER()
    hdr.biSize = ctypes.sizeof(hdr)
    hdr.biWidth = w
    hdr.biHeight = -h  # top-down rows
    hdr.biPlanes = 1
    hdr.biBitCount = 32
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = ctypes.windll.user32.GetDC(None)
    try:
        _gdi32.GetDIBits(hdc, hbm, 0, h, buf, ctypes.byref(hdr), 0)
    finally:
        ctypes.windll.user32.ReleaseDC(None, hdc)
    data = buf.raw
    # Some providers return fully opaque bitmaps with alpha=0; treat as opaque.
    fmt = QImage.Format.Format_ARGB32_Premultiplied
    if not any(data[3::4]):
        fmt = QImage.Format.Format_RGB32
    return QImage(data, w, h, w * 4, fmt).copy()


def shell_image(path: str, size: int, icon_only: bool) -> QImage | None:
    """Icon or thumbnail for `path` as Explorer draws it. COM must be initialised."""
    unk = ctypes.c_void_p()
    try:
        _shell32.SHCreateItemFromParsingName(
            path, None, ctypes.byref(_IID_IShellItemImageFactory), ctypes.byref(unk)
        )
    except OSError:
        return None
    vtbl = ctypes.cast(
        ctypes.cast(unk, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p)
    )
    hbm = wintypes.HBITMAP()
    try:
        _GetImage(vtbl[3])(
            unk, _SIZE(size, size), SIIGBF_ICONONLY if icon_only else 0, ctypes.byref(hbm)
        )
    except OSError:
        return None
    finally:
        _Release(vtbl[2])(unk)
    try:
        return _hbitmap_to_qimage(hbm.value)
    finally:
        _gdi32.DeleteObject(hbm)


class _JobQueue:
    """Waiting jobs, newest batch first; within a batch the order is kept.

    Only what gets painted is requested, so the newest batch is what is on screen.
    """

    def __init__(self):
        self._changed = threading.Condition()
        self._jobs: list[Job] = []
        self._closed = False

    def put_first(
        self, batch: Collection[Job], pending: Collection[Job]
    ) -> tuple[list[Job], list[Job]]:
        """Put `batch` ahead of everything waiting -> (jobs queued, old jobs dropped).

        Jobs in `pending` that no longer wait here are being loaded (or failed): skipped.
        """
        with self._changed:
            waiting = set(self._jobs)
            queued = [job for job in batch if job in waiting or job not in pending]
            front = set(queued)
            jobs = queued + [job for job in self._jobs if job not in front]
            keep = max(MAX_WAITING, len(queued))  # never drop what was just painted
            self._jobs = jobs[:keep]
            self._changed.notify()
        return queued, jobs[keep:]

    def get(self) -> Job | None:
        """The next job (blocks while there is none), or None once closed."""
        with self._changed:
            self._changed.wait_for(lambda: self._jobs or self._closed)
            return None if self._closed else self._jobs.pop(0)

    def close(self) -> None:
        with self._changed:
            self._closed = True
            self._changed.notify()


class _Worker(QThread):
    loaded = Signal(str, int, bool, QImage)

    def __init__(self, jobs: _JobQueue, parent=None):
        super().__init__(parent)
        self._jobs = jobs

    def run(self):
        _ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
        try:
            while True:
                job = self._jobs.get()
                if job is None:
                    return
                path, size, icon_only = job
                try:
                    img = shell_image(path, size, icon_only)
                    if img is not None and not img.isNull():
                        self.loaded.emit(path, size, icon_only, img)
                except Exception:  # one bad file must not stop every later icon
                    log.exception("Icon load failed: %s", path)
        finally:
            _ole32.CoUninitialize()


class IconLoader(QObject):
    """App-wide request queue; emits `loaded` on the GUI thread.

    One shared instance (see icon_loader()) serves every panel so a file's
    icon is fetched once no matter how many panels show it.
    """

    loaded = Signal(str, int, bool, QImage)  # path, size, icon_only, image

    def __init__(self):
        super().__init__()
        self._jobs = _JobQueue()
        self._pending: set[Job] = set()  # queued, being loaded, or failed
        self._batch: dict[Job, None] = {}  # requests since the last _send_batch, in order
        self._batch_timer = QTimer(self)
        self._batch_timer.setSingleShot(True)
        self._batch_timer.setInterval(0)  # fires once the current repaint is done
        self._batch_timer.timeout.connect(self._send_batch)
        self._worker = _Worker(self._jobs)
        self._worker.loaded.connect(self._on_loaded)
        self._worker.start()

    def request(self, path: str, size: int, icon_only: bool = True) -> None:
        """Queue an icon; whatever one repaint asks for loads before all earlier requests."""
        self._batch[(path, size, icon_only)] = None
        if not self._batch_timer.isActive():
            self._batch_timer.start()

    def _send_batch(self) -> None:
        batch, self._batch = self._batch, {}
        queued, dropped = self._jobs.put_first(batch, self._pending)
        self._pending.update(queued)
        self._pending.difference_update(dropped)

    def stop(self) -> None:
        self._batch_timer.stop()
        self._jobs.close()
        self._worker.wait(2000)

    def _on_loaded(self, path: str, size: int, icon_only: bool, img: QImage):
        self._pending.discard((path, size, icon_only))
        self.loaded.emit(path, size, icon_only, img)


_instance: IconLoader | None = None


def icon_loader() -> IconLoader:
    global _instance
    if _instance is None:
        _instance = IconLoader()
        app = QCoreApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(_instance.stop)
    return _instance
