"""插件专用的任务页面, 按从上到下的顺序配置任务。"""

from copy import deepcopy
from dataclasses import asdict
from uuid import uuid4

from ok import og
from ok.ui.qt.kit import Button, Card, Label
from ok.ui.qt.kit.inputs import ComboBox, NumberBox
from ok.ui.qt.kit.theme import theme
from ok.ui.qt.tasks.config_form import ConfigForm
from ok.ui.qt.tasks.tasks_page import TaskDetail, TasksPage, start_pending
from PySide6.QtCore import QEvent, QPoint, QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .config_io import save_config
from .queue import (
    CATEGORY_DOMAIN,
    CATEGORY_OPTIONS,
    CONF_QUEUE,
    MATERIAL_KINDS,
    new_queue_item,
    normalize_queue,
    target_options,
)


class _ConfigView(dict):
    """将现有表单的编辑同步到内存, 把文件保存与界面操作分离。"""

    def __init__(self, config, changed):
        super().__init__(config)
        self.source = config
        self.changed = changed

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        dict.__setitem__(self.source, key, value)
        self.changed()

    def has_user_config(self):
        return True

    def get_default(self, key):
        return self.source.get_default(key)


class QueueRow(Card):
    """第一行放分类和目标, 第二行左右分别放材料序号和次数。"""

    changed = Signal(str, dict)
    removed = Signal(str)

    def __init__(self, item, index, parent=None, *, hunter_targets=()):
        super().__init__(parent)
        # 避免删除区域的拉伸设置将整条任务在垂直方向拉长。
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.item_id = item.id
        self.editor = None
        self._press_position = None
        self._drag_started = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.index_label = Label(str(index + 1), "subtitle")
        self.index_label.setMinimumWidth(24)
        self.hunter_targets = tuple(hunter_targets)
        self.category_combo = ComboBox(CATEGORY_OPTIONS)
        self.category_combo.setCurrentText(item.category)
        self.category_combo.setFixedWidth(108)
        self.category_combo.setAccessibleName("体力本分类")
        self.target_combo = ComboBox()
        self._set_target_options(item.target)
        self.target_combo.setAccessibleName("奖励类型")
        self.target_combo.setMinimumWidth(130)
        self.count_box = NumberBox(item.count, 1, 999)
        self.count_box.setFixedWidth(138)
        self.count_box.setCursor(Qt.CursorShape.ArrowCursor)
        self.count_box.spin_box.setAccessibleName("任务次数")
        self.count_suffix = Label("次", "body")
        # 分类放在目标左侧, 第一行集中放置选择控件。
        main_line = QHBoxLayout()
        main_line.setSpacing(10)
        main_line.addWidget(self.index_label)
        main_line.addWidget(self.category_combo)
        main_line.addWidget(self.target_combo, 1)

        self.material_panel = QWidget()
        material_layout = QHBoxLayout(self.material_panel)
        material_layout.setContentsMargins(0, 0, 0, 0)
        self.material_label = Label("材料序号", "body")
        material_layout.addWidget(self.material_label)
        self.material_box = NumberBox(item.target_id, 1, 6 if item.target == "空幕" else 5)
        self.material_box.setFixedWidth(138)
        self.material_box.setCursor(Qt.CursorShape.ArrowCursor)
        self.material_box.spin_box.setAccessibleName("异能材料序号")
        material_layout.addWidget(self.material_box)
        # 将补充说明移到工具提示中, 避免挤占第二行右侧次数控件的位置。
        bottom_line = QHBoxLayout()
        bottom_line.setSpacing(10)
        bottom_line.addWidget(self.material_panel)
        bottom_line.addStretch(1)
        bottom_line.addWidget(self.count_box)
        bottom_line.addWidget(self.count_suffix)

        content = QWidget(self)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(16, 14, 16, 14)
        content_layout.setSpacing(10)
        content_layout.addLayout(main_line)
        content_layout.addLayout(bottom_line)

        # 不使用普通按钮的固定高度, 让卡片右侧整个高度都可点击。
        self.delete_button = QPushButton("删除", self)
        self.delete_button.setObjectName("staminaDeleteButton")
        self.delete_button.setFixedWidth(72)
        self.delete_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.delete_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.delete_button.setToolTip("删除任务")
        self.delete_button.setAccessibleName("删除任务")
        self._update_delete_style()
        theme.changed.connect(self._update_delete_style)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(content, 1)
        layout.addWidget(self.delete_button)
        self._refresh_options()
        self.category_combo.currentTextChanged.connect(self._category_changed)
        self.target_combo.currentIndexChanged.connect(self._edited)
        self.count_box.valueChanged.connect(self._edited)
        self.material_box.valueChanged.connect(self._edited)
        self.delete_button.clicked.connect(lambda: self.removed.emit(self.item_id))

    def _is_drag_surface(self, position):
        """即使事件从子控件向上传播, 也不允许从输入框或按钮区域开始拖拽。"""
        if self.editor is None or not self.editor.drag_enabled():
            return False
        child = self.childAt(position)
        if child is None:
            return True
        controls = (
            self.category_combo,
            self.target_combo,
            self.count_box,
            self.material_box,
            self.delete_button,
        )
        return not any(control is child or control.isAncestorOf(child) for control in controls)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._is_drag_surface(
            event.position().toPoint()
        ):
            self._press_position = event.globalPosition()
            self._drag_started = False
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self.grabMouse()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_position is None or not event.buttons() & Qt.MouseButton.LeftButton:
            return super().mouseMoveEvent(event)
        distance = (event.globalPosition() - self._press_position).manhattanLength()
        if not self._drag_started and distance >= QApplication.startDragDistance():
            self._drag_started = self.editor.start_drag(self.item_id, self._press_position)
            if self._drag_started:
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
        if self._drag_started:
            self.editor.move_drag(self.item_id, event.globalPosition())
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._press_position is not None:
            if self._drag_started:
                self.editor.move_drag(self.item_id, event.globalPosition())
                self.editor.finish_drag(commit=True)
            else:
                self.reset_press()
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def reset_press(self):
        """释放鼠标捕获前先清理状态, 避免 UngrabMouse 触发重复处理。"""
        self._press_position = None
        self._drag_started = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if QWidget.mouseGrabber() is self:
            self.releaseMouse()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self._press_position is not None:
            if self._drag_started:
                self.editor.finish_drag(commit=False)
            else:
                self.reset_press()
            event.accept()
        else:
            super().keyPressEvent(event)

    def event(self, event):
        cancel_events = (QEvent.Type.UngrabMouse, QEvent.Type.Hide, QEvent.Type.WindowDeactivate)
        if getattr(self, "_press_position", None) is not None and (
            event.type() in cancel_events
            or (event.type() == QEvent.Type.EnabledChange and not self.isEnabled())
        ):
            if self._drag_started:
                self.editor.finish_drag(commit=False)
            else:
                self.reset_press()
        return super().event(event)

    def _update_delete_style(self):
        """通常時はカードと同じ面色に合わせ, ホバー時は削除領域全体を赤くする。"""
        dark = theme.is_dark()
        foreground = "#FFFFFF" if dark else "#000000"
        background = theme.color("surface").name()
        border = theme.color("border").name()
        self.delete_button.setStyleSheet(
            "QPushButton#staminaDeleteButton {"
            f"color: {foreground}; background: {background}; border: none;"
            f"border-left: 1px solid {border};"
            "border-radius: 0; border-top-right-radius: 11px;"
            "border-bottom-right-radius: 11px; padding: 0; min-height: 0;"
            "}"
            "QPushButton#staminaDeleteButton:hover { background: #FF6B6B; }"
            "QPushButton#staminaDeleteButton:pressed { background: #F24B4B; }"
            "QPushButton#staminaDeleteButton:focus {"
            f"border: 2px solid {theme.accent().name()};"
            "}"
        )

    def _refresh_options(self):
        category = self.category_combo.currentText()
        target = self.target_combo.currentData()
        self.material_panel.setVisible(category == CATEGORY_DOMAIN and target in MATERIAL_KINDS)
        maximum = 6 if target == "空幕" else 5
        with QSignalBlocker(self.material_box):
            self.material_box.setRange(1, maximum)
        title = "项目序号" if target == "空幕" else "材料序号"
        self.material_label.setText(title)
        self.material_box.spin_box.setAccessibleName(title)
        self.material_box.setToolTip(f"选择列表中的第几项 (1-{maximum})")

    def _set_target_options(self, selected=None):
        """翻訳後の表示名と, 保存する対象キーを区別する。"""
        options = target_options(self.category_combo.currentText(), self.hunter_targets)
        with QSignalBlocker(self.target_combo):
            self.target_combo.clear()
            for value in options:
                label = og.app.tr(value) if og.app is not None else value
                self.target_combo.addItem(label, value)
            if selected is not None and selected not in options:
                self.target_combo.addItem(selected, selected)
            self.target_combo.setCurrentIndex(
                self.target_combo.findData(selected) if selected is not None else 0
            )

    def _category_changed(self, *_args):
        self._set_target_options()
        with QSignalBlocker(self.material_box):
            self.material_box.setValue(1)
        self._edited()

    def _edited(self, *_args):
        self._refresh_options()
        if self.target_combo.currentData() is None:
            return
        self.changed.emit(
            self.item_id,
            {
                "category": self.category_combo.currentText(),
                "target": self.target_combo.currentData(),
                "count": self.count_box.value(),
                "target_id": self.material_box.value(),
            },
        )


class QueueEditor(QWidget):
    """即时显示添加和排序结果, 在后台保存修改后的配置。"""

    save_failed = Signal(str)
    is_empty = False
    _daily_queue_editor = True
    MORE_SETTINGS_TAB = "daily_queue_more_settings"

    def __init__(self, task, parent=None):
        super().__init__(parent)
        self.setObjectName("dailyQueueEditor")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._update_editor_background()
        theme.changed.connect(self._update_editor_background)
        self.task = task
        # 保留原始 Config, 避免保存目标切换为运行时的临时 dict。
        self.config = getattr(task, "_queue_user_config", task.config)
        # 宿主初期化時のメタデータを使い, UI スレッドで素材を走査しない。
        self._hunter_targets = task.hunter_targets()
        self.rows = []
        self.scroll_area = None
        self._disposed = False
        self._settings_tabs = None
        self._settings_reset_button = None
        self._advanced_open = False
        self._drag_row = None
        self._drag_proxy = None
        self._drag_original_order = []
        self._drag_last_position = None
        self._drag_offset = 0
        self._drag_scroll_timer = QTimer(self)
        self._drag_scroll_timer.setInterval(30)
        self._drag_scroll_timer.timeout.connect(self._auto_scroll_drag)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(150)
        self._save_timer.timeout.connect(self._save_config)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.queue_hint = Label("拖动任务的空白区域调整顺序, 从上到下依次执行。", "secondary")
        self.queue_hint.setWordWrap(True)
        layout.addWidget(self.queue_hint)
        self.empty_label = Label("还没有任务, 点击右上角“添加任务”开始。", "secondary")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_label.setMinimumHeight(140)
        self.empty_label.setWordWrap(True)
        layout.addWidget(self.empty_label)
        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(10)
        layout.addWidget(self.rows_host)

        self.config_view = _ConfigView(self.config, self._schedule_save)
        self.advanced_form = ConfigForm(
            task, self.config_view, task.default_config, task.config_description, task.config_type
        )
        layout.addWidget(self.advanced_form)
        self.advanced_form.hide()
        self.error_label = Label("", "secondary", word_wrap=True)
        self.error_label.hide()
        layout.addWidget(self.error_label)
        self.save_failed.connect(self._show_save_error)
        self.update_config()

    def _update_editor_background(self):
        # 浅色主题使用白色卡片底色, 避免 QScrollArea 自动填充默认的灰色背景。
        # 只设置编辑器自身, 保留任务控件和深色主题原有的配色。
        background = theme.color("surface").name()
        self.setStyleSheet(f"QWidget#dailyQueueEditor {{ background-color: {background}; }}")

    def bind_settings_tabs(self, tabs, reset_button=None):
        """在宿主的设置右侧增加同级标签, 两个页面继续共用原配置。"""
        self._settings_tabs = tabs
        self._settings_reset_button = reset_button
        if self.MORE_SETTINGS_TAB not in tabs.keys():
            item = tabs.add_tab(self.MORE_SETTINGS_TAB, "更多设置")
            # 宿主还可能显示信息标签和重置按钮, 明确放在设置标签的紧邻右侧。
            layout = tabs.layout()
            layout.removeWidget(item)
            layout.insertWidget(layout.indexOf(tabs.item("settings")) + 1, item)
        tabs.item(self.MORE_SETTINGS_TAB).show()
        tabs.current_changed.connect(self._show_settings_page)
        self._show_settings_page(tabs.current_key())

    def bind_detail_controls(self, tabs, reset_button, add_button):
        """统一两个入口的标签和添加按钮, 宿主只提供标题栏中的按钮位置。"""
        self.bind_settings_tabs(tabs, reset_button)
        add_button.setText("添加任务")
        add_button.set_icon("plus")
        add_button.setAccessibleName("添加任务")
        add_button.show()

    def _show_settings_page(self, key):
        """仅切换表单内容, 保留任务行的顺序、输入和异步保存状态。"""
        self.finish_drag(commit=False)
        self._advanced_open = key == self.MORE_SETTINGS_TAB
        self.queue_hint.setVisible(not self._advanced_open)
        self.rows_host.setVisible(not self._advanced_open)
        self.empty_label.setVisible(not self._advanced_open and not self.rows)
        self.advanced_form.setVisible(self._advanced_open)
        if self._settings_reset_button is not None:
            self._settings_reset_button.setVisible(key in ("settings", self.MORE_SETTINGS_TAB))

    def showEvent(self, event):
        # 別の入口で編集された同じ設定を, 再表示時に読み直す。
        super().showEvent(event)
        if not self._disposed:
            self.update_config()

    def update_config(self):
        """保存済みの順序を表示し, 旧版の巡礼行があれば非同期で除去する。"""
        self.finish_drag(commit=False)
        for row in self.rows:
            self.rows_layout.removeWidget(row)
            row.hide()
            row.deleteLater()
        self.rows = []
        raw = self.config.get(CONF_QUEUE, [])
        items = normalize_queue(raw, hunter_targets=self._hunter_targets)
        cleaned = [asdict(item) for item in items]
        if cleaned != raw:
            # 旧追猎名の変換と巡礼の削除も, 同じ非同期保存経路に渡す。
            self._store_items(cleaned)
        self.empty_label.setVisible(not items)
        for item in items:
            self._append_row(item)
        self.config_view.clear()
        self.config_view.update(self.config)
        self.advanced_form.update_config()
        self._show_settings_page(
            self.MORE_SETTINGS_TAB if self._advanced_open else "settings"
        )

    def _append_row(self, item):
        """追加任务时不重建现有行, 保留滚动位置和输入状态。"""
        row = QueueRow(item, len(self.rows), self.rows_host, hunter_targets=self._hunter_targets)
        row.editor = self
        row.changed.connect(self._update_task)
        row.removed.connect(self.remove_task)
        self.rows_layout.addWidget(row)
        self.rows.append(row)

    def _store_items(self, items):
        cleaned = [
            asdict(item) for item in normalize_queue(items, hunter_targets=self._hunter_targets)
        ]
        dict.__setitem__(self.config, CONF_QUEUE, cleaned)
        self._schedule_save()

    def add_task(self):
        if not self.isEnabled():
            return
        if self._advanced_open and self._settings_tabs is not None:
            self._settings_tabs.set_current("settings")
        self.finish_drag(commit=False)
        items = deepcopy(self.config.get(CONF_QUEUE, []))
        item = new_queue_item()
        items.append(item)
        self._store_items(items)
        self.empty_label.hide()
        self._append_row(normalize_queue([item], hunter_targets=self._hunter_targets)[0])
        dict.__setitem__(self.config_view, CONF_QUEUE, deepcopy(items))

    def bind_scroll_area(self, area):
        """保存拖拽位置判断和边缘滚动所需的滚动区域。"""
        self.scroll_area = area

    def remove_task(self, item_id):
        if not self.isEnabled():
            return
        self.finish_drag(commit=False)
        items = [item for item in self.config.get(CONF_QUEUE, []) if item["id"] != item_id]
        self._store_items(items)
        self.update_config()

    def _update_task(self, item_id, values):
        self.finish_drag(commit=False)
        items = deepcopy(self.config.get(CONF_QUEUE, []))
        item = next(item for item in items if item["id"] == item_id)
        row = next(row for row in self.rows if row.item_id == item_id)
        # 更换奖励目标时视为新任务, 不沿用之前的领取次数。
        if any(
            item.get(key, CATEGORY_DOMAIN if key == "category" else None) != values[key]
            for key in ("category", "target", "target_id")
        ):
            item["id"] = uuid4().hex
            row.item_id = item["id"]
        item.update(values)
        if item["category"] != CATEGORY_DOMAIN:
            item["double"] = False
        self._store_items(items)

    def drag_enabled(self):
        """从任务开始执行到界面定期刷新之间, 也禁止调整顺序。"""
        return not (
            self._disposed
            or not self.isEnabled()
            or self.task.enabled
            or self.task.running
            or start_pending(self.task)
        )

    def start_drag(self, item_id, press_position):
        if not self.drag_enabled() or self._drag_row is not None or self.scroll_area is None:
            return False
        row = next((row for row in self.rows if row.item_id == item_id), None)
        if row is None:
            return False
        self._drag_row = row
        self._drag_original_order = list(self.rows)
        self._drag_last_position = press_position
        self._drag_offset = row.mapFromGlobal(press_position.toPoint()).y()
        proxy = QLabel(self.scroll_area.viewport())
        proxy.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        proxy.setPixmap(row.grab())
        proxy.resize(row.size())
        proxy_opacity = QGraphicsOpacityEffect(proxy)
        proxy_opacity.setOpacity(0.85)
        proxy.setGraphicsEffect(proxy_opacity)
        self._drag_proxy = proxy
        placeholder_opacity = QGraphicsOpacityEffect(row)
        placeholder_opacity.setOpacity(0.2)
        row.setGraphicsEffect(placeholder_opacity)
        self._drag_scroll_timer.start()
        return True

    def move_drag(self, item_id, global_position):
        row = self._drag_row
        if row is None or row.item_id != item_id:
            return
        if not self.drag_enabled():
            self.finish_drag(commit=False)
            return
        self._drag_last_position = global_position
        self._scroll_drag_edge()
        self._position_drag()

    def _position_drag(self):
        """以悬浮行的中心计算插入位置, 不重新创建输入控件。"""
        row = self._drag_row
        point = self._drag_last_position.toPoint()
        viewport = self.scroll_area.viewport()
        top = viewport.mapFromGlobal(point).y() - self._drag_offset
        left = row.mapTo(viewport, QPoint()).x()
        self._drag_proxy.move(left, max(-row.height(), min(top, viewport.height())))
        self._drag_proxy.raise_()
        self._drag_proxy.show()
        center = self.rows_host.mapFromGlobal(point).y() - self._drag_offset + row.height() / 2
        others = [candidate for candidate in self.rows if candidate is not row]
        destination = next(
            (
                index
                for index, candidate in enumerate(others)
                if center < candidate.geometry().center().y()
            ),
            len(others),
        )
        if self.rows.index(row) != destination:
            self.rows.remove(row)
            self.rows.insert(destination, row)
            self.rows_layout.removeWidget(row)
            self.rows_layout.insertWidget(destination, row)
            self.rows_layout.activate()
            self._number_rows()

    def _scroll_drag_edge(self):
        """仅在靠近边缘时滚动, 长列表中也能保持拖拽继续移动。"""
        viewport = self.scroll_area.viewport()
        point = viewport.mapFromGlobal(self._drag_last_position.toPoint())
        if not 0 <= point.x() <= viewport.width():
            return False
        if point.y() < 32:
            delta = -max(4, min(24, (32 - point.y()) // 2))
        elif point.y() > viewport.height() - 32:
            delta = max(4, min(24, (point.y() - viewport.height() + 32) // 2))
        else:
            return False
        bar = self.scroll_area.verticalScrollBar()
        previous = bar.value()
        bar.setValue(previous + delta)
        return bar.value() != previous

    def _auto_scroll_drag(self):
        if self._drag_row is None:
            return
        if not self.drag_enabled():
            self.finish_drag(commit=False)
        elif self._scroll_drag_edge():
            self._position_drag()

    def _number_rows(self):
        for index, row in enumerate(self.rows, 1):
            row.index_label.setText(str(index))
            row.setAccessibleName(f"任务{index}, 可拖动调整优先级")

    def finish_drag(self, *, commit=True):
        """仅在松开鼠标时保存, 取消拖拽时恢复原来的显示顺序。"""
        row = self._drag_row
        if row is None:
            return
        viewport = self.scroll_area.viewport()
        local_position = viewport.mapFromGlobal(self._drag_last_position.toPoint())
        inside = viewport.rect().contains(local_position)
        commit = commit and inside and self.drag_enabled()
        original = self._drag_original_order
        self._drag_row = None
        self._drag_original_order = []
        self._drag_scroll_timer.stop()
        self._drag_proxy.hide()
        self._drag_proxy.deleteLater()
        self._drag_proxy = None
        row.setGraphicsEffect(None)
        row.reset_press()
        if commit:
            items = self.config.get(CONF_QUEUE, [])
            by_id = {item["id"]: item for item in items}
            identifiers = [candidate.item_id for candidate in self.rows]
            if len(identifiers) == len(items) and set(identifiers) == set(by_id):
                if identifiers != [item["id"] for item in items]:
                    self._store_items([by_id[identifier] for identifier in identifiers])
                self._number_rows()
                return
        self.rows = original
        for index, candidate in enumerate(self.rows):
            self.rows_layout.removeWidget(candidate)
            self.rows_layout.insertWidget(index, candidate)
        self.rows_layout.activate()
        self._number_rows()

    def changeEvent(self, event):
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self.finish_drag(commit=False)
        super().changeEvent(event)

    def _schedule_save(self):
        self._save_timer.start()

    def _save_config(self):
        """将标准 Config 的文件保存交给后台线程, 避免阻塞界面。"""
        future = save_config(self.config)

        def report_error(result):
            error = result.exception()
            if error is not None and not self._disposed:
                self.save_failed.emit(str(error))

        future.add_done_callback(report_error)

    def _show_save_error(self, message):
        self.error_label.setText(f"保存失败, 请稍后重试: {message}")
        self.error_label.setStyleSheet(f"color: {theme.color('danger').name()};")
        self.error_label.show()

    def reset_config(self):
        """重置队列内容和高级设置, 保留日常列表中独立的勾选选择。"""
        for key, value in self.task.default_config.items():
            if key != self.task.CONF_ROUTINE_SELECTION:
                dict.__setitem__(self.config, key, deepcopy(value))
        self.update_config()
        self._schedule_save()

    def dispose(self):
        """提交尚未保存的修改, 销毁 Qt 对象时不等待文件读写完成。"""
        if self._disposed:
            return
        if self._settings_tabs is not None:
            # 标签属于宿主页面。离开队列后隐藏它, 并断开旧编辑器的信号。
            tabs = self._settings_tabs
            tabs.current_changed.disconnect(self._show_settings_page)
            if tabs.current_key() == self.MORE_SETTINGS_TAB:
                with QSignalBlocker(tabs):
                    tabs.set_current("settings")
            tabs.item(self.MORE_SETTINGS_TAB).hide()
            self._settings_tabs = None
            self._settings_reset_button = None
        self.finish_drag(commit=False)
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._save_config()
        self._disposed = True


class QueueTaskDetail(TaskDetail):
    """保留标准的运行、停止和信息展示, 仅替换编辑区域。"""

    _daily_queue_dedicated_detail = True

    def show_task(self, task, is_trigger=False):
        old_form = self.form
        if isinstance(old_form, QueueEditor):
            old_form.dispose()
        super().show_task(task, is_trigger)
        if task is None:
            return
        self.form = QueueEditor(task)
        self.form.bind_scroll_area(self.form_scroll)
        self.form_scroll.setWidget(self.form)
        self.form.bind_detail_controls(self.tabs, self.reset_button, self.edit_button)
        self.refresh()

    def edit_task(self):
        if isinstance(self.form, QueueEditor):
            self.form.add_task()

    def reset_config(self):
        if isinstance(self.form, QueueEditor):
            self.form.reset_config()

    def refresh(self):
        super().refresh()
        if self.task is not None:
            active = bool(self.task.enabled or self.task.running or start_pending(self.task))
            self.edit_button.setEnabled(not active)
            if isinstance(self.form, QueueEditor):
                self.form.setEnabled(not active)
                self.reset_button.setVisible(
                    self.tabs.current_key() in ("settings", self.form.MORE_SETTINGS_TAB)
                )
            self.reset_button.setEnabled(not active)


class DailyStaminaPage(TasksPage):
    """選択欄を重複させず, キューの詳細を直接表示する。"""

    state_name = "tasks_page_daily_stamina_queue"

    def __init__(self, task, parent=None):
        self.bound_task = task
        super().__init__(parent, title=task.name)
        self.setObjectName("DailyStaminaQueuePage")
        self.layout().setContentsMargins(0, 0, 0, 0)
        self.title_label.hide()
        self.filter_tabs.hide()
        # 単一キューの選択欄を隠し, 編集領域にページ全幅を使う。
        self.list_holder.hide()
        previous = self.detail
        self.detail = QueueTaskDetail()
        self.layout().replaceWidget(previous, self.detail)
        previous.hide()
        previous.deleteLater()
        self.detail.show_task(task, False)

    def collect_tasks(self):
        return [self.bound_task], []

    def dispose(self):
        if isinstance(self.detail.form, QueueEditor):
            self.detail.form.dispose()
        super().dispose()
