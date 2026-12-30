"""The video surface: libmpv renders into a QOpenGLWidget (render API), so Qt owns the window,
the mouse and the keyboard, and the controls can float over the picture."""
from __future__ import annotations

import ctypes

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from .keys import mods_text


class VideoWidget(QOpenGLWidget):
    frame = Signal()                     # mpv has a new frame (emitted from mpv's thread)
    ready = Signal()                     # the render context exists: files may be loaded now
    restarting = Signal()                # 2.1.1: a new OpenGL context: the picture is about to be made anew
    no_picture = Signal()                # 2.1.1: libmpv cannot draw with this OpenGL
    clicked = Signal()
    double_clicked = Signal()
    context_menu = Signal(QPoint)
    mouse = Signal(str)                  # the other buttons and the wheel by name: "Back", "Ctrl+WheelUp"
    moved = Signal()

    def __init__(self, mpv_module, player, parent=None, renderer: str = "auto"):
        super().__init__(parent)
        self._mpv = mpv_module
        self.player = player
        self.renderer = renderer             # "auto" (gpu-next where libmpv has it) | "gpu" (the old renderer)
        self.ctx = None
        self._gpa = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.frame.connect(self.update, Qt.QueuedConnection)
        self.frameSwapped.connect(self._swapped)
        self.drag_window = False            # mini player: dragging the picture moves the window
        self._press = None
        # one click toggles pause, a double click goes fullscreen: wait to see which one it is
        self._click = QTimer(self)
        self._click.setSingleShot(True)
        self._click.timeout.connect(self.clicked.emit)

    # ── mpv render context ────────────────────────────────────
    def initializeGL(self):
        ctx = QOpenGLContext.currentContext()

        def get_proc_address(_, name):
            addr = ctx.getProcAddress(name.decode() if isinstance(name, bytes) else name)
            return int(addr) if addr else 0
        # 2.1.1: Qt may start the widget again with a new OpenGL context; mpv allows one render context at a time, so
        # the old one goes first (an exception from here would take the whole program down)
        if self.ctx is not None:
            self.restarting.emit()
            self._free_ctx()
        self._gpa = self._mpv.MpvGlGetProcAddressFn(get_proc_address)
        extra = {}
        if self.renderer == "gpu":
            # 1.8.0: MPV_RENDER_PARAM_RENDERER (client API 2.7) — python-mpv does not know it yet; an older libmpv
            # skips a parameter it does not know. Without it libmpv takes gpu-next if it starts, otherwise gpu.
            self._mpv.MpvRenderParam.TYPES.setdefault("renderer", (23, str))
            extra["renderer"] = "gpu"
        try:
            self.ctx = self._mpv.MpvRenderContext(self.player, "opengl",
                                                  opengl_init_params={"get_proc_address": self._gpa}, **extra)
            self.ctx.update_cb = self._on_update
        except Exception:
            self._free_ctx()
            self.no_picture.emit()
            return
        self.ready.emit()

    def _on_update(self):
        try:
            self.frame.emit()
        except RuntimeError:           # widget already gone (shutdown)
            pass

    def paintGL(self):
        if self.ctx is None:
            f = self.context().functions()
            f.glClearColor(0, 0, 0, 1)
            f.glClear(0x4000)          # GL_COLOR_BUFFER_BIT
            return
        # the size of the widget's real framebuffer: Qt rounds (size × scale), int() cut it a pixel short at
        # 125 % / 175 % — mpv then drew the picture a pixel smaller than the screen, with a black line along an edge
        r = self.devicePixelRatioF()
        self.ctx.render(flip_y=True, opengl_fbo={"w": int(self.width() * r + 0.5), "h": int(self.height() * r + 0.5),
                                                 "fbo": self.defaultFramebufferObject()})

    def _swapped(self):
        """Tell mpv a frame reached the screen: needed for display-resample (smooth motion)."""
        if self.ctx is not None:
            try:
                self.ctx.report_swap()
            except Exception:
                pass

    def _free_ctx(self):
        if self.ctx is None:
            return
        # python-mpv frees the old callback before mpv has got the new one: a frame of mpv's thread in between
        # called freed memory (a rare crash when the player was closed). Held here until the context is gone.
        held = getattr(self.ctx, "_update_fn_wrapper", None)
        try:
            self.ctx.update_cb = None
            self.ctx.free()
        except Exception:
            pass
        self.ctx = None
        del held

    def shutdown(self):
        """Free the render context before mpv itself is terminated (with the GL context current)."""
        if self.ctx is not None:
            self.makeCurrent()
            self._free_ctx()
            self.doneCurrent()

    # ── mouse ─────────────────────────────────────────────────
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            from PySide6.QtWidgets import QApplication
            if self.drag_window:
                win = self.window()
                self._press = (e.globalPosition().toPoint(), win.pos(), False)
                return
            self._click.start(QApplication.doubleClickInterval())
        elif e.button() == Qt.RightButton:
            self.context_menu.emit(e.globalPosition().toPoint())
        else:
            name = {Qt.MiddleButton: "Middle", Qt.BackButton: "Back", Qt.ForwardButton: "Forward"}.get(e.button())
            if name:
                self.mouse.emit(mods_text(e.modifiers()) + name)

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._click.stop()
            self.double_clicked.emit()

    def mouseMoveEvent(self, e):
        if self.drag_window and self._press is not None and e.buttons() & Qt.LeftButton:
            start, wpos, _ = self._press
            delta = e.globalPosition().toPoint() - start
            if delta.manhattanLength() > 4:
                self._press = (start, wpos, True)
                self.window().move(wpos + delta)
        self.moved.emit()

    def mouseReleaseEvent(self, e):
        if self.drag_window and self._press is not None and e.button() == Qt.LeftButton:
            dragged = self._press[2]
            self._press = None
            if not dragged:
                from PySide6.QtWidgets import QApplication
                self._click.start(QApplication.doubleClickInterval())

    def wheelEvent(self, e):
        d = e.angleDelta().y() or e.angleDelta().x()          # with Alt held Qt turns the wheel sideways
        if d:
            self.mouse.emit(mods_text(e.modifiers()) + ("WheelUp" if d > 0 else "WheelDown"))
