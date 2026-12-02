"""验证体力分配、持久化和奖励确认的边界情况。"""

import json
import shutil
import sys
import tempfile
import unittest
from collections import Counter
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok import TaskDisabledException
from ok.core.plugins import forget_plugin_modules, import_plugin_class
from ok.core.script_packager import validate_plugin_manifest
from ok.core.task_manager import TaskManager
from ok.util.config import Config

from plugins.daily_stamina.planner import (
    REWARD_COST,
    Progress,
    ProgressStore,
    Reward,
    game_day,
    next_reward,
)
from plugins.daily_stamina.queue import new_queue_item
from plugins.daily_stamina.task import DailyStaminaTask
from src.tasks.AnomalyTask import AnomalyTask

DAY = "2026-12-01"


def consume(stamina, progress, day=DAY):
    """模拟成功领取, 返回实际消耗的体力和分配结果。"""
    rewards = []
    while reward := next_reward(stamina, day, 4, progress):
        rewards.append(reward)
        stamina -= reward.units * REWARD_COST
        progress = replace(progress, pending=reward).confirmed()
    return stamina, progress, rewards


class TestDailyStaminaPlanner(unittest.TestCase):
    def test_ability_requires_eighty_stamina_and_is_always_double(self):
        for stamina in (0, 39, 40, 79):
            with self.subTest(stamina=stamina):
                self.assertIsNone(next_reward(stamina, DAY, 4, Progress()))
        self.assertEqual(next_reward(80, DAY, 4, Progress()), Reward(DAY, "ability", 4, 2))

    def test_full_240_stamina_matches_requested_ratio(self):
        remaining, progress, rewards = consume(240, Progress())
        resources = Counter()
        for reward in rewards:
            if reward.kind == "resource":
                resources[reward.target_id] += reward.units
        self.assertEqual(resources, {1: 1, 2: 1, 3: 2})
        self.assertEqual([reward.units for reward in rewards if reward.kind == "ability"], [2])
        self.assertEqual((remaining, progress.ability_day, progress.cursor), (0, DAY, 0))

    def test_same_day_rerun_skips_ability_and_next_day_claims_once(self):
        _, progress, _ = consume(240, Progress())
        _, progress, rewards = consume(160, progress)
        self.assertTrue(all(reward.kind == "resource" for reward in rewards))
        _, progress, rewards = consume(80, progress, "2026-12-02")
        self.assertEqual(rewards, [Reward("2026-12-02", "ability", 4, 2)])
        self.assertEqual(progress.ability_day, "2026-12-02")

    def test_rounding_carries_across_runs_and_days(self):
        progress = Progress(ability_day=DAY)
        totals = Counter()
        for index in range(12):
            day = f"2026-12-{index + 1:02d}"
            progress = replace(progress, ability_day=day)
            _, progress, rewards = consume(40, progress, day)
            totals[rewards[0].target_id] += 1
        self.assertEqual(totals, {1: 3, 2: 3, 3: 6})

    def test_rewards_never_exceed_available_stamina(self):
        for stamina in range(401):
            remaining, _, rewards = consume(stamina, Progress())
            self.assertGreaterEqual(remaining, 0)
            self.assertEqual(remaining + sum(reward.units * 40 for reward in rewards), stamina)
            if stamina >= 80:
                self.assertLess(remaining, 40)
            else:
                self.assertEqual(rewards, [])

    def test_adjacent_coin_rewards_use_one_double_claim(self):
        reward = next_reward(80, DAY, 1, Progress(ability_day=DAY, cursor=3))
        self.assertEqual(reward, Reward(DAY, "resource", 3, 2))

    def test_unresolved_claim_blocks_another_reward(self):
        with self.assertRaises(ValueError):
            next_reward(240, DAY, 1, Progress(pending=Reward(DAY, "ability", 1, 2)))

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
        pending = Progress(cursor=2, pending=Reward(DAY, "ability", 5, 2))
        self.store.save(pending)
        self.assertEqual(self.store.load(), pending)
        self.store.save(pending.confirmed())
        self.assertEqual(self.store.load(), Progress(ability_day=DAY, cursor=2))

    def test_corrupt_record_is_not_reset_to_unclaimed(self):
        for payload in ("{", "[]", '{"version": 2}', '{"version": 1, "cursor": true}'):
            with self.subTest(payload=payload):
                self.store.path.write_text(payload, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "记录损坏"):
                    self.store.load()
                self.assertEqual(self.store.path.read_text(encoding="utf-8"), payload)

    def test_invalid_pending_record_is_rejected(self):
        progress = Progress(pending=Reward(DAY, "ability", 1, 1))
        self.store.path.write_text(json.dumps({"version": 1, **asdict(progress)}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.load()

    def test_failed_atomic_save_preserves_previous_record(self):
        previous = Progress(ability_day=DAY)
        self.store.save(previous)
        with patch("plugins.daily_stamina.planner.os.replace", side_effect=OSError("disk error")):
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


class TestDailyStaminaTask(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProgressStore(Path(self.temporary.name) / "progress.json")
        self.task = FakeDailyStaminaTask(self.store)

    def test_complete_run_preserves_settings_and_records_each_claim(self):
        task = self.task
        original_config = task.config
        task.config[task.CONF_ABILITY_ID] = 4
        # 实际按用户显示的队列顺序执行, 不采用固定分配。
        items = []
        for target, double in (
            ("异能升级材料", True),
            ("甲硬币", False),
            ("角色经验", False),
            ("弧盘经验", False),
            ("甲硬币", False),
        ):
            item = new_queue_item()
            item.update(target=target, double=double, target_id=4)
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
        self.assertIs(task.config, original_config)
        self.assertEqual(task.config[task.CONF_ABILITY_ID], 4)
        self.assertEqual(
            self.store.load(),
            Progress(queue_day=DAY, queue_counts={item["id"]: 1 for item in items}),
        )

    def test_failed_entry_and_cancellation_restore_original_config(self):
        task = self.task
        original_config = task.config
        reward = Reward(DAY, "ability", 2, 2)
        task.enter_anomaly.return_value = False
        self.assertFalse(task._run_reward(reward, 80))
        self.assertIs(task.config, original_config)
        task.enter_anomaly.side_effect = TaskDisabledException()
        with self.assertRaises(TaskDisabledException):
            task._run_reward(reward, 80)
        self.assertIs(task.config, original_config)
        self.assertEqual(self.store.load(), Progress())

    def test_insufficient_stamina_does_not_start_a_single_ability_claim(self):
        item = new_queue_item()
        item.update(target="异能升级材料", double=True)
        self.task.config[self.task.CONF_QUEUE] = [item]
        self.task.get_stamina = Mock(return_value=79)
        self.assertIsNone(self.task.do_run())
        self.task.enter_anomaly.assert_not_called()
        self.assertEqual(self.store.load(), Progress())

    def test_empty_queue_never_spends_stamina_or_runs_legacy_plan(self):
        self.task.get_stamina = Mock()
        self.assertIsNone(self.task.do_run())
        self.task.get_stamina.assert_not_called()
        self.task.enter_anomaly.assert_not_called()

    def test_pending_requires_user_resolution_and_does_not_read_game(self):
        self.store.save(Progress(pending=Reward(DAY, "ability", 2, 2)))
        self.task.get_stamina = Mock()
        with self.assertRaisesRegex(ValueError, "尚未确认"):
            self.task.do_run()
        self.task.get_stamina.assert_not_called()

    def test_explicit_recovery_updates_only_the_interrupted_reward(self):
        for resolution, expected in (
            (self.task.RESULT_CLAIMED, Progress(ability_day=DAY)),
            (self.task.RESULT_NOT_CLAIMED, Progress()),
        ):
            with self.subTest(resolution=resolution):
                self.task._progress = Progress(pending=Reward(DAY, "ability", 2, 2))
                self.task.config[self.task.CONF_PENDING_RESULT] = resolution
                self.task._resolve_pending()
                self.assertEqual(self.store.load(), expected)
                self.assertEqual(
                    self.task.config[self.task.CONF_PENDING_RESULT], self.task.RESULT_UNKNOWN
                )

    def prepare_claim(self):
        """替换单倍、双倍按钮和结果界面的识别行为。"""
        task = self.task
        task._active_reward = Reward(DAY, "ability", 2, 2)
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
        self.assertEqual(self.store.load(), Progress(ability_day=DAY))

    def test_uncertain_result_remains_pending_after_restart(self):
        self.prepare_claim()
        self.task.find_confirm.return_value = False
        with self.assertRaisesRegex(ValueError, "无法确认"):
            self.task.do_combat_and_claim(True)
        self.assertEqual(self.store.load().pending, Reward(DAY, "ability", 2, 2))
        self.assertEqual(self.store.load().ability_day, "")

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

    def test_ability_claim_across_reset_is_assigned_to_actual_claim_day(self):
        self.prepare_claim()
        self.task.current_game_day.return_value = "2026-12-02"
        self.assertTrue(self.task.do_combat_and_claim(True))
        self.assertEqual(self.store.load().ability_day, "2026-12-02")

    def test_resource_claim_across_reset_waits_for_new_daily_ability(self):
        self.prepare_claim()
        self.task._progress = Progress(ability_day=DAY)
        self.task._active_reward = Reward(DAY, "resource", 3, 1)
        self.task.current_game_day.return_value = "2026-12-02"
        self.assertFalse(self.task.do_combat_and_claim(False))
        self.task.operate_click.assert_not_called()

    def test_queue_claim_across_reset_does_not_preempt_new_top_priority(self):
        self.prepare_claim()
        self.task._active_reward = Reward(DAY, "resource", 3, 1, "lower-priority")
        self.task.current_game_day.return_value = "2026-12-02"
        self.assertFalse(self.task.do_combat_and_claim(False))
        self.task.operate_click.assert_not_called()
        self.assertEqual(self.store.load(), Progress())

    def test_plugin_manifest_loads_task_with_isolated_relative_imports(self):
        folder = Path(__file__).resolve().parents[1] / "plugins" / "daily_stamina"
        manifest = validate_plugin_manifest(
            json.loads((folder / "manifest.json").read_text("utf-8"))
        )
        self.addCleanup(forget_plugin_modules, folder)
        task_class = import_plugin_class(folder, manifest["tasks"][0])
        self.assertTrue(issubclass(task_class, AnomalyTask))
        schema = SimpleNamespace(default_config={}, config_type={}, config_description={})
        task_class.setup_config(schema)
        self.assertNotIn(AnomalyTask.CONF_STAMINA_TARGET, schema.default_config)
        self.assertEqual(schema.default_config[task_class.CONF_ABILITY_ID], 1)

    def test_real_task_initialization_exposes_schedule_and_material_selection(self):
        # 通过真实初始化流程, 确认任务可注册到界面。
        executor = Mock()
        executor.global_config.get_config.return_value = {}
        task = DailyStaminaTask(executor=executor, app=Mock())
        self.assertTrue(task.support_schedule_task)
        self.assertEqual(task.default_config[task.CONF_ABILITY_ID], 1)

    def test_manifest_rename_reaches_task_through_the_real_plugin_loader(self):
        """确认只修改清单名称时, 真实加载流程中的显示名称也会同步。"""
        source = Path(__file__).resolve().parents[1] / "plugins" / "daily_stamina"
        folder = Path(self.temporary.name) / "daily_stamina"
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
        self.assertEqual(task.group_name, manifest["script_name"])
        self.assertEqual(task.import_namespace, manifest["file_name"])
        self.assertTrue(Path(task.config.config_file).is_relative_to(self.temporary.name))


if __name__ == "__main__":
    unittest.main()
