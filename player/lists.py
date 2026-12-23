"""2.0: two small windows beside the film — the bookmarks (with their frames) and the lines of the subtitles."""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import APP_TITLE, config, phrases, style
from .i18n import t
from .widgets import fmt_time

FRAME = QSize(144, 81)


class _ListDialog(QDialog):
    def __init__(self, win, title: str, size: QSize):
        super().__init__(win)
        self.win = win
        self.setWindowTitle(title + " — " + APP_TITLE)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.resize(size)
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(14, 12, 14, 12)
        self.lay.setSpacing(8)
        self.list = QListWidget()
        self.list.setObjectName("playlist")
        self.list.setWordWrap(True)
        self.list.setStyleSheet(f"QListWidget#playlist {{ background: {style.PANEL}; border: 1px solid {style.BORDER};"
                                " border-radius: 10px; padding: 4px; }")
        self.list.itemActivated.connect(self.jump)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setAlignment(Qt.AlignCenter)
        self.note.setStyleSheet(f"color: {style.MUTED}; padding: 24px;")
        self.note.hide()

    def jump(self, it=None):
        it = it or self.list.currentItem()
        if it is not None:
            self.go(it)


class BookmarksDialog(_ListDialog):
    def __init__(self, win):
        super().__init__(win, t("bookmarks"), QSize(480, 520))
        self.list.setIconSize(FRAME)
        self.lay.addWidget(self.list, 1)
        self.lay.addWidget(self.note, 1)
        row = QHBoxLayout()
        for icon, text, slot in (("fa6s.plus", t("bm_add"), win.add_bookmark), ("fa6s.pen", t("bm_rename"), self.rename),
                                 ("fa6s.trash", t("bm_delete"), self.remove)):
            b = QPushButton(style.icon(icon), "  " + text)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, s=slot: s())
            row.addWidget(b)
        row.addStretch()
        self.lay.addLayout(row)
        self._want: list[float] = []
        self._wait = QTimer(self)                      # a frame that never came does not hold the others
        self._wait.setSingleShot(True)
        self._wait.setInterval(5000)
        self._wait.timeout.connect(self._next)
        win.thumbs.ready.connect(self._frame)
        self.fill()

    def fill(self):
        cur = self.list.currentItem()
        at = cur.data(Qt.UserRole) if cur else None
        self.list.clear()
        blank = QPixmap(FRAME)
        blank.fill(Qt.black)
        marks = config.bookmarks(self.win.cfg, self.win.path)
        self.list.setVisible(bool(marks))
        self.note.setVisible(not marks)
        self.note.setText(t("bm_none", self.win.k("bookmark") or t("bm_add")))
        for m in marks:
            it = QListWidgetItem(QIcon(blank), fmt_time(m["t"]) + (f"\n{m['name']}" if m.get("name") else ""))
            it.setData(Qt.UserRole, m["t"])
            self.list.addItem(it)
            if m["t"] == at:
                self.list.setCurrentItem(it)
        self._want = [m["t"] for m in marks] if self.win._thumbs_ok() else []
        self._next()

    def _next(self):
        while self._want:
            t0 = self._want.pop(0)
            img = self.win.thumbs.request(t0, t0)
            if img is None:
                self._wait.start()
                return
            self._put(t0, img)

    def _frame(self, path: str, sec: float, img):
        if path == self.win.path:
            self._put(sec, img)
            if self._wait.isActive():
                self._wait.stop()
                self._next()

    def _put(self, sec: float, img):
        from PySide6.QtGui import QPainter
        for i in range(self.list.count()):
            it = self.list.item(i)
            if abs(it.data(Qt.UserRole) - sec) < 1e-6:
                pm = QPixmap(FRAME)
                pm.fill(Qt.black)
                pic = QPixmap.fromImage(img).scaled(FRAME, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                p = QPainter(pm)
                p.drawPixmap((FRAME.width() - pic.width()) // 2, (FRAME.height() - pic.height()) // 2, pic)
                p.end()
                it.setIcon(QIcon(pm))

    def go(self, it):
        self.win.seek_abs(it.data(Qt.UserRole))

    def rename(self):
        it = self.list.currentItem()
        m = next((m for m in config.bookmarks(self.win.cfg, self.win.path) if it and m["t"] == it.data(Qt.UserRole)), None)
        if m is None:
            return
        name, ok = QInputDialog.getText(self, t("bm_rename"), t("bm_name"), text=m.get("name", ""))
        if ok:
            m["name"] = name.strip()
            self.win.bookmarks_changed()

    def remove(self):
        it = self.list.currentItem()
        if it is not None:
            config.remove_bookmark(self.win.cfg, self.win.path, it.data(Qt.UserRole))
            self.win.bookmarks_changed()

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Delete:
            self.remove()
        else:
            super().keyPressEvent(e)


class PhrasesDialog(_ListDialog):
    """All lines with a search; the line of the moment is lit."""
    found = Signal()

    def __init__(self, win):
        super().__init__(win, t("p_phrases"), QSize(520, 620))
        self.search = QLineEdit()
        self.search.setPlaceholderText(t("ph_search"))
        self.search.setClearButtonEnabled(True)
        self.search.addAction(style.icon("fa6s.magnifying-glass", style.MUTED), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self._filter)
        self.search.returnPressed.connect(self._enter)
        self.lay.addWidget(self.search)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.lay.addWidget(self.bar)
        self.list.setUniformItemSizes(False)
        self.lay.addWidget(self.list, 1)
        self.lay.addWidget(self.note, 1)
        self.count = QLabel()
        self.count.setStyleSheet(f"color: {style.MUTED};")
        self.lay.addWidget(self.count)
        self._lit = -1
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self._follow)
        self.timer.start()
        win.phrases_ready.connect(self.fill)
        win.phrases_part.connect(self.bar.setValue)
        self.fill()

    def fill(self):
        lines = self.win.phrases
        self.list.clear()
        self._lit = -1
        self.bar.setVisible(lines is None and not self.win.phrases_error)
        self.bar.setValue(0)
        for ln in lines or []:
            it = QListWidgetItem(f"{fmt_time(ln.start)}   {ln.text}")
            it.setData(Qt.UserRole, ln.start)
            self.list.addItem(it)
        note = self.win.phrases_error or (t("ph_none") if lines == [] else "")
        self.note.setText(note)
        self.note.setVisible(bool(note))
        self.list.setVisible(not note)
        self._filter(self.search.text())
        self._follow()

    def _filter(self, text: str):
        words = text.lower().replace("ё", "е").split()
        n = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            body = it.text().lower().replace("ё", "е")
            on = all(w in body for w in words)
            it.setHidden(not on)
            n += on
        self.count.setText(t("ph_count", n))

    def _enter(self):
        for i in range(self.list.count()):
            if not self.list.item(i).isHidden():
                self.list.setCurrentRow(i)
                self.jump()
                return

    def _follow(self):
        lines = self.win.phrases
        if not lines:
            return
        i = phrases.current(lines, self.win.sub_time())
        if i != self._lit and i < self.list.count():
            for row, on in ((self._lit, False), (i, True)):
                it = self.list.item(row) if row >= 0 else None
                if it is not None:
                    f = it.font()
                    f.setBold(on)
                    it.setFont(f)
                    it.setForeground(Qt.GlobalColor.white if not on else style_color())
            self._lit = i
            if i >= 0 and not self.search.text() and not self.list.underMouse():
                self.list.scrollToItem(self.list.item(i), QListWidget.PositionAtCenter)

    def go(self, it):
        self.win.go_phrase(self.list.row(it))


def style_color():
    from PySide6.QtGui import QColor
    return QColor(style.ACCENT_LIGHT)
