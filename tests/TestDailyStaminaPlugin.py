"""验证体力分配、持久化和奖励确认的边界情况。"""

import json
import shutil
import sys
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from ok import TaskDisabledException, WaitFailedException
from ok.core.plugins import forget_plugin_modules, import_plugin_class
from ok.core.script_packager import validate_plugin_manifest
from ok.core.task_manager import TaskManager
from ok.util.config import Config

from tests.daily_queue_support import isolate_host_integration

from plugins.daily_queue.planner import (
    Progress,
    ProgressStore,
    Reward,
    game_day,
)
from plugins.daily_queue.queue import new_queue_item
from plugins.daily_queue.task import DailyStaminaTask
from src.scene.PositionMap import PositionMap
from src.tasks.onetime.AnomalyTask import AnomalyTask

DAY = "2026-12-01"


class TestDailyStaminaGameDay(unittest.TestCase):
    def test_server_day_changes_at_configured_reset_hour(self):
        before = datetime(2026, 12, 1, 20, 59, tzinfo=UTC)
        after = datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
        self.assertEqual(game_day(before, 5, 8), "2026-12-01")
        self.assertEqual(game_day(after, 5, 8), "2026-12-02")
        self.assertEqual(game_day(after, 5, -5), "2026-12-01")
        with self.assertRaises(ValueError):
            game_day(datetime(2026, 12, 1), 5, 8)


class TestDailyStaminaProgress(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProgressStore(Path(self.temporary.name) / "progress.json")

    def test_pending_and_confirmed_records_survive_reload(self):
        self.assertEqual(self.store.load(), Progress())
        pending = Progress(pending=Reward(DAY, "ability", 5, 1, "material"))
        self.store.save(pending)
        self.assertEqual(self.store.load(), pending)
        self.store.save(pending.confirmed())
        self.assertEqual(self.store.load(), Progress(queue_day=DAY, queue_counts={"material": 1}))

    def test_corrupt_record_is_not_reset_to_unclaimed(self):
        for payload in ("{", "[]", '{"version": 2}', '{"version": 4, "pending": false}'):
            with self.subTest(payload=payload):
                self.store.path.write_text(payload, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "记录损坏"):
                    self.store.load()
                self.assertEqual(self.store.path.read_text(encoding="utf-8"), payload)

    def test_invalid_pending_record_is_rejected(self):
        progress = Progress(pending=Reward(DAY, "ability", 1, 0, "material"))
        self.store.path.write_text(json.dumps({"version": 4, **asdict(progress)}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.load()

    def test_failed_atomic_save_preserves_previous_record(self):
        previous = Progress(queue_day=DAY, queue_counts={"material": 1})
        self.store.save(previous)
        with patch("plugins.daily_queue.planner.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                self.store.save(Progress())
        self.assertEqual(self.store.load(), previous)
        self.assertEqual(list(self.store.path.parent.glob("*.tmp")), [])


class FakeDailyStaminaTask(DailyStaminaTask):
    """不发送游戏输入, 也不使用真实用户配置的测试任务。"""

    def __init__(self, store):
        schema = SimpleNamespace(default_config={}, config_type={}, config_description={})
        self.setup_config(schema)
        self.config = dict(schema.default_config)
        self.info = {}
        self.pos = PositionMap(self)
        self._progress = Progress()
        self._progress_store = store
        self._active_reward = None
        for name in (
            "sleep_check",
            "ensure_main",
            "open_f1_domain",
            "log_info",
            "log_warning",
            "enter_anomaly",
            "click_traval_button",
            "enter_anomaly_from_interac",
            "wait_in_team",
            "sleep",
            "wait_click_confirm",
            "walk_until_combat",
            "combat_once",
            "rotate_and_find_treasure",
            "operate_click",
            "walk_to_treasure",
            "send_interac",
            "box_of_screen",
        ):
            setattr(self, name, Mock())
        self.info_set = self.info.__setitem__
        self.current_game_day = Mock(return_value=DAY)
        self.create_progress_store = Mock(return_value=store)
        self.enter_anomaly.return_value = True
        self.find_confirms = Mock(return_value=[SimpleNamespace(y=10)])
        self.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())


class TestDailyStaminaTask(unittest.TestCase):
    def setUp(self):
        isolate_host_integration(self)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProgressStore(Path(self.temporary.name) / "progress.json")
        self.task = FakeDailyStaminaTask(self.store)

    def test_complete_run_preserves_settings_and_records_each_claim(self):
        task = self.task
        original_config = task.config
        # 实际按用户显示的队列顺序执行, 不采用固定分配。
        items = []
        for target, count in (
            ("异能升级材料", 2),
            ("甲硬币", 1),
            ("角色经验", 1),
            ("弧盘经验", 1),
            ("甲硬币", 1),
        ):
            item = new_queue_item()
            item.update(target=target, count=count, target_id=4)
            items.append(item)
        task.config[task.CONF_QUEUE] = items
        task.get_stamina = Mock(side_effect=[240, 160, 120, 80, 40, 0])
        claimed = []

        def claim(double):
            reward = task._active_reward
            claimed.append((task.config[task.CONF_TASK_TYPE], reward.target_id, double))
            task._progress = replace(task._progress, pending=reward).confirmed()
            self.store.save(task._progress)
            return True

        task.do_combat_and_claim = Mock(side_effect=claim)
        self.assertTrue(task.do_run())
        self.assertEqual(claimed[0], (task.TASK_ABILITY, 4, True))
        self.assertEqual(len(claimed), 5)
        self.assertTrue(all(kind == task.TASK_EXP_COIN for kind, _, _ in claimed[1:]))
        # 毎回の体力確認で開いた画面を使い, 入場のために開き直さない。
        self.assertEqual(task.open_f1_domain.call_count, len(items))
        self.assertEqual(task.ensure_main.call_count, len(items))
        task.enter_anomaly.assert_not_called()
        task.operate_click.assert_any_call(*task.pos.panels.f1.domain.skill, after_sleep=0.5)
        self.assertIs(task.config, original_config)
        self.assertEqual(task.config[task.CONF_QUEUE], items)
        self.assertEqual(
            self.store.load(),
            Progress(queue_day=DAY, queue_counts={item["id"]: item["count"] for item in items}),
        )

    def test_failed_entry_and_cancellation_restore_original_config(self):
        task = self.task
        original_config = task.config
        reward = Reward(DAY, "ability", 2, 2, "material")
        # 画面を再利用できない場合は, ホストの入場経路で再試行する。
        task.click_traval_button.side_effect = WaitFailedException("travel button missing")
        task.enter_anomaly.return_value = False
        self.assertFalse(task._run_reward(reward, 80))
        task.enter_anomaly.assert_called_once_with(1)
        task.enter_anomaly_from_interac.assert_not_called()
        self.assertIs(task.config, original_config)
        task.enter_anomaly.reset_mock()
        task.click_traval_button.side_effect = TaskDisabledException()
        with self.assertRaises(TaskDisabledException):
            task._run_reward(reward, 80)
        task.enter_anomaly.assert_not_called()
        self.assertIs(task.config, original_config)
        self.assertEqual(self.store.load(), Progress())

    def test_preclaim_stop_and_restart_preserve_remaining_daily_count(self):
        """战斗开始时停止不增加完成次数, 重启只执行当天剩余次数。"""
        for completed in (0, 1):
            with self.subTest(completed=completed):
                item = new_queue_item()
                item.update(target="异能升级材料", target_id=2, count=2)
                counts = {item["id"]: completed} if completed else {}
                progress = Progress(queue_day=DAY, queue_counts=counts)
                self.store.save(progress)
                task = FakeDailyStaminaTask(self.store)
                task.config[task.CONF_QUEUE] = [item]
                task.get_stamina = Mock(return_value=1000)
                task.combat_once.side_effect = TaskDisabledException()

                with self.assertRaises(TaskDisabledException):
                    task.do_run()
                self.assertEqual(self.store.load(), progress)

                # 用成功领取替换游戏操作, 验证实际调度次数和最终持久化记录。
                task.do_combat_and_claim = Mock(
                    side_effect=lambda double: task.claim_with_tracking(lambda: True)
                )
                self.assertTrue(task.do_run())
                task.do_combat_and_claim.assert_called_once_with(completed == 0)
                self.assertEqual(self.store.load().queue_counts[item["id"]], 2)

    def test_insufficient_stamina_for_double_claim_clicks_single_and_saves_one(self):
        self.prepare_claim()
        item = new_queue_item()
        item.update(target="异能升级材料", count=2, double=True)
        self.task.config[self.task.CONF_QUEUE] = [item]
        # 単倍の受け取り後は体力が39になり, 残り1回分を次の実行に持ち越す。
        self.task.get_stamina = Mock(side_effect=[79, 39])
        self.assertTrue(self.task.do_run())
        self.assertEqual(self.task.operate_click.call_args, call("single"))
        self.task.enter_anomaly_from_interac.assert_called_once_with(0)
        self.assertEqual(self.store.load(), Progress(queue_day=DAY, queue_counts={item["id"]: 1}))

    def test_empty_queue_never_reads_stamina(self):
        self.task.get_stamina = Mock()
        self.assertIsNone(self.task.do_run())
        self.task.get_stamina.assert_not_called()
        self.task.open_f1_domain.assert_not_called()

    def test_pending_requires_user_resolution_and_does_not_read_game(self):
        self.store.save(Progress(pending=Reward(DAY, "ability", 2, 1, "material")))
        self.task.get_stamina = Mock()
        with self.assertRaisesRegex(ValueError, "尚未确认"):
            self.task.do_run()
        self.task.get_stamina.assert_not_called()

    def test_explicit_recovery_updates_only_the_interrupted_reward(self):
        for resolution, expected in (
            (self.task.RESULT_CLAIMED, Progress(queue_day=DAY, queue_counts={"material": 2})),
            (self.task.RESULT_NOT_CLAIMED, Progress()),
        ):
            with self.subTest(resolution=resolution):
                self.task._progress = Progress(pending=Reward(DAY, "ability", 2, 2, "material"))
                self.task.config[self.task.CONF_PENDING_RESULT] = resolution
                self.task._resolve_pending()
                self.assertEqual(self.store.load(), expected)
                self.assertEqual(
                    self.task.config[self.task.CONF_PENDING_RESULT], self.task.RESULT_UNKNOWN
                )

    def prepare_claim(self):
        """替换单倍、双倍按钮和结果界面的识别行为。"""
        task = self.task
        task._active_reward = Reward(DAY, "ability", 2, 2, "material")
        single = SimpleNamespace(x=10, width=5, copy=Mock(return_value="single"))
        double = SimpleNamespace(x=30, width=5, copy=Mock(return_value="double"))
        task.retry_on_action = Mock(return_value=[single, double])
        task.find_all_claim = Mock(return_value=[])
        task.find_confirm = Mock(return_value=True)
        task.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())

    def test_claim_is_saved_before_click_and_committed_after_result(self):
        self.prepare_claim()
        self.task.operate_click.side_effect = lambda button: self.assertEqual(
            self.store.load().pending, self.task._active_reward
        )
        self.assertTrue(self.task.do_combat_and_claim(True))
        self.task.operate_click.assert_called_once_with("double")
        self.assertEqual(self.store.load(), Progress(queue_day=DAY, queue_counts={"material": 2}))

    def test_uncertain_result_remains_pending_after_restart(self):
        self.prepare_claim()
        self.task.find_confirm.return_value = False
        with self.assertRaisesRegex(ValueError, "无法确认"):
            self.task.do_combat_and_claim(True)
        self.assertEqual(self.store.load().pending, Reward(DAY, "ability", 2, 2, "material"))
        self.assertEqual(self.store.load().queue_counts, {})

    def test_save_failure_prevents_claim_click(self):
        self.prepare_claim()
        self.store.save = Mock(side_effect=OSError("disk full"))
        with self.assertRaises(OSError):
            self.task.do_combat_and_claim(True)
        self.task.operate_click.assert_not_called()

    def test_missing_double_button_does_not_fall_back_to_single(self):
        self.prepare_claim()
        self.task.retry_on_action.return_value = self.task.retry_on_action.return_value[:1]
        self.assertFalse(self.task.do_combat_and_claim(True))
        self.task.operate_click.assert_not_called()
        self.assertEqual(self.store.load(), Progress())

    def test_queue_claim_across_reset_does_not_preempt_new_top_priority(self):
        self.prepare_claim()
        self.task._active_reward = Reward(DAY, "resource", 3, 1, "lower-priority")
        self.task.current_game_day.return_value = "2026-12-02"
        self.assertFalse(self.task.do_combat_and_claim(False))
        self.task.operate_click.assert_not_called()
        self.assertEqual(self.store.load(), Progress())

    def test_plugin_manifest_loads_task_with_isolated_relative_imports(self):
        # 从临时副本加载, 清理时不移除其他测试已经引用的源目录模块。
        source = Path(__file__).resolve().parents[1] / "plugins" / "daily_queue"
        folder = Path(self.temporary.name) / "daily_queue"
        shutil.copytree(source, folder, ignore=shutil.ignore_patterns("__pycache__"))
        manifest = validate_plugin_manifest(
            json.loads((folder / "manifest.json").read_text("utf-8"))
        )
        self.addCleanup(forget_plugin_modules, folder)
        task_class = import_plugin_class(folder, manifest["tasks"][0])
        self.assertTrue(issubclass(task_class, AnomalyTask))
        schema = SimpleNamespace(default_config={}, config_type={}, config_description={})
        task_class.setup_config(schema)
        self.assertNotIn(AnomalyTask.CONF_STAMINA_TARGET, schema.default_config)
        self.assertEqual(schema.default_config[task_class.CONF_QUEUE], [])
        self.assertNotIn(task_class.CONF_ABILITY_ID, schema.default_config)

    def test_real_task_initialization_excludes_schedule_and_exposes_queue_settings(self):
        # キューの設定は保持し, 単独の計画実行候補だけを無効にする。
        executor = Mock()
        executor.global_config.get_config.return_value = {}
        task = DailyStaminaTask(executor=executor, app=Mock())
        self.assertFalse(task.support_schedule_task)
        self.assertEqual(task.default_config[task.CONF_QUEUE], [])

    def test_manifest_rename_reaches_task_through_the_real_plugin_loader(self):
        """确认只修改清单名称时, 真实加载流程中的显示名称也会同步。"""
        source = Path(__file__).resolve().parents[1] / "plugins" / "daily_queue"
        folder = Path(self.temporary.name) / "daily_queue"
        shutil.copytree(source, folder, ignore=shutil.ignore_patterns("__pycache__"))
        manifest_path = folder / "manifest.json"
        manifest = json.loads(manifest_path.read_text("utf-8"))
        manifest["script_name"] = "清单中修改的新名称"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        # 跳过常规初始化, 只使用已隔离用户配置的真实加载器。
        executor = Mock(onetime_tasks=[], trigger_tasks=[])
        executor.global_config.get_config.return_value = {}
        manager = TaskManager.__new__(TaskManager)
        manager.task_executor = executor
        manager.app = Mock()
        manager.scene = executor.scene
        manager.task_errors = {}
        manager.task_map = {}
        previous_path = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), previous_path))
        self.addCleanup(forget_plugin_modules, folder)

        config_folder = str(Path(self.temporary.name) / "configs")
        with patch.object(Config, "config_folder", config_folder):
            entry = manager._prepare_import_entry({**manifest, "folder": str(folder)})

        self.assertEqual(entry["errors"], [])
        self.assertEqual(len(entry["tasks"]), 1)
        task = entry["tasks"][0]
        self.assertEqual(task.name, manifest["script_name"])
        self.assertEqual(task.group_name, "体力本")
        self.assertEqual(task.import_namespace, manifest["file_name"])
        self.assertTrue(Path(task.config.config_file).is_relative_to(self.temporary.name))


if __name__ == "__main__":
    unittest.main()
