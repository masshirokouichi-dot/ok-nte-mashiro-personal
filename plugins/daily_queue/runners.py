"""既存の追猎フローで一戦ずつ実行し, 報酬の進捗をキューで記録する。"""

from src.combat.BaseCombatTask import TeamSurvivalStatus
from src.tasks.AnomalyHunter import AnomalyHunter

from .hunter import get_hunter_targets, migrate_hunter_target


class _OwnedRunner:
    """在相同运行环境下使用独立实例, 不修改普通任务的持久配置。"""

    def __init__(self, owner):
        super().__init__(executor=owner.executor, app=owner._app)
        self.owner = owner
        self.scene = owner.scene
        self.config = {}
        self.info = owner.info


class QueueHunterRunner(_OwnedRunner, AnomalyHunter):
    """处理一个追猎目标, 仅把确认成功的领取记为完成。"""

    def run_once(self, reward):
        # 未知の対象を宿主の既定 Boss に置換せず, 入場前に停止する。
        target = migrate_hunter_target(reward.target_name)
        if target not in get_hunter_targets():
            raise ValueError("追猎目标无效, 请重新选择")
        self.config = {self.CONF_HUNTER_TARGET: target, self.CONF_CLAIM_REWARD_COUNT: 1}
        self.info_set("追猎目标", target)
        self.open_hunter_page()
        # 新しい入場 API は素材名を直接受け取る。第2引数は再表示フラグ。
        self.start_hunter_attempt(target)
        self.wait_in_team(settle_time=0.25)
        if not self.do_combat_and_claim():
            return False
        self.exit_anomaly()
        self.click_nearest_map_teleport()
        self.wait_in_team(time_out=300, settle_time=1)
        return True

    def do_combat_and_claim(self):
        """复用现有战斗和宝箱搜索, 在持久化记录保护下点击领奖按钮。"""
        if not self.rotate_and_find_treasure():
            if not self.walk_until_combat(run=True, delay=1):
                return False
            if self.combat_once(retarget_turn=False) is TeamSurvivalStatus.WIPED:
                self.operate_click(0.5008, 0.7757)
                self.wait_in_team(time_out=60)
                return False
        if not self.walk_to_boss_treasure():
            return False
        if not self.wait_until(
            self.is_claim_btn_ready,
            pre_action=lambda: self.send_interac(handle_claim=False),
            time_out=5,
            raise_if_not_found=False,
        ):
            return False

        def claim():
            return bool(
                self.wait_until(
                    self.is_in_team,
                    pre_action=lambda: self.operate_click(0.609, 0.659, after_sleep=2),
                    time_out=20,
                    settle_time=0.5,
                    raise_if_not_found=False,
                )
            )

        return self.owner.claim_with_tracking(claim)
