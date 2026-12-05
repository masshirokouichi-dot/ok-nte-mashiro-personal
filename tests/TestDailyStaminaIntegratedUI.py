"""既存画面に組み込んだキューの編集状態と共有設定を検証する。"""

import importlib
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ok import og
from ok.ui.qt.tasks.config_form import ConfigForm
from ok.ui.qt.tasks.tasks_page import TaskDetail
from PySide6.QtCore import QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QAbstractButton, QApplication

from plugins.daily_queue.config_io import CONFIG_WRITER
from plugins.daily_queue.task import DailyStaminaTask
from plugins.daily_queue.ui import DailyStaminaPage, QueueEditor
from src.tasks.daily.DailyRoutineTask import DailyRoutineEntry, DailyRoutineTask
from src.ui.DailyRoutineTab import DailyRoutineTab
from tests.TestDailyStaminaQueueUI import _MemoryConfig
from tests.daily_queue_support import isolate_host_integration


class _OtherTask:
    """通常の設定フォームに必要な値だけを用意し, ゲームは操作しない。"""

    def __init__(self):
        self.name = "普通任务"
        self.description = ""
        self.enabled = False
        self.running = False
        self.paused = False
        self.info = {}
        self.instructions = None
        self.is_custom = False
        self.show_create_shortcut = False
        self.default_config = {"Option": True}
        self.config = _MemoryConfig(self.default_config)
        self.config_description = {}
        self.config_type = {}


class TestDailyStaminaIntegratedUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from plugins.daily_queue.integration import install_task_integration
        from plugins.daily_queue.ui_integration import install_queue_forms

        isolate_host_integration(self)
        install_queue_forms()
        install_task_integration(DailyStaminaTask)
        self.pending = None
        self.runtime_app = Mock()
        self.runtime_app.tr.side_effect = lambda text: text
        self.runtime_app.start_controller.starting = False
        self.runtime_app.start_controller.is_task_pending.side_effect = (
            lambda task: task is self.pending
        )
        self.executor = Mock()
        self.executor.global_config.get_config.return_value = {}
        self.executor.waiting_for_task.return_value = None
        self.executor.get_task_by_class.return_value = SimpleNamespace(
            config_type={"目标": {"options_available": ["Good Boy Stamp"]}}
        )
        self.task = DailyStaminaTask(executor=self.executor, app=self.runtime_app)
        self.task.config = _MemoryConfig(self.task.default_config)
        self.task.import_namespace = "daily_queue"
        self.task.group_name = "日常队列"
        self.task.is_custom = True
        self.other = _OtherTask()
        self.widgets = []
        for replacement in (
            patch.object(og, "app", self.runtime_app),
            patch.object(og, "executor", self.executor),
            patch.object(og, "config", {}),
            patch("ok.ui.qt.tasks.tasks_page.Config", _MemoryConfig),
        ):
            replacement.start()
            self.addCleanup(replacement.stop)
        self.addCleanup(self._dispose_widgets)

    def _dispose_widgets(self):
        """保存待ちの変更を確定してから, テスト用の Qt オブジェクトを破棄する。"""
        for widget in reversed(self.widgets):
            dispose = getattr(widget, "dispose", None)
            if callable(dispose):
                dispose()
            elif isinstance(getattr(widget, "form", None), QueueEditor):
                widget.form.dispose()
            widget.close()
            widget.deleteLater()
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.drain_events()

    def drain_events(self):
        for _ in range(5):
            self.app.processEvents()

    def make_detail(self):
        detail = TaskDetail()
        self.widgets.append(detail)
        detail.resize(1100, 800)
        detail.show_task(self.task, False)
        detail.show()
        self.drain_events()
        return detail

    def make_routine_page(self):
        """日常項目のメタデータだけを差し替え, ホストの設定と画面を使用する。"""
        module = importlib.import_module("src.tasks.daily.DailyRoutineTask")
        entries = (
            DailyRoutineEntry("daily_queue", DailyStaminaTask),
            DailyRoutineEntry("other", _OtherTask),
        )
        entry_patch = patch.object(module, "DAILY_ROUTINE_ENTRIES", entries)
        entry_patch.start()
        self.addCleanup(entry_patch.stop)
        routine = object.__new__(DailyRoutineTask)
        routine.name = "日常任务"
        routine._enabled = False
        routine._paused = False
        routine.running = False
        routine.first_run_alert = None
        routine.info = {}
        routine.single_task_request = None
        routine.task_status = {}
        routine.default_config = {routine.CONF_ITEMS: routine.default_items()}
        routine.config_description = {}
        routine.config_type = {routine.CONF_ITEMS: {"hidden": True}}
        routine.config = _MemoryConfig(routine.default_config)
        routine.routine_task_configs = _MemoryConfig({"daily_queue": {}, "other": {}})
        children = {"daily_queue": self.task, "other": self.other}
        routine.task_for_id = children.get
        page = DailyRoutineTab()
        self.widgets.append(page)
        page.executor = SimpleNamespace(get_task_by_class=lambda cls: routine)
        page.resize(1100, 800)
        page.show()
        page.select_task("daily_queue")
        self.drain_events()
        return page, routine

    def queue_editor(self, form):
        if isinstance(form, QueueEditor):
            return form
        editors = form.findChildren(QueueEditor)
        self.assertEqual(len(editors), 1)
        return editors[0]

    def add_button(self, page):
        buttons = [
            button for button in page.findChildren(QAbstractButton)
            if button.text() == "添加任务"
        ]
        self.assertEqual(len(buttons), 1)
        return buttons[0]

    def test_host_task_detail_adds_queue_and_preserves_normal_forms(self):
        detail = self.make_detail()
        editor = self.queue_editor(detail.form)
        self.assertEqual(detail.edit_button.text(), "添加任务")
        detail.edit_button.click()
        self.drain_events()
        self.assertEqual(len(self.task.config[self.task.CONF_QUEUE]), 1)
        self.assertEqual(editor.rows[0].target_combo.currentText(), "甲硬币")

        self.pending = self.task
        detail.refresh()
        self.assertFalse(detail.reset_button.isEnabled())
        detail.show_task(self.other, False)
        self.assertTrue(editor._disposed)
        self.assertIsInstance(detail.form, ConfigForm)
        self.assertIs(detail.form.config, self.other.config)
        self.assertTrue(detail.reset_button.isEnabled())

    def test_daily_and_main_forms_edit_the_same_queue_configuration(self):
        detail = self.make_detail()
        detail.edit_button.click()
        main_editor = self.queue_editor(detail.form)
        main_editor.rows[0].target_combo.setCurrentText("角色经验")
        detail.hide()
        page, _routine = self.make_routine_page()
        daily_editor = self.queue_editor(page.task_form)
        self.assertIs(daily_editor.config, self.task.config)
        self.assertEqual(daily_editor.rows[0].target_combo.currentText(), "角色经验")
        self.add_button(page).click()
        self.drain_events()
        self.assertEqual(len(self.task.config[self.task.CONF_QUEUE]), 2)

        # 再選択せずにページへ戻っても, 別の入口で追加した行が表示される。
        detail.show()
        self.drain_events()
        self.assertEqual(len(self.queue_editor(detail.form).rows), 2)

    def test_daily_add_button_is_in_header_and_both_entries_use_the_same_editor(self):
        """两个入口共享组件和按钮配置, 日常入口不再在滚动内容里添加按钮。"""
        detail = self.make_detail()
        page, _routine = self.make_routine_page()
        editor = self.queue_editor(page.task_form)
        button = self.add_button(page)
        self.assertIs(type(editor), type(detail.form))
        self.assertIs(editor.config, detail.form.config)
        self.assertFalse(editor.isAncestorOf(button))
        self.assertFalse(page.task_scroll.isAncestorOf(button))
        self.assertEqual(button.text(), detail.edit_button.text())
        self.assertEqual(button.accessibleName(), detail.edit_button.accessibleName())
        for width in (900, 1180, 1600):
            with self.subTest(width=width):
                page.resize(width, 800)
                self.drain_events()
                add_position = button.mapTo(page, QPoint())
                run_position = page.run_button.mapTo(page, QPoint())
                self.assertAlmostEqual(
                    add_position.y() + button.height() / 2,
                    run_position.y() + page.run_button.height() / 2,
                    delta=1,
                )
                self.assertEqual(run_position.x() - add_position.x() - button.width(), 8)

    def test_daily_header_button_is_reused_and_only_adds_to_the_current_editor(self):
        """切换子任务后继续复用标题栏按钮, 一次点击只添加一条任务。"""
        page, _routine = self.make_routine_page()
        button = self.add_button(page)
        for target in ("other", None, "other"):
            previous = self.queue_editor(page.task_form)
            page.select_task(target)
            self.drain_events()
            self.assertTrue(previous._disposed)
            self.assertTrue(button.isHidden())
            count = len(self.task.config[self.task.CONF_QUEUE])
            button.click()
            self.assertEqual(len(self.task.config[self.task.CONF_QUEUE]), count)

            page.select_task("daily_queue")
            self.drain_events()
            self.assertIs(self.add_button(page), button)
            self.assertTrue(button.isVisible())
            button.click()
            self.assertEqual(len(self.task.config[self.task.CONF_QUEUE]), count + 1)

    def test_daily_header_keeps_the_original_routine_run_action(self):
        """标题栏复用编辑控件, 运行仍走日常任务的单项执行流程。"""
        page, _routine = self.make_routine_page()
        with patch.object(page, "_start") as start:
            page.run_button.click()
        start.assert_called_once_with(task_id="daily_queue")

    def test_clearing_host_selection_disposes_and_saves_pending_editor(self):
        detail = self.make_detail()
        detail.edit_button.click()
        editor = self.queue_editor(detail.form)
        writes = self.task.config.writes

        detail.show_task(None, False)
        self.assertTrue(editor._disposed)
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)
        self.assertGreater(self.task.config.writes, writes)

    def test_switching_daily_child_disposes_and_saves_pending_editor(self):
        page, _routine = self.make_routine_page()
        self.add_button(page).click()
        editor = self.queue_editor(page.task_form)
        editor.rows[0].count_box.setValue(3)
        self.assertTrue(editor._save_timer.isActive())
        writes = self.task.config.writes

        page.select_task("other")
        self.assertTrue(editor._disposed)
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)
        self.assertGreater(self.task.config.writes, writes)
        self.assertEqual(self.task.config[self.task.CONF_QUEUE][0]["count"], 3)
        self.assertIsInstance(page.task_form, ConfigForm)

    def test_host_detail_disables_edits_while_running_or_pending(self):
        detail = self.make_detail()
        editor = self.queue_editor(detail.form)
        for running, pending in ((True, None), (False, self.task)):
            with self.subTest(running=running):
                self.task._enabled = running
                self.task.running = running
                self.pending = pending
                detail.refresh()
                self.assertFalse(editor.isEnabled())
                self.assertFalse(detail.edit_button.isEnabled())

        self.task._enabled = False
        self.task.running = False
        self.pending = None
        detail.refresh()
        self.assertTrue(editor.isEnabled())
        self.assertTrue(detail.edit_button.isEnabled())

    def test_daily_form_disables_edits_for_active_routine_or_pending_child(self):
        page, routine = self.make_routine_page()
        editor = self.queue_editor(page.task_form)
        button = self.add_button(page)
        routine._enabled = True
        routine.running = True
        page._refresh_controls(routine, True)
        self.assertFalse(editor.isEnabled())
        self.assertFalse(button.isEnabled())

        routine._enabled = False
        routine.running = False
        self.pending = self.task
        page._refresh_controls(routine, False)
        self.assertFalse(editor.isEnabled())
        self.assertFalse(button.isEnabled())

        self.pending = None
        # 切换回队列时立即恢复按钮, 不依赖后续定时刷新。
        page.select_task("other")
        page.select_task("daily_queue")
        editor = self.queue_editor(page.task_form)
        self.assertTrue(editor.isEnabled())
        self.assertTrue(button.isEnabled())

    def test_daily_page_disposal_flushes_pending_queue_edits(self):
        page, _routine = self.make_routine_page()
        self.add_button(page).click()
        editor = self.queue_editor(page.task_form)
        writes = self.task.config.writes

        page.dispose()
        self.assertTrue(editor._disposed)
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)
        self.assertGreater(self.task.config.writes, writes)

    def test_reset_queue_content_preserves_hidden_selection_in_both_entries(self):
        """キューの設定を初期化しても, 日常一覧の選択状態と位置を維持する。"""
        for entry in ("main", "daily"):
            with self.subTest(entry=entry):
                saved = {"enabled": True, "position": 1}
                dict.__setitem__(self.task.config, self.task.CONF_ROUTINE_SELECTION, saved)
                if entry == "main":
                    owner = self.make_detail()
                    editor = self.queue_editor(owner.form)
                else:
                    owner, _routine = self.make_routine_page()
                    editor = self.queue_editor(owner.task_form)
                editor.add_task()
                self.assertEqual(len(editor.rows), 1)
                owner.reset_config()
                self.assertEqual(self.task.config[self.task.CONF_QUEUE], [])
                self.assertEqual(self.task.config[self.task.CONF_ROUTINE_SELECTION], saved)

    def test_task_creation_restores_selection_before_daily_page_reads_it(self):
        """タスク初期化後の日常一覧に, 保存済みの位置と選択状態が表示される。"""
        page, routine = self.make_routine_page()
        saved = {"enabled": True, "position": 1}
        dict.__setitem__(self.task.config, self.task.CONF_ROUTINE_SELECTION, saved)
        self.executor.get_task_by_class.return_value = routine
        self.task.on_create()
        page.refresh_tasks()
        self.assertEqual([row.task_id for row in page._ordered_rows()], ["other", "daily_queue"])
        self.assertTrue(page.rows["daily_queue"].enabled_check.isChecked())
        routine.set_item_enabled("daily_queue", False)
        self.assertEqual(self.task.config[self.task.CONF_ROUTINE_SELECTION], {"enabled": False, "position": 1})

    def test_main_more_settings_is_a_peer_tab_and_keeps_queue_when_switching_views(self):
        detail = self.make_detail()
        detail.edit_button.click()
        editor = self.queue_editor(detail.form)
        first_id = editor.rows[0].item_id
        key = editor.MORE_SETTINGS_TAB
        more = detail.tabs.item(key)
        layout = detail.tabs.layout()
        self.assertEqual(layout.indexOf(more), layout.indexOf(detail.tabs.item("settings")) + 1)
        self.assertTrue(detail.instructions_button.isHidden())

        more.click()
        self.drain_events()
        self.assertTrue(editor.advanced_form.isVisible())
        self.assertTrue(editor.rows_host.isHidden())
        self.assertTrue(detail.reset_button.isVisible())
        self.assertEqual(editor.rows[0].item_id, first_id)
        # 从更多设置添加任务时回到列表, 避免新任务加在不可见的页面里。
        detail.edit_button.click()
        self.drain_events()
        self.assertEqual(detail.tabs.current_key(), "settings")
        self.assertFalse(editor.advanced_form.isVisible())
        self.assertEqual(len(editor.rows), 2)

        detail.show_task(self.other, False)
        self.assertTrue(more.isHidden())
        self.assertEqual(detail.tabs.current_key(), "settings")

    def test_daily_more_settings_tab_is_reused_and_hidden_for_other_tasks(self):
        page, _routine = self.make_routine_page()
        editor = self.queue_editor(page.task_form)
        key = editor.MORE_SETTINGS_TAB
        more = page.tabs.item(key)
        more.click()
        self.drain_events()
        self.assertTrue(editor.advanced_form.isVisible())
        self.assertTrue(self.add_button(page).isVisible())
        self.assertIn(self.task.CONF_RESET_HOUR, editor.advanced_form.config_widget_by_key)
        self.assertTrue(page.reset_button.isVisible())
        # 与任务页一致, 在更多设置中也能直接添加, 并返回队列列表。
        self.add_button(page).click()
        self.drain_events()
        self.assertEqual(page.tabs.current_key(), "settings")
        self.assertEqual(len(editor.rows), 1)

        page.select_task("other")
        self.drain_events()
        self.assertTrue(more.isHidden())
        self.assertEqual(page.tabs.current_key(), "settings")
        page.select_task("daily_queue")
        self.drain_events()
        self.assertIs(page.tabs.item(key), more)
        self.assertFalse(more.isHidden())
        self.assertEqual(page.tabs.keys().count(key), 1)

    def test_standalone_fallback_uses_full_width_without_task_picker(self):
        page = DailyStaminaPage(self.task)
        self.widgets.append(page)
        page.show()
        for width in (900, 1180, 1600):
            with self.subTest(width=width):
                page.resize(width, 800)
                self.drain_events()
                self.assertFalse(page.list_holder.isVisible())
                self.assertLessEqual(page.detail.x(), 1)
                self.assertAlmostEqual(page.detail.width(), page.width(), delta=2)


if __name__ == "__main__":
    unittest.main()
