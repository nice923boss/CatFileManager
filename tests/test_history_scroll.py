"""Back / Forward return to where the list was scrolled, not to the top."""

import pytest
from PySide6.QtCore import QCoreApplication, QElapsedTimer

from panels import FilePanel


def _settle(panel: FilePanel) -> None:
    timer = QElapsedTimer()
    timer.start()
    while panel.model.is_loading() and timer.elapsed() < 5000:
        QCoreApplication.processEvents()
    for _ in range(5):  # delayed item layout and any queued scroll restore
        QCoreApplication.processEvents()


@pytest.fixture
def tree(tmp_path):
    big = tmp_path / "big"
    big.mkdir()
    for i in range(300):
        (big / f"file_{i:03d}.txt").write_text("x")
    (big / "zz_sub").mkdir()
    for i in range(300):
        (big / "zz_sub" / f"inner_{i:03d}.txt").write_text("x")
    return big


@pytest.mark.parametrize("mode", ["details", "icons"])
def test_back_and_forward_restore_scroll(qapp, tree, mode):
    panel = FilePanel(0, None)
    panel.resize(600, 400)
    panel.show()
    panel.set_view_mode(mode)
    panel.navigate_to(str(tree))
    _settle(panel)
    bar = panel.view().verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum() // 2)
    outer = bar.value()

    panel.navigate_to(str(tree / "zz_sub"))
    _settle(panel)
    assert bar.value() == 0  # a new folder starts at the top
    bar.setValue(bar.maximum() // 3)
    inner = bar.value()
    assert inner not in (0, outer)

    panel._go_back()
    _settle(panel)
    assert bar.value() == outer

    panel._go_forward()
    _settle(panel)
    assert bar.value() == inner
    panel.close()


def test_refresh_keeps_scroll(qapp, tree):
    panel = FilePanel(0, None)
    panel.resize(600, 400)
    panel.show()
    panel.navigate_to(str(tree))
    _settle(panel)
    bar = panel.view().verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    before = bar.value()
    panel.model.refresh()  # also what the folder watcher triggers
    _settle(panel)
    assert bar.value() == before
    panel.close()


def test_back_before_new_folder_loaded(qapp, tree):
    panel = FilePanel(0, None)
    panel.resize(600, 400)
    panel.show()
    panel.navigate_to(str(tree))
    _settle(panel)
    bar = panel.view().verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    outer = bar.value()
    panel.navigate_to(str(tree / "zz_sub"))
    panel._go_back()  # zz_sub has not finished loading
    _settle(panel)
    assert bar.value() == outer
    panel._go_forward()
    _settle(panel)
    assert bar.value() == 0  # zz_sub was never scrolled
    panel.close()


@pytest.mark.parametrize("mode", ["details", "icons"])
def test_back_from_short_folder(qapp, tree, mode):
    # The short folder shrinks the scroll range to 0 before the long list returns.
    (tree / "aa_small").mkdir()
    (tree / "aa_small" / "one.txt").write_text("x")
    panel = FilePanel(0, None)
    panel.resize(600, 400)
    panel.show()
    panel.set_view_mode(mode)
    panel.navigate_to(str(tree))
    _settle(panel)
    bar = panel.view().verticalScrollBar()
    bar.setValue(bar.maximum() * 3 // 4)
    outer = bar.value()
    panel.navigate_to(str(tree / "aa_small"))
    _settle(panel)
    assert bar.maximum() == 0
    panel._go_back()
    _settle(panel)
    assert bar.value() == outer
    panel.close()


@pytest.mark.parametrize("mode", ["details", "icons"])
def test_go_up_restores_parent_scroll(qapp, tree, mode):
    panel = FilePanel(0, None)
    panel.resize(600, 400)
    panel.show()
    panel.set_view_mode(mode)
    panel.navigate_to(str(tree))
    _settle(panel)
    bar = panel.view().verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    outer = bar.value()
    panel.navigate_to(str(tree / "zz_sub"))
    _settle(panel)
    bar.setValue(bar.maximum() // 3)
    panel._go_up()
    _settle(panel)
    assert bar.value() == outer
    panel.close()


def test_go_up_to_unvisited_parent_starts_at_top(qapp, tree):
    panel = FilePanel(0, None)
    panel.resize(600, 400)
    panel.show()
    panel.navigate_to(str(tree / "zz_sub"))
    _settle(panel)
    bar = panel.view().verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    panel._go_up()
    _settle(panel)
    assert bar.value() == 0
    panel.close()
