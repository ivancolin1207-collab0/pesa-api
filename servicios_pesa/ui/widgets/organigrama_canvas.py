# -*- coding: utf-8 -*-
"""
servicios_pesa/ui/widgets/organigrama_canvas.py — Workspace Interactivo de Organigrama
y Delegación Jerárquica para KPI Global (Básculas PESA).

Características:
  - Canvas vectorial QGraphicsView / QGraphicsScene (Apple/Linear Claro & Oscuro).
  - Auto-layout jerárquico balanceado garantizando 0 traslapes entre nodos (236×104 px).
  - Conectores ortogonales de 90° para jerarquía + líneas punteadas opcionales para
    delegaciones cruzadas.
  - Privacidad RBAC estricta: nodos cuyo `cumplimiento_pct` viene en `None` muestran
    estado protegido sin filtrar métricas numéricas ajenas.
  - Exportación PNG (~300 DPI) y PDF Landscape mediante QPdfWriter.
  - Panel derecho (340 px) con sección `Sin ubicar` + Inspector + acciones Admin.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QPointF, QRectF, QRunnable, QSize, Qt, QThreadPool, QTimer, pyqtSignal, QObject, QMarginsF
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPageLayout,
    QPageSize,
    QPainter,
    QPainterPath,
    QPdfWriter,
    QPen,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsObject,
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

try:
    from ui.responsive import fit_dialog_to_screen
except Exception:  # pragma: no cover
    def fit_dialog_to_screen(dialog, pref_w: int, pref_h: int, **_kw) -> tuple[int, int]:
        dialog.resize(pref_w, pref_h)
        return (pref_w, pref_h)

try:
    from services.kpi_matriz_engine import validar_sin_ciclo_organigrama as _validar_sin_ciclo
except Exception:  # pragma: no cover
    def _validar_sin_ciclo(personal_id: int, nuevo_padre_id: Optional[int], padres_map: Dict[int, Optional[int]]) -> None:
        if nuevo_padre_id is None:
            return
        eid = int(personal_id)
        pid = int(nuevo_padre_id)
        if eid == pid:
            raise ValueError("Un colaborador no puede reportar a sí mismo.")
        seen = {eid}
        curr: Optional[int] = pid
        while curr is not None:
            if curr == eid or curr in seen:
                raise ValueError("Ciclo detectado en la jerarquía del organigrama.")
            seen.add(curr)
            nxt = padres_map.get(curr)
            curr = int(nxt) if nxt is not None else None

try:
    from ui.theme import PALETTE, get_palette, theme_manager
except Exception:  # pragma: no cover
    PALETTE = {}
    theme_manager = None

    def get_palette(modo: Optional[str] = None) -> Dict[str, str]:
        return {}


NODE_W = 236.0
NODE_H = 104.0
H_GAP = 36.0
V_GAP = 64.0
TREE_GAP = 56.0


def _org_tokens(is_dark: Optional[bool] = None) -> tuple[str, Dict[str, str]]:
    if is_dark is None:
        try:
            prop = getattr(theme_manager, "is_dark", False) if theme_manager is not None else False
            dark = bool(prop() if callable(prop) else prop)
        except Exception:
            dark = False
    else:
        dark = bool(is_dark)
    t = "dark" if dark else "light"
    p = get_palette(t) if callable(get_palette) else (PALETTE if isinstance(PALETTE, dict) else {})
    if dark:
        return "dark", {
            "bg": p.get("canvas", "#0E1117"),
            "canvas": p.get("canvas", "#0E1117"),
            "surface": p.get("surface", "#151922"),
            "surface_alt": p.get("surface_elevated", "#1C2230"),
            "border": p.get("border", "#232938"),
            "border_strong": p.get("border_strong", "#334155"),
            "text": p.get("text_primary", "#F3F4F6"),
            "muted": p.get("text_secondary", "#9CA3AF"),
            "line": "#334155",
            "cross": "#60A5FA",
        }
    return "light", {
        "bg": p.get("canvas", "#F5F6F9"),
        "canvas": p.get("canvas", "#F5F6F9"),
        "surface": p.get("surface", "#FFFFFF"),
        "surface_alt": p.get("surface_elevated", "#F8FAFC"),
        "border": p.get("border", "#E6E8EF"),
        "border_strong": p.get("border_strong", "#CBD5E1"),
        "text": p.get("text_primary", "#111827"),
        "muted": p.get("text_secondary", "#64748B"),
        "line": "#CBD5E1",
        "cross": "#2563EB",
    }


def _semaforo_color(node: Dict[str, Any], theme: str) -> str:
    if bool(node.get("es_raiz_organigrama")):
        return "#C8102E"
    pct = node.get("cumplimiento_pct")
    if pct is None:
        return "#9CA3AF"
    sem = str(node.get("semaforo") or "").upper()
    if sem == "VERDE" or float(pct) >= 90.0:
        return "#16A34A" if theme == "light" else "#4ADE80"
    if sem == "AMARILLO" or float(pct) >= 75.0:
        return "#D97706" if theme == "light" else "#FBBF24"
    return "#DC2626" if theme == "light" else "#F87171"


def _clear_layout_safe(layout) -> None:
    if layout is None:
        return
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
        else:
            cl = item.layout()
            if cl is not None:
                _clear_layout_safe(cl)


class _OrgWorkerSignals(QObject):
    done = pyqtSignal(str, object)


class _OrgAsyncWorker(QRunnable):
    def __init__(self, signals: _OrgWorkerSignals, mode: str, fn) -> None:
        super().__init__()
        self._signals = signals
        self._mode = mode
        self._fn = fn

    def run(self) -> None:
        try:
            res = self._fn()
            self._signals.done.emit(self._mode, res)
        except Exception as exc:
            try:
                self._signals.done.emit("error", str(exc))
            except RuntimeError:
                pass


class OrganigramaNodeItem(QGraphicsObject):
    """Tarjeta vectorial interactiva (236×104 px) para un colaborador en el organigrama."""

    clicked = pyqtSignal(int)
    double_clicked = pyqtSignal(int)

    def __init__(self, node: Dict[str, Any], selected: bool = False) -> None:
        super().__init__()
        self.node = dict(node)
        self.personal_id = int(node["personal_id"])
        self._selected = bool(selected)
        self._drop_target = False
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2.0)

    def set_selected_flag(self, sel: bool) -> None:
        if self._selected != bool(sel):
            self._selected = bool(sel)
            self.update()

    def set_drop_target_flag(self, target: bool) -> None:
        if self._drop_target != bool(target):
            self._drop_target = bool(target)
            self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(0.0, 0.0, NODE_W, NODE_H)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.personal_id)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.personal_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        theme, tk = _org_tokens()
        rect = self.boundingRect()
        accent_hex = _semaforo_color(self.node, theme)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Fondo tarjeta
        if self._drop_target:
            bg_col = QColor("#ECFDF5" if theme == "light" else "#102A1E")
            brd_col = QColor("#16A34A")
            brd_w = 2.6
        else:
            bg_col = QColor(tk["surface"])
            sel_col = QColor("#111827" if theme == "light" else "#F8FAFC")
            brd_col = sel_col if self._selected else QColor(tk["border"])
            brd_w = 2.0 if self._selected else 1.0
        painter.setBrush(QBrush(bg_col))
        painter.setPen(QPen(brd_col, brd_w))
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 10.0, 10.0)

        # Barra superior semántica
        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect.adjusted(1.0, 1.0, -1.0, -1.0), 9.0, 9.0)
        painter.save()
        painter.setClipPath(clip_path)
        painter.fillRect(QRectF(0.0, 0.0, NODE_W, 4.0), QColor(accent_hex))
        painter.restore()

        # Avatar iniciales (32x32)
        av_rect = QRectF(12.0, 14.0, 32.0, 32.0)
        av_bg = QColor("#FDE8EB") if bool(self.node.get("es_raiz_organigrama")) else QColor(tk["surface_alt"])
        av_fg = QColor("#C8102E") if bool(self.node.get("es_raiz_organigrama")) else QColor(tk["text"])
        painter.setBrush(QBrush(av_bg))
        painter.setPen(QPen(QColor(tk["border"]), 1.0))
        painter.drawEllipse(av_rect)

        f_av = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(f_av)
        painter.setPen(av_fg)
        painter.drawText(av_rect, Qt.AlignmentFlag.AlignCenter, str(self.node.get("iniciales") or "PE")[:2])

        # Nombre (1 línea elided)
        f_nom = QFont("Segoe UI", 9, QFont.Weight.Bold)
        painter.setFont(f_nom)
        painter.setPen(QColor(tk["text"]))
        fm_nom = QFontMetrics(f_nom)
        nom_rect = QRectF(52.0, 12.0, NODE_W - 64.0, 18.0)
        nom_txt = fm_nom.elidedText(str(self.node.get("nombre_completo") or ""), Qt.TextElideMode.ElideRight, int(nom_rect.width()))
        painter.drawText(nom_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, nom_txt)

        # Subtítulo puestos / cargo (elided 1-2 líneas)
        f_sub = QFont("Segoe UI", 8)
        painter.setFont(f_sub)
        painter.setPen(QColor(tk["muted"]))
        sub_rect = QRectF(52.0, 31.0, NODE_W - 64.0, 28.0)
        sub_raw = str(self.node.get("puestos_resumen") or "Sin perfil definido")
        painter.drawText(sub_rect, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap, sub_raw)

        # Separador tenue inferior
        painter.setPen(QPen(QColor(tk["border"]), 0.8))
        painter.drawLine(QPointF(12.0, 68.0), QPointF(NODE_W - 12.0, 68.0))

        # Píldora inferior izquierda: Cumplimiento o Protegido
        f_pill = QFont("Segoe UI", 8, QFont.Weight.DemiBold)
        painter.setFont(f_pill)
        pct = self.node.get("cumplimiento_pct")
        puede_ver = bool(self.node.get("puede_ver_kpi", False))
        if not puede_ver or pct is None:
            kpi_txt = "Protegido" if not puede_ver else "Sin evaluar"
            kpi_bg = QColor(tk["surface_alt"])
            kpi_fg = QColor(tk["muted"])
        else:
            kpi_txt = f"{float(pct):.1f}%"
            sem_c = QColor(accent_hex)
            kpi_bg = QColor(sem_c.red(), sem_c.green(), sem_c.blue(), 26)
            kpi_fg = sem_c

        kpi_rect = QRectF(12.0, 74.0, 82.0, 21.0)
        painter.setBrush(QBrush(kpi_bg))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(kpi_rect, 6.0, 6.0)
        painter.setPen(kpi_fg)
        painter.drawText(kpi_rect, Qt.AlignmentFlag.AlignCenter, kpi_txt)

        # Píldora inferior derecha: Sin vincular o Evaluadores N
        right_rect = QRectF(100.0, 74.0, NODE_W - 112.0, 21.0)
        if not bool(self.node.get("vinculado_usuario", True)):
            r_txt = "Sin cuenta"
            r_bg = QColor("#FEF3C7") if theme == "light" else QColor("#3F2E12")
            r_fg = QColor("#92400E") if theme == "light" else QColor("#FCD34D")
        else:
            n_eval = len(self.node.get("evaluadores_asignados") or [])
            r_txt = f"Eval.: {n_eval}" if n_eval > 0 else "Solo Admin"
            r_bg = QColor(tk["surface_alt"])
            r_fg = QColor(tk["muted"])
        painter.setBrush(QBrush(r_bg))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(right_rect, 6.0, 6.0)
        painter.setPen(r_fg)
        painter.drawText(right_rect, Qt.AlignmentFlag.AlignCenter, r_txt)

        painter.restore()


class OrganigramaGraphicsView(QGraphicsView):
    """Canvas QGraphicsView con selección directa, drag & drop jerárquico, pan en vacío y exportación."""

    node_selected = pyqtSignal(int)
    node_double_clicked = pyqtSignal(int)
    node_reparent_requested = pyqtSignal(int, int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setFrameShape(QFrame.Shape.NoFrame)

        self._node_items: Dict[int, OrganigramaNodeItem] = {}
        self._zoom = 1.0
        self._selected_id: Optional[int] = None
        self._mostrar_cross = True
        self._can_edit = False
        self._last_payload: Dict[str, Any] = {}

        # Estado interacción mouse (pan en fondo vs click/drag en nodo)
        self._panning = False
        self._pan_start = None
        self._drag_node_id: Optional[int] = None
        self._drag_origin = None
        self._dragging_node = False
        self._drop_target_id: Optional[int] = None
        self._drag_ghost: Optional[QGraphicsRectItem] = None

        self._apply_bg()

    def set_can_edit(self, editable: bool) -> None:
        self._can_edit = bool(editable)

    def _find_node_at(self, pos) -> Optional[OrganigramaNodeItem]:
        for it in self.items(pos):
            if isinstance(it, OrganigramaNodeItem):
                return it
        return None

    def _clear_drag_visuals(self) -> None:
        if self._drag_ghost is not None:
            try:
                if self._drag_ghost.scene() is self._scene:
                    self._scene.removeItem(self._drag_ghost)
            except Exception:
                pass
            self._drag_ghost = None
        for item in self._node_items.values():
            item.set_drop_target_flag(False)
        self._drop_target_id = None

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            node = self._find_node_at(event.pos())
            if node is not None:
                self._panning = False
                self._drag_node_id = int(node.personal_id)
                self._drag_origin = event.pos()
                self._dragging_node = False
                self._drop_target_id = None
                self.select_node(int(node.personal_id))
                self.node_selected.emit(int(node.personal_id))
                event.accept()
                return
            self._drag_node_id = None
            self._dragging_node = False
            self._panning = True
            self._pan_start = event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning and self._pan_start is not None:
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            hs = self.horizontalScrollBar()
            vs = self.verticalScrollBar()
            if hs is not None:
                hs.setValue(hs.value() - delta.x())
            if vs is not None:
                vs.setValue(vs.value() - delta.y())
            event.accept()
            return

        if self._drag_node_id is not None and self._can_edit and self._drag_origin is not None:
            if not self._dragging_node:
                if (event.pos() - self._drag_origin).manhattanLength() > 10:
                    self._dragging_node = True
                    self.setCursor(Qt.CursorShape.DragMoveCursor)
                    ghost = QGraphicsRectItem(0.0, 0.0, NODE_W, NODE_H)
                    g_pen = QPen(QColor("#16A34A"), 2.0, Qt.PenStyle.DashLine)
                    ghost.setPen(g_pen)
                    ghost.setBrush(QBrush(QColor(22, 163, 74, 28)))
                    ghost.setZValue(10.0)
                    self._scene.addItem(ghost)
                    self._drag_ghost = ghost
            if self._dragging_node:
                if self._drag_ghost is not None:
                    sc_pt = self.mapToScene(event.pos())
                    self._drag_ghost.setPos(sc_pt.x() - NODE_W / 2.0, sc_pt.y() - NODE_H / 2.0)
                tgt = self._find_node_at(event.pos())
                new_tgt_id = int(tgt.personal_id) if (tgt is not None and int(tgt.personal_id) != int(self._drag_node_id)) else None
                if new_tgt_id != self._drop_target_id:
                    self._drop_target_id = new_tgt_id
                    for pid, item in self._node_items.items():
                        item.set_drop_target_flag(new_tgt_id is not None and int(pid) == int(new_tgt_id))
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._panning and event.button() == Qt.MouseButton.LeftButton:
            self._panning = False
            self._pan_start = None
            self.unsetCursor()
            event.accept()
            return

        if self._drag_node_id is not None and event.button() == Qt.MouseButton.LeftButton:
            drag_id = int(self._drag_node_id)
            tgt = self._find_node_at(event.pos())
            tgt_id = self._drop_target_id
            if tgt_id is None and tgt is not None and int(tgt.personal_id) != drag_id:
                tgt_id = int(tgt.personal_id)
            was_drag = bool(self._dragging_node)
            self._clear_drag_visuals()
            self._drag_node_id = None
            self._drag_origin = None
            self._dragging_node = False
            self.unsetCursor()
            if was_drag and tgt_id is not None and int(tgt_id) != drag_id:
                self.node_reparent_requested.emit(drag_id, int(tgt_id))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            node = self._find_node_at(event.pos())
            if node is not None:
                self.node_double_clicked.emit(int(node.personal_id))
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _apply_bg(self) -> None:
        _, tk = _org_tokens()
        self.setBackgroundBrush(QBrush(QColor(tk["canvas"])))

    def set_mostrar_delegaciones(self, show: bool) -> None:
        self._mostrar_cross = bool(show)
        if self._last_payload:
            self.render_organigrama(self._last_payload, fit=False)

    def select_node(self, personal_id: Optional[int]) -> None:
        self._selected_id = int(personal_id) if personal_id is not None else None
        for pid, item in self._node_items.items():
            item.set_selected_flag(pid == self._selected_id)

    def zoom_in(self) -> None:
        self._set_zoom(self._zoom * 1.15)

    def zoom_out(self) -> None:
        self._set_zoom(self._zoom / 1.15)

    def zoom_reset(self) -> None:
        self._set_zoom(1.0)

    def _set_zoom(self, val: float) -> None:
        clamped = max(0.35, min(2.2, float(val)))
        self._zoom = clamped
        self.resetTransform()
        self.scale(clamped, clamped)

    def fit_view(self) -> None:
        rect = self._scene.itemsBoundingRect()
        if rect.isNull():
            return
        self.fitInView(rect.adjusted(-40, -40, 40, 40), Qt.AspectRatioMode.KeepAspectRatio)
        self._zoom = max(0.35, min(2.0, float(self.transform().m11())))

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta > 0:
            self.zoom_in()
        elif delta < 0:
            self.zoom_out()
        event.accept()

    def node_items(self) -> Dict[int, OrganigramaNodeItem]:
        return dict(self._node_items)

    def render_organigrama(self, payload: Dict[str, Any], *, fit: bool = True) -> None:
        self._clear_drag_visuals()
        self._apply_bg()
        self._last_payload = dict(payload or {})
        self._scene.clear()
        self._node_items.clear()

        theme, tk = _org_tokens()
        all_by_id = {int(n["personal_id"]): dict(n) for n in (payload.get("nodos") or [])}
        by_id: Dict[int, Dict[str, Any]] = {
            pid: dict(n) for pid, n in all_by_id.items() if bool(n.get("ubicado", False))
        }
        # Anti-huérfanos defensivo: asegurar que cualquier superior referenciado se dibuje en el árbol
        changed = True
        while changed:
            changed = False
            for pid, n in list(by_id.items()):
                par = n.get("reporta_a_personal_id")
                if par is not None and not bool(n.get("es_raiz_organigrama", False)):
                    par_i = int(par)
                    if par_i in all_by_id and par_i not in by_id:
                        pn = dict(all_by_id[par_i])
                        pn["ubicado"] = True
                        if pn.get("reporta_a_personal_id") is None:
                            pn["es_raiz_organigrama"] = True
                        by_id[par_i] = pn
                        changed = True

        nodos = list(by_id.values())
        if not nodos:
            self._scene.setSceneRect(QRectF(0, 0, 600, 320))
            return

        children: Dict[int, List[int]] = {pid: [] for pid in by_id}
        roots: List[int] = []

        for n in sorted(nodos, key=lambda x: (int(x.get("orden_organigrama") or 0), str(x.get("nombre_completo") or "").lower())):
            eid = int(n["personal_id"])
            par = n.get("reporta_a_personal_id")
            if bool(n.get("es_raiz_organigrama", False)) or par is None or int(par) not in by_id or int(par) == eid:
                roots.append(eid)
            else:
                children.setdefault(int(par), []).append(eid)

        if not roots:
            roots = [min(by_id.keys())]

        width_cache: Dict[int, float] = {}

        def _subtree_w(nid: int, vis: set[int]) -> float:
            if nid in width_cache:
                return width_cache[nid]
            if nid in vis:
                return NODE_W
            vis2 = set(vis)
            vis2.add(nid)
            kids = [k for k in children.get(nid, []) if k not in vis2]
            if not kids:
                w = NODE_W
            else:
                tot = sum(_subtree_w(k, vis2) for k in kids) + H_GAP * (len(kids) - 1)
                w = max(NODE_W, tot)
            width_cache[nid] = w
            return w

        positions: Dict[int, Tuple[float, float]] = {}
        placed: set[int] = set()

        def _place(nid: int, left_x: float, level: int) -> None:
            if nid in placed:
                return
            placed.add(nid)
            sw = _subtree_w(nid, set())
            x = left_x + (sw - NODE_W) / 2.0
            y = float(level) * (NODE_H + V_GAP)
            positions[nid] = (x, y)

            kids = [k for k in children.get(nid, []) if k not in placed]
            if not kids:
                return
            tot_kids = sum(_subtree_w(k, set()) for k in kids) + H_GAP * (len(kids) - 1)
            cur_x = left_x + max(0.0, (sw - tot_kids) / 2.0)
            for k in kids:
                kw = _subtree_w(k, set())
                _place(k, cur_x, level + 1)
                cur_x += kw + H_GAP

        cursor_x = 0.0
        for r_id in roots:
            rw = _subtree_w(r_id, set())
            _place(r_id, cursor_x, 0)
            cursor_x += rw + TREE_GAP

        # Colocar nodos colocados desconectados si quedara alguno residual
        for nid in sorted(by_id.keys()):
            if nid not in positions:
                _place(nid, cursor_x, 0)
                cursor_x += NODE_W + TREE_GAP

        # Conectores ortogonales 90 grados (padre -> hijos)
        pen_line = QPen(QColor(tk["line"]), 1.6)
        pen_line.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen_line.setJoinStyle(Qt.PenJoinStyle.RoundJoin)

        for nid, (px, py) in positions.items():
            par = by_id[nid].get("reporta_a_personal_id")
            if par is None or bool(by_id[nid].get("es_raiz_organigrama")) or int(par) not in positions:
                continue
            bx, by = positions[int(par)]
            x1 = bx + NODE_W / 2.0
            y1 = by + NODE_H
            x2 = px + NODE_W / 2.0
            y2 = py
            mid_y = y1 + (y2 - y1) / 2.0

            path = QPainterPath()
            path.moveTo(x1, y1)
            path.lineTo(x1, mid_y)
            path.lineTo(x2, mid_y)
            path.lineTo(x2, y2 - 4.0)
            # Flecha sutil
            path.moveTo(x2 - 4.0, y2 - 6.0)
            path.lineTo(x2, y2 - 1.0)
            path.lineTo(x2 + 4.0, y2 - 6.0)

            e_item = QGraphicsPathItem(path)
            e_item.setPen(pen_line)
            e_item.setZValue(0.5)
            self._scene.addItem(e_item)

        # Líneas punteadas de delegaciones cruzadas
        if self._mostrar_cross:
            pen_cross = QPen(QColor(tk["cross"]), 1.4, Qt.PenStyle.DashLine)
            for idx_c, d in enumerate(payload.get("delegaciones_cruzadas") or []):
                if not d.get("es_cruzada", True):
                    continue
                ev_id = int(d.get("evaluador_personal_id") or 0)
                to_id = int(d.get("evaluado_personal_id") or 0)
                if ev_id not in positions or to_id not in positions or ev_id == to_id:
                    continue
                x1, y1 = positions[ev_id]
                x2, y2 = positions[to_id]
                p1 = QPointF(x1 + NODE_W - 14.0, y1 + NODE_H / 2.0)
                p2 = QPointF(x2 + 14.0, y2 + NODE_H / 2.0)
                ctrl_y = min(p1.y(), p2.y()) - (28.0 + (idx_c % 3) * 14.0)
                cpath = QPainterPath()
                cpath.moveTo(p1)
                cpath.quadTo(QPointF((p1.x() + p2.x()) / 2.0, ctrl_y), p2)
                c_item = QGraphicsPathItem(cpath)
                c_item.setPen(pen_cross)
                c_item.setZValue(1.0)
                c_item.setToolTip(
                    f"Delegación cruzada: {d.get('evaluador_nombre', '')} evalúa a {d.get('evaluado_nombre', '')}"
                )
                self._scene.addItem(c_item)

        # Dibujar nodos
        for nid, (nx, ny) in positions.items():
            item = OrganigramaNodeItem(by_id[nid], selected=(nid == self._selected_id))
            item.setPos(nx, ny)
            item.clicked.connect(self.node_selected.emit)
            item.double_clicked.connect(self.node_double_clicked.emit)
            self._scene.addItem(item)
            self._node_items[nid] = item

        b_rect = self._scene.itemsBoundingRect().adjusted(-48.0, -48.0, 48.0, 48.0)
        self._scene.setSceneRect(b_rect)
        if fit:
            self.fit_view()

    def exportar_png(self, file_path: str) -> None:
        _, tk = _org_tokens()
        src = self._scene.itemsBoundingRect().adjusted(-36.0, -36.0, 36.0, 36.0)
        if src.isNull():
            src = QRectF(0.0, 0.0, 800.0, 450.0)
        scale = 3.0  # ~300 DPI nítido
        w = max(800, int(src.width() * scale))
        h = max(450, int(src.height() * scale))
        img = QImage(w, h, QImage.Format.Format_ARGB32)
        img.fill(QColor(tk["canvas"]))
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self._scene.render(painter, QRectF(0, 0, w, h), src)
        painter.end()
        if not img.save(file_path, "PNG"):
            raise IOError(f"No se pudo guardar la imagen PNG en {file_path}")

    def exportar_pdf(self, file_path: str, *, periodo: str = "") -> None:
        _, tk = _org_tokens()
        writer = QPdfWriter(file_path)
        layout = QPageLayout(
            QPageSize(QPageSize.PageSizeId.Letter),
            QPageLayout.Orientation.Landscape,
            QMarginsF(12.0, 12.0, 12.0, 12.0),
            QPageLayout.Unit.Millimeter,
        )
        writer.setPageLayout(layout)
        writer.setResolution(300)

        painter = QPainter(writer)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        page_rect = QRectF(writer.pageLayout().paintRectPixels(writer.resolution()))

        # Cabecera corporativa
        painter.fillRect(page_rect, QColor("#FFFFFF"))
        painter.setPen(QColor("#C8102E"))
        painter.fillRect(QRectF(page_rect.left(), page_rect.top(), 8.0, 140.0), QColor("#C8102E"))
        painter.setFont(QFont("Helvetica", 15, QFont.Weight.Bold))
        painter.setPen(QColor("#111827"))
        painter.drawText(
            QRectF(page_rect.left() + 28.0, page_rect.top() + 8.0, page_rect.width() - 40.0, 75.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            "Organigrama Corporativo y Alcance de Evaluación — Básculas PESA",
        )
        painter.setFont(QFont("Helvetica", 10))
        painter.setPen(QColor("#6B7280"))
        sub_txt = f"Periodo: {periodo}" if periodo else "Estructura jerárquica vigente"
        painter.drawText(
            QRectF(page_rect.left() + 28.0, page_rect.top() + 82.0, page_rect.width() - 40.0, 50.0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            sub_txt,
        )

        src = self._scene.itemsBoundingRect().adjusted(-24.0, -24.0, 24.0, 24.0)
        if not src.isNull():
            target = QRectF(
                page_rect.left(),
                page_rect.top() + 170.0,
                page_rect.width(),
                max(200.0, page_rect.height() - 180.0),
            )
            self._scene.render(painter, target, src, Qt.AspectRatioMode.KeepAspectRatio)
        painter.end()


class _SyncDelegacionesOrgDialog(QDialog):
    """Modal para generar delegaciones de evaluadores desde la jerarquía del Organigrama."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sincronizar Permisos desde Organigrama")
        self.setModal(True)
        try:
            from ui.responsive import fit_dialog_to_screen
            fit_dialog_to_screen(self, 480, 320)
        except Exception:
            self.setMinimumWidth(460)
        _, tk = _org_tokens()
        self.setStyleSheet(
            f"QDialog {{ background: {tk['bg']}; color: {tk['text']}; }}"
            f"QLabel {{ color: {tk['text']}; }}"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(10)

        t = QLabel("Generar Permisos de Evaluación desde el Organigrama")
        t.setStyleSheet("font-size: 15px; font-weight: 700;")
        root.addWidget(t)
        sub = QLabel("Cada colaborador con personal a su cargo recibirá permiso para evaluar a quienes le reportan en el árbol.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size: 12px; color: {tk['muted']};")
        root.addWidget(sub)

        self._rb_add = QRadioButton("Agregar faltantes (conserva delegaciones manuales actuales)")
        self._rb_add.setChecked(True)
        self._rb_rep = QRadioButton("Reemplazar permisos actuales con la jerarquía del organigrama")
        root.addWidget(self._rb_add)
        root.addWidget(self._rb_rep)

        self._chk_indirect = QCheckBox("Incluir subordinados indirectos (nietos / toda la rama)")
        root.addWidget(self._chk_indirect)
        self._chk_eval = QCheckBox("Permitir evaluar desempeño")
        self._chk_eval.setChecked(True)
        self._chk_perf = QCheckBox("Permitir asignar/editar perfiles y puestos")
        self._chk_perf.setChecked(True)
        self._chk_met = QCheckBox("Permitir agregar/editar medidores")
        self._chk_met.setChecked(True)
        root.addWidget(self._chk_eval)
        root.addWidget(self._chk_perf)
        root.addWidget(self._chk_met)

        btns = QHBoxLayout()
        btns.addStretch()
        bc = QPushButton("Cancelar")
        bc.setFixedHeight(34)
        bc.setStyleSheet(f"QPushButton {{ background: {tk['surface']}; border: 1px solid {tk['border']}; border-radius: 8px; padding: 0 14px; color: {tk['text']}; }}")
        bc.clicked.connect(self.reject)
        ba = QPushButton("Aplicar Sincronización")
        ba.setFixedHeight(34)
        ba.setStyleSheet("QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 16px; font-weight: 700; }")
        ba.clicked.connect(self.accept)
        btns.addWidget(bc)
        btns.addWidget(ba)
        root.addLayout(btns)

    def payload(self) -> Dict[str, Any]:
        return {
            "modo": "reemplazar" if self._rb_rep.isChecked() else "agregar",
            "incluir_subordinados_indirectos": bool(self._chk_indirect.isChecked()),
            "puede_evaluar": bool(self._chk_eval.isChecked()),
            "puede_asignar_perfiles": bool(self._chk_perf.isChecked()),
            "puede_editar_metricas": bool(self._chk_met.isChecked()),
        }


class _UnplacedRowCard(QFrame):
    """Fila 100% clicable en 'Sin ubicar' con elipsis segura sin desborde horizontal."""

    clicked = pyqtSignal(int)

    def __init__(
        self,
        personal_id: int,
        nombre: str,
        puestos_resumen: str,
        *,
        is_adm: bool,
        selected: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.personal_id = int(personal_id)
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        theme, tk = _org_tokens()
        if selected:
            bg = "#F1F5F9" if theme == "light" else "#1E2533"
            brd = "#111827" if theme == "light" else "#F8FAFC"
            bw = "1.5px"
        else:
            bg = tk["surface_alt"]
            brd = tk["border"]
            bw = "1px"
        self.setStyleSheet(
            f"QFrame {{ background: {bg}; border: {bw} solid {brd}; border-radius: 8px; }}"
        )

        rl = QHBoxLayout(self)
        rl.setContentsMargins(9, 6, 8, 6)
        rl.setSpacing(6)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        nm = QLabel(nombre)
        nm.setMinimumWidth(0)
        nm.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        nm.setToolTip(f"{nombre} — {puestos_resumen}")
        nm.setStyleSheet(f"color: {tk['text']}; font-size: 12px; font-weight: 600; border: none; background: transparent;")
        sb = QLabel(puestos_resumen)
        sb.setMinimumWidth(0)
        sb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sb.setToolTip(puestos_resumen)
        sb.setStyleSheet(f"color: {tk['muted']}; font-size: 10px; border: none; background: transparent;")
        col.addWidget(nm)
        col.addWidget(sb)
        rl.addLayout(col, 1)

        self.btn_pick = QPushButton("+ Ubicar" if is_adm else "Ver")
        self.btn_pick.setFixedSize(66, 24)
        self.btn_pick.setObjectName("orgToolBtn")
        self.btn_pick.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_pick.clicked.connect(lambda _=False: self.clicked.emit(self.personal_id))
        rl.addWidget(self.btn_pick, 0)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.personal_id)
            event.accept()
            return
        super().mousePressEvent(event)


class ArmarOrganigramaRapidoDialog(QDialog):
    """Modal para configurar a todos los colaboradores del organigrama de una sola vez."""

    def __init__(self, nodos: List[Dict[str, Any]], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Armar Estructura Rápida del Organigrama")
        self.setModal(True)
        self.setProperty("pesa_skip_qss_adapt", True)
        self.setMinimumSize(680, 440)
        fit_dialog_to_screen(self, 920, 600)

        self._nodos = sorted([dict(n) for n in (nodos or [])], key=lambda x: str(x.get("nombre_completo") or "").lower())
        self._rows_controls: Dict[int, Dict[str, Any]] = {}
        self._valid = False

        _, tk = _org_tokens()
        self.setStyleSheet(
            f"QDialog {{ background: {tk['bg']}; color: {tk['text']}; }}"
            f"QLabel {{ color: {tk['text']}; background: transparent; }}"
            f"QTableWidget {{ background: {tk['surface']}; color: {tk['text']}; border: 1px solid {tk['border']}; border-radius: 10px; }}"
            f"QHeaderView::section {{ background: {tk['surface_alt']}; color: {tk['muted']}; border: none; border-bottom: 1px solid {tk['border']}; padding: 7px 6px; font-size: 10.5px; font-weight: 700; }}"
            f"QTableWidget::item {{ border-bottom: 1px solid {tk['border']}; padding: 2px 6px; }}"
            f"QComboBox, QLineEdit, QSpinBox {{ background: {tk['surface']}; color: {tk['text']}; border: 1px solid {tk['border']}; border-radius: 6px; padding: 3px 8px; font-size: 11.5px; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        lbl_t = QLabel("Armar Organigrama Completo")
        lbl_t.setStyleSheet("font-size: 16px; font-weight: 700;")
        lbl_s = QLabel("Define en un solo paso quién es Raíz y a quién reporta cada colaborador. Si asignas un superior sin ubicar, pasará automáticamente al mapa.")
        lbl_s.setWordWrap(True)
        lbl_s.setStyleSheet(f"font-size: 12px; color: {tk['muted']};")
        root.addWidget(lbl_t)
        root.addWidget(lbl_s)

        self._tbl = QTableWidget(len(self._nodos), 5)
        self._tbl.setHorizontalHeaderLabels([
            "COLABORADOR", "RAÍZ", "REPORTA A (JEFE INMEDIATO)", "CARGO VISIBLE (OPCIONAL)", "ORDEN",
        ])
        self._tbl.verticalHeader().setVisible(False)
        self._tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tbl.setShowGrid(False)
        hh = self._tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        hh.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._tbl.setColumnWidth(1, 64)
        self._tbl.setColumnWidth(3, 180)
        self._tbl.setColumnWidth(4, 72)

        for r_i, n in enumerate(self._nodos):
            pid = int(n["personal_id"])
            self._tbl.setRowHeight(r_i, 46)

            col_w = QWidget()
            col_w.setStyleSheet("background: transparent;")
            cl = QVBoxLayout(col_w)
            cl.setContentsMargins(6, 3, 6, 3)
            cl.setSpacing(1)
            lb_n = QLabel(str(n.get("nombre_completo") or ""))
            lb_n.setStyleSheet("font-size: 12px; font-weight: 700;")
            lb_p = QLabel(str(n.get("puesto_principal") or n.get("puestos_resumen") or "Sin puesto"))
            lb_p.setStyleSheet(f"font-size: 10px; color: {tk['muted']};")
            cl.addWidget(lb_n)
            cl.addWidget(lb_p)
            self._tbl.setCellWidget(r_i, 0, col_w)

            chk_w = QWidget()
            chk_w.setStyleSheet("background: transparent;")
            chl = QHBoxLayout(chk_w)
            chl.setContentsMargins(0, 0, 0, 0)
            chl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            chk_r = QCheckBox()
            is_r = bool(n.get("es_raiz_organigrama", False))
            chk_r.setChecked(is_r)
            chl.addWidget(chk_r)
            self._tbl.setCellWidget(r_i, 1, chk_w)

            cmb_p = QComboBox()
            cmb_p.setFixedHeight(28)
            cmb_p.setMinimumWidth(0)
            cmb_p.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            cmb_p.addItem("— Sin ubicar —", None)
            for oth in self._nodos:
                oid = int(oth["personal_id"])
                if oid != pid:
                    cmb_p.addItem(str(oth.get("nombre_completo") or ""), oid)
            par_v = n.get("reporta_a_personal_id")
            if par_v is not None and not is_r:
                idx = cmb_p.findData(int(par_v))
                if idx >= 0:
                    cmb_p.setCurrentIndex(idx)
            cmb_p.setEnabled(not is_r)
            self._tbl.setCellWidget(r_i, 2, cmb_p)

            inp_e = QLineEdit(str(n.get("etiqueta_organigrama") or ""))
            inp_e.setFixedHeight(28)
            inp_e.setPlaceholderText("Cargo opcional...")
            self._tbl.setCellWidget(r_i, 3, inp_e)

            sp_o = QSpinBox()
            sp_o.setRange(0, 99)
            sp_o.setFixedHeight(28)
            sp_o.setValue(int(n.get("orden_organigrama") or 0))
            self._tbl.setCellWidget(r_i, 4, sp_o)

            self._rows_controls[pid] = {
                "nombre": str(n.get("nombre_completo") or ""),
                "chk_raiz": chk_r,
                "cmb_parent": cmb_p,
                "inp_etiqueta": inp_e,
                "sp_orden": sp_o,
            }

            chk_r.toggled.connect(lambda checked, x_cmb=cmb_p: (x_cmb.setEnabled(not bool(checked)), x_cmb.setCurrentIndex(0) if checked else None, self._validate_live()))
            cmb_p.currentIndexChanged.connect(lambda _idx: self._validate_live())

        root.addWidget(self._tbl, 1)

        foot = QHBoxLayout()
        foot.setSpacing(10)
        self._lbl_val_status = QLabel("")
        self._lbl_val_status.setWordWrap(True)
        foot.addWidget(self._lbl_val_status, 1)

        btn_cancel = QPushButton("Cancelar")
        btn_cancel.setFixedHeight(34)
        btn_cancel.setStyleSheet(f"QPushButton {{ background: {tk['surface']}; border: 1px solid {tk['border']}; border-radius: 8px; padding: 0 14px; color: {tk['text']}; font-weight: 600; }}")
        btn_cancel.clicked.connect(self.reject)

        self._btn_save_all = QPushButton("Guardar Todo el Organigrama")
        self._btn_save_all.setFixedHeight(34)
        self._btn_save_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_save_all.setStyleSheet(
            "QPushButton { background: #C8102E; color: #FFFFFF; border: none; border-radius: 8px; padding: 0 16px; font-weight: 700; }"
            "QPushButton:hover { background: #A60D26; }"
            f"QPushButton:disabled {{ background: {tk['border']}; color: {tk['muted']}; }}"
        )
        self._btn_save_all.clicked.connect(self._on_accept)
        foot.addWidget(btn_cancel)
        foot.addWidget(self._btn_save_all)
        root.addLayout(foot)

        self._validate_live()

    def _validate_live(self) -> bool:
        padres_map: Dict[int, Optional[int]] = {}
        raices = 0
        for pid, ctrls in self._rows_controls.items():
            is_r = bool(ctrls["chk_raiz"].isChecked())
            par = None if is_r else ctrls["cmb_parent"].currentData()
            padres_map[pid] = int(par) if par is not None else None
            if is_r:
                raices += 1

        try:
            for pid, par in padres_map.items():
                _validar_sin_ciclo(pid, par, padres_map)
        except ValueError as exc:
            self._valid = False
            self._lbl_val_status.setText(f"Error de jerarquía: {exc}")
            self._lbl_val_status.setStyleSheet("color: #DC2626; font-size: 11.5px; font-weight: 700;")
            self._btn_save_all.setEnabled(False)
            return False

        refs = {int(par) for par in padres_map.values() if par is not None}
        ubic = sum(1 for pid, par in padres_map.items() if par is not None or self._rows_controls[pid]["chk_raiz"].isChecked() or pid in refs)
        self._valid = True
        self._lbl_val_status.setText(f"Estructura válida · {ubic} de {len(padres_map)} ubicados en el mapa")
        self._lbl_val_status.setStyleSheet("color: #16A34A; font-size: 11.5px; font-weight: 600;")
        self._btn_save_all.setEnabled(True)
        return True

    def build_nodos_payload(self) -> List[Dict[str, Any]]:
        padres_map: Dict[int, Optional[int]] = {}
        for pid, ctrls in self._rows_controls.items():
            is_r = bool(ctrls["chk_raiz"].isChecked())
            par = None if is_r else ctrls["cmb_parent"].currentData()
            padres_map[pid] = int(par) if par is not None else None
        refs = {int(par) for par in padres_map.values() if par is not None}

        out: List[Dict[str, Any]] = []
        for n in self._nodos:
            pid = int(n["personal_id"])
            ctrls = self._rows_controls[pid]
            is_r = bool(ctrls["chk_raiz"].isChecked())
            par = padres_map[pid]
            if not is_r and par is None and pid in refs:
                is_r = True
            out.append({
                "personal_id": pid,
                "es_raiz_organigrama": is_r,
                "reporta_a_personal_id": None if is_r else par,
                "etiqueta_organigrama": ctrls["inp_etiqueta"].text().strip(),
                "orden_organigrama": int(ctrls["sp_orden"].value()),
                "nivel_organigrama": 0,
            })
        return out

    def _on_accept(self) -> None:
        if self._validate_live():
            self.accept()


class _NoHScrollBody(QWidget):
    """Contenedor interno de QScrollArea cuyo ancho mínimo nunca fuerza scroll horizontal."""

    def minimumSizeHint(self) -> QSize:
        sh = super().minimumSizeHint()
        return QSize(0, sh.height())


class OrganigramaTabWidget(QWidget):
    """Pestaña completa de Organigrama para KpiGlobalTab (Master Canvas + Inspector sin recortes)."""

    evaluar_solicitado = pyqtSignal(int, int)
    ver_tablero_solicitado = pyqtSignal(int)
    delegaciones_sincronizadas = pyqtSignal()

    def __init__(self, repo: Any, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._repo = repo
        self._payload: Dict[str, Any] = {}
        self._nodos_by_id: Dict[int, Dict[str, Any]] = {}
        self._selected_id: Optional[int] = None
        self._periodo = ""
        self._inspector_width = 360
        self._resize_fit_timer = QTimer(self)
        self._resize_fit_timer.setSingleShot(True)
        self._resize_fit_timer.setInterval(120)
        self._resize_fit_timer.timeout.connect(self._on_resize_fit_view)
        self._signals = _OrgWorkerSignals(self)
        self._signals.done.connect(self._on_worker_done)

        self._build_ui()

    def _build_ui(self) -> None:
        _, tk = _org_tokens()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 6, 0, 0)
        root.setSpacing(8)

        # Toolbar superior adaptativo (1 fila en Standard/Ultrawide; 2 filas limpias en Compact)
        bar = QFrame()
        bar.setObjectName("orgToolbar")
        bl = QGridLayout(bar)
        self._toolbar_lay = bl
        bl.setContentsMargins(10, 6, 10, 6)
        bl.setHorizontalSpacing(8)
        bl.setVerticalSpacing(5)

        self._lbl_summary = QLabel("Cargando organigrama...")
        self._lbl_summary.setMinimumWidth(0)
        self._lbl_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        self._tb_grp_view = QWidget()
        self._tb_grp_view.setStyleSheet("background: transparent;")
        gv_l = QHBoxLayout(self._tb_grp_view)
        gv_l.setContentsMargins(0, 0, 0, 0)
        gv_l.setSpacing(5)
        self._chk_cross = QCheckBox("Delegaciones")
        self._chk_cross.setToolTip("Mostrar líneas de delegaciones cruzadas")
        self._chk_cross.setChecked(True)
        self._chk_cross.toggled.connect(lambda checked: self._canvas.set_mostrar_delegaciones(checked))
        gv_l.addWidget(self._chk_cross)

        for lbl, slot, fw in (
            ("-", lambda: self._canvas.zoom_out(), 26),
            ("100%", lambda: self._canvas.zoom_reset(), 44),
            ("+", lambda: self._canvas.zoom_in(), 26),
            ("Ajustar vista", lambda: self._canvas.fit_view(), 0),
        ):
            b = QPushButton(lbl)
            b.setFixedHeight(28)
            if fw > 0:
                b.setFixedWidth(fw)
            b.setObjectName("orgToolBtn")
            b.clicked.connect(slot)
            gv_l.addWidget(b)

        self._tb_grp_actions = QWidget()
        self._tb_grp_actions.setStyleSheet("background: transparent;")
        ga_l = QHBoxLayout(self._tb_grp_actions)
        ga_l.setContentsMargins(0, 0, 0, 0)
        ga_l.setSpacing(5)

        self._btn_toggle_insp = QPushButton("Ocultar inspector")
        self._btn_toggle_insp.setFixedHeight(28)
        self._btn_toggle_insp.setObjectName("orgToolBtn")
        self._btn_toggle_insp.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle_insp.clicked.connect(self._toggle_inspector)
        ga_l.addWidget(self._btn_toggle_insp)

        self._btn_png = QPushButton("PNG")
        self._btn_png.setFixedHeight(28)
        self._btn_png.setObjectName("orgToolBtn")
        self._btn_png.clicked.connect(self._on_export_png)
        ga_l.addWidget(self._btn_png)

        self._btn_pdf = QPushButton("PDF")
        self._btn_pdf.setFixedHeight(28)
        self._btn_pdf.setObjectName("orgToolBtn")
        self._btn_pdf.clicked.connect(self._on_export_pdf)
        ga_l.addWidget(self._btn_pdf)

        self._btn_armar_rapido = QPushButton("Armar Estructura Rápida")
        self._btn_armar_rapido.setFixedHeight(28)
        self._btn_armar_rapido.setObjectName("orgToolBtn")
        self._btn_armar_rapido.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_armar_rapido.clicked.connect(self._on_armar_estructura_rapida)
        ga_l.addWidget(self._btn_armar_rapido)

        self._btn_sync_del = QPushButton("Sincronizar permisos")
        self._btn_sync_del.setFixedHeight(28)
        self._btn_sync_del.setObjectName("orgPrimaryBtn")
        self._btn_sync_del.clicked.connect(self._on_sync_delegaciones)
        ga_l.addWidget(self._btn_sync_del)

        bl.addWidget(self._lbl_summary, 0, 0)
        bl.addWidget(self._tb_grp_view, 0, 1, Qt.AlignmentFlag.AlignRight)
        bl.addWidget(self._tb_grp_actions, 0, 2, Qt.AlignmentFlag.AlignRight)
        bl.setColumnStretch(0, 1)
        root.addWidget(bar)

        # Split Canvas + Panel Derecho fijo en ancho (sin scroll horizontal ni recortes)
        self._split = QSplitter(Qt.Orientation.Horizontal)
        self._split.setChildrenCollapsible(False)

        left_box = QWidget()
        lbl_left = QVBoxLayout(left_box)
        lbl_left.setContentsMargins(0, 0, 0, 0)
        lbl_left.setSpacing(4)

        self._canvas = OrganigramaGraphicsView()
        self._canvas.node_selected.connect(self._select_colaborador)
        self._canvas.node_double_clicked.connect(self._on_double_click_node)
        self._canvas.node_reparent_requested.connect(self._on_drag_reparent)
        lbl_left.addWidget(self._canvas, 1)

        self._empty_banner = QFrame()
        self._empty_banner.setObjectName("orgEmptyBanner")
        ebl = QHBoxLayout(self._empty_banner)
        ebl.setContentsMargins(14, 10, 14, 10)
        self._lbl_empty = QLabel("Aún no hay nodos ubicados en el organigrama. Selecciona un colaborador arriba o en 'Sin ubicar' a la derecha y asígnale si es Raíz o a quién reporta.")
        self._lbl_empty.setWordWrap(True)
        ebl.addWidget(self._lbl_empty, 1)
        lbl_left.addWidget(self._empty_banner)
        self._empty_banner.setVisible(False)
        self._split.addWidget(left_box)

        # Panel Derecho (Selector directo fijo arriba + Scroll vertical sin desborde horizontal + Footer fijo abajo)
        right_panel = QFrame()
        self._right_panel = right_panel
        right_panel.setObjectName("orgRightPanel")
        right_panel.setMinimumWidth(340)
        right_panel.setMaximumWidth(380)
        rp_lay = QVBoxLayout(right_panel)
        rp_lay.setContentsMargins(0, 0, 0, 0)
        rp_lay.setSpacing(6)

        # Top Bar FIJO fuera del scroll: selector rápido de cualquiera de los colaboradores
        jump_bar = QFrame()
        jump_bar.setObjectName("orgPanelCard")
        jump_bar.setMinimumWidth(0)
        jbl = QVBoxLayout(jump_bar)
        jbl.setContentsMargins(12, 8, 12, 8)
        jbl.setSpacing(4)
        lbl_jmp = QLabel("Colaborador activo")
        lbl_jmp.setMinimumWidth(0)
        lbl_jmp.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_jmp.setStyleSheet("font-size: 11px; font-weight: 700;")
        self._cmb_jump_colab = QComboBox()
        self._cmb_jump_colab.setMinimumWidth(0)
        self._cmb_jump_colab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._cmb_jump_colab.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._cmb_jump_colab.setMinimumContentsLength(8)
        self._cmb_jump_colab.setFixedHeight(30)
        self._cmb_jump_colab.currentIndexChanged.connect(self._on_jump_colab_changed)
        jbl.addWidget(lbl_jmp)
        jbl.addWidget(self._cmb_jump_colab)
        rp_lay.addWidget(jump_bar)

        # Scroll vertical estricto SIN desborde horizontal
        right_scroll = QScrollArea()
        self._right_scroll = right_scroll
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_scroll.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)

        right_w = _NoHScrollBody()
        right_w.setMinimumWidth(0)
        right_w.setStyleSheet("background: transparent;")
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(0, 0, 2, 4)
        rl.setSpacing(8)

        # 1. Sin ubicar (con scroll propio acotado para no empujar el Inspector)
        self._card_unplaced = QFrame()
        self._card_unplaced.setObjectName("orgPanelCard")
        self._card_unplaced.setMinimumWidth(0)
        ucl = QVBoxLayout(self._card_unplaced)
        ucl.setContentsMargins(12, 10, 12, 10)
        ucl.setSpacing(6)
        self._lbl_unplaced_title = QLabel("Sin ubicar en el árbol (0)")
        self._lbl_unplaced_title.setMinimumWidth(0)
        self._lbl_unplaced_title.setWordWrap(True)
        self._lbl_unplaced_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_unplaced_title.setStyleSheet("font-size: 12.5px; font-weight: 700;")
        ucl.addWidget(self._lbl_unplaced_title)

        self._unplaced_scroll = QScrollArea()
        self._unplaced_scroll.setWidgetResizable(True)
        self._unplaced_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._unplaced_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._unplaced_scroll.setMaximumHeight(190)
        unp_host = _NoHScrollBody()
        unp_host.setMinimumWidth(0)
        unp_host.setStyleSheet("background: transparent;")
        self._unplaced_list_lay = QVBoxLayout(unp_host)
        self._unplaced_list_lay.setContentsMargins(0, 0, 2, 0)
        self._unplaced_list_lay.setSpacing(5)
        self._unplaced_scroll.setWidget(unp_host)
        ucl.addWidget(self._unplaced_scroll)
        rl.addWidget(self._card_unplaced)

        # 2. Inspector
        self._card_insp = QFrame()
        self._card_insp.setObjectName("orgPanelCard")
        self._card_insp.setMinimumWidth(0)
        il = QVBoxLayout(self._card_insp)
        il.setContentsMargins(12, 12, 12, 12)
        il.setSpacing(7)
        self._lbl_insp_hdr = QLabel("Inspector del Colaborador")
        self._lbl_insp_hdr.setMinimumWidth(0)
        self._lbl_insp_hdr.setWordWrap(True)
        self._lbl_insp_hdr.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_insp_hdr.setStyleSheet("font-size: 12px; font-weight: 700;")
        il.addWidget(self._lbl_insp_hdr)

        self._lbl_insp_name = QLabel("Selecciona un colaborador")
        self._lbl_insp_name.setWordWrap(True)
        self._lbl_insp_name.setMinimumWidth(0)
        self._lbl_insp_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._lbl_insp_name.setStyleSheet("font-size: 14px; font-weight: 700;")
        il.addWidget(self._lbl_insp_name)

        self._lbl_insp_meta = QLabel("Toca un nodo en el mapa o en la lista 'Sin ubicar'.")
        self._lbl_insp_meta.setWordWrap(True)
        self._lbl_insp_meta.setMinimumWidth(0)
        self._lbl_insp_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        il.addWidget(self._lbl_insp_meta)

        self._lbl_insp_kpi = QLabel("")
        self._lbl_insp_kpi.setWordWrap(True)
        self._lbl_insp_kpi.setMinimumWidth(0)
        self._lbl_insp_kpi.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        il.addWidget(self._lbl_insp_kpi)

        qrow = QHBoxLayout()
        qrow.setSpacing(6)
        self._btn_eval_now = QPushButton("Evaluar ahora")
        self._btn_eval_now.setFixedHeight(30)
        self._btn_eval_now.setMinimumWidth(0)
        self._btn_eval_now.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._btn_eval_now.setObjectName("orgSecondaryDarkBtn")
        self._btn_eval_now.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_eval_now.clicked.connect(self._on_eval_now)
        self._btn_ver_tab = QPushButton("Ver en Tablero")
        self._btn_ver_tab.setFixedHeight(30)
        self._btn_ver_tab.setMinimumWidth(0)
        self._btn_ver_tab.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._btn_ver_tab.setObjectName("orgToolBtn")
        self._btn_ver_tab.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_ver_tab.clicked.connect(self._on_ver_tablero)
        qrow.addWidget(self._btn_eval_now, 1)
        qrow.addWidget(self._btn_ver_tab, 1)
        il.addLayout(qrow)

        # Editor de Jerarquía (Admin Only)
        self._admin_box = QFrame()
        self._admin_box.setObjectName("orgAdminEditor")
        self._admin_box.setMinimumWidth(0)
        al = QVBoxLayout(self._admin_box)
        al.setContentsMargins(0, 6, 0, 0)
        al.setSpacing(6)

        lbl_ed = QLabel("Jerarquía (Admin)")
        lbl_ed.setMinimumWidth(0)
        lbl_ed.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl_ed.setStyleSheet("font-size: 11px; font-weight: 700;")
        al.addWidget(lbl_ed)

        # Barra contextual rápida del nodo seleccionado: + Subordinado y orden ← →
        ctx_bar = QHBoxLayout()
        ctx_bar.setSpacing(4)
        self._btn_add_sub = QPushButton("+ Subordinado")
        self._btn_add_sub.setFixedHeight(28)
        self._btn_add_sub.setMinimumWidth(0)
        self._btn_add_sub.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._btn_add_sub.setObjectName("orgToolBtn")
        self._btn_add_sub.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_sub.setToolTip("Asignar a alguien para que reporte directamente a este colaborador")
        self._btn_add_sub.clicked.connect(self._on_menu_add_subordinado)

        self._btn_order_left = QPushButton("←")
        self._btn_order_left.setFixedSize(32, 28)
        self._btn_order_left.setObjectName("orgToolBtn")
        self._btn_order_left.setToolTip("Mover a la izquierda entre hermanos")
        self._btn_order_left.clicked.connect(lambda: self._nudge_sibling_order(-1))

        self._btn_order_right = QPushButton("→")
        self._btn_order_right.setFixedSize(32, 28)
        self._btn_order_right.setObjectName("orgToolBtn")
        self._btn_order_right.setToolTip("Mover a la derecha entre hermanos")
        self._btn_order_right.clicked.connect(lambda: self._nudge_sibling_order(1))

        ctx_bar.addWidget(self._btn_add_sub, 1)
        ctx_bar.addWidget(self._btn_order_left)
        ctx_bar.addWidget(self._btn_order_right)
        al.addLayout(ctx_bar)

        self._chk_raiz = QCheckBox("Es nodo raíz (Dirección)")
        self._chk_raiz.setToolTip("Es nodo raíz (Dirección General)")
        self._chk_raiz.setMinimumWidth(0)
        self._chk_raiz.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._chk_raiz.toggled.connect(self._on_raiz_toggled)
        al.addWidget(self._chk_raiz)

        lbl_rep = QLabel("Reporta a:")
        lbl_rep.setMinimumWidth(0)
        lbl_rep.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        al.addWidget(lbl_rep)
        self._cmb_parent = QComboBox()
        self._cmb_parent.setMinimumWidth(0)
        self._cmb_parent.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._cmb_parent.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._cmb_parent.setMinimumContentsLength(8)
        self._cmb_parent.setFixedHeight(30)
        al.addWidget(self._cmb_parent)

        lbl_etq = QLabel("Cargo en organigrama:")
        lbl_etq.setMinimumWidth(0)
        lbl_etq.setWordWrap(True)
        lbl_etq.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        al.addWidget(lbl_etq)
        self._inp_etiqueta = QLineEdit()
        self._inp_etiqueta.setMinimumWidth(0)
        self._inp_etiqueta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._inp_etiqueta.setPlaceholderText("Opcional (ej. Gerente)")
        al.addWidget(self._inp_etiqueta)

        orow = QHBoxLayout()
        orow.addWidget(QLabel("Orden:"))
        self._sp_orden = QSpinBox()
        self._sp_orden.setRange(0, 999)
        self._sp_orden.setFixedWidth(68)
        orow.addWidget(self._sp_orden)
        orow.addStretch()
        al.addLayout(orow)

        il.addWidget(self._admin_box)
        rl.addWidget(self._card_insp)
        rl.addStretch()

        right_scroll.setWidget(right_w)
        rp_lay.addWidget(right_scroll, 1)

        # Footer ANCLADO FUERA del scroll: Guardar ubicación + Quitar del árbol siempre visibles
        self._footer_actions = QFrame()
        self._footer_actions.setObjectName("orgFooterBar")
        fl_act = QHBoxLayout(self._footer_actions)
        fl_act.setContentsMargins(12, 8, 12, 8)
        fl_act.setSpacing(8)
        self._btn_save_node = QPushButton("Guardar ubicación")
        self._btn_save_node.setFixedHeight(32)
        self._btn_save_node.setMinimumWidth(0)
        self._btn_save_node.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._btn_save_node.setObjectName("orgPrimaryBtn")
        self._btn_save_node.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_save_node.clicked.connect(self._on_save_node)

        self._btn_unplace = QPushButton("Quitar del árbol")
        self._btn_unplace.setFixedHeight(32)
        self._btn_unplace.setMinimumWidth(0)
        self._btn_unplace.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._btn_unplace.setObjectName("orgToolBtn")
        self._btn_unplace.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_unplace.clicked.connect(self._on_unplace_node)

        fl_act.addWidget(self._btn_save_node, 1)
        fl_act.addWidget(self._btn_unplace, 0)
        rp_lay.addWidget(self._footer_actions)

        self._split.addWidget(right_panel)
        self._split.setStretchFactor(0, 1)
        self._split.setStretchFactor(1, 0)
        self._split.setSizes([860, 360])
        root.addWidget(self._split, 1)
        self.apply_theme()

    def _toggle_inspector(self) -> None:
        if not hasattr(self, "_right_panel") or self._right_panel is None:
            return
        will_show = not self._right_panel.isVisible()
        self._right_panel.setVisible(will_show)
        if hasattr(self, "_btn_toggle_insp") and self._btn_toggle_insp is not None:
            self._btn_toggle_insp.setText("Ocultar inspector" if will_show else "Mostrar inspector")
        QTimer.singleShot(50, self._on_resize_fit_view)

    def _on_resize_fit_view(self) -> None:
        try:
            if self._payload and (self._payload.get("ubicados_count") or 0) > 0:
                self._canvas.fit_view()
        except Exception:
            pass

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_resize_fit_timer") and self._resize_fit_timer is not None:
            self._resize_fit_timer.start()

    def apply_responsive_profile(self, profile: str) -> None:
        from ui.responsive import ResponsiveProfile
        is_compact = (profile == ResponsiveProfile.COMPACT)
        self._inspector_width = 305 if is_compact else 360
        if hasattr(self, "_toolbar_lay") and self._toolbar_lay is not None:
            bl = self._toolbar_lay
            bl.setContentsMargins(8 if is_compact else 10, 5 if is_compact else 6, 8 if is_compact else 10, 5 if is_compact else 6)
            bl.setHorizontalSpacing(4 if is_compact else 8)
            for w_tb in (self._lbl_summary, self._tb_grp_view, self._tb_grp_actions):
                bl.removeWidget(w_tb)
            if is_compact:
                bl.addWidget(self._lbl_summary, 0, 0)
                bl.addWidget(self._tb_grp_view, 0, 1, Qt.AlignmentFlag.AlignRight)
                bl.addWidget(self._tb_grp_actions, 1, 0, 1, 2, Qt.AlignmentFlag.AlignRight)
                bl.setColumnStretch(0, 1)
                bl.setColumnStretch(1, 0)
                bl.setColumnStretch(2, 0)
            else:
                bl.addWidget(self._lbl_summary, 0, 0)
                bl.addWidget(self._tb_grp_view, 0, 1, Qt.AlignmentFlag.AlignRight)
                bl.addWidget(self._tb_grp_actions, 0, 2, Qt.AlignmentFlag.AlignRight)
                bl.setColumnStretch(0, 1)
                bl.setColumnStretch(1, 0)
                bl.setColumnStretch(2, 0)
        if hasattr(self, "_right_panel") and self._right_panel is not None:
            self._right_panel.setMinimumWidth(300 if is_compact else 340)
            self._right_panel.setMaximumWidth(320 if is_compact else 380)
            if self._right_panel.isVisible():
                tot_w = max(900, self._split.width() or 1200)
                self._split.setSizes([max(500, tot_w - self._inspector_width), self._inspector_width])
        QTimer.singleShot(60, self._on_resize_fit_view)

    def apply_theme(self, is_dark: Optional[bool] = None) -> None:
        self.setProperty("pesa_skip_qss_adapt", True)
        theme, tk = _org_tokens(is_dark)
        dark_btn_bg = "#F8FAFC" if theme == "dark" else "#18181B"
        dark_btn_fg = "#0F172A" if theme == "dark" else "#FFFFFF"
        dark_btn_hv = "#E2E8F0" if theme == "dark" else "#27272A"
        self.setStyleSheet(
            f"QFrame#orgToolbar, QFrame#orgPanelCard, QFrame#orgEmptyBanner, QFrame#orgFooterBar {{"
            f"  background: {tk['surface']}; border: 1px solid {tk['border']}; border-radius: 12px;"
            f"}}"
            f"QFrame#orgRightPanel {{ background: transparent; border: none; }}"
            f"QPushButton#orgToolBtn {{"
            f"  background: {tk['surface']}; border: 1px solid {tk['border']}; border-radius: 7px; padding: 0 9px; color: {tk['text']}; font-size: 11px; font-weight: 600;"
            f"}}"
            f"QPushButton#orgToolBtn:hover {{ background: {tk['surface_alt']}; border-color: {tk['border_strong']}; }}"
            f"QPushButton#orgToolBtn:disabled {{ color: {tk['muted']}; }}"
            f"QPushButton#orgSecondaryDarkBtn {{"
            f"  background: {dark_btn_bg}; color: {dark_btn_fg}; border: none; border-radius: 7px; padding: 0 10px; font-size: 11px; font-weight: 700;"
            f"}}"
            f"QPushButton#orgSecondaryDarkBtn:hover {{ background: {dark_btn_hv}; }}"
            f"QPushButton#orgSecondaryDarkBtn:disabled {{ background: {tk['border']}; color: {tk['muted']}; }}"
            f"QPushButton#orgPrimaryBtn {{"
            f"  background: #C8102E; color: #FFFFFF; border: none; border-radius: 7px; padding: 0 12px; font-size: 11px; font-weight: 700;"
            f"}}"
            f"QPushButton#orgPrimaryBtn:hover {{ background: #A60D26; }}"
            f"QPushButton#orgPrimaryBtn:disabled {{ background: {tk['border']}; color: {tk['muted']}; }}"
            f"QLabel {{ color: {tk['text']}; }}"
            f"QCheckBox {{ color: {tk['text']}; font-size: 12px; }}"
            f"QComboBox, QLineEdit, QSpinBox {{"
            f"  background: {tk['surface']}; color: {tk['text']}; border: 1px solid {tk['border']}; border-radius: 7px; padding: 4px 8px;"
            f"}}"
        )
        self._canvas._apply_bg()
        if self._payload:
            self._canvas.render_organigrama(self._payload, fit=False)
            self._poblar_sin_ubicar()

    def cargar(self, *, periodo: str = "", force: bool = True) -> None:
        self._periodo = str(periodo or "").strip()
        self._lbl_summary.setText("Actualizando organigrama...")
        QThreadPool.globalInstance().start(
            _OrgAsyncWorker(
                self._signals,
                "loaded",
                lambda: self._repo.obtener_organigrama(periodo=self._periodo),
            )
        )

    def render_payload(self, payload: Dict[str, Any], *, fit: bool = True) -> None:
        self._payload = dict(payload or {})
        raw_nodos = [dict(n) for n in (self._payload.get("nodos") or [])]

        # Consistencia defensiva anti-huérfanos en cliente también
        by_id_raw = {int(n["personal_id"]): n for n in raw_nodos}
        refs = {
            int(n["reporta_a_personal_id"])
            for n in raw_nodos
            if n.get("reporta_a_personal_id") is not None and not bool(n.get("es_raiz_organigrama", False))
        }
        for n in raw_nodos:
            pid = int(n["personal_id"])
            if not bool(n.get("es_raiz_organigrama", False)) and n.get("reporta_a_personal_id") is None and pid in refs:
                n["es_raiz_organigrama"] = True
                n["ubicado"] = True
                n["nivel_organigrama"] = 0
            elif n.get("reporta_a_personal_id") is not None and int(n["reporta_a_personal_id"]) in by_id_raw:
                n["ubicado"] = True

        self._nodos_by_id = {int(n["personal_id"]): n for n in raw_nodos}
        self._payload["nodos"] = raw_nodos
        ub = sum(1 for n in raw_nodos if bool(n.get("ubicado", False)))
        su = len(raw_nodos) - ub
        self._payload["ubicados_count"] = ub
        self._payload["sin_ubicar_count"] = su

        dc = len([d for d in (self._payload.get("delegaciones_cruzadas") or []) if d.get("es_cruzada", True)])
        self._lbl_summary.setText(f"{ub} ubicados · {su} sin ubicar · {dc} delegaciones cruzadas")

        is_adm = bool(self._payload.get("puede_editar", False))
        self._canvas.set_can_edit(is_adm)
        self._btn_sync_del.setVisible(is_adm)
        self._btn_armar_rapido.setVisible(is_adm)
        self._admin_box.setVisible(is_adm)
        self._footer_actions.setVisible(is_adm)
        self._empty_banner.setVisible(ub == 0)

        self._canvas.render_organigrama(self._payload, fit=fit)
        self._poblar_combo_colaboradores()
        self._poblar_sin_ubicar()

        if self._selected_id is None or self._selected_id not in self._nodos_by_id:
            if raw_nodos:
                placed_first = next((int(n["personal_id"]) for n in raw_nodos if n.get("ubicado")), int(raw_nodos[0]["personal_id"]))
                self._select_colaborador(placed_first)
            else:
                self._actualizar_inspector()
        else:
            self._select_colaborador(self._selected_id)

    def _poblar_combo_colaboradores(self) -> None:
        if not hasattr(self, "_cmb_jump_colab"):
            return
        self._cmb_jump_colab.blockSignals(True)
        self._cmb_jump_colab.clear()
        for n in sorted(self._nodos_by_id.values(), key=lambda x: str(x.get("nombre_completo") or "").lower()):
            pid = int(n["personal_id"])
            dot = "●" if bool(n.get("ubicado", False)) else "○"
            self._cmb_jump_colab.addItem(f"{dot} {n.get('nombre_completo') or ''}", pid)
        if self._selected_id is not None:
            idx = self._cmb_jump_colab.findData(int(self._selected_id))
            if idx >= 0:
                self._cmb_jump_colab.setCurrentIndex(idx)
        self._cmb_jump_colab.blockSignals(False)

    def _on_jump_colab_changed(self, _idx: int) -> None:
        pid = self._cmb_jump_colab.currentData()
        if pid is not None and int(pid) != int(self._selected_id or -1):
            self._select_colaborador(int(pid))

    def _on_worker_done(self, mode: str, payload: object) -> None:
        if mode == "error":
            self._lbl_summary.setText("Error al sincronizar organigrama")
            QMessageBox.warning(self, "Organigrama KPI Global", str(payload))
            return
        if isinstance(payload, dict):
            org_data = payload.get("organigrama") if isinstance(payload.get("organigrama"), dict) else payload
            self.render_payload(org_data, fit=(mode in ("loaded", "estructura_saved")))
            if mode == "synced":
                self.delegaciones_sincronizadas.emit()
                proc = int(payload.get("procesadas") or 0)
                om = list(payload.get("omitidos_sin_usuario") or [])
                msg = f"Se sincronizaron {proc} asignaciones de evaluación desde el organigrama."
                if om:
                    msg += "\n\nSin cuenta vinculada (no recibieron acceso):\n- " + "\n- ".join(om)
                QMessageBox.information(self, "Sincronización Completa", msg)

    def _poblar_sin_ubicar(self) -> None:
        _, tk = _org_tokens()
        _clear_layout_safe(self._unplaced_list_lay)
        unplaced = [n for n in self._nodos_by_id.values() if not bool(n.get("ubicado", False))]
        unplaced.sort(key=lambda x: str(x.get("nombre_completo") or "").lower())
        self._lbl_unplaced_title.setText(f"Sin ubicar en el árbol ({len(unplaced)})")

        if not unplaced:
            ok_lbl = QLabel("Todo el personal activo ya está ubicado en el organigrama.")
            ok_lbl.setWordWrap(True)
            ok_lbl.setMinimumWidth(0)
            ok_lbl.setStyleSheet(f"font-size: 11px; color: {tk['muted']};")
            self._unplaced_list_lay.addWidget(ok_lbl)
            return

        is_adm = bool(self._payload.get("puede_editar", False))
        for n in unplaced:
            pid = int(n["personal_id"])
            card = _UnplacedRowCard(
                pid,
                str(n.get("nombre_completo") or ""),
                str(n.get("puestos_resumen") or "Sin perfil"),
                is_adm=is_adm,
                selected=(self._selected_id is not None and pid == int(self._selected_id)),
                parent=self._card_unplaced,
            )
            card.clicked.connect(self._select_colaborador)
            self._unplaced_list_lay.addWidget(card)

    def _select_colaborador(self, personal_id: int) -> None:
        self._selected_id = int(personal_id)
        self._canvas.select_node(self._selected_id)
        if hasattr(self, "_cmb_jump_colab"):
            idx = self._cmb_jump_colab.findData(self._selected_id)
            if idx >= 0 and self._cmb_jump_colab.currentIndex() != idx:
                self._cmb_jump_colab.blockSignals(True)
                self._cmb_jump_colab.setCurrentIndex(idx)
                self._cmb_jump_colab.blockSignals(False)
        self._poblar_sin_ubicar()
        self._actualizar_inspector()

    def _actualizar_inspector(self) -> None:
        _, tk = _org_tokens()
        node = self._nodos_by_id.get(int(self._selected_id)) if self._selected_id is not None else None
        if not node:
            self._lbl_insp_name.setText("Sin selección")
            self._lbl_insp_meta.setText("Selecciona un nodo del mapa o un colaborador pendiente.")
            self._lbl_insp_kpi.setText("")
            self._btn_eval_now.setEnabled(False)
            self._btn_ver_tab.setEnabled(False)
            self._btn_save_node.setEnabled(False)
            self._btn_unplace.setEnabled(False)
            self._btn_add_sub.setEnabled(False)
            self._btn_order_left.setEnabled(False)
            self._btn_order_right.setEnabled(False)
            return

        pid = int(node["personal_id"])
        self._lbl_insp_name.setText(str(node.get("nombre_completo") or ""))
        evals_txt = ", ".join(str(d.get("evaluador_nombre") or "") for d in (node.get("evaluadores_asignados") or [])) or "Solo Admin"
        vinc = "Cuenta vinculada" if node.get("vinculado_usuario") else "Sin cuenta vinculada"
        self._lbl_insp_meta.setText(
            f"Perfil: {node.get('puestos_resumen') or 'Sin perfil'}\n"
            f"Evaluadores: {evals_txt} · {vinc}"
        )

        if bool(node.get("puede_ver_kpi")) and node.get("cumplimiento_pct") is not None:
            self._lbl_insp_kpi.setText(
                f"Cumplimiento ({self._payload.get('periodo', '')}): {float(node['cumplimiento_pct']):.1f}% "
                f"({node.get('cobertura_txt') or ''})"
            )
            self._lbl_insp_kpi.setStyleSheet("font-size: 12px; font-weight: 700; color: #16A34A;")
        elif bool(node.get("puede_ver_kpi")):
            self._lbl_insp_kpi.setText(f"Sin evaluaciones registradas en {self._payload.get('periodo', 'el periodo')}.")
            self._lbl_insp_kpi.setStyleSheet(f"font-size: 12px; color: {tk['muted']};")
        else:
            self._lbl_insp_kpi.setText("Métricas protegidas (fuera de tu alcance de evaluación).")
            self._lbl_insp_kpi.setStyleSheet(f"font-size: 12px; color: {tk['muted']};")

        self._btn_eval_now.setEnabled(bool(node.get("puede_evaluar_yo")))
        self._btn_ver_tab.setEnabled(bool(node.get("puede_ver_kpi")))

        self._chk_raiz.blockSignals(True)
        self._chk_raiz.setChecked(bool(node.get("es_raiz_organigrama", False)))
        self._chk_raiz.blockSignals(False)

        self._cmb_parent.clear()
        self._cmb_parent.addItem("— Selecciona superior —", None)
        for other in sorted(self._nodos_by_id.values(), key=lambda x: str(x.get("nombre_completo") or "").lower()):
            oid = int(other["personal_id"])
            if oid != pid:
                dot_o = "● " if bool(other.get("ubicado", False)) else "○ "
                self._cmb_parent.addItem(f"{dot_o}{other.get('nombre_completo') or ''}", oid)
        par_id = node.get("reporta_a_personal_id")
        if par_id is not None:
            idx = self._cmb_parent.findData(int(par_id))
            if idx >= 0:
                self._cmb_parent.setCurrentIndex(idx)
        self._cmb_parent.setEnabled(not self._chk_raiz.isChecked())

        self._inp_etiqueta.setText(str(node.get("etiqueta_organigrama") or ""))
        self._sp_orden.setValue(int(node.get("orden_organigrama") or 0))
        self._btn_save_node.setEnabled(True)
        ubic = bool(node.get("ubicado", False))
        self._btn_unplace.setEnabled(ubic)
        self._btn_add_sub.setEnabled(True)
        siblings = self._get_sorted_siblings(pid)
        self._btn_order_left.setEnabled(ubic and len(siblings) > 1 and int(siblings[0]["personal_id"]) != pid)
        self._btn_order_right.setEnabled(ubic and len(siblings) > 1 and int(siblings[-1]["personal_id"]) != pid)

    def _padres_map_actual(self) -> Dict[int, Optional[int]]:
        return {
            int(pid): (
                None if bool(n.get("es_raiz_organigrama")) else (int(n["reporta_a_personal_id"]) if n.get("reporta_a_personal_id") is not None else None)
            )
            for pid, n in self._nodos_by_id.items()
        }

    def _get_sorted_siblings(self, pid: int) -> List[Dict[str, Any]]:
        node = self._nodos_by_id.get(int(pid))
        if not node or not bool(node.get("ubicado", False)):
            return []
        is_r = bool(node.get("es_raiz_organigrama", False))
        par = None if is_r else node.get("reporta_a_personal_id")
        sibs = [
            n for n in self._nodos_by_id.values()
            if bool(n.get("ubicado", False))
            and bool(n.get("es_raiz_organigrama", False)) == is_r
            and (n.get("reporta_a_personal_id") if not is_r else None) == par
        ]
        sibs.sort(key=lambda x: (int(x.get("orden_organigrama") or 0), str(x.get("nombre_completo") or "").lower()))
        return sibs

    def _nudge_sibling_order(self, delta: int) -> None:
        if self._selected_id is None:
            return
        pid = int(self._selected_id)
        sibs = self._get_sorted_siblings(pid)
        idx = next((i for i, s in enumerate(sibs) if int(s["personal_id"]) == pid), -1)
        nxt = idx + int(delta)
        if idx < 0 or nxt < 0 or nxt >= len(sibs):
            return
        sibs[idx], sibs[nxt] = sibs[nxt], sibs[idx]
        nodos_payload = [
            {
                "personal_id": int(s["personal_id"]),
                "es_raiz_organigrama": bool(s.get("es_raiz_organigrama", False)),
                "reporta_a_personal_id": None if bool(s.get("es_raiz_organigrama", False)) else s.get("reporta_a_personal_id"),
                "orden_organigrama": i,
                "nivel_organigrama": int(s.get("nivel_organigrama") or 0),
            }
            for i, s in enumerate(sibs)
        ]
        QThreadPool.globalInstance().start(
            _OrgAsyncWorker(
                self._signals,
                "updated",
                lambda: self._repo.guardar_estructura_organigrama({"nodos": nodos_payload}, periodo=self._periodo),
            )
        )

    def _on_menu_add_subordinado(self) -> None:
        if self._selected_id is None:
            return
        parent_id = int(self._selected_id)
        parent_node = self._nodos_by_id.get(parent_id)
        if not parent_node:
            return
        padres_map = self._padres_map_actual()

        candidatos_unp: List[Dict[str, Any]] = []
        candidatos_loc: List[Dict[str, Any]] = []
        for other in sorted(self._nodos_by_id.values(), key=lambda x: str(x.get("nombre_completo") or "").lower()):
            cid = int(other["personal_id"])
            if cid == parent_id:
                continue
            if padres_map.get(cid) == parent_id and not bool(other.get("es_raiz_organigrama", False)):
                continue
            test_map = dict(padres_map)
            test_map[cid] = parent_id
            try:
                _validar_sin_ciclo(cid, parent_id, test_map)
            except ValueError:
                continue
            if not bool(other.get("ubicado", False)):
                candidatos_unp.append(other)
            else:
                candidatos_loc.append(other)

        if not candidatos_unp and not candidatos_loc:
            QMessageBox.information(self, "Sin candidatos", "No hay colaboradores disponibles para asignar debajo de este nodo sin crear un ciclo.")
            return

        menu = QMenu(self)
        for cand in candidatos_unp:
            cid = int(cand["personal_id"])
            act = menu.addAction(f"○ {cand.get('nombre_completo')} ({cand.get('puesto_principal') or 'Sin perfil'})")
            act.triggered.connect(lambda _=False, x_cid=cid: self._assign_child_to_parent(x_cid, parent_id))
        if candidatos_unp and candidatos_loc:
            menu.addSeparator()
        for cand in candidatos_loc:
            cid = int(cand["personal_id"])
            act = menu.addAction(f"● Mover: {cand.get('nombre_completo')}")
            act.triggered.connect(lambda _=False, x_cid=cid: self._assign_child_to_parent(x_cid, parent_id))

        pos = self._btn_add_sub.mapToGlobal(self._btn_add_sub.rect().bottomLeft())
        menu.exec(pos)

    def _assign_child_to_parent(self, child_id: int, parent_id: int) -> None:
        child = self._nodos_by_id.get(int(child_id)) or {}
        payload = {
            "es_raiz_organigrama": False,
            "reporta_a_personal_id": int(parent_id),
            "etiqueta_organigrama": str(child.get("etiqueta_organigrama") or "").strip(),
            "orden_organigrama": int(child.get("orden_organigrama") or 0),
            "nivel_organigrama": 0,
        }
        QThreadPool.globalInstance().start(
            _OrgAsyncWorker(
                self._signals,
                "updated",
                lambda: self._repo.guardar_nodo_organigrama(int(child_id), payload, periodo=self._periodo),
            )
        )

    def _on_drag_reparent(self, dragged_id: int, target_id: int) -> None:
        if not bool(self._payload.get("puede_editar", False)):
            return
        if int(dragged_id) == int(target_id):
            return
        padres_map = self._padres_map_actual()
        padres_map[int(dragged_id)] = int(target_id)
        try:
            _validar_sin_ciclo(int(dragged_id), int(target_id), padres_map)
        except ValueError as exc:
            QMessageBox.warning(self, "Movimiento no permitido", str(exc))
            return
        self._assign_child_to_parent(int(dragged_id), int(target_id))

    def _on_armar_estructura_rapida(self) -> None:
        nodos = list(self._nodos_by_id.values())
        if not nodos:
            return
        dlg = ArmarOrganigramaRapidoDialog(nodos, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            nodos_payload = dlg.build_nodos_payload()
            QThreadPool.globalInstance().start(
                _OrgAsyncWorker(
                    self._signals,
                    "estructura_saved",
                    lambda: self._repo.guardar_estructura_organigrama({"nodos": nodos_payload}, periodo=self._periodo),
                )
            )

    def _on_raiz_toggled(self, checked: bool) -> None:
        self._cmb_parent.setEnabled(not bool(checked))

    def _on_save_node(self) -> None:
        if self._selected_id is None:
            return
        es_raiz = bool(self._chk_raiz.isChecked())
        par_id = None if es_raiz else self._cmb_parent.currentData()
        if not es_raiz and par_id is None:
            QMessageBox.information(self, "Superior requerido", "Elige 'Es nodo raíz' o selecciona a quién reporta este colaborador.")
            return
        payload = {
            "es_raiz_organigrama": es_raiz,
            "reporta_a_personal_id": int(par_id) if par_id is not None else None,
            "etiqueta_organigrama": self._inp_etiqueta.text().strip(),
            "orden_organigrama": int(self._sp_orden.value()),
            "nivel_organigrama": 0,
        }
        pid = int(self._selected_id)
        QThreadPool.globalInstance().start(
            _OrgAsyncWorker(
                self._signals,
                "updated",
                lambda: self._repo.guardar_nodo_organigrama(pid, payload, periodo=self._periodo),
            )
        )

    def _on_unplace_node(self) -> None:
        if self._selected_id is None:
            return
        pid = int(self._selected_id)
        payload = {
            "es_raiz_organigrama": False,
            "reporta_a_personal_id": None,
            "etiqueta_organigrama": self._inp_etiqueta.text().strip(),
            "orden_organigrama": 0,
            "nivel_organigrama": 0,
        }
        QThreadPool.globalInstance().start(
            _OrgAsyncWorker(
                self._signals,
                "updated",
                lambda: self._repo.guardar_nodo_organigrama(pid, payload, periodo=self._periodo),
            )
        )

    def _on_double_click_node(self, personal_id: int) -> None:
        node = self._nodos_by_id.get(int(personal_id))
        if node and node.get("puede_evaluar_yo"):
            self.evaluar_solicitado.emit(int(personal_id), 0)

    def _on_eval_now(self) -> None:
        if self._selected_id is not None:
            self.evaluar_solicitado.emit(int(self._selected_id), 0)

    def _on_ver_tablero(self) -> None:
        if self._selected_id is not None:
            self.ver_tablero_solicitado.emit(int(self._selected_id))

    def _on_sync_delegaciones(self) -> None:
        dlg = _SyncDelegacionesOrgDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            payload = dlg.payload()
            QThreadPool.globalInstance().start(
                _OrgAsyncWorker(
                    self._signals,
                    "synced",
                    lambda: self._repo.sincronizar_delegaciones_organigrama(payload, periodo=self._periodo),
                )
            )

    def _on_export_png(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "Exportar Organigrama (PNG)", "Organigrama_PESA.png", "Imagen PNG (*.png)")
        if not fp:
            return
        try:
            self._canvas.exportar_png(fp)
            QMessageBox.information(self, "Exportación Lista", f"Imagen PNG guardada en:\n{fp}")
        except Exception as exc:
            QMessageBox.warning(self, "Error Exportando PNG", str(exc))

    def _on_export_pdf(self) -> None:
        fp, _ = QFileDialog.getSaveFileName(self, "Exportar Organigrama (PDF)", "Organigrama_PESA.pdf", "PDF (*.pdf)")
        if not fp:
            return
        try:
            self._canvas.exportar_pdf(fp, periodo=str(self._payload.get("periodo") or self._periodo))
            QMessageBox.information(self, "Exportación Lista", f"PDF del organigrama guardado en:\n{fp}")
        except Exception as exc:
            QMessageBox.warning(self, "Error Exportando PDF", str(exc))
