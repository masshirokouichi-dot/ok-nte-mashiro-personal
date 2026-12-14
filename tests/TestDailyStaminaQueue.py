"""验证可编辑的优先级队列和按日保存的领取记录。"""

import json
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from plugins.daily_queue.hunter import get_hunter_targets
from plugins.daily_queue.planner import Progress, ProgressStore, Reward
from plugins.daily_queue.queue import (
    CATEGORY_DOMAIN,
    CATEGORY_HUNTER,
    CATEGORY_OPTIONS,
    QueueItem,
    new_queue_item,
    next_queue_reward,
    normalize_queue,
)

HUNTER_TARGETS = get_hunter_targets()
DAY = "2026-12-01"


class TestDailyStaminaQueue(unittest.TestCase):
    def test_new_rows_default_to_one_coin_claim_and_have_independent_ids(self):
        first = new_queue_item()
        second = new_queue_item()
        self.assertEqual(first["target"], "甲硬币")
        self.assertEqual(first["count"], 1)
        self.assertEqual(first["category"], CATEGORY_DOMAIN)
        self.assertFalse(first["double"])
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(normalize_queue([first]), [QueueItem(id=first["id"])])

    def test_normalization_preserves_order_and_each_editable_value(self):
        rows = [
            QueueItem("material", "异能升级材料", count=3, target_id=5, double=True),
            QueueItem("character", "角色经验", count=2),
        ]
        self.assertEqual(normalize_queue([asdict(row) for row in rows]), rows)

    def test_invalid_configuration_is_rejected_instead_of_spending_on_fallback(self):
        valid = new_queue_item()
        invalid_changes = (
            {"id": ""},
            {"id": 1},
            {"target": "不存在"},
            {"target": ["甲硬币"]},
            {"count": 0},
            {"count": 1000},
            {"count": True},
            {"target_id": 0},
            {"target_id": 6},
            {"target_id": True},
            {"double": 1},
            {"unknown": "字段"},
        )
        for change in invalid_changes:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    normalize_queue([{**valid, **change}])
        for raw in (None, {}, "queue", [valid, valid], [None]):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    normalize_queue(raw)

    def test_topmost_unfinished_row_runs_until_its_count_is_complete(self):
        items = [QueueItem("first", "角色经验", 3), QueueItem("second", "甲硬币")]
        progress = Progress()
        selected = []
        # 3回分の行は2回分と1回分に分け, 完了してから次の行に進む。
        for stamina in (160, 80, 40):
            reward = next_queue_reward(stamina, DAY, items, progress)
            selected.append((reward.task_id, reward.units))
            progress = replace(progress, pending=reward).confirmed()
        self.assertEqual(selected, [("first", 2), ("first", 1), ("second", 1)])
        self.assertEqual(progress.queue_counts, {"first": 3, "second": 1})
        self.assertIsNone(next_queue_reward(240, DAY, items, progress))

    def test_reordering_changes_next_priority_without_losing_completed_counts(self):
        first = QueueItem("first", "角色经验", 2)
        second = QueueItem("second", "甲硬币")
        progress = Progress(queue_day=DAY, queue_counts={"first": 1})
        self.assertEqual(next_queue_reward(240, DAY, [first, second], progress).task_id, "first")
        self.assertEqual(next_queue_reward(240, DAY, [second, first], progress).task_id, "second")

    def test_domain_claim_uses_available_stamina_regardless_of_legacy_setting(self):
        # 旧設定の有無にかかわらず, 40と80の境界で受け取り回数が変わる。
        for legacy_double in (False, True):
            items = [
                QueueItem("first", "异能升级材料", count=2, double=legacy_double),
                QueueItem("second"),
            ]
            for stamina, units in ((0, 0), (39, 0), (40, 1), (79, 1), (80, 2)):
                with self.subTest(stamina=stamina, legacy_double=legacy_double):
                    expected = Reward(DAY, "ability", 1, units, "first") if units else None
                    self.assertEqual(next_queue_reward(stamina, DAY, items, Progress()), expected)

    def test_single_remaining_material_claim_does_not_use_extra_stamina(self):
        items = [QueueItem("material", "异能升级材料", target_id=4)]
        self.assertEqual(
            next_queue_reward(240, DAY, items, Progress()),
            Reward(DAY, "ability", 4, 1, "material"),
        )

    def test_double_claim_adds_two_and_preserves_other_queue_counts(self):
        pending = Reward(DAY, "resource", 3, 2, "coin")
        progress = Progress(pending=pending, queue_day=DAY, queue_counts={"material": 2})
        confirmed = progress.confirmed()
        self.assertEqual(confirmed.queue_counts, {"material": 2, "coin": 2})
        self.assertEqual(confirmed.queue_day, DAY)
        self.assertIsNone(confirmed.pending)

    def test_new_day_restarts_counts_and_ignores_removed_or_completed_rows(self):
        items = [QueueItem("coin")]
        progress = Progress(queue_day=DAY, queue_counts={"coin": 1, "removed": 3})
        self.assertIsNone(next_queue_reward(40, DAY, items, progress))
        reward = next_queue_reward(40, "2026-12-02", items, progress)
        confirmed = replace(progress, pending=reward).confirmed()
        self.assertEqual(confirmed.queue_day, "2026-12-02")
        self.assertEqual(confirmed.queue_counts, {"coin": 1})

    def test_increasing_count_runs_only_the_added_claims(self):
        progress = Progress(queue_day=DAY, queue_counts={"coin": 1})
        items = [QueueItem("coin", count=2)]
        reward = next_queue_reward(40, DAY, items, progress)
        progress = replace(progress, pending=reward).confirmed()
        self.assertIsNone(next_queue_reward(40, DAY, items, progress))

    def test_empty_queue_never_falls_back_to_old_fixed_ratio(self):
        self.assertIsNone(next_queue_reward(240, DAY, [], Progress()))

    def test_old_rows_without_category_keep_domain_selection_and_identifier(self):
        old = {"id": "old", "target": "角色经验", "count": 2}
        item = normalize_queue([old])[0]
        self.assertEqual((item.id, item.category, item.target), ("old", CATEGORY_DOMAIN, "角色经验"))

    def test_hunter_uses_sixty_stamina_and_keeps_target_name(self):
        target = HUNTER_TARGETS[1]
        items = [QueueItem("boss", target, category=CATEGORY_HUNTER), QueueItem("coin")]
        self.assertIsNone(next_queue_reward(59, DAY, items, Progress()))
        reward = next_queue_reward(60, DAY, items, Progress())
        self.assertEqual((reward.kind, reward.target_name), ("hunter", target))
        self.assertEqual(reward.stamina_cost, 60)
        self.assertEqual(replace(Progress(), pending=reward).confirmed().queue_counts, {"boss": 1})

    def test_legacy_pilgrimage_rows_are_removed_without_replacing_other_rows(self):
        first = QueueItem("material", "异能升级材料", count=2, target_id=3)
        last = QueueItem("hunter", HUNTER_TARGETS[0], count=3, category=CATEGORY_HUNTER)
        weekly = {"id": "weekly", "category": "巡礼", "target": "Good Boy Stamp", "count": 1}
        saved = [asdict(first), weekly, asdict(last)]

        self.assertEqual(CATEGORY_OPTIONS, (CATEGORY_DOMAIN, CATEGORY_HUNTER))
        self.assertEqual(normalize_queue(saved), [first, last])
        self.assertEqual(saved[1], weekly)
        self.assertEqual(normalize_queue([weekly]), [])

    def test_removed_category_cannot_be_planned_even_without_normalization(self):
        # 古い呼び出し元が検証を省いても, 巡礼の実行計画は作成しない。
        legacy = QueueItem("weekly", "Good Boy Stamp", category="巡礼")
        with self.assertRaises(ValueError):
            next_queue_reward(240, DAY, [legacy], Progress())

    def test_new_domain_material_types_keep_material_index_and_cost(self):
        for target, kind, identifier in (("弧盘突破材料", "arc", 5), ("空幕", "console", 6)):
            with self.subTest(target=target):
                item = QueueItem("material", target, target_id=identifier)
                self.assertEqual(normalize_queue([asdict(item)]), [item])
                reward = next_queue_reward(40, DAY, [item], Progress())
                self.assertEqual((reward.kind, reward.target_id, reward.stamina_cost),
                                 (kind, identifier, 40))

    def test_category_and_target_must_match_and_bosses_cannot_use_legacy_double(self):
        for changes in (
            {"category": "不存在"},
            {"category": CATEGORY_HUNTER},
            {"category": CATEGORY_DOMAIN, "target": HUNTER_TARGETS[0]},
            {"category": CATEGORY_HUNTER, "target": HUNTER_TARGETS[0], "double": True},
        ):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    normalize_queue([{**new_queue_item(), **changes}])

    def test_unresolved_claim_prevents_another_queue_claim(self):
        progress = Progress(pending=Reward(DAY, "resource", 3, 1, "coin"))
        with self.assertRaises(ValueError):
            next_queue_reward(240, DAY, [QueueItem("coin")], progress)


class TestDailyStaminaQueueStore(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = ProgressStore(Path(self.temporary.name) / "progress.json")

    def test_version_one_load_preserves_legacy_pending_and_can_save_current_version(self):
        legacy = {
            "version": 1,
            "ability_day": "2026-11-30",
            "cursor": 3,
            "pending": {"day": DAY, "kind": "ability", "target_id": 2, "units": 2},
        }
        self.store.path.write_text(json.dumps(legacy), encoding="utf-8")
        progress = self.store.load()
        self.assertEqual(progress.pending, Reward(DAY, "ability", 2, 2))
        self.assertEqual((progress.queue_day, progress.queue_counts), ("", {}))
        with self.assertRaisesRegex(ValueError, "请先确认"):
            next_queue_reward(240, DAY, [QueueItem("material")], progress)

        # 旧记录没有队列ID, 确认结果后不会给任意新建任务增加次数。
        confirmed = progress.confirmed()
        self.assertEqual(confirmed, Progress())
        self.store.save(confirmed)
        data = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"version", "pending", "queue_day", "queue_counts"})
        self.assertEqual(data["version"], 4)
        self.assertEqual(self.store.load(), confirmed)

    def test_single_material_pending_and_completed_counts_survive_reload(self):
        progress = Progress(
            pending=Reward(DAY, "ability", 5, 1, "material"),
            queue_day=DAY,
            queue_counts={"coin": 3},
        )
        self.store.save(progress)
        data = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(data, {"version": 4, **asdict(progress)})
        self.assertEqual(self.store.load(), progress)
        self.store.save(self.store.load().confirmed())
        self.assertEqual(self.store.load().queue_counts, {"coin": 3, "material": 1})

    def test_version_two_completion_is_retained_for_old_rows_without_category(self):
        old = {
            "version": 2,
            "ability_day": "",
            "cursor": 0,
            "pending": None,
            "queue_day": DAY,
            "queue_counts": {"old": 1},
        }
        self.store.path.write_text(json.dumps(old), encoding="utf-8")
        progress = self.store.load()
        items = normalize_queue([{"id": "old", "target": "甲硬币", "count": 1}])
        self.assertIsNone(next_queue_reward(240, DAY, items, progress))
        self.store.save(progress)
        self.assertEqual(self.store.load().queue_counts, {"old": 1})

    def test_version_three_migration_retains_queue_counts_and_uncertain_claim(self):
        pending = Reward(DAY, "ability", 2, 1, "material")
        old = {
            "version": 3,
            "ability_day": "2026-11-30",
            "cursor": 3,
            "pending": asdict(pending),
            "queue_day": DAY,
            "queue_counts": {"material": 1, "coin": 2},
        }
        self.store.path.write_text(json.dumps(old), encoding="utf-8")
        progress = self.store.load()
        self.assertEqual(
            progress,
            Progress(pending=pending, queue_day=DAY, queue_counts={"material": 1, "coin": 2}),
        )
        self.assertEqual(json.loads(self.store.path.read_text(encoding="utf-8")), old)
        with self.assertRaisesRegex(ValueError, "请先确认"):
            next_queue_reward(240, DAY, [QueueItem("material", count=2)], progress)

        # 升级保存仍保留待确认领取, 直到用户明确确认才推进该行进度。
        self.store.save(progress)
        migrated = json.loads(self.store.path.read_text(encoding="utf-8"))
        self.assertEqual(migrated, {"version": 4, **asdict(progress)})
        self.assertEqual(self.store.load(), progress)
        self.store.save(self.store.load().confirmed())
        self.assertEqual(self.store.load().queue_counts, {"material": 2, "coin": 2})

    def test_legacy_confirmation_does_not_change_current_queue_counts(self):
        progress = Progress(
            pending=Reward(DAY, "ability", 2, 2),
            queue_day=DAY,
            queue_counts={"material": 1},
        )
        self.assertEqual(
            progress.confirmed(), Progress(queue_day=DAY, queue_counts={"material": 1})
        )

    def test_invalid_queue_progress_does_not_reset_daily_completion(self):
        base = {"version": 2, **asdict(Progress())}
        changes = (
            {"queue_day": 1},
            {"queue_day": "invalid"},
            {"queue_counts": []},
            {"queue_day": DAY, "queue_counts": {"coin": -1}},
            {"queue_day": DAY, "queue_counts": {"coin": True}},
            {"queue_day": DAY, "queue_counts": {" ": 1}},
            {"queue_counts": {"coin": 1}},
        )
        for change in changes:
            with self.subTest(change=change):
                self.store.path.write_text(json.dumps({**base, **change}), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "记录损坏"):
                    self.store.load()

    def test_hunter_and_legacy_pilgrimage_pending_can_be_recovered_after_reload(self):
        for kind, name in (("hunter", HUNTER_TARGETS[0]), ("pilgrimage", "Good Boy Stamp")):
            with self.subTest(kind=kind):
                pending = Reward(DAY, kind, 1, 1, "boss", name)
                self.store.save(Progress(pending=pending))
                loaded = self.store.load()
                self.assertEqual(loaded.pending, pending)
                self.assertEqual(loaded.confirmed().queue_counts, {"boss": 1})


if __name__ == "__main__":
    unittest.main()
