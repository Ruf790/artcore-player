"""The playlist panel on the right: tabs, search, the files with their lengths, the buttons under them.
It floats over the picture or stands beside it (the pin)."""
from __future__ import annotations

import os

from PySide6.QtCore import QEvent, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QStyle,
                               QStyledItemDelegate, QTabBar, QVBoxLayout, QWidget)

from . import style
from .i18n import t
from .playlists import is_url
from .widgets import ctl_button, fmt_time

PATH, LENGTH, STATE = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2      # STATE: "" | now | gone


def shown_name(path: str) -> str:
    return path if is_url(path) else os.path.basename(os.path.normpath(path)) or path


class _Search(QLineEdit):
    """The letters typed here are not the keys of the player."""
    play = Signal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.play.emit()
        elif e.key() == Qt.Key_Escape:
            self.clear()
            self.clearFocus()
        else:
            super().keyPressEvent(e)
        e.accept()


class _Row(QStyledItemDelegate):
    """Icon, number and name (two lines at most), the length at the right."""
    PAD, ICON, GAP = 8, 20, 8
    FLAGS = Qt.AlignLeft | Qt.AlignVCenter | Qt.TextWrapAnywhere

    def _name_rect(self, opt, index) -> QRect:
        r = opt.rect
        w = QFontMetrics(opt.font).horizontalAdvance(index.data(LENGTH) or "")
        left = r.left() + self.PAD + self.ICON + self.GAP
        return QRect(left, r.top(), max(40, r.right() - self.PAD - left - (w + 12 if w else 0)), r.height())

    @staticmethod
    def _bold(font: QFont) -> QFont:
        f = QFont(font)
        f.setBold(True)
        return f

    def sizeHint(self, opt, index):
        lw = self.parent()
        opt.rect = QRect(0, 0, lw.viewport().width(), 40)
        # measured in bold: the row does not jump when its file starts
        fm = QFontMetrics(self._bold(opt.font))
        two = fm.horizontalAdvance(index.data(Qt.DisplayRole)) > self._name_rect(opt, index).width() - 2
        return QSize(60, fm.lineSpacing() * (2 if two else 1) + 14)

    def paint(self, p: QPainter, opt, index):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        state = index.data(STATE)
        box = opt.rect.adjusted(1, 1, -1, -1)
        sel, over = bool(opt.state & QStyle.State_Selected), bool(opt.state & QStyle.State_MouseOver)
        if sel or over:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(13, 110, 253, 90) if sel else QColor(255, 255, 255, 22))
            p.drawRoundedRect(box, 8, 8)
        ic = style.icon("fa6s.play", style.ACCENT_LIGHT) if state == "now" else index.data(Qt.DecorationRole)
        if ic is not None and not ic.isNull():
            ic.paint(p, QRect(opt.rect.left() + self.PAD, opt.rect.center().y() - self.ICON // 2, self.ICON, self.ICON))
        r = self._name_rect(opt, index)
        p.setFont(self._bold(opt.font) if state == "now" else opt.font)
        p.setPen(QColor(style.ACCENT_LIGHT if state == "now" else "#6b7280" if state == "gone" else style.TEXT))
        fm = p.fontMetrics()
        text = fm.elidedText(index.data(Qt.DisplayRole), Qt.ElideMiddle, int(r.width() * 1.9)) \
            if fm.horizontalAdvance(index.data(Qt.DisplayRole)) > r.width() else index.data(Qt.DisplayRole)
        p.drawText(r, self.FLAGS, text)
        length = index.data(LENGTH)
        if length:
            p.setFont(opt.font)
            p.setPen(QColor(style.ACCENT_LIGHT if state == "now" else style.MUTED))
            p.drawText(opt.rect.adjusted(0, 0, -self.PAD, 0), Qt.AlignRight | Qt.AlignVCenter, length)
        p.restore()


class _Files(QListWidget):
    moved = Signal(list, int)                # rows, the row they go before
    dropped = Signal(list, int)              # paths from Explorer, the row

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("playlist")
        self.setFocusPolicy(Qt.NoFocus)
        self.setMouseTracking(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setResizeMode(QListWidget.Adjust)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setItemDelegate(_Row(self))
        self._line = -1                      # y of the drop line
        self.hint = ""

    def rows(self) -> list[int]:
        return sorted(i.row() for i in self.selectionModel().selectedRows())

    def _place(self, pos) -> tuple[int, int]:
        """The row a drop goes before, and the y of the line between the rows."""
        it = self.itemAt(pos)
        if it is None:
            last = next((self.item(i) for i in reversed(range(self.count())) if not self.item(i).isHidden()), None)
            return self.count(), self.visualItemRect(last).bottom() + 1 if last else 0
        r = self.visualItemRect(it)
        after = pos.y() > r.center().y()
        return self.row(it) + after, r.bottom() + 1 if after else r.top()

    def _ours(self, e) -> bool:
        return e.source() is self

    def dragEnterEvent(self, e):
        if self._ours(e) or e.mimeData().hasUrls():
            e.accept()
        else:
            e.ignore()

    def dragMoveEvent(self, e):
        super().dragMoveEvent(e)                      # scrolls at the edges
        if self._ours(e) or e.mimeData().hasUrls():
            self._line = self._place(e.position().toPoint())[1]
            self.viewport().update()
            e.setDropAction(Qt.MoveAction if self._ours(e) else Qt.CopyAction)
            e.accept()

    def dragLeaveEvent(self, e):
        super().dragLeaveEvent(e)
        self._line = -1
        self.viewport().update()

    def dropEvent(self, e):
        at = self._place(e.position().toPoint())[0]
        self._line = -1
        self.stopAutoScroll()
        self.setState(QAbstractItemView.NoState)
        self.viewport().update()
        if self._ours(e):
            e.setDropAction(Qt.CopyAction)            # the list itself removes nothing after the drag
            e.accept()
            self.moved.emit(self.rows(), at)
        elif e.mimeData().hasUrls():
            e.setDropAction(Qt.CopyAction)
            e.accept()
            self.dropped.emit([u.toLocalFile() if u.isLocalFile() else u.toString() for u in e.mimeData().urls()], at)

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self.viewport())
        if self._line >= 0:
            p.setPen(QPen(QColor(style.ACCENT_LIGHT), 2))
            y = min(self.viewport().height() - 1, max(1, self._line))
            p.drawLine(4, y, self.viewport().width() - 4, y)
        if self.hint:
            p.setPen(QColor(style.MUTED))
            p.drawText(self.viewport().rect().adjusted(24, 0, -24, 0), Qt.AlignCenter | Qt.TextWordWrap, self.hint)


class _Tabs(QTabBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setUsesScrollButtons(True)
        self.setMinimumWidth(40)                      # the «+» stands right after the last tab
        self.setIconSize(QSize(10, 10))
        self.setElideMode(Qt.ElideRight)
        self.setStyleSheet(
            f"QTabBar::tab {{ background: transparent; color: {style.MUTED}; padding: 5px 9px; margin: 0; border: none;"
            f" border-bottom: 2px solid transparent; min-width: 40px; max-width: 130px; }}"
            f"QTabBar::tab:hover {{ color: {style.TEXT}; background: rgba(255,255,255,22); }}"
            f"QTabBar::tab:selected {{ color: #ffffff; background: transparent; border-bottom: 2px solid {style.ACCENT}; }}"
            f"QTabBar QToolButton {{ background: {style.PANEL2}; border: none; }}")


class PlaylistPanel(QWidget):
    play = Signal(int)                       # a row of the shown list
    view = Signal(int)                       # another tab
    tab_menu = Signal(int, object)           # tab (-1 = the empty place), global position
    rename = Signal(int)
    file_menu = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground)
        self.docked = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 8)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(2)
        self.title = QLabel(t("playlist"))
        self.title.setStyleSheet("font-weight: 700; font-size: 11pt; padding-left: 6px; background: transparent;")
        head.addWidget(self.title, 1)
        self.pin_btn = ctl_button("fa6s.table-columns", t("pl_pin"), 15)
        self.close_btn = ctl_button("fa6s.xmark", t("close"), 15)
        head.addWidget(self.pin_btn)
        head.addWidget(self.close_btn)
        lay.addLayout(head)
        row = QHBoxLayout()
        row.setSpacing(2)
        self.tabs = _Tabs()
        self.tabs.currentChanged.connect(self.view)
        self.tabs.tabBarDoubleClicked.connect(lambda i: self.rename.emit(i) if i > 0 else None)
        self.tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(
            lambda pos: self.tab_menu.emit(self.tabs.tabAt(pos), self.tabs.mapToGlobal(pos)))
        self.new_btn = ctl_button("fa6s.plus", t("pl_new"), 13)
        row.addWidget(self.tabs)
        row.addWidget(self.new_btn)
        row.addStretch(1)
        lay.addLayout(row)
        self.search = _Search()
        self.search.setFocusPolicy(Qt.ClickFocus)            # never by itself: the keys belong to the player
        self.search.setPlaceholderText(t("pl_search"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(style.icon("fa6s.magnifying-glass", style.MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._filter)
        self.search.play.connect(self._play_first)
        lay.addWidget(self.search)
        self.list = _Files()
        self.list.itemDoubleClicked.connect(lambda it: self.play.emit(self.list.row(it)))
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(lambda pos: self.file_menu.emit(self.list.viewport().mapToGlobal(pos)))
        lay.addWidget(self.list, 1)
        foot = QHBoxLayout()
        foot.setSpacing(0)
        self.add_btn = ctl_button("fa6s.plus", t("pl_add"), 15)
        self.del_btn = ctl_button("fa6s.minus", t("pl_remove") + " (Del)", 15)
        self.sort_btn = ctl_button("fa6s.arrow-down-short-wide", t("pl_sort"), 15)
        self.more_btn = ctl_button("fa6s.ellipsis", t("more"), 15)
        for b in (self.add_btn, self.del_btn, self.sort_btn, self.more_btn):
            if b is not self.del_btn:
                b.setPopupMode(b.ToolButtonPopupMode.InstantPopup)
            foot.addWidget(b)
        foot.addStretch(1)
        self.total = QLabel()
        self.total.setStyleSheet(f"color: {style.MUTED}; background: transparent; padding-right: 4px;")
        foot.addWidget(self.total)
        lay.addLayout(foot)
        self.set_docked(False)
        self.hide()

    def event(self, e):
        # a click beside the rows must not reach the picture under the panel (pause, volume)
        if e.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick, QEvent.Wheel):
            e.accept()
            return True
        return super().event(e)

    def set_docked(self, on: bool):
        self.docked = on
        back = style.PANEL if on else "rgba(15,17,21,228)"
        self.setStyleSheet(f"PlaylistPanel {{ background: {back}; border-left: 1px solid rgba(255,255,255,30); }}")

    def set_pinned(self, on: bool):
        self.pin_btn.setIcon(style.icon("fa6s.table-columns", style.ACCENT_LIGHT if on else "#ffffff"))
        self.pin_btn.setToolTip(t("pl_unpin") if on else t("pl_pin"))

    def set_tabs(self, names: list[str], view: int, playing: int):
        b = self.tabs
        b.blockSignals(True)
        while b.count() > len(names):
            b.removeTab(b.count() - 1)
        while b.count() < len(names):
            b.addTab("")
        for i, n in enumerate(names):
            b.setTabText(i, n.replace("&", "&&"))
            b.setTabToolTip(i, n)
            b.setTabIcon(i, style.icon("fa6s.play", style.ACCENT_LIGHT) if i == playing and i != view else QIcon())
        b.setCurrentIndex(view)
        b.blockSignals(False)

    # ── the files ─────────────────────────────────────────────
    def set_items(self, paths: list[str], current: int, lengths=None, select=(), scroll: bool = True):
        lw = self.list
        at = lw.verticalScrollBar().value()
        lw.setUpdatesEnabled(False)
        lw.clear()
        for i, p in enumerate(paths):
            it = QListWidgetItem(f"{i + 1}.  {shown_name(p)}")
            it.setToolTip(p)
            it.setData(PATH, p)
            ic = style.format_icon(p) or style.icon("fa6s.globe" if is_url(p) else "fa6s.film", style.MUTED)
            it.setIcon(ic)
            it.setData(STATE, "now" if i == current else "")
            lw.addItem(it)
        self.set_lengths(lengths)
        for i in select:
            if 0 <= i < lw.count():
                lw.item(i).setSelected(True)
        self._filter(self.search.text())
        lw.setUpdatesEnabled(True)
        if scroll and 0 <= current < lw.count():
            lw.scrollToItem(lw.item(current), QListWidget.PositionAtCenter)
        else:
            lw.doItemsLayout()
            lw.verticalScrollBar().setValue(at)

    def set_lengths(self, lengths, only: set | None = None):
        """All the rows, or only those of some files."""
        lw = self.list
        total, wait = 0.0, False
        for i in range(lw.count()):
            it = lw.item(i)
            p = it.data(PATH)
            sec = lengths.get(p) if lengths else None
            total += sec or 0
            wait = wait or bool(lengths and lengths.waiting(p))
            if only is None or p in only:
                it.setData(LENGTH, fmt_time(sec) if sec else "")
                if it.data(STATE) != "now":
                    gone = bool(lengths and lengths.missing(p))
                    it.setData(STATE, "gone" if gone else "")
                    it.setToolTip(p + ("\n" + t("pl_gone") if gone else ""))
        n = lw.count()
        self.total.setText(t("pl_total", n) + (" · " + fmt_time(total) + ("…" if wait else "") if total else ""))

    def rows(self) -> list[int]:
        """The chosen files; the ones hidden by the search are never among them."""
        return [r for r in self.list.rows() if not self.list.item(r).isHidden()]

    def _filter(self, text: str):
        words = text.lower().replace("ё", "е").split()
        n = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            name = shown_name(it.data(PATH)).lower().replace("ё", "е")
            on = all(w in name for w in words)
            it.setHidden(not on)
            if not on:
                it.setSelected(False)
            n += on
        self.list.hint = t("pl_empty") if not self.list.count() else t("pl_nothing") if not n else ""
        self.list.viewport().update()

    def _play_first(self):
        for i in range(self.list.count()):
            if not self.list.item(i).isHidden():
                self.play.emit(i)
                return
