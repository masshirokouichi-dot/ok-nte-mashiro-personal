"""每次复用现有追猎或巡礼流程执行一场, 领取进度由队列记录。"""

from ok import og

from src.combat.BaseCombatTask import TeamSurvivalStatus
from src.tasks.AnomalyHunter import AnomalyHunter
from src.tasks.AnomalyPilgrimage import AnomalyPilgrimage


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
        target = reward.target_name
        if target not in self.HUNTER_TARGETS:
            raise ValueError("追猎目标无效, 请重新选择")
        self.config = {self.CONF_HUNTER_TARGET: target, self.CONF_CLAIM_REWARD_COUNT: 1}
        self.info_set("追猎目标", target)
        self.open_hunter_page()
        self.start_hunter_attempt(target, self.get_target_idx(target))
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


class QueuePilgrimageRunner(_OwnedRunner, AnomalyPilgrimage):
    """通过游戏画面确认本周剩余次数, 仅执行一次选定的巡礼。"""

    def run_once(self, reward):
        self.config = {self.CONF_TARGET: [reward.target_name]}
        self.resolve_targets()
        available = False

        def enter():
            nonlocal available
            self.open_target_list()
            remaining = self.read_remaining_attempts()
            self.info_set("本周巡礼剩余次数", remaining)
            available = remaining > 0
            if available:
                self.enter_target_from_list(reward.target_name)

        try:
            if not self.retry_full_entry(enter):
                return False
            if not available:
                # 周次数耗尽不计入完成次数, 由调用方仅在本轮跳过该行。
                return None
            if not self.run_target_combat(reward.target_name):
                self.exit_target()
                return False
            if not self.claim_target_reward():
                return False
            return self.exit_target()
        finally:
            if og.my_app is not None:
                og.my_app.release_openvino_model("general")

    def claim_target_reward(self):
        """观察到巡礼结果按钮后, 才推进队列的领取次数。"""
        claim_box = self.box_of_screen(*self.REWARD_CLAIM_BOX, hcenter=True)

        def find_reward():
            if self.find_confirm(box=claim_box):
                return True
            self.walk_to_box(
                find_function=self.find_boss_claim,
                end_condition=self.find_interac,
                x_threshold=0.1,
            )
            self.send_interac(handle_claim=False)
            return self.wait_until(
                lambda: self.find_confirm(box=claim_box),
                time_out=5,
                raise_if_not_found=False,
            )

        if not self.find_confirm(box=claim_box):
            self.rotate_and_find(find=self.find_boss_claim, interrupt=self.find_interac, count=8)
        if not self.retry_on_action(find_reward):
            return False

        def claim():
            self.wait_click_confirm(range=self.REWARD_CLAIM_BOX)
            exit_box = self.box_of_screen(*self.REWARD_EXIT_BOX, hcenter=True)
            retry_box = self.box_of_screen(*self.REWARD_RETRY_BOX, hcenter=True)
            return bool(
                self.wait_until(
                    lambda: self.find_confirm(box=exit_box) and self.find_confirm(box=retry_box),
                    time_out=20,
                    settle_time=0.5,
                    raise_if_not_found=False,
                )
            )

        return self.owner.claim_with_tracking(claim)
