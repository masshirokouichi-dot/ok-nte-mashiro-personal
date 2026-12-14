"""复用现有副本流程, 按优先级执行日常队列任务。"""

from dataclasses import asdict, replace
from datetime import UTC, datetime

from ok import CannotFindException, Logger, WaitFailedException
from ok.util.config import Config
from ok.util.file import get_relative_path

from src.tasks.AnomalyTask import AnomalyTask

from .config_io import save_config
from .hunter import get_hunter_targets
from .integration import CONF_ROUTINE_SELECTION
from .planner import Progress, ProgressStore, Reward, game_day
from .queue import CONF_QUEUE, next_queue_reward, normalize_queue


class DailyStaminaTask(AnomalyTask):
    """按界面中的优先级顺序, 领取每行设置次数的奖励。"""

    _daily_queue_plugin = True

    CONF_QUEUE = CONF_QUEUE
    CONF_ROUTINE_SELECTION = CONF_ROUTINE_SELECTION
    CONF_RESET_HOUR = "每日重置小时"
    CONF_UTC_OFFSET = "服务器 UTC 时差"
    CONF_PENDING_RESULT = "上次中断的领取"
    RESULT_UNKNOWN = "尚未确认"
    RESULT_CLAIMED = "确认已领取"
    RESULT_NOT_CLAIMED = "确认未领取"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.description = "自动按列表从上到下进行任务"
        # 計画実行は日常タスク側から行い, キュー単独の作成候補には表示しない。
        self.support_schedule_task = False
        # 宿主根据此字段决定是否显示使用说明按钮, 队列页面不再提供说明弹窗。
        self.instructions = None
        self._progress = Progress()
        self._progress_store = None
        self._active_reward = None
        self._active_routine_task = None
        self._runners = {}
        # UI 作成前に対象一覧を用意し, コンボボックスで素材ディレクトリを読まない。
        self._hunter_targets = get_hunter_targets()

    def hunter_targets(self):
        """初期化済みの対象一覧を UI に渡し, ファイル操作を発生させない。"""
        return self._hunter_targets

    @property
    def group_name(self):
        """ホストの既存の体力本グループにタスクを追加する。"""
        return "体力本"

    @group_name.setter
    def group_name(self, value):
        # 表示名はマニフェストに合わせ, グループ名には使用しない。
        if value is not None and getattr(self, "import_namespace", None):
            self.name = value

    def on_create(self):
        # クラスの参照だけでは登録せず, ホストの初期化完了後に連携する。
        super().on_create()
        _install_host_integration(self)

    @classmethod
    def setup_config(cls, instance, daily=False):
        """仅公开专用配置, 不混入普通任务的奖励次数设置。"""
        instance.default_config.update(
            {
                cls.CONF_QUEUE: [],
                # 初回は空の辞書とし, 日常一覧での選択状態と位置を後から保存する。
                cls.CONF_ROUTINE_SELECTION: {},
                cls.CONF_RESET_HOUR: 5,
                cls.CONF_UTC_OFFSET: 8,
                cls.CONF_PENDING_RESULT: cls.RESULT_UNKNOWN,
            }
        )
        instance.config_type.update(
            {
                cls.CONF_QUEUE: {"hidden": True},
                cls.CONF_ROUTINE_SELECTION: {"hidden": True},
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
                cls.CONF_ROUTINE_SELECTION: "保存日常任务列表中的勾选状态和位置, 启动后自动恢复",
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
        # 実行前に旧名称を移行し, 進捗に使う各行の ID は変えない。
        raw = self.config.get(self.CONF_QUEUE, [])
        items = normalize_queue(raw)
        cleaned = [asdict(item) for item in items]
        if cleaned != raw:
            dict.__setitem__(self.config, self.CONF_QUEUE, cleaned)
            save_config(self.config).result()
        if not items:
            self.log_info("尚未添加任务, 请先点击添加任务")
            return None
        completed = False
        while True:
            self.sleep_check()
            day = self.current_game_day()
            if next_queue_reward(10**9, day, items, self._progress) is None:
                self.log_info("今日队列中的任务已全部完成")
                return True if completed else None
            self.ensure_main(check_exit=True)
            self.open_f1_domain()
            stamina = self.get_stamina()
            if stamina < 0:
                raise CannotFindException("无法识别当前体力, 已停止分配")
            reward = next_queue_reward(stamina, self.current_game_day(), items, self._progress)
            if reward is None:
                self.log_info("体力不足以执行当前任务, 保留队列顺序并停止本次运行")
                self.ensure_main(check_exit=True)
                return True if completed else None
            item = next(item for item in items if item.id == reward.task_id)
            self.info_set("当前任务", f"{items.index(item) + 1}. {item.category} / {item.target}")
            result = self._run_reward(reward, stamina)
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

    def _run_reward(self, reward: Reward, stamina: int) -> bool:
        """用临时配置复用现有移动和入场流程, 不保存普通任务的配置。"""
        if reward.kind == "hunter":
            return self._run_boss_reward(reward)
        # 旧版の報酬や不明な種別で, 実行設定を変更しない。
        if reward.kind not in ("ability", "arc", "console", "resource"):
            raise ValueError("日常队列不支持此奖励类型")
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
            if not self._enter_domain_from_open_page(reward.kind, reward.target_id - 1):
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

    def _enter_domain_from_open_page(self, kind: str, idx: int) -> bool:
        """体力を確認した界域画面から続けて入場する。"""
        domain = self.pos.panels.f1.domain
        tabs = {
            "ability": domain.skill,
            "arc": domain.arc,
            "console": domain.console,
            "resource": domain.exp,
        }
        try:
            self.operate_click(*tabs[kind], after_sleep=0.5)
            # ホストと同じ位置で「前往」を探し, 選んだタブの入口に移動する。
            entry_area = self.box_of_screen(0.925, 0.190, 0.982, 0.760)
            entries = self.wait_until(
                lambda: self.find_confirms(entry_area), time_out=10, raise_if_not_found=True
            )
            self.operate_click(min(entries, key=lambda entry: entry.y))
            self.click_traval_button()
            self.wait_in_team(time_out=300)
            # 転送後のステージ選択と入場判定はホストに任せる。
            self.enter_anomaly_from_interac(idx)
        except (CannotFindException, WaitFailedException):
            # 画面の認識や入場に失敗した場合は, メイン画面からやり直す。
            self.log_warning("从当前界域页入场失败, 重新执行完整入场流程")
            return self.enter_anomaly(idx) is True
        return True

    def create_runner(self, kind):
        """通常タスクとは独立した追猎の実行状態を作る。"""
        from .runners import QueueHunterRunner

        if kind != "hunter":
            raise ValueError("日常队列仅支持界域和追猎")
        runners = getattr(self, "_runners", None)
        if runners is None:
            self._runners = runners = {}
        if kind not in runners:
            runners[kind] = QueueHunterRunner(self)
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
        # 所有实际执行的奖励都来自队列, 跨日时重新按当天优先级规划。
        if reward.day != self._active_reward.day:
            self.log_warning("已跨每日重置时间, 本次停止领取; 再次运行会从队列顶部开始")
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


def _install_host_integration(task):
    """メモリ上で既存画面と連携し, 非互換時は独立ページを残す。"""
    try:
        from .ui_integration import install_queue_forms

        if install_queue_forms():
            from .integration import install_task_integration, restore_routine_selection

            if install_task_integration(type(task)):
                # ホストはプラグイン登録前に一覧を整えるため, 登録後に状態を戻す。
                restore_routine_selection(task)
    except Exception as error:
        Logger.get_logger(__name__).warning(f"日常队列挂接未启用, 保留独立入口: {error}")
