from PySide6.QtCore import QRect

from window_placement import center_on, is_reachable

LAPTOP = QRect(0, 0, 1920, 1032)
EXTERNAL_RIGHT = QRect(1920, 0, 2560, 1400)


def test_window_on_unplugged_monitor_is_unreachable():
    win = QRect(2200, 100, 1400, 800)
    assert is_reachable(win, [LAPTOP, EXTERNAL_RIGHT])
    assert not is_reachable(win, [LAPTOP])


def test_partly_visible_title_bar_counts():
    win = QRect(1800, 100, 1400, 800)  # 120 px still on the laptop
    assert is_reachable(win, [LAPTOP])
    assert not is_reachable(QRect(1850, 100, 1400, 800), [LAPTOP])


def test_title_bar_above_screen_is_unreachable():
    assert not is_reachable(QRect(100, -900, 1400, 800), [LAPTOP])


def test_lost_window_is_centred_on_primary():
    moved = center_on(QRect(2200, 100, 1400, 800), LAPTOP)
    assert moved == QRect(260, 116, 1400, 800)


def test_centre_shrinks_window_larger_than_screen():
    moved = center_on(QRect(3000, 0, 2500, 1400), LAPTOP)
    assert moved == LAPTOP


def test_main_window_restores_onto_primary(qapp, monkeypatch, tmp_path):
    from PySide6.QtGui import QGuiApplication

    import file_manager

    saved = {"window": {"x": 50000, "y": 50000, "width": 900, "height": 600}}
    real_load = file_manager.load_settings

    def fake_load():
        s = real_load()
        s.update(saved)
        return s

    monkeypatch.setattr(file_manager, "load_settings", fake_load)
    monkeypatch.setattr(file_manager, "save_settings", lambda _s: None)
    win = file_manager.FileManagerWindow()
    area = QGuiApplication.primaryScreen().availableGeometry()
    assert area.contains(win.geometry().center())
    win.close()


def test_shown_window_moved_off_screen_comes_back(qapp, monkeypatch):
    from PySide6.QtGui import QGuiApplication

    import file_manager

    monkeypatch.setattr(file_manager, "save_settings", lambda _s: None)
    win = file_manager.FileManagerWindow()
    win.show()
    qapp.processEvents()
    win.move(60000, 60000)  # as if its monitor had been unplugged
    qapp.processEvents()
    win.ensure_on_screen()
    qapp.processEvents()
    area = QGuiApplication.primaryScreen().availableGeometry()
    assert area.contains(win.frameGeometry().topLeft())
    win.close()
