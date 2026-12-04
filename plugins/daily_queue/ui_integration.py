"""ホストのファイルを変更せず, 既存画面でキュー編集を共有する。"""

import inspect
import warnings
from functools import wraps

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)
_REGISTRY = "_daily_queue_ui_registry"


def _queue_task(task):
    return task is not None and getattr(type(task), "_daily_queue_plugin", False)


def _queue_editor(form):
    return form is not None and getattr(form, "_daily_queue_editor", False)


def _dispose_editor(form):
    if _queue_editor(form):
        form.dispose()


def _active(task):
    from ok.ui.qt.tasks.tasks_page import start_pending

    return bool(task is not None and (task.enabled or task.running or start_pending(task)))


def _new_editor(task, scroll):
    """两个入口都使用同一个编辑组件, 不再按页面增加内嵌按钮。"""
    from .ui import QueueEditor

    editor = QueueEditor(task)
    editor.bind_scroll_area(scroll)
    return editor


def _daily_add_button(page):
    """补齐日常页面的标题栏操作位, 按钮配置交给共享的队列组件。"""
    button = getattr(page, "_daily_queue_add_button", None)
    if button is not None:
        return button

    from ok.ui.qt.kit import Button
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QHBoxLayout

    # 宿主未公开标题栏布局, 在现有运行按钮旁插入同级操作组。
    # 不替换运行按钮, 保留日常任务的单项运行和状态报告逻辑。
    card = page.run_button.parentWidget()
    header = card.layout().itemAt(0).layout()
    if not isinstance(header, QHBoxLayout) or header.indexOf(page.run_button) < 0:
        raise ValueError("日常任务标题栏布局已变化, 无法放置添加任务按钮")
    position = header.indexOf(page.run_button)
    header.removeWidget(page.run_button)
    actions = QHBoxLayout()
    actions.setSpacing(8)
    header.insertLayout(position, actions)
    button = Button("添加任务", "plus", parent=card)
    actions.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
    actions.addWidget(page.run_button, 0, Qt.AlignmentFlag.AlignVCenter)
    page._daily_queue_add_button = button

    def add_task():
        # 每次点击查找当前表单, 避免切换任务后仍操作已销毁的编辑器。
        editor = page.task_form
        if _queue_editor(editor) and not (page._routine_is_active() or _active(editor.task)):
            editor.add_task()

    button.clicked.connect(add_task)
    return button


def _reset_editor(editor):
    # 非同期保存を再利用し, UI スレッドで設定ファイルを書き込まない。
    editor.reset_config()


def _bind_slot(button, owner, original, replacement):
    """既存のボタンにも対応し, 既知のスロット接続だけを置き換える。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        for method in (original, replacement):
            try:
                button.clicked.disconnect(method.__get__(owner, type(owner)))
            except (RuntimeError, TypeError):
                pass
    button.clicked.connect(replacement.__get__(owner, type(owner)))


def install_queue_forms():
    """タスクの識別子でフォームを選び, 再読込時の多重ラップを防ぐ。"""
    from ok.ui.qt.tasks.tasks_page import TaskDetail, TasksPage
    from src.ui.DailyRoutineTab import DailyRoutineTab

    previous = getattr(TaskDetail, _REGISTRY, None)
    if previous is not None:
        previous["factory"] = _new_editor
        return True

    targets = (
        (TaskDetail, "show_task", ("self", "task", "is_trigger")),
        (TaskDetail, "edit_task", ("self",)),
        (TaskDetail, "reset_config", ("self",)),
        (TaskDetail, "refresh", ("self",)),
        (TasksPage, "dispose", ("self",)),
        (DailyRoutineTab, "_bind_task_form", ("self",)),
        (DailyRoutineTab, "_replace_form", ("self", "scroll", "form")),
        (DailyRoutineTab, "reset_config", ("self",)),
        (DailyRoutineTab, "_refresh_controls", ("self", "task", "active")),
        (DailyRoutineTab, "dispose", ("self",)),
    )
    originals = {}
    try:
        for owner, name, expected in targets:
            method = getattr(owner, name)
            if tuple(inspect.signature(method).parameters)[:len(expected)] != expected:
                raise ValueError(f"宿主接口签名已变化: {owner.__name__}.{name}")
            originals[(owner, name)] = method
    except Exception as error:
        logger.warning(f"日常队列表单挂接未启用: {error}")
        return False

    registry = {"factory": _new_editor}

    @wraps(originals[(TaskDetail, "show_task")])
    def show_task(self, task, is_trigger=False):
        original = originals[(TaskDetail, "show_task")]
        if getattr(self, "_daily_queue_dedicated_detail", False):
            return original(self, task, is_trigger)
        old_form = self.form
        _dispose_editor(old_form)
        state = getattr(self, "_daily_queue_edit_state", None)
        if state is not None:
            text, accessible_name, enabled, reset_enabled = state
            self.edit_button.setText(text)
            self.edit_button.set_icon("pen")
            self.edit_button.setAccessibleName(accessible_name)
            self.edit_button.setEnabled(enabled)
            self.reset_button.setEnabled(reset_enabled)
            del self._daily_queue_edit_state
        if task is None and _queue_editor(old_form):
            self.form_scroll.takeWidget()
            old_form.deleteLater()
            self.form = None
        result = original(self, task, is_trigger)
        if not _queue_task(task):
            return result

        if not getattr(self, "_daily_queue_slots_bound", False):
            _bind_slot(self.edit_button, self, originals[(TaskDetail, "edit_task")], edit_task)
            _bind_slot(
                self.reset_button, self, originals[(TaskDetail, "reset_config")], reset_config
            )
            self._daily_queue_slots_bound = True
        self._daily_queue_edit_state = (
            self.edit_button.text(), self.edit_button.accessibleName(),
            self.edit_button.isEnabled(), self.reset_button.isEnabled(),
        )
        generic = self.form_scroll.takeWidget()
        if generic is not None:
            generic.deleteLater()
        self.form = registry["factory"](task, self.form_scroll)
        self.form_scroll.setWidget(self.form)
        self.form.bind_detail_controls(self.tabs, self.reset_button, self.edit_button)
        self.refresh()

    @wraps(originals[(TaskDetail, "edit_task")])
    def edit_task(self):
        if _queue_task(self.task) and _queue_editor(self.form):
            if not _active(self.task):
                self.form.add_task()
            return
        return originals[(TaskDetail, "edit_task")](self)

    @wraps(originals[(TaskDetail, "reset_config")])
    def reset_config(self):
        if _queue_task(self.task) and _queue_editor(self.form):
            if not _active(self.task):
                _reset_editor(self.form)
            return
        return originals[(TaskDetail, "reset_config")](self)

    @wraps(originals[(TaskDetail, "refresh")])
    def refresh(self):
        result = originals[(TaskDetail, "refresh")](self)
        if not getattr(self, "_daily_queue_dedicated_detail", False):
            if _queue_task(self.task) and _queue_editor(self.form):
                enabled = not _active(self.task)
                self.form.setEnabled(enabled)
                self.edit_button.setEnabled(enabled)
                self.reset_button.setEnabled(enabled)
                self.reset_button.setVisible(
                    self.tabs.current_key() in ("settings", self.form.MORE_SETTINGS_TAB)
                )
        return result

    @wraps(originals[(TasksPage, "dispose")])
    def dispose_tasks_page(self):
        _dispose_editor(getattr(getattr(self, "detail", None), "form", None))
        return originals[(TasksPage, "dispose")](self)

    @wraps(originals[(DailyRoutineTab, "_bind_task_form")])
    def bind_task_form(self):
        routine = self.task
        task_id = self.selected_task_id
        child = routine.task_for_id(task_id) if routine is not None and task_id else None
        if not _queue_task(child):
            button = getattr(self, "_daily_queue_add_button", None)
            if button is not None:
                button.hide()
            if hasattr(self, "_daily_queue_reset_enabled"):
                self.reset_button.setEnabled(self._daily_queue_reset_enabled)
                del self._daily_queue_reset_enabled
            return originals[(DailyRoutineTab, "_bind_task_form")](self)
        if not hasattr(self, "_daily_queue_reset_enabled"):
            self._daily_queue_reset_enabled = self.reset_button.isEnabled()
        if not getattr(self, "_daily_queue_slots_bound", False):
            _bind_slot(
                self.reset_button, self,
                originals[(DailyRoutineTab, "reset_config")], reset_daily_config,
            )
            self._daily_queue_slots_bound = True
        self._daily_config = routine.daily_task_config(task_id, child)
        self.task_form = registry["factory"](child, self.task_scroll)
        self._replace_form(self.task_scroll, self.task_form)
        button = _daily_add_button(self)
        self.task_form.bind_detail_controls(self.tabs, self.reset_button, button)
        # 标题栏按钮不再是编辑器的子控件, 切换回来时需要立即同步可编辑状态。
        enabled = not (self._routine_is_active() or _active(child))
        self.task_form.setEnabled(enabled)
        button.setEnabled(enabled)

    @wraps(originals[(DailyRoutineTab, "_replace_form")])
    def replace_form(self, scroll, form):
        previous_form = scroll.widget()
        if previous_form is not form:
            _dispose_editor(previous_form)
        return originals[(DailyRoutineTab, "_replace_form")](self, scroll, form)

    @wraps(originals[(DailyRoutineTab, "reset_config")])
    def reset_daily_config(self):
        if _queue_editor(self.task_form):
            child = self.task_form.task
            if self.tabs.current_key() in ("settings", self.task_form.MORE_SETTINGS_TAB) and not (
                _active(self.task) or _active(child)
            ):
                _reset_editor(self.task_form)
            return
        return originals[(DailyRoutineTab, "reset_config")](self)

    @wraps(originals[(DailyRoutineTab, "_refresh_controls")])
    def refresh_controls(self, task, active):
        result = originals[(DailyRoutineTab, "_refresh_controls")](self, task, active)
        if _queue_editor(self.task_form):
            enabled = not (active or _active(self.task_form.task))
            self.task_form.setEnabled(enabled)
            self._daily_queue_add_button.setEnabled(enabled)
            self.reset_button.setEnabled(enabled)
            self.reset_button.setVisible(
                self.tabs.current_key() in ("settings", self.task_form.MORE_SETTINGS_TAB)
            )
        return result

    @wraps(originals[(DailyRoutineTab, "dispose")])
    def dispose_daily_page(self):
        _dispose_editor(self.task_form)
        return originals[(DailyRoutineTab, "dispose")](self)

    replacements = (
        show_task, edit_task, reset_config, refresh, dispose_tasks_page,
        bind_task_form, replace_form, reset_daily_config, refresh_controls, dispose_daily_page,
    )
    for (owner, name, _expected), replacement in zip(targets, replacements):
        setattr(owner, name, replacement)
    setattr(TaskDetail, _REGISTRY, registry)
    return True
