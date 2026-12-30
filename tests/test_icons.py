"""Icon loader survives bad files; per-file icons and thumbnails stay within the cache cap."""

import logging
from collections import OrderedDict

import pytest
from PySide6.QtCore import QCoreApplication, QElapsedTimer
from PySide6.QtGui import QImage

import file_model
import icon_loader
from file_model import DirectoryModel, FileEntry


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
