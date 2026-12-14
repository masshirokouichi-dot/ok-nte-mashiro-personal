"""验证各分类的执行入口、体力消耗和领取记录, 不发送真实游戏输入。"""

import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from ok import TaskDisabledException, og

from plugins.daily_queue.hunter import get_hunter_targets
from plugins.daily_queue.planner import Progress, ProgressStore, Reward
from plugins.daily_queue.queue import QueueItem
from plugins.daily_queue.runners import QueueHunterRunner
from plugins.daily_queue.task import DailyStaminaTask
from tests.TestDailyStaminaPlugin import FakeDailyStaminaTask

HUNTER_TARGETS = get_hunter_targets()
DAY = "2026-12-01"


class TestDailyStaminaCategories(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProgressStore(Path(self.temporary.name) / "progress.json")
        self.task = FakeDailyStaminaTask(self.store)
        self.task.sleep_check_interval = 0.1
        self.task._active_routine_task = None
        self.app_patch = patch.object(og, "my_app", None)
        self.app_patch.start()
        self.addCleanup(self.app_patch.stop)

    def test_arc_and_console_use_their_own_domain_tab_and_material_index(self):
        domain = self.task.pos.panels.f1.domain
        for kind, task_type, identifier, tab in (
            ("arc", self.task.TASK_ARC, 5, domain.arc),
            ("console", self.task.TASK_CONSOLE, 6, domain.console),
        ):
            with self.subTest(kind=kind):
                original = self.task.config
                captured = []
                self.task.do_combat_and_claim = Mock(
                    side_effect=lambda double: captured.append(dict(self.task.config)) or True
                )
                reward = Reward(DAY, kind, identifier, 1, "material")
                self.assertTrue(self.task._run_reward(reward, 40))
                self.assertEqual(captured[0][self.task.CONF_TASK_TYPE], task_type)
                self.task.operate_click.assert_any_call(*tab, after_sleep=0.5)
                self.task.enter_anomaly_from_interac.assert_called_with(identifier - 1)
                self.assertIs(self.task.config, original)

    def test_boss_delegation_restores_owner_state_even_when_cancelled(self):
        runner = Mock(sleep_check_interval=0.2)
        self.task.create_runner = Mock(return_value=runner)
        original = self.task.config
        reward = Reward(DAY, "hunter", 1, 1, "boss", HUNTER_TARGETS[0])

        def run_once(selected):
            self.assertEqual(selected, reward)
            self.assertIs(self.task._active_routine_task, runner)
            self.assertIs(self.task._active_reward, reward)
            return True

        runner.run_once.side_effect = run_once
        self.assertTrue(self.task._run_reward(reward, 60))
        self.assertIsNone(self.task._active_routine_task)
        self.assertIsNone(self.task._active_reward)
        self.assertEqual(self.task.sleep_check_interval, 0.1)
        self.assertIs(self.task.config, original)
        runner.run_once.side_effect = TaskDisabledException()
        with self.assertRaises(TaskDisabledException):
            self.task._run_reward(reward, 60)
        self.assertIsNone(self.task._active_routine_task)
        self.assertIsNone(self.task._active_reward)
        self.assertEqual(self.task.sleep_check_interval, 0.1)

    def test_mixed_categories_run_in_queue_order_and_save_individual_counts(self):
        items = [
            QueueItem("coin"),
            QueueItem("hunter", HUNTER_TARGETS[1], category="追猎"),
            QueueItem("material", "异能升级材料", target_id=2),
        ]
        self.task.config[self.task.CONF_QUEUE] = [asdict(item) for item in items]
        self.task.get_stamina = Mock(side_effect=[140, 100, 40])
        claimed = []

        def run(reward, stamina):
            claimed.append((reward.task_id, reward.kind, reward.stamina_cost))
            self.task._active_reward = reward
            return self.task.claim_with_tracking(lambda: True)

        self.task._run_reward = Mock(side_effect=run)
        self.assertTrue(self.task.do_run())
        self.assertEqual(claimed, [
            ("coin", "resource", 40),
            ("hunter", "hunter", 60),
            ("material", "ability", 40),
        ])
        self.assertEqual(self.store.load().queue_counts, {item.id: 1 for item in items})

    def test_legacy_pilgrimage_is_removed_without_spending_or_resetting_other_progress(self):
        # 完了済みの行と残り回数を含め, 巡礼の削除後も進捗を引き継ぐ。
        items = [
            QueueItem("done", "角色经验"),
            QueueItem("weekly", "Good Boy Stamp", category="巡礼"),
            QueueItem("coin", count=2),
            QueueItem("hunter", HUNTER_TARGETS[0], category="追猎"),
        ]
        self.task.config[self.task.CONF_QUEUE] = [asdict(item) for item in items]
        self.store.save(Progress(queue_day=DAY, queue_counts={"done": 1, "coin": 1}))
        self.task.get_stamina = Mock(side_effect=[100, 60])
        claimed = []

        def run(reward, stamina):
            claimed.append(reward.task_id)
            self.task._active_reward = reward
            return self.task.claim_with_tracking(lambda: True)

        self.task._run_reward = Mock(side_effect=run)
        self.assertTrue(self.task.do_run())
        self.assertEqual(claimed, ["coin", "hunter"])
        self.assertEqual(self.store.load().queue_counts, {"done": 1, "coin": 2, "hunter": 1})
        self.assertEqual(
            self.task.config[self.task.CONF_QUEUE],
            [asdict(item) for item in items if item.id != "weekly"],
        )

    def test_removed_pilgrimage_pending_still_requires_and_accepts_explicit_resolution(self):
        pending = Reward(DAY, "pilgrimage", 1, 1, "weekly", "Good Boy Stamp")
        original = Progress(pending=pending, queue_day=DAY, queue_counts={"coin": 1})
        self.store.save(original)
        self.task.get_stamina = Mock()

        with self.assertRaisesRegex(ValueError, "尚未确认"):
            self.task.do_run()
        self.task.get_stamina.assert_not_called()
        self.assertEqual(self.store.load(), original)

        self.task.config[self.task.CONF_PENDING_RESULT] = self.task.RESULT_NOT_CLAIMED
        self.assertIsNone(self.task.do_run())
        self.assertEqual(self.store.load(), Progress(queue_day=DAY, queue_counts={"coin": 1}))
        self.task.get_stamina.assert_not_called()

    def test_removed_pilgrimage_reward_cannot_start_a_runner(self):
        self.task.create_runner = Mock()
        original_config = self.task.config
        reward = Reward(DAY, "pilgrimage", 1, 1, "weekly", "Good Boy Stamp")

        with self.assertRaises(ValueError):
            self.task._run_reward(reward, 60)

        self.task.create_runner.assert_not_called()
        self.task.enter_anomaly.assert_not_called()
        self.assertIs(self.task.config, original_config)
        self.assertIsNone(self.task._active_reward)
        self.assertEqual(self.store.load(), Progress())

    def make_hunter(self):
        """替换入场操作和宝箱检测, 只执行真实的领奖保护逻辑。"""
        runner = object.__new__(QueueHunterRunner)
        runner.owner = self.task
        for name in (
            "info_set", "open_hunter_page", "start_hunter_attempt", "wait_in_team",
            "send_interac", "exit_anomaly", "click_nearest_map_teleport",
        ):
            setattr(runner, name, Mock())
        runner.rotate_and_find_treasure = Mock(return_value=True)
        runner.walk_to_boss_treasure = Mock(return_value=True)
        runner.is_in_team = Mock(return_value=True)
        runner.is_claim_btn_ready = Mock(return_value=True)

        def wait(condition, **kwargs):
            action = kwargs.get("pre_action")
            if action:
                action()
            return condition()

        runner.wait_until = Mock(side_effect=wait)
        runner.operate_click = Mock(side_effect=lambda *args, **kwargs: self.assertEqual(
            self.store.load().pending.kind, "hunter"
        ))
        return runner

    def test_hunter_saves_pending_before_click_and_confirms_one_sixty_stamina_claim(self):
        reward = Reward(DAY, "hunter", 2, 1, "hunt", HUNTER_TARGETS[1])
        self.task._active_reward = reward
        runner = self.make_hunter()
        self.assertTrue(runner.run_once(reward))
        runner.start_hunter_attempt.assert_called_once_with(HUNTER_TARGETS[1])
        runner.operate_click.assert_called_once_with(0.609, 0.659, after_sleep=2)
        self.assertEqual(self.store.load().queue_counts, {"hunt": 1})
        self.assertIsNone(self.store.load().pending)

    def test_uncertain_hunter_reward_is_not_retried_as_a_fresh_claim(self):
        reward = Reward(DAY, "hunter", 1, 1, "hunt", HUNTER_TARGETS[0])
        self.task._active_reward = reward
        runner = self.make_hunter()
        runner.is_in_team.return_value = False
        with self.assertRaisesRegex(ValueError, "无法确认"):
            runner.run_once(reward)
        self.assertEqual(self.store.load().pending, reward)
        self.assertEqual(self.store.load().queue_counts, {})

    def test_real_runner_initialization_keeps_normal_task_configs_independent(self):
        executor = Mock()
        executor.global_config.get_config.return_value = {}
        owner = DailyStaminaTask(executor=executor, app=Mock())
        owner.config = {"unrelated": "keep"}
        hunter = owner.create_runner("hunter")
        self.assertIsInstance(hunter, QueueHunterRunner)
        self.assertIs(owner.create_runner("hunter"), hunter)
        self.assertIsNot(hunter.config, owner.config)
        self.assertEqual(owner.config, {"unrelated": "keep"})


if __name__ == "__main__":
    unittest.main()
