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

from PyQt6.QtCore import QPointF, QRectF, QRunnable, Qt, QThreadPool, QTimer, pyqtSignal, QObject, QMarginsF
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
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsObject,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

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
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(2.0)

    def set_selected_flag(self, sel: bool) -> None:
        if self._selected != bool(sel):
            self._selected = bool(sel)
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
    """Canvas QGraphicsView con layout jerárquico balanceado, zoom y exportación."""

    node_selected = pyqtSignal(int)
    node_double_clicked = pyqtSignal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setFrameShape(QFrame.Shape.NoFrame)

        self._node_items: Dict[int, OrganigramaNodeItem] = {}
        self._zoom = 1.0
        self._selected_id: Optional[int] = None
        self._mostrar_cross = True
        self._last_payload: Dict[str, Any] = {}
        self._apply_bg()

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
        self._apply_bg()
        self._last_payload = dict(payload or {})
        self._scene.clear()
        self._node_items.clear()

        theme, tk = _org_tokens()
        nodos = [dict(n) for n in (payload.get("nodos") or []) if bool(n.get("ubicado", False))]
        if not nodos:
            self._scene.setSceneRect(QRectF(0, 0, 600, 320))
            return

        by_id = {int(n["personal_id"]): n for n in nodos}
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


class OrganigramaTabWidget(QWidget):
    """Pestaña completa de Organigrama para KpiGlobalTab (Master Canvas + Panel 340 px)."""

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
        self._inspector_width = 340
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

        # Toolbar superior limpio
        bar = QFrame()
        bar.setObjectName("orgToolbar")
        bl = QHBoxLayout(bar)
        self._toolbar_lay = bl
        bl.setContentsMargins(10, 6, 10, 6)
        bl.setSpacing(6)

        self._lbl_summary = QLabel("Cargando organigrama...")
        bl.addWidget(self._lbl_summary)
        bl.addStretch()

        self._chk_cross = QCheckBox("Delegaciones cruzadas")
        self._chk_cross.setChecked(True)
        self._chk_cross.toggled.connect(lambda checked: self._canvas.set_mostrar_delegaciones(checked))
        bl.addWidget(self._chk_cross)

        for lbl, slot in (("-", lambda: self._canvas.zoom_out()), ("100%", lambda: self._canvas.zoom_reset()), ("+", lambda: self._canvas.zoom_in()), ("Ajustar vista", lambda: self._canvas.fit_view())):
            b = QPushButton(lbl)
            b.setFixedHeight(28)
            b.setObjectName("orgToolBtn")
            b.clicked.connect(slot)
            bl.addWidget(b)

        self._btn_toggle_insp = QPushButton("Ocultar inspector")
        self._btn_toggle_insp.setFixedHeight(28)
        self._btn_toggle_insp.setObjectName("orgToolBtn")
        self._btn_toggle_insp.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_toggle_insp.clicked.connect(self._toggle_inspector)
        bl.addWidget(self._btn_toggle_insp)

        self._btn_png = QPushButton("PNG")
        self._btn_png.setFixedHeight(28)
        self._btn_png.setObjectName("orgToolBtn")
        self._btn_png.clicked.connect(self._on_export_png)
        bl.addWidget(self._btn_png)

        self._btn_pdf = QPushButton("PDF")
        self._btn_pdf.setFixedHeight(28)
        self._btn_pdf.setObjectName("orgToolBtn")
        self._btn_pdf.clicked.connect(self._on_export_pdf)
        bl.addWidget(self._btn_pdf)

        self._btn_sync_del = QPushButton("Sincronizar permisos")
        self._btn_sync_del.setFixedHeight(28)
        self._btn_sync_del.setObjectName("orgPrimaryBtn")
        self._btn_sync_del.clicked.connect(self._on_sync_delegaciones)
        bl.addWidget(self._btn_sync_del)
        root.addWidget(bar)

        # Split Canvas + Panel Derecho 340px
        self._split = QSplitter(Qt.Orientation.Horizontal)
        self._split.setChildrenCollapsible(False)

        left_box = QWidget()
        lbl_left = QVBoxLayout(left_box)
        lbl_left.setContentsMargins(0, 0, 0, 0)
        lbl_left.setSpacing(4)

        self._canvas = OrganigramaGraphicsView()
        self._canvas.node_selected.connect(self._select_colaborador)
        self._canvas.node_double_clicked.connect(self._on_double_click_node)
        lbl_left.addWidget(self._canvas, 1)

        self._empty_banner = QFrame()
        self._empty_banner.setObjectName("orgEmptyBanner")
        ebl = QHBoxLayout(self._empty_banner)
        ebl.setContentsMargins(14, 10, 14, 10)
        self._lbl_empty = QLabel("Aún no hay nodos ubicados en el organigrama. Selecciona un colaborador en 'Sin ubicar' a la derecha y asígnale si es Raíz o a quién reporta.")
        self._lbl_empty.setWordWrap(True)
        ebl.addWidget(self._lbl_empty, 1)
        lbl_left.addWidget(self._empty_banner)
        self._empty_banner.setVisible(False)
        self._split.addWidget(left_box)

        # Panel Derecho adaptable (290 px en COMPACT / 340 px en STANDARD/ULTRAWIDE)
        right_scroll = QScrollArea()
        self._right_scroll = right_scroll
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        right_scroll.setMinimumWidth(280)
        right_scroll.setMaximumWidth(370)

        right_w = QWidget()
        rl = QVBoxLayout(right_w)
        rl.setContentsMargins(8, 2, 8, 10)
        rl.setSpacing(10)

        # 1. Sin ubicar
        self._card_unplaced = QFrame()
        self._card_unplaced.setObjectName("orgPanelCard")
        ucl = QVBoxLayout(self._card_unplaced)
        ucl.setContentsMargins(12, 10, 12, 10)
        ucl.setSpacing(6)
        self._lbl_unplaced_title = QLabel("Sin ubicar en el árbol (0)")
        self._lbl_unplaced_title.setStyleSheet("font-size: 13px; font-weight: 700;")
        ucl.addWidget(self._lbl_unplaced_title)
        self._unplaced_list_lay = QVBoxLayout()
        self._unplaced_list_lay.setSpacing(5)
        ucl.addLayout(self._unplaced_list_lay)
        rl.addWidget(self._card_unplaced)

        # 2. Inspector
        self._card_insp = QFrame()
        self._card_insp.setObjectName("orgPanelCard")
        il = QVBoxLayout(self._card_insp)
        il.setContentsMargins(12, 12, 12, 12)
        il.setSpacing(8)
        self._lbl_insp_hdr = QLabel("Inspector del Colaborador")
        self._lbl_insp_hdr.setStyleSheet("font-size: 13px; font-weight: 700;")
        il.addWidget(self._lbl_insp_hdr)

        self._lbl_insp_name = QLabel("Selecciona un colaborador")
        self._lbl_insp_name.setWordWrap(True)
        self._lbl_insp_name.setStyleSheet("font-size: 14px; font-weight: 700;")
        il.addWidget(self._lbl_insp_name)

        self._lbl_insp_meta = QLabel("Toca un nodo en el mapa o en la lista 'Sin ubicar'.")
        self._lbl_insp_meta.setWordWrap(True)
        il.addWidget(self._lbl_insp_meta)

        self._lbl_insp_kpi = QLabel("")
        self._lbl_insp_kpi.setWordWrap(True)
        il.addWidget(self._lbl_insp_kpi)

        qrow = QHBoxLayout()
        self._btn_eval_now = QPushButton("Evaluar ahora")
        self._btn_eval_now.setFixedHeight(30)
        self._btn_eval_now.setObjectName("orgPrimaryBtn")
        self._btn_eval_now.clicked.connect(self._on_eval_now)
        self._btn_ver_tab = QPushButton("Ver en Tablero")
        self._btn_ver_tab.setFixedHeight(30)
        self._btn_ver_tab.setObjectName("orgToolBtn")
        self._btn_ver_tab.clicked.connect(self._on_ver_tablero)
        qrow.addWidget(self._btn_eval_now)
        qrow.addWidget(self._btn_ver_tab)
        il.addLayout(qrow)

        # Editor de Jerarquía (Admin Only)
        self._admin_box = QFrame()
        self._admin_box.setObjectName("orgAdminEditor")
        al = QVBoxLayout(self._admin_box)
        al.setContentsMargins(0, 8, 0, 0)
        al.setSpacing(6)

        lbl_ed = QLabel("Ubicación Jerárquica (Admin)")
        lbl_ed.setStyleSheet("font-size: 11px; font-weight: 700;")
        al.addWidget(lbl_ed)

        self._chk_raiz = QCheckBox("Es nodo raíz (Dirección General)")
        self._chk_raiz.toggled.connect(self._on_raiz_toggled)
        al.addWidget(self._chk_raiz)

        al.addWidget(QLabel("Reporta a:"))
        self._cmb_parent = QComboBox()
        al.addWidget(self._cmb_parent)

        al.addWidget(QLabel("Etiqueta de puesto en el organigrama:"))
        self._inp_etiqueta = QLineEdit()
        self._inp_etiqueta.setPlaceholderText("Opcional (ej. Gerente de Operaciones)")
        al.addWidget(self._inp_etiqueta)

        orow = QHBoxLayout()
        orow.addWidget(QLabel("Orden:"))
        self._sp_orden = QSpinBox()
        self._sp_orden.setRange(0, 999)
        orow.addWidget(self._sp_orden)
        orow.addStretch()
        al.addLayout(orow)

        abrow = QHBoxLayout()
        self._btn_save_node = QPushButton("Guardar posición")
        self._btn_save_node.setFixedHeight(30)
        self._btn_save_node.setObjectName("orgPrimaryBtn")
        self._btn_save_node.clicked.connect(self._on_save_node)
        self._btn_unplace = QPushButton("Quitar")
        self._btn_unplace.setFixedHeight(30)
        self._btn_unplace.setObjectName("orgToolBtn")
        self._btn_unplace.clicked.connect(self._on_unplace_node)
        abrow.addWidget(self._btn_save_node, 1)
        abrow.addWidget(self._btn_unplace)
        al.addLayout(abrow)

        il.addWidget(self._admin_box)
        rl.addWidget(self._card_insp)
        rl.addStretch()

        right_scroll.setWidget(right_w)
        self._split.addWidget(right_scroll)
        self._split.setStretchFactor(0, 1)
        self._split.setStretchFactor(1, 0)
        self._split.setSizes([860, 340])
        root.addWidget(self._split, 1)
        self.apply_theme()

    def _toggle_inspector(self) -> None:
        if not hasattr(self, "_right_scroll") or self._right_scroll is None:
            return
        will_show = not self._right_scroll.isVisible()
        self._right_scroll.setVisible(will_show)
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
        self._inspector_width = 290 if is_compact else 340
        if hasattr(self, "_toolbar_lay") and self._toolbar_lay is not None:
            self._toolbar_lay.setContentsMargins(8 if is_compact else 10, 5 if is_compact else 6, 8 if is_compact else 10, 5 if is_compact else 6)
            self._toolbar_lay.setSpacing(4 if is_compact else 8)
        if hasattr(self, "_right_scroll") and self._right_scroll is not None:
            self._right_scroll.setMinimumWidth(275 if is_compact else 310)
            self._right_scroll.setMaximumWidth(315 if is_compact else 370)
            if self._right_scroll.isVisible():
                tot_w = max(900, self._split.width() or 1200)
                self._split.setSizes([max(500, tot_w - self._inspector_width), self._inspector_width])
        QTimer.singleShot(60, self._on_resize_fit_view)

    def apply_theme(self, is_dark: Optional[bool] = None) -> None:
        self.setProperty("pesa_skip_qss_adapt", True)
        _, tk = _org_tokens(is_dark)
        self.setStyleSheet(
            f"QFrame#orgToolbar, QFrame#orgPanelCard, QFrame#orgEmptyBanner {{"
            f"  background: {tk['surface']}; border: 1px solid {tk['border']}; border-radius: 12px;"
            f"}}"
            f"QPushButton#orgToolBtn {{"
            f"  background: {tk['surface']}; border: 1px solid {tk['border']}; border-radius: 7px; padding: 0 10px; color: {tk['text']}; font-size: 11px; font-weight: 600;"
            f"}}"
            f"QPushButton#orgToolBtn:hover {{ background: {tk['surface_alt']}; border-color: {tk['border_strong']}; }}"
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
        nodos = list(self._payload.get("nodos") or [])
        self._nodos_by_id = {int(n["personal_id"]): dict(n) for n in nodos}
        ub = int(self._payload.get("ubicados_count") or 0)
        su = int(self._payload.get("sin_ubicar_count") or 0)
        dc = len([d for d in (self._payload.get("delegaciones_cruzadas") or []) if d.get("es_cruzada", True)])
        self._lbl_summary.setText(f"{ub} ubicados · {su} sin ubicar · {dc} delegaciones cruzadas")

        is_adm = bool(self._payload.get("puede_editar", False))
        self._btn_sync_del.setVisible(is_adm)
        self._admin_box.setVisible(is_adm)
        self._empty_banner.setVisible(ub == 0)

        self._canvas.render_organigrama(self._payload, fit=fit)
        self._poblar_sin_ubicar()

        if self._selected_id is None or self._selected_id not in self._nodos_by_id:
            if nodos:
                placed_first = next((int(n["personal_id"]) for n in nodos if n.get("ubicado")), int(nodos[0]["personal_id"]))
                self._select_colaborador(placed_first)
            else:
                self._actualizar_inspector()
        else:
            self._select_colaborador(self._selected_id)

    def _on_worker_done(self, mode: str, payload: object) -> None:
        if mode == "error":
            self._lbl_summary.setText("Error al sincronizar organigrama")
            QMessageBox.warning(self, "Organigrama KPI Global", str(payload))
            return
        if isinstance(payload, dict):
            org_data = payload.get("organigrama") if isinstance(payload.get("organigrama"), dict) else payload
            self.render_payload(org_data, fit=(mode == "loaded"))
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
            ok_lbl.setStyleSheet(f"font-size: 11px; color: {tk['muted']};")
            self._unplaced_list_lay.addWidget(ok_lbl)
            return

        is_adm = bool(self._payload.get("puede_editar", False))
        for n in unplaced:
            pid = int(n["personal_id"])
            row = QFrame()
            row.setStyleSheet(f"QFrame {{ background: {tk['surface_alt']}; border: 1px solid {tk['border']}; border-radius: 8px; }}")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(8, 6, 8, 6)
            rl.setSpacing(6)
            col = QVBoxLayout()
            col.setSpacing(1)
            nm = QLabel(str(n.get("nombre_completo") or ""))
            nm.setStyleSheet("font-size: 12px; font-weight: 600; border: none; background: transparent;")
            sb = QLabel(str(n.get("puestos_resumen") or "Sin perfil"))
            sb.setStyleSheet(f"font-size: 10px; color: {tk['muted']}; border: none; background: transparent;")
            col.addWidget(nm)
            col.addWidget(sb)
            rl.addLayout(col, 1)

            btn_pick = QPushButton("Ubicar" if is_adm else "Ver")
            btn_pick.setFixedHeight(24)
            btn_pick.setObjectName("orgToolBtn")
            btn_pick.clicked.connect(lambda _, eid=pid: self._select_colaborador(eid))
            rl.addWidget(btn_pick)
            self._unplaced_list_lay.addWidget(row)

    def _select_colaborador(self, personal_id: int) -> None:
        self._selected_id = int(personal_id)
        self._canvas.select_node(self._selected_id)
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
                self._cmb_parent.addItem(str(other.get("nombre_completo") or ""), oid)
        par_id = node.get("reporta_a_personal_id")
        if par_id is not None:
            idx = self._cmb_parent.findData(int(par_id))
            if idx >= 0:
                self._cmb_parent.setCurrentIndex(idx)
        self._cmb_parent.setEnabled(not self._chk_raiz.isChecked())

        self._inp_etiqueta.setText(str(node.get("etiqueta_organigrama") or ""))
        self._sp_orden.setValue(int(node.get("orden_organigrama") or 0))
        self._btn_save_node.setEnabled(True)
        self._btn_unplace.setEnabled(bool(node.get("ubicado", False)))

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
