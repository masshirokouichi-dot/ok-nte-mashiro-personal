"""通过实际交互验证从非操作区域拖拽排序及取消拖拽。"""

import unittest
from copy import deepcopy

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

import tests.TestDailyStaminaQueueUI as queue_ui


class TestDailyStaminaDragUI(unittest.TestCase):
    """只复用现有页面的测试夹具, 不重复运行父类测试。"""

    setUpClass = classmethod(queue_ui.TestDailyStaminaQueueUI.setUpClass.__func__)
    setUp = queue_ui.TestDailyStaminaQueueUI.setUp
    make_page = queue_ui.TestDailyStaminaQueueUI.make_page
    _dispose_pages = queue_ui.TestDailyStaminaQueueUI._dispose_pages
    drain_events = queue_ui.TestDailyStaminaQueueUI.drain_events
    editor = queue_ui.TestDailyStaminaQueueUI.editor
    add_tasks = queue_ui.TestDailyStaminaQueueUI.add_tasks
    queue = queue_ui.TestDailyStaminaQueueUI.queue

    @staticmethod
    def _mouse(widget, event_type, global_position, button, buttons):
        """向 Qt 发送带局部坐标的事件, 不移动系统鼠标指针。"""
        global_position = QPointF(global_position)
        local = QPointF(widget.mapFromGlobal(global_position.toPoint()))
        QApplication.sendEvent(
            widget,
            QMouseEvent(
                event_type,
                local,
                global_position,
                button,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            ),
        )

    def _press(self, row, local=None):
        """按住任务行左侧空白区域, 单击时不改变顺序。"""
        local = QPoint(10, row.height() // 2) if local is None else local
        position = row.mapToGlobal(local)
        self._mouse(
            row, QEvent.Type.MouseButtonPress, position,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        )
        return position

    def _move(self, row, position):
        self._mouse(
            row, QEvent.Type.MouseMove, position,
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
        )
        self.drain_events()

    def _release(self, row, position):
        self._mouse(
            row, QEvent.Type.MouseButtonRelease, position,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
        )
        self.drain_events()

    def _ids(self):
        return [item["id"] for item in self.queue()]

    def test_blank_area_drag_moves_first_to_last_and_preserves_all_fields(self):
        self.add_tasks(3)
        first = self.editor.rows[0]
        first.target_combo.setCurrentText("异能升级材料")
        first.material_box.setValue(4)
        first.count_box.setValue(3)
        self.drain_events()
        saved = deepcopy(self.queue())
        row = self.editor.rows[0]
        destination_row = self.editor.rows[-1]
        destination = destination_row.mapToGlobal(QPoint(10, destination_row.height() - 3))
        self._press(row)
        self._move(row, destination)
        self.assertIs(self.editor._drag_row, row)
        self.assertIsNotNone(self.editor._drag_proxy)
        self.assertEqual(self.queue(), saved)
        self._release(row, destination)
        self.assertEqual(self.queue(), saved[1:] + saved[:1])
        self.assertEqual([row.index_label.text() for row in self.editor.rows], ["1", "2", "3"])
        self.assertIsNone(self.editor._drag_row)
        self.assertIsNone(self.editor._drag_proxy)
        reopened = self.make_page()
        self.assertEqual([row.item_id for row in reopened.detail.form.rows], self._ids())

    def test_blank_area_drag_moves_last_before_first(self):
        self.add_tasks(4)
        saved = deepcopy(self.queue())
        row = self.editor.rows[-1]
        destination = self.editor.rows[0].mapToGlobal(QPoint(10, 2))
        self._press(row)
        self._move(row, destination)
        self._release(row, destination)
        self.assertEqual(self.queue(), saved[-1:] + saved[:-1])

    def test_passive_row_number_can_start_drag(self):
        self.add_tasks(3)
        saved = deepcopy(self.queue())
        row = self.editor.rows[0]
        label = row.index_label
        position = label.mapToGlobal(label.rect().center())
        self._mouse(
            label, QEvent.Type.MouseButtonPress, position,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        )
        last = self.editor.rows[-1]
        destination = last.mapToGlobal(QPoint(10, last.height() - 2))
        self._move(row, destination)
        self.assertIs(self.editor._drag_row, row)
        self._release(row, destination)
        self.assertEqual(self.queue(), saved[1:] + saved[:1])

    def test_click_and_short_movement_do_not_start_drag(self):
        self.add_tasks(3)
        saved = deepcopy(self.queue())
        row = self.editor.rows[0]
        press = self._press(row)
        destination = press + QPoint(1, 1)
        self._move(row, destination)
        self.assertIsNone(self.editor._drag_row)
        self._release(row, destination)
        self.assertEqual(self.queue(), saved)

    def test_interactive_control_regions_never_start_row_drag(self):
        self.add_tasks(3)
        row = self.editor.rows[0]
        row.target_combo.setCurrentText("异能升级材料")
        self.drain_events()
        saved = deepcopy(self.queue())
        destination = self.editor.rows[-1].mapToGlobal(QPoint(10, 2))
        for control in (
            row.category_combo,
            row.target_combo,
            row.count_box,
            row.material_box,
            row.delete_button,
        ):
            with self.subTest(control=control.accessibleName()):
                # 即使子控件未处理事件并向上传递, 任务行也应排除可操作区域。
                press = control.mapTo(row, control.rect().center())
                self._press(row, press)
                self._move(row, destination)
                self.assertIsNone(self.editor._drag_row)
                self._release(row, destination)
                self.assertEqual(self.queue(), saved)

    def test_escape_restores_preview_order_without_saving(self):
        self.add_tasks(4)
        saved = deepcopy(self.queue())
        row = self.editor.rows[0]
        destination = self.editor.rows[-1].mapToGlobal(QPoint(10, 2))
        self._press(row)
        self._move(row, destination)
        self.assertIsNotNone(self.editor._drag_row)
        QApplication.sendEvent(
            row, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
        )
        self.drain_events()
        self.assertIsNone(self.editor._drag_row)
        self.assertEqual(self.queue(), saved)
        self.assertEqual([item.item_id for item in self.editor.rows], self._ids())

    def test_running_task_cancels_drag_and_keeps_original_priority(self):
        self.add_tasks(3)
        saved = deepcopy(self.queue())
        row = self.editor.rows[0]
        destination = self.editor.rows[-1].mapToGlobal(QPoint(10, 2))
        self._press(row)
        self._move(row, destination)
        self.task._enabled = True
        self.task.running = True
        self.page.detail.refresh()
        self.drain_events()
        self.assertIsNone(self.editor._drag_row)
        self.assertEqual(self.queue(), saved)
        self.assertEqual([item.item_id for item in self.editor.rows], self._ids())

    def test_lost_mouse_grab_and_disposal_cancel_without_commit(self):
        self.add_tasks(3)
        saved = deepcopy(self.queue())
        for event in (QEvent.Type.UngrabMouse, None):
            with self.subTest(event=event):
                row = self.editor.rows[0]
                destination = self.editor.rows[-1].mapToGlobal(QPoint(10, 2))
                self._press(row)
                self._move(row, destination)
                if event is None:
                    self.page.dispose()
                else:
                    QApplication.sendEvent(row, QEvent(event))
                self.drain_events()
                self.assertIsNone(self.editor._drag_row)
                self.assertEqual(self.queue(), saved)

    def test_drag_near_viewport_edge_scrolls_long_queue(self):
        self.page.resize(1180, 490)
        self.add_tasks(20)
        scroll = self.page.detail.form_scroll
        bar = scroll.verticalScrollBar()
        bar.setValue(0)
        self.drain_events()
        row = self.editor.rows[0]
        destination = scroll.viewport().mapToGlobal(
            QPoint(20, scroll.viewport().height() - 2)
        )
        self._press(row)
        self._move(row, destination)
        # 通过 Qt 事件循环驱动自动滚动计时器, 不使用休眠等待。
        loop = QEventLoop()
        QTimer.singleShot(180, loop.quit)
        loop.exec()
        self.assertGreater(bar.value(), 0)
        self.editor.finish_drag(commit=False)
        self.drain_events()


if __name__ == "__main__":
    unittest.main()
