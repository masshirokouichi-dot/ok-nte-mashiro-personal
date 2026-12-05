"""验证体力任务的添加、优先级调整、编辑和滚动交互。"""

import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ok import og
from ok.ui.qt.kit.theme import theme
from ok.util.config import Config
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent, QPalette
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel

from plugins.daily_queue.config_io import CONFIG_WRITER
from plugins.daily_queue.hunter import get_hunter_targets
from plugins.daily_queue.task import DailyStaminaTask
from plugins.daily_queue.ui import DailyStaminaPage, QueueEditor


HUNTER_TARGETS = get_hunter_targets()


class _MemoryConfig(Config):
    """仅在内存中保存配置, 不访问用户文件。"""

    def __init__(self, name_or_default, default=None, values=None):
        self.default = deepcopy(default if default is not None else name_or_default)
        self.validator = None
        self.writes = 0
        dict.__init__(self, deepcopy(self.default if values is None else values))

    def save_file(self):
        self.writes += 1


class TestDailyStaminaQueueUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.runtime_app = Mock()
        self.runtime_app.tr.side_effect = lambda value: value
        self.runtime_app.start_controller.is_task_pending.return_value = False
        self.executor = Mock()
        self.executor.global_config.get_config.return_value = {}
        self.executor.waiting_for_task.return_value = None
        self.executor.get_task_by_class.return_value = SimpleNamespace(
            config_type={"目标": {"options_available": ["Good Boy Stamp", "Eternal Memory"]}}
        )
        self.task = DailyStaminaTask(executor=self.executor, app=self.runtime_app)
        self.task.config = _MemoryConfig(self.task.default_config)
        self.task.is_custom = True
        self.task.import_namespace = "daily_queue"
        self.executor.onetime_tasks = [self.task]
        self.executor.trigger_tasks = []
        self.patches = (
            patch.object(og, "app", self.runtime_app),
            patch.object(og, "executor", self.executor),
            patch.object(og, "config", {}),
            patch("ok.ui.qt.tasks.tasks_page.Config", _MemoryConfig),
        )
        for replacement in self.patches:
            replacement.start()
            self.addCleanup(replacement.stop)
        self.pages = []
        self.addCleanup(self._dispose_pages)
        self.page = self.make_page()

    def make_page(self):
        """使用同一个真实任务, 以便验证页面再次显示时的恢复行为。"""
        page = DailyStaminaPage(self.task)
        self.pages.append(page)
        page.resize(1180, 940)
        page.show()
        self.drain_events()
        return page

    def _dispose_pages(self):
        for page in reversed(self.pages):
            page.dispose()
            page.close()
            page.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.drain_events()

    def drain_events(self, rounds=5):
        """处理布局完成后的滚动事件, 不使用固定时长等待。"""
        for _ in range(rounds):
            self.app.processEvents()

    @property
    def editor(self):
        return self.page.detail.form

    def add_tasks(self, count):
        for _ in range(count):
            self.page.detail.edit_button.click()
        self.drain_events()

    def queue(self):
        return self.task.config["任务队列"]

    def test_header_adds_coin_once_at_tail_and_preserves_existing_task(self):
        self.assertIsInstance(self.editor, QueueEditor)
        self.assertEqual(self.page.detail.edit_button.text(), "添加任务")
        self.add_tasks(1)
        self.editor.rows[0].target_combo.setCurrentText("角色经验")
        self.editor.rows[0].count_box.setValue(3)
        first_id = self.queue()[0]["id"]
        self.add_tasks(1)
        self.assertEqual(len(self.editor.rows), 2)
        self.assertEqual(self.queue()[0]["id"], first_id)
        self.assertEqual(self.queue()[0]["target"], "角色经验")
        self.assertEqual(self.queue()[0]["count"], 3)
        self.assertEqual(self.queue()[-1]["target"], "甲硬币")
        self.assertEqual(self.queue()[-1]["count"], 1)
        self.assertFalse(self.queue()[-1]["double"])
        self.assertNotEqual(self.queue()[0]["id"], self.queue()[-1]["id"])

    def test_category_and_target_share_top_line_with_count_at_bottom_right(self):
        self.add_tasks(1)
        row = self.editor.rows[0]
        type_center = row.target_combo.mapTo(row, row.target_combo.rect().center())
        category_center = row.category_combo.mapTo(row, row.category_combo.rect().center())
        count_center = row.count_box.mapTo(row, row.count_box.rect().center())
        self.assertLessEqual(abs(category_center.y() - type_center.y()), 2)
        self.assertLess(category_center.x(), type_center.x())
        self.assertGreater(count_center.y(), type_center.y())
        count_right = row.count_box.mapTo(row, row.count_box.rect().topRight()).x()
        delete_left = row.delete_button.mapTo(row, QPoint()).x()
        self.assertLess(count_right, delete_left)
        self.assertLess(delete_left - count_right, 60)
        texts = {
            control.text()
            for control in [*row.findChildren(QLabel), *row.findChildren(QAbstractButton)]
            if control.isVisible()
        }
        self.assertIn("次", texts)
        self.assertTrue(texts.isdisjoint({"次数", "上移", "下移", "双倍领取"}))

    def test_delete_area_fills_right_edge_and_turns_red_on_hover(self):
        self.add_tasks(1)
        row = self.editor.rows[0]
        row.target_combo.setCurrentText("异能升级材料")
        self.drain_events()
        button = row.delete_button
        position = button.mapTo(row, QPoint())
        self.assertLessEqual(abs(position.x() + button.width() - row.width()), 1)
        self.assertLessEqual(position.y(), 1)
        self.assertGreaterEqual(button.height(), row.height() - 2)
        foreground = "#ffffff" if theme.is_dark() else "#000000"
        self.assertEqual(button.palette().color(QPalette.ColorRole.ButtonText).name(), foreground)
        # 实际渲染避开文字的区域, 确认悬停时背景变为红色。
        position = button.rect().center()
        local = QPointF(position)
        global_position = QPointF(button.mapToGlobal(position))
        QApplication.sendEvent(
            button, QEnterEvent(local, QPointF(button.mapToParent(position)), global_position)
        )
        QApplication.sendEvent(
            button,
            QMouseEvent(
                QEvent.Type.MouseMove,
                local,
                global_position,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )
        self.drain_events()
        color = button.grab().toImage().pixelColor(8, button.height() // 2)
        self.assertGreater(color.red(), color.green() * 1.4)
        self.assertGreater(color.red(), color.blue() * 1.4)

    def test_delete_removes_only_selected_task_and_can_clear_queue(self):
        self.add_tasks(3)
        original_ids = [item["id"] for item in self.queue()]
        self.editor.rows[1].delete_button.click()
        self.drain_events()
        self.assertEqual([item["id"] for item in self.queue()], original_ids[::2])
        while self.editor.rows:
            self.editor.rows[0].delete_button.click()
            self.drain_events()
        self.assertEqual(self.queue(), [])
        self.assertTrue(self.page.detail.edit_button.isEnabled())

    def test_material_and_count_editing_preserves_existing_hidden_claim_setting(self):
        self.add_tasks(1)
        # 验证旧配置兼容性, 编辑时保留已从界面移除的配置项。
        self.queue()[0]["double"] = True
        self.editor.update_config()
        self.drain_events()
        row = self.editor.rows[0]
        self.assertFalse(row.material_box.isVisible())
        row.target_combo.setCurrentText("异能升级材料")
        self.drain_events()
        row = self.editor.rows[0]
        self.assertTrue(row.material_box.isVisible())
        row.material_box.setValue(4)
        row.count_box.setValue(2)
        item = self.queue()[0]
        self.assertEqual((item["target"], item["target_id"]), ("异能升级材料", 4))
        self.assertEqual((item["count"], item["double"]), (2, True))
        material_center = row.material_box.mapTo(row, row.material_box.rect().center())
        count_center = row.count_box.mapTo(row, row.count_box.rect().center())
        self.assertLessEqual(abs(material_center.y() - count_center.y()), 2)
        self.assertLess(material_center.x(), count_center.x())

    def test_category_switch_refreshes_targets_and_resets_daily_row_identity(self):
        self.add_tasks(1)
        row = self.editor.rows[0]
        original = self.queue()[0]["id"]
        row.category_combo.setCurrentText("追猎")
        self.assertEqual(self.queue()[0]["category"], "追猎")
        self.assertEqual(row.target_combo.currentData(), HUNTER_TARGETS[0])
        self.assertNotEqual(self.queue()[0]["id"], original)
        self.assertFalse(row.material_box.isVisible())
        row.target_combo.setCurrentText(HUNTER_TARGETS[1])
        self.assertEqual(self.queue()[0]["target"], HUNTER_TARGETS[1])
        row.category_combo.setCurrentText("界域")
        row.target_combo.setCurrentText("空幕")
        row.material_box.setValue(6)
        self.assertEqual(self.queue()[0]["target_id"], 6)

    def test_translated_hunter_label_keeps_original_target_key(self):
        translations = {HUNTER_TARGETS[0]: "Translated Hunter"}
        self.runtime_app.tr.side_effect = lambda value: translations.get(value, value)
        self.add_tasks(1)
        row = self.editor.rows[0]
        row.category_combo.setCurrentText("追猎")
        self.assertEqual(row.target_combo.currentText(), "Translated Hunter")
        self.assertEqual(self.queue()[0]["target"], HUNTER_TARGETS[0])
        reopened = self.make_page()
        restored = reopened.detail.form.rows[0]
        self.assertEqual(restored.target_combo.currentData(), HUNTER_TARGETS[0])
        self.assertEqual(restored.target_combo.currentText(), "Translated Hunter")

    def test_legacy_pilgrimage_rows_disappear_without_changing_remaining_tasks(self):
        self.add_tasks(2)
        self.editor.rows[0].target_combo.setCurrentText("异能升级材料")
        self.editor.rows[0].material_box.setValue(2)
        self.editor.rows[0].count_box.setValue(3)
        expected = deepcopy(self.queue())
        weekly = {
            "id": "weekly", "category": "巡礼", "target": "Good Boy Stamp", "count": 1,
        }
        # 旧設定の巡礼行だけを取り除き, 残った行の入力値はそのまま表示する。
        dict.__setitem__(self.task.config, "任务队列", [expected[0], weekly, expected[1]])
        self.editor.update_config()
        self.drain_events()

        self.assertEqual(self.queue(), expected)
        self.assertEqual([row.item_id for row in self.editor.rows], [item["id"] for item in expected])
        for row in self.editor.rows:
            self.assertEqual(
                [row.category_combo.itemText(index) for index in range(row.category_combo.count())],
                ["界域", "追猎"],
            )

    def test_legacy_hunter_name_is_saved_without_changing_row_identity_or_scanning_assets(self):
        # 対象一覧はタスク初期化時に読込済み。表示中にディレクトリを再走査しない。
        saved = {
            "id": "old-boss", "category": "追猎", "target": "无首铁驭", "count": 2,
        }
        dict.__setitem__(self.task.config, "任务队列", [saved])
        with patch.object(Path, "iterdir", side_effect=AssertionError("UI asset scan")):
            self.editor.update_config()
        row = self.editor.rows[0]
        self.assertEqual(row.target_combo.currentData(), "Charging Knight Spark Plug")
        self.assertEqual((self.queue()[0]["id"], self.queue()[0]["count"]), ("old-boss", 2))
        self.assertEqual(self.queue()[0]["target"], "Charging Knight Spark Plug")

    def test_reopened_page_restores_saved_order_and_values(self):
        self.add_tasks(2)
        self.editor.rows[0].target_combo.setCurrentText("弧盘经验")
        self.editor.rows[0].count_box.setValue(5)
        # 预置已保存的倒序配置, 拖拽交互本身由独立的拖拽测试覆盖。
        self.task.config["任务队列"] = list(reversed(self.queue()))
        self.drain_events()
        saved = deepcopy(self.queue())
        reopened = self.make_page()
        rows = reopened.detail.form.rows
        self.assertEqual([row.target_combo.currentText() for row in rows], [
            item["target"] for item in saved
        ])
        self.assertEqual([row.count_box.value() for row in rows], [
            item["count"] for item in saved
        ])
        self.assertEqual(self.queue(), saved)

    def test_pending_save_uses_original_config_during_game_execution(self):
        # 确认执行开始后的临时配置不会导致尚未保存的编辑内容丢失。
        self.add_tasks(1)
        original = self.task.config
        expected = deepcopy(self.queue())
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "queue.json"
            original.config_file = str(path)
            self.task.config = {"领取奖励次数": 1}
            try:
                self.editor._save_timer.stop()
                self.editor._save_config()
                CONFIG_WRITER.submit(lambda: None).result(timeout=3)
                self.assertEqual(json.loads(path.read_text("utf-8"))["任务队列"], expected)
            finally:
                self.task.config = original
                del original.config_file

    def test_addition_to_long_queue_preserves_current_scroll_position(self):
        self.page.resize(1180, 490)
        self.add_tasks(18)
        scroll = self.page.detail.form_scroll.verticalScrollBar()
        self.assertGreater(scroll.maximum(), 0)
        # 无论当前位于顶部、中间还是底部, 添加后都保持原滚动位置。
        for name, fraction in (("top", 0), ("middle", 0.5), ("bottom", 1)):
            with self.subTest(position=name):
                scroll.setValue(round(scroll.maximum() * fraction))
                self.drain_events(8)
                previous_position = scroll.value()
                previous_items = deepcopy(self.queue())
                self.page.detail.edit_button.click()
                self.drain_events(8)
                self.assertEqual(scroll.value(), previous_position)
                self.assertEqual(self.queue()[:-1], previous_items)
                self.assertEqual(len(self.editor.rows), len(previous_items) + 1)
                self.assertEqual(self.queue()[-1]["target"], "甲硬币")
                self.assertEqual(self.queue()[-1]["count"], 1)

    def test_running_paused_and_launch_pending_disable_queue_mutation(self):
        self.add_tasks(1)
        saved = deepcopy(self.queue())
        states = (
            (True, True, False, False),
            (True, False, True, False),
            (False, False, False, True),
        )
        for enabled, running, paused, pending in states:
            with self.subTest(enabled=enabled, running=running, paused=paused, pending=pending):
                self.task._enabled = enabled
                self.task.running = running
                self.task._paused = paused
                self.runtime_app.start_controller.is_task_pending.return_value = pending
                self.page.detail.refresh()
                self.assertFalse(self.page.detail.edit_button.isEnabled())
                self.assertFalse(self.editor.rows[0].target_combo.isEnabled())
                self.page.detail.edit_button.click()
                self.assertEqual(self.queue(), saved)
        self.task._enabled = False
        self.task.running = False
        self.task._paused = False
        self.runtime_app.start_controller.is_task_pending.return_value = False
        self.page.detail.refresh()
        self.assertTrue(self.page.detail.edit_button.isEnabled())
        self.assertTrue(self.editor.rows[0].target_combo.isEnabled())

    def test_narrow_window_keeps_queue_controls_inside_scrollable_area(self):
        self.add_tasks(10)
        self.page.resize(960, 600)
        self.drain_events(8)
        scroll = self.page.detail.form_scroll
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        for row in self.editor.rows:
            for control in (row.category_combo, row.target_combo, row.count_box, row.delete_button):
                if not control.isVisible():
                    continue
                position = control.mapTo(row, QPoint())
                self.assertGreaterEqual(position.x(), 0)
                self.assertLessEqual(position.x() + control.width(), row.width())


if __name__ == "__main__":
    unittest.main()
