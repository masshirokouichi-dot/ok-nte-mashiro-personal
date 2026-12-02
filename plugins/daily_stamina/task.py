"""复用现有异象界域操作的每日体力分配任务。"""

from dataclasses import replace
from datetime import UTC, datetime

from ok import CannotFindException
from ok.util.config import Config
from ok.util.file import get_relative_path

from src.tasks.AnomalyPilgrimage import AnomalyPilgrimage
from src.tasks.AnomalyTask import AnomalyTask

from .config_io import save_config
from .planner import Progress, ProgressStore, Reward, game_day
from .queue import CONF_QUEUE, next_queue_reward, normalize_queue


class DailyStaminaTask(AnomalyTask):
    """按界面中的优先级顺序, 领取每行设置次数的奖励。"""

    CONF_QUEUE = CONF_QUEUE
    CONF_RESET_HOUR = "每日重置小时"
    CONF_UTC_OFFSET = "服务器 UTC 时差"
    CONF_PENDING_RESULT = "上次中断的领取"
    RESULT_UNKNOWN = "尚未确认"
    RESULT_CLAIMED = "确认已领取"
    RESULT_NOT_CLAIMED = "确认未领取"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.description = "按列表从上到下执行, 每条任务可选择界域、追猎或巡礼及目标"
        self.support_schedule_task = True
        self.instructions = (
            "点击右上角“添加任务”, 在列表末尾添加一条甲硬币任务, 默认1次。\n"
            "第一行选择界域、追猎或巡礼和对应目标, 第二行设置材料序号与次数。\n"
            "拖动任务的空白区域调整优先级, 按列表从上到下执行。\n"
            "同一天再次运行会跳过已完成的次数; 上方任务体力不足时暂停整个队列。\n"
            "巡礼本周可领取次数耗尽时, 本次跳过该任务并继续后面的任务。\n"
            "每日重置时间与领奖中断恢复可在列表下方“更多设置”中调整。"
        )
        self._progress = Progress()
        self._progress_store = None
        self._active_reward = None
        self._active_routine_task = None
        self._runners = {}

    @property
    def group_name(self):
        """保留宿主设置的任务分组名称。"""
        return getattr(self, "_group_name", None)

    @group_name.setter
    def group_name(self, value):
        self._group_name = value
        # 宿主先设置导入标识, 再将清单中的名称传到这里。
        if value is not None and getattr(self, "import_namespace", None):
            self.name = value

    @classmethod
    def setup_config(cls, instance, daily=False):
        """仅公开专用配置, 不混入普通任务的奖励次数设置。"""
        instance.default_config.update(
            {
                cls.CONF_QUEUE: [],
                cls.CONF_ABILITY_ID: 1,
                cls.CONF_RESET_HOUR: 5,
                cls.CONF_UTC_OFFSET: 8,
                cls.CONF_PENDING_RESULT: cls.RESULT_UNKNOWN,
            }
        )
        instance.config_type.update(
            {
                cls.CONF_QUEUE: {"hidden": True},
                cls.CONF_ABILITY_ID: {"hidden": True, "min": 1, "max": 5},
                cls.CONF_RESET_HOUR: {"min": 0, "max": 23},
                cls.CONF_UTC_OFFSET: {"min": -12, "max": 14},
                cls.CONF_PENDING_RESULT: {
                    "type": "drop_down",
                    "options": [cls.RESULT_UNKNOWN, cls.RESULT_CLAIMED, cls.RESULT_NOT_CLAIMED],
                },
            }
        )
        instance.config_description.update(
            {
                cls.CONF_QUEUE: "按列表从上到下执行, 新增任务默认为甲硬币1次",
                cls.CONF_ABILITY_ID: "异能升级材料列表中的第几项 (1-5), 每天双倍领取一次",
                cls.CONF_RESET_HOUR: "按服务器时区计算新的一天, 请按账号区服设置 (0-23)",
                cls.CONF_UTC_OFFSET: "服务器相对UTC的小时差, 中国区可设为8",
                cls.CONF_PENDING_RESULT: (
                    "仅在上次领奖中断且结果不明时使用。检查游戏后选择已领取或未领取; "
                    "处理后自动恢复为尚未确认。"
                ),
            }
        )

    def create_import_page(self, parent):
        """使用宿主的扩展入口, 将改动限制在本插件的任务详情页。"""
        from .ui import DailyStaminaPage

        return DailyStaminaPage(self, parent)

    def pilgrimage_targets(self):
        """复用已初始化巡礼任务的选项, 避免在界面中扫描素材文件。"""
        task = self.get_task_by_class(AnomalyPilgrimage)
        schema = getattr(task, "config_type", {})
        if not isinstance(schema, dict):
            return ()
        values = schema.get(AnomalyPilgrimage.CONF_TARGET, {}).get("options_available", ())
        return tuple(values) if isinstance(values, (list, tuple)) else ()

    def current_game_day(self):
        """真实日期使用带时区的时间对象。"""
        return game_day(
            datetime.now(UTC),
            self.config[self.CONF_RESET_HOUR],
            self.config[self.CONF_UTC_OFFSET],
        )

    def create_progress_store(self):
        """在执行线程读写进度, 不在界面初始化期间进行文件操作。"""
        return ProgressStore(get_relative_path(Config.config_folder, "DailyStaminaProgress.json"))

    def do_run(self) -> bool | None:
        self._progress_store = self.create_progress_store()
        self._progress = self._progress_store.load()
        self._resolve_pending()
        # 运行期间禁用界面编辑, 固定本次执行的任务顺序。
        items = normalize_queue(self.config.get(self.CONF_QUEUE, []))
        if not items:
            self.log_info("尚未添加任务, 请先点击添加任务")
            return None
        completed = False
        unavailable = set()
        while True:
            self.sleep_check()
            day = self.current_game_day()
            candidates = [item for item in items if item.id not in unavailable]
            if next_queue_reward(10**9, day, candidates, self._progress) is None:
                self.log_info(
                    "本次可执行任务已处理, 部分巡礼任务本周次数已耗尽"
                    if unavailable
                    else "今日队列中的任务已全部完成"
                )
                return True if completed else None
            self.ensure_main(check_exit=True)
            self.open_f1_domain()
            stamina = self.get_stamina()
            if stamina < 0:
                raise CannotFindException("无法识别当前体力, 已停止分配")
            reward = next_queue_reward(stamina, self.current_game_day(), candidates, self._progress)
            if reward is None:
                self.log_info("体力不足以执行当前任务, 保留队列顺序并停止本次运行")
                self.ensure_main(check_exit=True)
                return True if completed else None
            item = next(item for item in items if item.id == reward.task_id)
            self.info_set("当前任务", f"{items.index(item) + 1}. {item.category} / {item.target}")
            result = self._run_reward(reward, stamina)
            if result is None:
                unavailable.add(item.id)
                self.log_info("本周巡礼可领取次数已耗尽, 本次跳过该任务")
                continue
            if not result:
                return False
            completed = True

    def _resolve_pending(self):
        """不自动重试结果不明的领取, 根据用户确认结果恢复。"""
        resolution = self.config[self.CONF_PENDING_RESULT]
        if self._progress.pending is not None:
            if resolution == self.RESULT_CLAIMED:
                progress = self._progress.confirmed()
            elif resolution == self.RESULT_NOT_CLAIMED:
                progress = replace(self._progress, pending=None)
            else:
                raise ValueError(
                    "上次领奖时中断, 领取结果尚未确认。请检查游戏, "
                    "在“上次中断的领取”中选择确认已领取或确认未领取后重试。"
                )
            self._progress_store.save(progress)
            self._progress = progress
        if resolution != self.RESULT_UNKNOWN:
            dict.__setitem__(self.config, self.CONF_PENDING_RESULT, self.RESULT_UNKNOWN)
            # 按与界面保存相同的顺序消费确认标记, 仅在执行线程等待保存完成。
            save_config(self.config).result()

    def _run_reward(self, reward: Reward, stamina: int) -> bool | None:
        """用临时配置复用现有移动和入场流程, 不保存普通任务的配置。"""
        if reward.kind in ("hunter", "pilgrimage"):
            return self._run_boss_reward(reward)
        original_config = self.config
        self._queue_user_config = original_config
        self.config = dict(original_config)
        self._active_reward = reward
        self.config[self.CONF_TASK_TYPE] = {
            "ability": self.TASK_ABILITY,
            "arc": self.TASK_ARC,
            "console": self.TASK_CONSOLE,
            "resource": self.TASK_EXP_COIN,
        }[reward.kind]
        self.config[self.CONF_ABILITY_ID] = reward.target_id
        self.config[self.CONF_ARC_ID] = reward.target_id
        self.config[self.CONF_CONSOLE_ID] = reward.target_id
        self.config[self.CONF_EXP_TARGET] = self.TASK_ID_TO_CONFIG_VALUE[self.TASK_EXP_COIN].get(
            reward.target_id
        )
        self.config[self.CONF_CLAIM_REWARD_COUNT] = reward.units
        # 每次更换目标时清除上一次的体力计划。
        for key in ("当前体力", "must use stamina", "双倍次数", "单倍次数"):
            self.info.pop(key, None)
        self.info_set("当前体力", stamina)
        self.info_set("双倍次数", reward.units // 2)
        self.info_set("单倍次数", reward.units % 2)
        self.info_set("任务类型", self.config[self.CONF_TASK_TYPE])
        self.info_set("本次消耗体力", reward.stamina_cost)
        try:
            if self.enter_anomaly(reward.target_id - 1) is not True:
                return False
            self.wait_in_team()
            self.sleep(1)
            if not self.do_combat_and_claim(reward.units == 2):
                return False
            self.wait_click_confirm(range=(0.4074, 0.8174, 0.4578, 0.9056))
            return True
        finally:
            self.config = original_config
            self._active_reward = None

    def create_runner(self, kind):
        """在后台初始化独立于普通任务的运行状态。"""
        from .runners import QueueHunterRunner, QueuePilgrimageRunner

        runners = getattr(self, "_runners", None)
        if runners is None:
            self._runners = runners = {}
        if kind not in runners:
            runner_type = QueueHunterRunner if kind == "hunter" else QueuePilgrimageRunner
            runners[kind] = runner_type(self)
        return runners[kind]

    def _run_boss_reward(self, reward):
        runner = self.create_runner(reward.kind)
        original_delegate = getattr(self, "_active_routine_task", None)
        original_interval = self.sleep_check_interval
        self._active_routine_task = runner
        self.sleep_check_interval = runner.sleep_check_interval
        self._active_reward = reward
        runner.info = self.info
        if hasattr(self, "next_monthly_card_start"):
            runner.next_monthly_card_start = self.next_monthly_card_start
        self.info_set("本次消耗体力", reward.stamina_cost)
        try:
            return runner.run_once(reward)
        finally:
            if hasattr(self, "next_monthly_card_start"):
                self.next_monthly_card_start = runner.next_monthly_card_start
            self._active_reward = None
            self._active_routine_task = original_delegate
            self.sleep_check_interval = original_interval

    def sleep_check(self):
        """与日常任务一样, 将中断检查交给当前实际战斗的子任务。"""
        active = getattr(self, "_active_routine_task", None)
        if active is not None:
            return active.sleep_check()
        return super().sleep_check()

    def do_combat_and_claim(self, double: bool):
        """记录领奖按钮点击前后的状态, 仅在确认结果画面后计为完成。"""
        self.walk_until_combat(run=True, delay=1)
        self.combat_once()
        self.rotate_and_find_treasure()

        def find_reward():
            self.walk_to_treasure()
            self.send_interac(handle_claim=False)
            return self.find_all_claim()

        claims = self.retry_on_action(find_reward)
        if not claims or (double and len(claims) < 2):
            self.log_warning("未找到所需的领取按钮, 本次未记录为完成")
            return False

        box = (
            max(claims, key=lambda value: value.x)
            if double
            else min(claims, key=lambda value: value.x)
        )

        def claim():
            self.operate_click(box.copy(x_offset=box.width * 3))
            result_box = self.box_of_screen(0.4074, 0.8174, 0.4578, 0.9056, hcenter=True)
            return self.wait_until(
                lambda: not self.find_all_claim() and self.find_confirm(box=result_box),
                time_out=12,
                settle_time=0.5,
                raise_if_not_found=False,
            )

        return self.claim_with_tracking(claim)

    def claim_with_tracking(self, claim):
        """各分类共用同一套领取事务, 结果不明时不自动再次领取。"""
        reward = replace(self._active_reward, day=self.current_game_day())
        if reward.task_id and reward.day != self._active_reward.day:
            self.log_warning("已跨每日重置时间, 本次停止领取; 再次运行会从队列顶部开始")
            return False
        if (
            not reward.task_id
            and reward.kind == "resource"
            and self._progress.ability_day != reward.day
        ):
            # 战斗期间跨日时, 先领取新一天的异能材料。
            self.log_warning("已跨每日重置时间, 本次停止领取; 再次运行会先领取异能材料")
            return False
        pending_progress = replace(self._progress, pending=reward)
        self._progress_store.save(pending_progress)
        self._progress = pending_progress
        if not claim():
            raise ValueError("无法确认领取结果, 已保存中断记录, 请检查游戏后确认")
        progress = self._progress.confirmed()
        self._progress_store.save(progress)
        self._progress = progress
        return True
