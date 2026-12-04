"""新版宿主への適合と, 旧設定の進捗を維持する移行を検証する。"""

import shutil
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from ok.core.plugins import forget_plugin_modules, import_plugin_class

from plugins.daily_queue.hunter import get_hunter_targets
from plugins.daily_queue.planner import Progress, ProgressStore, Reward
from plugins.daily_queue.queue import CATEGORY_HUNTER, QueueItem, next_queue_reward, normalize_queue
from plugins.daily_queue.runners import QueueHunterRunner
from src.utils.game_templates import WORLDBOSS_ITEM
from tests.TestDailyStaminaPlugin import FakeDailyStaminaTask

DAY = "2026-12-04"


class TestDailyQueueHostCompatibility(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProgressStore(Path(self.temporary.name) / "progress.json")
        self.task = FakeDailyStaminaTask(self.store)
        self.task.current_game_day.return_value = DAY

    def test_isolated_plugin_import_does_not_require_a_hunter_target_catalog(self):
        # 正式ローダーでの読込自体は, 素材一覧がまだ利用できなくても成功する。
        source = Path(__file__).resolve().parents[1] / "plugins" / "daily_queue"
        folder = Path(self.temporary.name) / "plugin"
        shutil.copytree(source, folder, ignore=shutil.ignore_patterns("__pycache__"))
        self.addCleanup(forget_plugin_modules, folder)
        with patch.object(WORLDBOSS_ITEM, "list_names", side_effect=AssertionError) as lookup:
            task_class = import_plugin_class(folder, ("task", "DailyStaminaTask"))
        self.assertTrue(task_class._daily_queue_plugin)
        lookup.assert_not_called()

    def test_new_asset_names_and_more_than_seven_targets_can_be_planned_and_reloaded(self):
        names = tuple(f"New Material {index}" for index in range(10))
        with patch.object(WORLDBOSS_ITEM, "list_names", return_value=names):
            self.assertEqual(get_hunter_targets(), names)
            items = normalize_queue([asdict(QueueItem("new", names[-1], category=CATEGORY_HUNTER))])
            reward = next_queue_reward(60, DAY, items, Progress())
        self.assertEqual((reward.target_name, reward.task_id, reward.stamina_cost), (names[-1], "new", 60))
        self.store.save(Progress(pending=reward))
        self.assertEqual(self.store.load().pending, reward)

    def test_legacy_boss_name_migration_preserves_id_count_order_and_completed_claims(self):
        rows = [
            QueueItem("boss", "无首铁驭", count=2, category=CATEGORY_HUNTER),
            QueueItem("coin"),
        ]
        self.task.config[self.task.CONF_QUEUE] = [asdict(row) for row in rows]
        self.store.save(Progress(queue_day=DAY, queue_counts={"boss": 1, "coin": 1}))
        self.task.get_stamina = Mock(return_value=60)
        claimed = []

        def run(reward, stamina):
            claimed.append((reward.task_id, reward.target_name))
            self.task._active_reward = reward
            return self.task.claim_with_tracking(lambda: True)

        self.task._run_reward = Mock(side_effect=run)
        self.assertTrue(self.task.do_run())
        self.assertEqual(claimed, [("boss", "Charging Knight Spark Plug")])
        saved = self.task.config[self.task.CONF_QUEUE]
        self.assertEqual([row["id"] for row in saved], ["boss", "coin"])
        self.assertEqual((saved[0]["count"], saved[0]["target"]), (2, "Charging Knight Spark Plug"))
        self.assertEqual(self.store.load().queue_counts, {"boss": 2, "coin": 1})

    def test_unknown_saved_target_stops_before_game_input_instead_of_using_default_boss(self):
        self.task.config[self.task.CONF_QUEUE] = [
            asdict(QueueItem("boss", "Removed Material", category=CATEGORY_HUNTER))
        ]
        with self.assertRaisesRegex(ValueError, "奖励目标无效"):
            self.task.do_run()
        self.task.ensure_main.assert_not_called()
        self.assertEqual(self.store.load(), Progress())

    def test_runner_uses_actual_new_host_entry_method_without_a_target_index(self):
        # 宿主の start_hunter_attempt は置換せず, その先の実入力だけをモックする。
        runner = object.__new__(QueueHunterRunner)
        for name in (
            "info_set", "open_hunter_page", "travel_to_hunter_target", "enter_hunter",
            "wait_in_team", "exit_anomaly", "click_nearest_map_teleport",
        ):
            setattr(runner, name, Mock())
        runner.do_combat_and_claim = Mock(return_value=True)
        target = get_hunter_targets()[1]
        self.assertTrue(runner.run_once(Reward(DAY, "hunter", 1, 1, "boss", target)))
        runner.open_hunter_page.assert_called_once_with()
        runner.travel_to_hunter_target.assert_called_once_with(target)
        runner.enter_hunter.assert_called_once_with(target)

    def test_legacy_pending_confirmation_does_not_repeat_already_claimed_boss(self):
        row = QueueItem("boss", "无首铁驭", category=CATEGORY_HUNTER)
        self.task.config[self.task.CONF_QUEUE] = [asdict(row)]
        self.store.save(Progress(pending=Reward(DAY, "hunter", 2, 1, "boss", "无首铁驭")))
        self.task.config[self.task.CONF_PENDING_RESULT] = self.task.RESULT_CLAIMED
        self.assertIsNone(self.task.do_run())
        self.task.ensure_main.assert_not_called()
        self.assertEqual(self.store.load(), Progress(queue_day=DAY, queue_counts={"boss": 1}))
