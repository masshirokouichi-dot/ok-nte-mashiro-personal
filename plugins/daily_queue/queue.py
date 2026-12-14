"""可编辑的体力任务列表, 显示顺序即执行优先级。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from uuid import uuid4

from .hunter import get_hunter_targets, migrate_hunter_target
from .planner import REWARD_COST, Progress, Reward

CONF_QUEUE = "任务队列"
CATEGORY_DOMAIN = "界域"
CATEGORY_HUNTER = "追猎"
CATEGORY_OPTIONS = (CATEGORY_DOMAIN, CATEGORY_HUNTER)
TARGET_OPTIONS = ("甲硬币", "角色经验", "弧盘经验", "异能升级材料", "弧盘突破材料", "空幕")
RESOURCE_TARGETS = {"角色经验": 1, "弧盘经验": 2, "甲硬币": 3}
MATERIAL_KINDS = {"异能升级材料": "ability", "弧盘突破材料": "arc", "空幕": "console"}


def target_options(category: str, hunter_targets=None) -> tuple[str, ...]:
    """日常キューで選択できる界域と追猎の対象を返す。"""
    if category == CATEGORY_DOMAIN:
        return TARGET_OPTIONS
    if category == CATEGORY_HUNTER:
        return get_hunter_targets() if hunter_targets is None else tuple(hunter_targets)
    raise ValueError("未知的体力本分类")


@dataclass(frozen=True)
class QueueItem:
    """使用固定ID跟踪每一行的领取次数, 排序后仍对应同一条任务。"""

    id: str
    target: str = "甲硬币"
    count: int = 1
    target_id: int = 1
    # 旧設定をそのまま読み込めるように保持する。受け取り方法は実行時に決める。
    double: bool = False
    category: str = CATEGORY_DOMAIN


def new_queue_item() -> dict:
    """每次添加都创建一条独立的“甲硬币, 1次”任务。"""
    return asdict(QueueItem(id=uuid4().hex))


def normalize_queue(raw, *, hunter_targets=None) -> list[QueueItem]:
    """巡礼を除去し, 旧追猎名を変換しても順序と進捗用 ID を維持する。"""
    if not isinstance(raw, list):
        raise ValueError("任务队列必须是列表")
    items = []
    identifiers = set()
    fields = {"id", "target", "count", "target_id", "double", "category"}
    for index, value in enumerate(raw, 1):
        if not isinstance(value, dict) or set(value) - fields:
            raise ValueError(f"第{index}条任务格式错误")
        # 旧版の巡礼行だけを除外し, 他の行の順序と進捗用 ID は維持する。
        if value.get("category") == "巡礼":
            continue
        identifier = value.get("id")
        if (
            not isinstance(identifier, str)
            or not identifier.strip()
            or identifier in identifiers
        ):
            raise ValueError(f"第{index}条任务编号为空或重复")
        target = value.get("target", "甲硬币")
        category = value.get("category", CATEGORY_DOMAIN)
        count = value.get("count", 1)
        target_id = value.get("target_id", 1)
        double = value.get("double", False)
        if not isinstance(category, str) or category not in CATEGORY_OPTIONS:
            raise ValueError(f"第{index}条任务的体力本分类无效")
        if category == CATEGORY_HUNTER and isinstance(target, str):
            target = migrate_hunter_target(target)
        valid_targets = target_options(category, hunter_targets)
        if (
            not isinstance(target, str)
            or not target.strip()
            or target not in valid_targets
        ):
            raise ValueError(f"第{index}条任务的奖励目标无效")
        if type(count) is not int or not 1 <= count <= 999:
            raise ValueError(f"第{index}条任务次数必须在1到999之间")
        maximum = 6 if category == CATEGORY_DOMAIN and target == "空幕" else 5
        if type(target_id) is not int or not 1 <= target_id <= maximum:
            raise ValueError(f"第{index}条任务的材料序号必须在1到{maximum}之间")
        if type(double) is not bool:
            raise ValueError(f"第{index}条任务的双倍领取设置无效")
        if category != CATEGORY_DOMAIN and double:
            raise ValueError(f"第{index}条任务的分类不支持双倍领取")
        items.append(QueueItem(identifier, target, count, target_id, double, category))
        identifiers.add(identifier)
    return items


def next_queue_reward(
    stamina: int,
    day: str,
    items: list[QueueItem],
    progress: Progress,
) -> Reward | None:
    """执行最上方未完成的任务, 体力不足时也不跳到下方任务。"""
    if progress.pending is not None:
        raise ValueError("请先确认上次中断的领取结果")
    if type(stamina) is not int or stamina < 0:
        raise ValueError("当前体力必须是非负整数")
    date.fromisoformat(day)
    counts = progress.queue_counts if progress.queue_day == day else {}
    for item in items:
        if item.category not in CATEGORY_OPTIONS:
            raise ValueError("日常队列仅支持界域和追猎")
        remaining = item.count - counts.get(item.id, 0)
        if remaining <= 0:
            continue
        if item.category == CATEGORY_HUNTER:
            if stamina < 60:
                return None
            # 新版は一覧の位置ではなく素材名で移動するため, 序号を実行に使わない。
            return Reward(day, "hunter", 1, 1, item.id, item.target)
        # 残り回数と現在の体力に合わせ, 2回分に足りなければ1回分を受け取る。
        units = min(2, remaining, stamina // REWARD_COST)
        if units == 0:
            return None
        if item.target in MATERIAL_KINDS:
            return Reward(day, MATERIAL_KINDS[item.target], item.target_id, units, item.id)
        return Reward(day, "resource", RESOURCE_TARGETS[item.target], units, item.id)
    return None
