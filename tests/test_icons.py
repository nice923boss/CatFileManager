"""Icon loader: visible first, survives bad files; cached icons stay within the cap."""

import logging
import threading
from collections import OrderedDict

import pytest
from PySide6.QtCore import QCoreApplication, QElapsedTimer
from PySide6.QtGui import QImage

import file_model
import icon_loader
from file_model import DirectoryModel, FileEntry
from panel_widgets import _FileIconView


def _image(size=96):
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(0xFF336699)
    return img


def _wait_until(condition, ms=5000):
    timer = QElapsedTimer()
    timer.start()
    while not condition() and timer.elapsed() < ms:
        QCoreApplication.processEvents()
    return condition()


@pytest.mark.parametrize(
    "error", [ValueError("bad bitmap"), OSError("access violation"), MemoryError()]
)
def test_loader_continues_after_exception(qapp, monkeypatch, caplog, error):
    def fake_shell_image(path, size, icon_only):
        if path == "bad.png":
            raise error
        return _image(size)

    monkeypatch.setattr(icon_loader, "shell_image", fake_shell_image)
    loader = icon_loader.IconLoader()
    loaded = []
    loader.loaded.connect(lambda path, *_: loaded.append(path))
    try:
        with caplog.at_level(logging.ERROR, logger="icon_loader"):
            for path in ("a.png", "bad.png", "b.png", "c.png"):
                loader.request(path, 96, False)
            assert _wait_until(lambda: len(loaded) == 3), loaded
        assert loaded == ["a.png", "b.png", "c.png"]
        assert "bad.png" in caplog.text  # the log names the file that failed
    finally:
        loader.stop()
    assert loader._worker.isFinished()


@pytest.fixture
def held_loader(qapp, monkeypatch):
    """A loader stuck on its first job until `release` is set; `started` lists loads in order."""
    release, started = threading.Event(), []

    def fake_shell_image(path, size, icon_only):
        started.append(path)
        release.wait(5)
        return None if path == "broken" else _image(size)

    monkeypatch.setattr(icon_loader, "shell_image", fake_shell_image)
    loader = icon_loader.IconLoader()

    def paint(*paths):
        for path in paths:
            loader.request(path, 96, False)
        QCoreApplication.processEvents()  # end of this repaint

    paint("first")
    assert _wait_until(lambda: started == ["first"])
    yield loader, paint, release, started
    release.set()
    loader.stop()
    assert loader._worker.isFinished()


def test_newest_repaint_loads_first(held_loader):
    _, paint, release, started = held_loader
    paint("old1", "old2")
    paint("seen1", "seen2", "seen3")
    release.set()
    assert _wait_until(lambda: len(started) == 6)
    assert started == ["first", "seen1", "seen2", "seen3", "old1", "old2"]


def test_scrolling_back_moves_waiting_jobs_ahead(held_loader):
    _, paint, release, started = held_loader
    paint("a", "b", "c")
    paint("d")
    paint("b", "first", "c")  # "first" is being loaded: not queued twice
    release.set()
    assert _wait_until(lambda: len(started) == 5)
    paint("end")
    assert _wait_until(lambda: started[-1] == "end")
    assert started == ["first", "b", "c", "d", "a", "end"]


def test_backlog_is_limited_and_dropped_jobs_can_return(held_loader, monkeypatch):
    _, paint, release, started = held_loader
    monkeypatch.setattr(icon_loader, "MAX_WAITING", 3)
    paint("old1", "old2")
    paint("new1", "new2")  # over the limit: old2 goes
    release.set()
    assert _wait_until(lambda: len(started) == 4)
    assert started == ["first", "new1", "new2", "old1"]
    paint("old2")
    assert _wait_until(lambda: started[-1] == "old2")


def test_one_repaint_is_never_cut_short(held_loader, monkeypatch):
    _, paint, release, started = held_loader
    monkeypatch.setattr(icon_loader, "MAX_WAITING", 3)
    screen = [f"s{i}" for i in range(10)]
    paint(*screen)
    release.set()
    assert _wait_until(lambda: len(started) == 11)
    assert started[1:] == screen


def test_file_without_a_picture_is_tried_once(held_loader):
    _, paint, release, started = held_loader
    release.set()
    paint("broken")
    assert _wait_until(lambda: started[-1] == "broken")
    paint("broken", "end")
    assert _wait_until(lambda: started[-1] == "end")
    assert started == ["first", "broken", "end"]


def test_backlog_cannot_evict_what_is_on_screen():
    assert icon_loader.MAX_WAITING * 2 <= file_model._FILE_ICON_CACHE_MAX


@pytest.mark.parametrize("last", [(96, 54), (54, 96)])
def test_name_fits_below_every_picture(small_cache, last):
    """The view sizes all items like the last one, here a wide or a tall thumbnail."""
    model, _ = small_cache
    model._on_icon_loaded(model._entries[-1].path, 96, False, _image().scaled(*last))
    view = _FileIconView()
    view.setModel(model)
    view.resize(600, 600)
    view.doItemsLayout()
    needed = _FileIconView.ICON_SIZE + view.fontMetrics().height()
    assert view.visualRect(model.index(0, 0)).height() >= needed


class _FakeLoader:
    def __init__(self):
        self.requests = []

    def request(self, path, size, icon_only=True):
        self.requests.append(path)


@pytest.fixture
def small_cache(qapp, monkeypatch):
    """A model showing 20 pictures as large icons, with room for 8 cached thumbnails."""
    model = DirectoryModel()
    model.set_icon_size(96)
    model._entries = [
        FileEntry(f"{i}.png", rf"C:\pics\{i}.png", False, 1, 0, ".png") for i in range(20)
    ]
    model._rebuild_row_index()
    loader = _FakeLoader()
    monkeypatch.setattr(file_model, "icon_loader", lambda: loader)
    monkeypatch.setattr(file_model, "_file_icon_cache", OrderedDict())
    monkeypatch.setattr(file_model, "_FILE_ICON_CACHE_MAX", 8)
    return model, loader


def _show(model, entry):
    """Paint, receive the loaded thumbnail, paint again (what scrolling to it does)."""
    model._get_icon(entry)
    model._on_icon_loaded(entry.path, 96, False, _image())
    return model._get_icon(entry)


def test_thumbnails_are_not_kept_beyond_the_cap(small_cache):
    model, loader = small_cache
    for entry in model._entries:
        _show(model, entry)
    cached = {icon.cacheKey() for icon in file_model._file_icon_cache.values()}
    assert len(cached) == 8
    held = {e._icon.cacheKey() for e in model._entries if e._icon is not None}
    assert held <= cached  # no entry keeps an evicted thumbnail alive


def test_evicted_thumbnail_is_loaded_again(small_cache):
    model, loader = small_cache
    for entry in model._entries:
        _show(model, entry)
    first, last = model._entries[0], model._entries[-1]
    loader.requests.clear()
    model._get_icon(last)
    assert loader.requests == []  # still cached
    model._get_icon(first)
    assert loader.requests == [first.path]
    model._on_icon_loaded(first.path, 96, False, _image())
    icon = model._get_icon(first)
    assert icon.cacheKey() == next(reversed(file_model._file_icon_cache.values())).cacheKey()


def test_visible_thumbnail_is_not_evicted(small_cache):
    model, loader = small_cache
    visible = model._entries[0]
    icon = _show(model, visible)
    for entry in model._entries[1:]:
        _show(model, entry)
        assert model._get_icon(visible).cacheKey() == icon.cacheKey()
    assert loader.requests.count(visible.path) == 1


def test_shared_icon_is_kept_on_the_entry(qapp):
    model = DirectoryModel()
    entry = FileEntry("a.txt", r"C:\a.txt", False, 1, 0, ".txt")
    assert model._get_icon(entry) is model._get_icon(entry)


def test_shortcut_keeps_its_badge(small_cache):
    model, loader = small_cache
    lnk = FileEntry("App.lnk", r"C:\pics\App.lnk", False, 1, 0, ".lnk")
    model._entries.append(lnk)
    model._rebuild_row_index()
    model._get_icon(lnk)
    model._on_icon_loaded(lnk.path, 96, True, _image())
    plain = next(iter(file_model._file_icon_cache.values()))
    badged = model._get_icon(lnk)
    assert badged.cacheKey() != plain.cacheKey()
    assert model._get_icon(lnk).cacheKey() == badged.cacheKey()  # badge is not redrawn
