"""独立于界面操作的奖励规划和领取记录。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REWARD_COST = 40


@dataclass(frozen=True)
class Reward:
    """1回の戦闘で受け取る報酬の回数と対象を保持する。"""

    day: str
    kind: str
    target_id: int
    units: int
    task_id: str = ""
    target_name: str = ""

    @property
    def stamina_cost(self) -> int:
        """追猎は60体力, 界域は40体力で計算し, 旧版の中断記録にも対応する。"""
        cost = 60 if self.kind in ("hunter", "pilgrimage") else REWARD_COST
        return cost * self.units


@dataclass(frozen=True)
class Progress:
    """按游戏日期记录队列完成次数, 并保留结果尚未确认的领取。"""

    pending: Reward | None = None
    queue_day: str = ""
    queue_counts: dict[str, int] = field(default_factory=dict)

    def confirmed(self) -> Progress:
        """仅将已确认领取的奖励计入完成记录。"""
        if self.pending is None:
            raise ValueError("没有等待确认的领取记录")
        if not self.pending.task_id:
            # 旧记录没有稳定的队列ID, 人工确认后只清除中断记录, 不记到任何当前任务。
            return replace(self, pending=None)

        # 受け取りの確定後にだけ加算する。2倍受け取りは2回分として記録する。
        counts = dict(self.queue_counts) if self.queue_day == self.pending.day else {}
        task_id = self.pending.task_id
        counts[task_id] = counts.get(task_id, 0) + self.pending.units
        return replace(
            self,
            queue_day=self.pending.day,
            queue_counts=counts,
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
            if type(version) is not int or version not in (1, 2, 3, 4):
                raise ValueError("未知的记录版本")
            # 旧版本的固定分配字段不再参与运行, 只保留仍有意义的队列和中断记录。
            pending = Reward(**data["pending"]) if data["pending"] is not None else None
            if pending is not None:
                date.fromisoformat(pending.day)
                limits = {
                    "resource": 3,
                    "ability": 5,
                    "arc": 5,
                    "console": 6,
                    "hunter": 7,
                    "pilgrimage": 1,  # 旧版の未確認報酬を手動確認するためだけに残す。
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
            return Progress(pending=pending, queue_day=queue_day, queue_counts=queue_counts)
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
                json.dump({"version": 4, **asdict(progress)}, output, ensure_ascii=False, indent=2)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, self.path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
