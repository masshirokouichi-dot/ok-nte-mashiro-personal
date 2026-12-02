"""验证各分类的执行入口、体力消耗和领取记录, 不发送真实游戏输入。"""

import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from ok import TaskDisabledException, og

from plugins.daily_stamina.planner import Progress, ProgressStore, Reward
from plugins.daily_stamina.queue import HUNTER_TARGETS, QueueItem
from plugins.daily_stamina.runners import QueueHunterRunner, QueuePilgrimageRunner
from plugins.daily_stamina.task import DailyStaminaTask
from tests.TestDailyStaminaPlugin import FakeDailyStaminaTask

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
        for kind, task_type, identifier in (
            ("arc", self.task.TASK_ARC, 5),
            ("console", self.task.TASK_CONSOLE, 6),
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
                self.task.enter_anomaly.assert_called_with(identifier - 1)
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
            QueueItem("pilgrimage", "Good Boy Stamp", category="巡礼"),
        ]
        self.task.config[self.task.CONF_QUEUE] = [asdict(item) for item in items]
        self.task.get_stamina = Mock(side_effect=[160, 120, 60])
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
            ("pilgrimage", "pilgrimage", 60),
        ])
        self.assertEqual(self.store.load().queue_counts, {item.id: 1 for item in items})

    def test_exhausted_pilgrimage_is_skipped_without_claiming_or_completing_it(self):
        items = [QueueItem("weekly", "Good Boy Stamp", category="巡礼"), QueueItem("coin")]
        self.task.config[self.task.CONF_QUEUE] = [asdict(item) for item in items]
        self.task.get_stamina = Mock(return_value=100)

        def run(reward, stamina):
            if reward.kind == "pilgrimage":
                return None
            self.task._active_reward = reward
            return self.task.claim_with_tracking(lambda: True)

        self.task._run_reward = Mock(side_effect=run)
        self.assertTrue(self.task.do_run())
        self.assertEqual(self.store.load().queue_counts, {"coin": 1})
        self.assertEqual(self.task._run_reward.call_count, 2)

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
        runner.start_hunter_attempt.assert_called_once_with(HUNTER_TARGETS[1], 1)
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

    def make_pilgrimage(self, remaining=3):
        """通过预设值代替读取界面上的每周次数, 验证领奖记录的持久化。"""
        runner = object.__new__(QueuePilgrimageRunner)
        runner.owner = self.task
        for name in ("info_set", "resolve_targets", "open_target_list", "enter_target_from_list"):
            setattr(runner, name, Mock())
        runner.read_remaining_attempts = Mock(return_value=remaining)

        def enter(action):
            action()
            return True

        runner.retry_full_entry = Mock(side_effect=enter)
        runner.run_target_combat = Mock(return_value=True)
        runner.exit_target = Mock(return_value=True)
        runner.box_of_screen = Mock(return_value="box")
        runner.find_confirm = Mock(return_value=True)
        runner.retry_on_action = Mock(side_effect=lambda action: action())
        runner.wait_click_confirm = Mock(side_effect=lambda **kwargs: self.assertEqual(
            self.store.load().pending.kind, "pilgrimage"
        ))
        runner.wait_until = Mock(side_effect=lambda condition, **kwargs: condition())
        return runner

    def test_pilgrimage_checks_weekly_remaining_and_records_after_result_buttons(self):
        reward = Reward(DAY, "pilgrimage", 1, 1, "weekly", "Good Boy Stamp")
        self.task._active_reward = reward
        runner = self.make_pilgrimage()
        self.assertTrue(runner.run_once(reward))
        runner.enter_target_from_list.assert_called_once_with("Good Boy Stamp")
        self.assertEqual(self.store.load().queue_counts, {"weekly": 1})
        self.assertIsNone(self.store.load().pending)

    def test_pilgrimage_with_no_weekly_rewards_does_not_enter_or_spend(self):
        reward = Reward(DAY, "pilgrimage", 1, 1, "weekly", "Good Boy Stamp")
        runner = self.make_pilgrimage(remaining=0)
        self.assertIsNone(runner.run_once(reward))
        runner.enter_target_from_list.assert_not_called()
        runner.run_target_combat.assert_not_called()
        self.assertEqual(self.store.load(), Progress())

    def test_real_runner_initialization_keeps_normal_task_configs_independent(self):
        executor = Mock()
        executor.global_config.get_config.return_value = {}
        owner = DailyStaminaTask(executor=executor, app=Mock())
        owner.config = {"unrelated": "keep"}
        hunter = owner.create_runner("hunter")
        pilgrimage = owner.create_runner("pilgrimage")
        self.assertIsInstance(hunter, QueueHunterRunner)
        self.assertIsInstance(pilgrimage, QueuePilgrimageRunner)
        self.assertIs(owner.create_runner("hunter"), hunter)
        self.assertIsNot(hunter.config, owner.config)
        self.assertIsNot(pilgrimage.config, owner.config)
        self.assertEqual(owner.config, {"unrelated": "keep"})


if __name__ == "__main__":
    unittest.main()
