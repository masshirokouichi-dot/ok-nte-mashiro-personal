"""キューの登録, 設定共有, 独立した入口の非表示を検証する。"""

import importlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok.ui.qt.plugins.imported_tabs import ImportedTabs
from ok.util.config import Config

from plugins.daily_queue.config_io import CONFIG_WRITER
from plugins.daily_queue.integration import (
    CONF_ROUTINE_SELECTION,
    TASK_ID,
    install_task_integration,
    restore_routine_selection,
)

host = importlib.import_module("src.tasks.daily.DailyRoutineTask")


class _QueueTask:
    """連携に必要な識別子だけを用意し, 実際のゲームタスクは初期化しない。"""

    _daily_queue_plugin = True


class TestDailyStaminaIntegration(unittest.TestCase):
    def setUp(self):
        # テストごとにホストのインターフェースを隔離し, 他のテストに影響させない。
        self.original_entries = host.DAILY_ROUTINE_ENTRIES
        self.config_reader = Mock(return_value="host config")
        self.page_creator = Mock(return_value="host page")
        config_reader = self.config_reader
        page_creator = self.page_creator

        def read_config(self, task_id, task, schema=None):
            return config_reader(self, task_id, task, schema=schema)

        def create_page(self, namespace, entry):
            return page_creator(self, namespace, entry)

        # 実際と同じ引数名を使用し, 互換性の検証も通す。
        self.replacements = [
            patch.object(host, "DAILY_ROUTINE_ENTRIES", tuple(self.original_entries)),
            patch.object(host.DailyRoutineTask, "daily_task_config", read_config),
            patch.object(host.DailyRoutineTask, "set_items", host.DailyRoutineTask.set_items),
            patch.object(ImportedTabs, "_create", create_page),
        ]
        for replacement in self.replacements:
            replacement.start()
            self.addCleanup(replacement.stop)

    def test_registers_disabled_queue_and_preserves_other_entries(self):
        self.assertTrue(install_task_integration(_QueueTask))
        entries = host.DAILY_ROUTINE_ENTRIES
        queue_entries = [entry for entry in entries if entry.task_id == TASK_ID]
        self.assertEqual(len(queue_entries), 1)
        self.assertIs(queue_entries[0].task_class, _QueueTask)
        self.assertFalse(queue_entries[0].enabled_by_default)
        self.assertFalse(queue_entries[0].daily_config)
        self.assertEqual(
            [entry for entry in entries if entry.task_id != TASK_ID],
            [entry for entry in self.original_entries if entry.task_id != TASK_ID],
        )

    def test_reinstall_updates_class_without_duplicate_entries_or_wrappers(self):
        self.assertTrue(install_task_integration(_QueueTask))
        config_method = host.DailyRoutineTask.daily_task_config
        sidebar_method = ImportedTabs._create
        selection_method = host.DailyRoutineTask.set_items
        replacement_task = type("ReloadedQueue", (), {"_daily_queue_plugin": True})
        self.assertTrue(install_task_integration(replacement_task))
        entries = [entry for entry in host.DAILY_ROUTINE_ENTRIES if entry.task_id == TASK_ID]
        self.assertEqual(len(entries), 1)
        self.assertIs(entries[0].task_class, replacement_task)
        self.assertIs(host.DailyRoutineTask.daily_task_config, config_method)
        self.assertIs(ImportedTabs._create, sidebar_method)
        self.assertIs(host.DailyRoutineTask.set_items, selection_method)

    def make_routine(self, config=None):
        """只构建真实列表逻辑所需的对象, 不运行游戏或读写用户的配置。"""
        routine = object.__new__(host.DailyRoutineTask)
        routine.config = config if config is not None else {
            routine.CONF_ITEMS: routine.default_items()
        }
        routine.task_for_id = lambda task_id: object()
        return routine

    def bind_selection(self, routine, config):
        task = _QueueTask()
        task.config = config
        task.get_task_by_class = lambda task_class: routine
        restore_routine_selection(task)
        return task

    def test_order_and_selection_survive_startup_cleanup_and_disk_reload(self):
        """起動時に未登録の項目が削除されても, 並び順と選択状態を復元する。"""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(lambda: CONFIG_WRITER.submit(lambda: None).result(timeout=3))
        folder = Path(temporary.name)
        builtin_entries = tuple(entry for entry in self.original_entries if entry.task_id != TASK_ID)
        host.DAILY_ROUTINE_ENTRIES = builtin_entries
        defaults = {host.DailyRoutineTask.CONF_ITEMS: host.DailyRoutineTask.default_items()}
        routine = self.make_routine(Config("routine", defaults, folder=folder))
        config = Config("queue", {CONF_ROUTINE_SELECTION: {}}, folder=folder)
        self.assertTrue(install_task_integration(_QueueTask))
        self.bind_selection(routine, config)
        self.assertFalse(next(item for item in routine.normalize_items() if item["id"] == TASK_ID)["enabled"])
        routine.set_item_enabled("anomaly_pilgrimage", True)

        for position, enabled in ((1, True), (len(builtin_entries), False), (0, False)):
            with self.subTest(position=position, enabled=enabled):
                routine.set_item_enabled(TASK_ID, enabled)
                ordered_ids = [
                    item["id"] for item in routine.normalize_items() if item["id"] != TASK_ID
                ]
                ordered_ids.insert(position, TASK_ID)
                expected = routine.set_available_item_order(ordered_ids)
                CONFIG_WRITER.submit(lambda: None).result(timeout=3)
                config = Config("queue", {CONF_ROUTINE_SELECTION: {}}, folder=folder)
                reread = Config("routine", defaults, folder=folder)
                self.assertEqual([item["id"] for item in reread[routine.CONF_ITEMS]], ordered_ids)

                # ホストの起動を再現し, プラグイン登録前に保存済みの項目を削除する。
                host.DAILY_ROUTINE_ENTRIES = builtin_entries
                routine = self.make_routine(Config("routine", defaults, folder=folder))
                self.assertNotIn(TASK_ID, [item["id"] for item in routine.normalize_items()])
                self.assertTrue(install_task_integration(_QueueTask))
                self.bind_selection(routine, config)
                self.assertEqual(routine.normalize_items(), expected)
                self.assertEqual(
                    routine.queue_batch_status(), [item["id"] for item in expected if item["enabled"]]
                )
                reread = Config("routine", defaults, folder=folder)
                self.assertEqual(reread[routine.CONF_ITEMS], expected)

    def test_legacy_selection_keeps_current_position_when_no_position_was_saved(self):
        self.assertTrue(install_task_integration(_QueueTask))
        routine = self.make_routine()
        order = [item["id"] for item in routine.normalize_items() if item["id"] != TASK_ID]
        order.insert(1, TASK_ID)
        routine.set_available_item_order(order)

        config = {CONF_ROUTINE_SELECTION: {"enabled": True}}
        self.bind_selection(routine, config)

        self.assertEqual([item["id"] for item in routine.normalize_items()], order)
        self.assertEqual(config[CONF_ROUTINE_SELECTION], {"enabled": True, "position": 1})
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)

    def test_first_upgrade_keeps_existing_choice_and_selection_controls_update_backup(self):
        self.assertTrue(install_task_integration(_QueueTask))
        routine = self.make_routine()
        routine.set_item_enabled(TASK_ID, True)
        config = {CONF_ROUTINE_SELECTION: {}}
        self.bind_selection(routine, config)
        self.assertEqual(config[CONF_ROUTINE_SELECTION], {"enabled": True, "position": 0})
        routine.set_all_available_items_selected(False)
        self.assertEqual(config[CONF_ROUTINE_SELECTION], {"enabled": False, "position": 0})
        routine.set_all_available_items_selected(True)
        self.assertEqual(config[CONF_ROUTINE_SELECTION], {"enabled": True, "position": 0})
        order = [item["id"] for item in routine.normalize_items()]
        order.append(order.pop(0))
        routine.set_available_item_order(order)
        routine.reset_items()
        self.assertEqual(config[CONF_ROUTINE_SELECTION], {"enabled": False, "position": 0})
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)

    def test_restore_rebinds_new_config_after_reload_and_uses_original_during_execution(self):
        self.assertTrue(install_task_integration(_QueueTask))
        routine = self.make_routine()
        old_config = {CONF_ROUTINE_SELECTION: {"enabled": True}}
        self.bind_selection(routine, old_config)
        new_config = {CONF_ROUTINE_SELECTION: {"enabled": True}}
        task = _QueueTask()
        task.config = {"临时执行": True}
        task._queue_user_config = new_config
        task.get_task_by_class = lambda task_class: routine
        self.assertTrue(install_task_integration(_QueueTask))
        restore_routine_selection(task)
        routine.set_item_enabled(TASK_ID, False)
        self.assertEqual(old_config[CONF_ROUTINE_SELECTION], {"enabled": True, "position": 0})
        self.assertEqual(new_config[CONF_ROUTINE_SELECTION], {"enabled": False, "position": 0})
        self.assertEqual(task.config, {"临时执行": True})
        CONFIG_WRITER.submit(lambda: None).result(timeout=3)

    def test_normalizing_existing_selection_preserves_saved_order_and_flags(self):
        self.assertTrue(install_task_integration(_QueueTask))
        old_entries = [entry for entry in self.original_entries if entry.task_id != TASK_ID]
        saved = [{"id": entry.task_id, "enabled": False} for entry in reversed(old_entries)]
        saved[0]["enabled"] = True
        routine = host.DailyRoutineTask.__new__(host.DailyRoutineTask)
        routine.config = {routine.CONF_ITEMS: saved}

        normalized = routine.normalize_items()

        self.assertEqual([item for item in normalized if item["id"] != TASK_ID], saved)
        self.assertEqual(
            next(item for item in normalized if item["id"] == TASK_ID),
            {"id": TASK_ID, "enabled": False},
        )

    def test_queue_daily_config_uses_original_even_during_temporary_execution(self):
        self.assertTrue(install_task_integration(_QueueTask))
        task = _QueueTask()
        original = {"任务队列": [{"id": "first"}]}
        task.config = original
        routine = SimpleNamespace()
        self.assertIs(host.DailyRoutineTask.daily_task_config(routine, TASK_ID, task), original)
        task._queue_user_config = original
        task.config = {"临时执行": True}
        self.assertIs(host.DailyRoutineTask.daily_task_config(routine, TASK_ID, task), original)
        self.config_reader.assert_not_called()

    def test_other_tasks_keep_their_existing_daily_config(self):
        self.assertTrue(install_task_integration(_QueueTask))
        routine = SimpleNamespace()
        task = SimpleNamespace(config={})
        schema = object()
        result = host.DailyRoutineTask.daily_task_config(routine, "coffee", task, schema)
        self.assertEqual(result, "host config")
        self.config_reader.assert_called_once_with(routine, "coffee", task, schema=schema)

    def test_only_queue_sidebar_is_hidden_and_update_is_finished(self):
        self.assertTrue(install_task_integration(_QueueTask))
        owner = SimpleNamespace()
        entry = {"tasks": [_QueueTask()], "tab_errors": {}}
        with patch("ok.core.plugin_staging.finish_plugin_update") as finish:
            ImportedTabs._create(owner, TASK_ID, entry)
        finish.assert_called_once_with(TASK_ID, error=None)
        self.page_creator.assert_not_called()

    def test_other_plugin_and_unmarked_task_keep_original_sidebar(self):
        self.assertTrue(install_task_integration(_QueueTask))
        owner = SimpleNamespace()
        other_entry = {"tasks": [_QueueTask()]}
        self.assertEqual(ImportedTabs._create(owner, "other_plugin", other_entry), "host page")
        unmarked_entry = {"tasks": [object()]}
        self.assertEqual(ImportedTabs._create(owner, TASK_ID, unmarked_entry), "host page")
        self.assertEqual(self.page_creator.call_count, 2)

    def test_incompatible_host_does_not_modify_registration_or_interfaces(self):
        def incompatible(owner, task):
            return None

        with patch.object(host.DailyRoutineTask, "daily_task_config", incompatible):
            entries = host.DAILY_ROUTINE_ENTRIES
            sidebar = ImportedTabs._create
            self.assertFalse(install_task_integration(_QueueTask))
            self.assertIs(host.DAILY_ROUTINE_ENTRIES, entries)
            self.assertIs(host.DailyRoutineTask.daily_task_config, incompatible)
            self.assertIs(ImportedTabs._create, sidebar)
