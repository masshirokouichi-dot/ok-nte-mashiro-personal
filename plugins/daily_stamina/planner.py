"""独立于界面操作的奖励规划和领取记录。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REWARD_COST = 40
# 4个位置按角色经验:弧盘经验:甲硬币=1:1:2分配, 余量从甲硬币开始。
RESOURCE_CYCLE = (3, 1, 2, 3)


@dataclass(frozen=True)
class Reward:
    """以40点体力为单位表示一次战斗领取的奖励。"""

    day: str
    kind: str
    target_id: int
    units: int
    task_id: str = ""
    target_name: str = ""

    @property
    def stamina_cost(self) -> int:
        """追猎和巡礼按现有任务每次60体力计算, 界域每次40体力。"""
        cost = 60 if self.kind in ("hunter", "pilgrimage") else REWARD_COST
        return cost * self.units


@dataclass(frozen=True)
class Progress:
    """分离日期和分配位置, 跨日时保留未用完的分配进度。"""

    ability_day: str = ""
    cursor: int = 0
    pending: Reward | None = None
    queue_day: str = ""
    queue_counts: dict[str, int] = field(default_factory=dict)

    def confirmed(self) -> Progress:
        """仅将已确认领取的奖励计入完成记录。"""
        if self.pending is None:
            raise ValueError("没有等待确认的领取记录")
        if self.pending.task_id:
            # 单倍与双倍都按一次战斗计数, 与旧版固定分配状态分开记录。
            counts = dict(self.queue_counts) if self.queue_day == self.pending.day else {}
            counts[self.pending.task_id] = counts.get(self.pending.task_id, 0) + 1
            return replace(
                self,
                queue_day=self.pending.day,
                queue_counts=counts,
                pending=None,
            )
        if self.pending.kind == "ability":
            return replace(self, ability_day=self.pending.day, pending=None)
        return replace(
            self,
            cursor=(self.cursor + self.pending.units) % len(RESOURCE_CYCLE),
            pending=None,
        )


def game_day(now: datetime, reset_hour: int, utc_offset: int) -> str:
    """根据配置的服务器时间划分日期, 不依赖操作系统时区。"""
    if now.tzinfo is None:
        raise ValueError("日期必须包含时区")
    if not 0 <= reset_hour <= 23 or not -12 <= utc_offset <= 14:
        raise ValueError("每日重置小时或服务器时区超出范围")
    local = now.astimezone(timezone(timedelta(hours=utc_offset)))
    return (local - timedelta(hours=reset_hour)).date().isoformat()


def next_reward(stamina: int, day: str, ability_id: int, progress: Progress) -> Reward | None:
    """优先领取异能材料, 其余按持久化的1:1:2顺序消耗。"""
    if progress.pending is not None:
        raise ValueError("请先确认上次中断的领取结果")
    units = stamina // REWARD_COST
    if progress.ability_day != day:
        # 体力不足80时不改为单倍, 而是等待指定的双倍领取。
        return Reward(day, "ability", ability_id, 2) if units >= 2 else None
    if units < 1:
        return None
    target_id = RESOURCE_CYCLE[progress.cursor]
    next_id = RESOURCE_CYCLE[(progress.cursor + 1) % len(RESOURCE_CYCLE)]
    count = 2 if units >= 2 and target_id == next_id else 1
    return Reward(day, "resource", target_id, count)


class ProgressStore:
    """以原子方式保存记录, 避免写入中断或保存失败导致已领取记录丢失。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> Progress:
        if not self.path.exists():
            return Progress()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            version = data["version"]
            if type(version) is not int or version not in (1, 2, 3):
                raise ValueError("未知的记录版本")
            ability_day = data["ability_day"]
            if not isinstance(ability_day, str):
                raise ValueError("日期格式错误")
            if ability_day:
                date.fromisoformat(ability_day)
            cursor = data["cursor"]
            if type(cursor) is not int or not 0 <= cursor < len(RESOURCE_CYCLE):
                raise ValueError("配分位置错误")
            pending = Reward(**data["pending"]) if data["pending"] is not None else None
            if pending is not None:
                date.fromisoformat(pending.day)
                limits = {
                    "resource": 3,
                    "ability": 5,
                    "arc": 5,
                    "console": 6,
                    "hunter": 7,
                    "pilgrimage": 1,
                }
                max_id = limits.get(pending.kind, 0)
                if (
                    pending.kind not in limits
                    or type(pending.target_id) is not int
                    or not 1 <= pending.target_id <= max_id
                    or type(pending.units) is not int
                    or pending.units not in (1, 2)
                    or not isinstance(pending.task_id, str)
                    or (pending.task_id and not pending.task_id.strip())
                    or (version == 1 and pending.task_id)
                    or (not pending.task_id and pending.kind == "ability" and pending.units != 2)
                    or not isinstance(pending.target_name, str)
                    or (
                        pending.kind in ("hunter", "pilgrimage")
                        and (pending.units != 1 or not pending.target_name.strip())
                    )
                ):
                    raise ValueError("领取内容错误")
            queue_day = ""
            queue_counts = {}
            if version >= 2:
                queue_day = data["queue_day"]
                queue_counts = data["queue_counts"]
                if not isinstance(queue_day, str):
                    raise ValueError("任务队列日期格式错误")
                if queue_day:
                    date.fromisoformat(queue_day)
                if not isinstance(queue_counts, dict) or any(
                    not isinstance(key, str)
                    or not key.strip()
                    or type(value) is not int
                    or value < 0
                    for key, value in queue_counts.items()
                ):
                    raise ValueError("任务队列次数错误")
                if queue_counts and not queue_day:
                    raise ValueError("任务队列记录缺少日期")
            return Progress(ability_day, cursor, pending, queue_day, queue_counts)
        except (ValueError, KeyError, TypeError) as error:
            # 记录损坏时不自动重置, 避免误判为未领取而重复消耗。
            raise ValueError("每日体力领取记录损坏, 已停止以避免重复领取") from error

    def save(self, progress: Progress) -> None:
        """将保存失败传递给调用方, 无法写入记录时不继续领取。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.stem}.",
                suffix=".tmp",
                delete=False,
            ) as output:
                temporary_path = Path(output.name)
                json.dump({"version": 3, **asdict(progress)}, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, self.path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
