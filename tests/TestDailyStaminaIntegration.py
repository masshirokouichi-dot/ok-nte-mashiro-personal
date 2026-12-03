"""キューの登録, 設定共有, 独立した入口の非表示を検証する。"""

import importlib
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok.ui.qt.plugins.imported_tabs import ImportedTabs

from plugins.daily_stamina.integration import TASK_ID, install_task_integration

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
        replacement_task = type("ReloadedQueue", (), {"_daily_queue_plugin": True})
        self.assertTrue(install_task_integration(replacement_task))
        entries = [entry for entry in host.DAILY_ROUTINE_ENTRIES if entry.task_id == TASK_ID]
        self.assertEqual(len(entries), 1)
        self.assertIs(entries[0].task_class, replacement_task)
        self.assertIs(host.DailyRoutineTask.daily_task_config, config_method)
        self.assertIs(ImportedTabs._create, sidebar_method)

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
