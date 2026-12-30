"""Undo stack: move back, rename back, restore from the recycle bin."""

import os
import stat
import time

from PySide6.QtWidgets import QMessageBox
from send2trash import send2trash

import panel_actions
import undo
from panels import FilePanel
from undo import UndoStack, trash_records


def test_undo_move_and_rename(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "sub" / "b.txt"
    b.parent.mkdir()
    b.write_text("x")
    stack = UndoStack()
    stack.push("移動 a.txt", [("moved", str(a), str(b))])
    assert stack.peek_label() == "移動 a.txt"
    label, errors = stack.undo()
    assert not errors and a.read_text() == "x" and not b.exists()
    assert stack.undo() is None


def test_undo_cross_drive_move_with_read_only_files(tmp_path, monkeypatch):
    def cross_drive_rename(src, dst):
        raise OSError(17, "不同的磁碟機")  # what os.rename does across drives

    monkeypatch.setattr("undo.same_drive", lambda a, b: False)
    orig = tmp_path / "repo"
    moved = tmp_path / "other" / "repo"
    (moved / ".git").mkdir(parents=True)
    obj = moved / ".git" / "obj"
    obj.write_text("o")
    os.chmod(obj, stat.S_IREAD)
    stack = UndoStack()
    stack.push("移動 repo", [("moved", str(orig), str(moved))])
    monkeypatch.setattr(os, "rename", cross_drive_rename)
    _, errors = stack.undo()
    monkeypatch.undo()
    assert not errors and not moved.exists()
    assert (orig / ".git" / "obj").read_text() == "o"


def test_undo_refuses_to_clobber(tmp_path):
    (tmp_path / "old.txt").write_text("someone else")
    (tmp_path / "new.txt").write_text("mine")
    stack = UndoStack()
    stack.push("重新命名", [("renamed", str(tmp_path / "old.txt"), str(tmp_path / "new.txt"))])
    _, errors = stack.undo()
    assert errors and (tmp_path / "old.txt").read_text() == "someone else"


def test_restore_from_recycle_bin(tmp_path):
    f = tmp_path / "trash_me.txt"
    f.write_text("come back")
    records = trash_records([str(f)])
    send2trash(str(f))
    assert not f.exists()
    stack = UndoStack()
    stack.push("刪除", records)
    _, errors = stack.undo()
    assert not errors
    assert f.read_text() == "come back"


def test_restore_waits_for_the_recycle_bin_to_catch_up(tmp_path, monkeypatch):
    f = tmp_path / "late.txt"
    f.write_text("come back")
    records = trash_records([str(f)])
    send2trash(str(f))
    real_find, calls = undo.find_in_recycle_bin, []

    def late_find(*args):
        calls.append(args)
        return real_find(*args) if len(calls) > 3 else None

    monkeypatch.setattr(undo, "find_in_recycle_bin", late_find)
    stack = UndoStack()
    stack.push("刪除", records)
    _, errors = stack.undo()
    assert not errors and len(calls) >= 4
    assert f.read_text() == "come back"


def test_emptied_recycle_bin_does_not_wait_per_file(tmp_path, monkeypatch):
    monkeypatch.setattr(undo, "find_in_recycle_bin", lambda *_: None)
    monkeypatch.setattr(undo, "_RESTORE_WAIT", 0.1)
    stack = UndoStack()
    stack.push("刪除", trash_records([str(tmp_path / f"{i}.txt") for i in range(50)]))
    start = time.monotonic()
    _, errors = stack.undo()
    assert len(errors) == 50
    assert time.monotonic() - start < 1  # 50 x 0.1 s would be 5 s


def test_delete_is_stamped_before_it_starts(qapp, tmp_path, monkeypatch):
    """A big delete takes seconds; its first files must not look older than the record."""
    f = tmp_path / "a.txt"
    f.write_text("x")
    started = []

    def slow_delete(paths):
        time.sleep(0.05)
        started.append(time.time())
        os.remove(paths[0])
        return True, ""

    stack = UndoStack()
    monkeypatch.setattr(panel_actions, "undo_stack", stack)
    monkeypatch.setattr(panel_actions, "delete_to_trash", slow_delete)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    panel = FilePanel(0, None)
    panel._delete([str(f)])
    ((kind, path, stamp), *_) = stack._entries[-1].records
    assert (kind, path) == ("trashed", str(f))
    assert stamp < started[0]


def test_only_deleted_files_are_recorded(qapp, tmp_path, monkeypatch):
    gone, kept = tmp_path / "gone.txt", tmp_path / "kept.txt"
    gone.write_text("x")
    kept.write_text("x")
    stack = UndoStack()
    monkeypatch.setattr(panel_actions, "undo_stack", stack)
    monkeypatch.setattr(
        panel_actions, "delete_to_trash", lambda paths: (os.remove(paths[0]), (False, "使用中"))[1]
    )
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    FilePanel(0, None)._delete([str(gone), str(kept)])
    assert [rec[1] for rec in stack._entries[-1].records] == [str(gone)]
    assert stack.peek_label() == "刪除 1 個項目"
