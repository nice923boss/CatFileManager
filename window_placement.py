"""Keep the main window reachable when a monitor is unplugged.

A saved or live position on a monitor that no longer exists leaves the window
off-screen: the app runs but nothing can be seen or dragged back.
"""

from PySide6.QtCore import QRect

# The window counts as reachable when this much of its title bar is on a screen.
MIN_VISIBLE_WIDTH = 120
TITLE_BAR_HEIGHT = 30


def is_reachable(rect: QRect, screens: list[QRect]) -> bool:
    """True when enough of the title bar strip lies on some screen to drag it."""
    title_bar = QRect(rect.x(), rect.y(), rect.width(), TITLE_BAR_HEIGHT)
    for area in screens:
        visible = title_bar.intersected(area)
        if visible.width() >= min(MIN_VISIBLE_WIDTH, rect.width()) and visible.height() > 0:
            return True
    return False


def center_on(rect: QRect, primary: QRect) -> QRect:
    """Same size as `rect` (shrunk to fit), centred on `primary`."""
    width = min(rect.width(), primary.width())
    height = min(rect.height(), primary.height())
    x = primary.x() + (primary.width() - width) // 2
    y = primary.y() + (primary.height() - height) // 2
    return QRect(x, y, width, height)
