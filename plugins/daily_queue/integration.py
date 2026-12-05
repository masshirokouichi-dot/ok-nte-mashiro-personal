"""ホストのソースを変更せず, プラグインを既存のタスク一覧に登録する。"""

import importlib
import inspect
from functools import wraps

from ok.util.logger import Logger

from .config_io import save_config

TASK_ID = "daily_queue"
CONF_ROUTINE_SELECTION = "日常任务选择"
_CONFIG_HOOK = "_daily_queue_shared_config"
_SIDEBAR_HOOK = "_daily_queue_inline_sidebar"
_SELECTION_HOOK = "_daily_queue_saved_selection"
_SELECTION_CONFIG = "_daily_queue_selection_config"
logger = Logger.get_logger(__name__)


def _check_parameters(method, names):
    """ホストのインターフェース変更時には連携を中止する。"""
    parameters = tuple(inspect.signature(method).parameters)
    if parameters[:len(names)] != names:
        raise ValueError(f"宿主接口签名已变化: {method.__qualname__}")


def _shared_config_method(original):
    """このプラグインだけで既存設定を共有し, 他の日常項目の保存先は維持する。"""
    if getattr(original, _CONFIG_HOOK, False):
        return original

    @wraps(original)
    def daily_task_config(self, task_id, task, schema=None, *args, **kwargs):
        if task_id == TASK_ID and getattr(task, "_daily_queue_plugin", False):
            # 実行中に task.config が一時辞書に変わっても, 編集には元の設定を使う。
            return getattr(task, "_queue_user_config", task.config)
        return original(self, task_id, task, schema=schema, *args, **kwargs)

    setattr(daily_task_config, _CONFIG_HOOK, True)
    return daily_task_config


def _inline_sidebar_method(original):
    """このプラグインの独立した入口だけを隠す。"""
    if getattr(original, _SIDEBAR_HOOK, False):
        return original

    @wraps(original)
    def create(self, namespace, entry, *args, **kwargs):
        tasks = entry.get("tasks", ())
        is_queue = any(getattr(task, "_daily_queue_plugin", False) for task in tasks)
        if namespace != TASK_ID or not is_queue:
            return original(self, namespace, entry, *args, **kwargs)

        from ok.core.plugin_staging import finish_plugin_update

        # 重複するページは作らず, インストーラーには更新完了を通知する。
        errors = entry.get("tab_errors", {})
        finish_plugin_update(namespace, error="\n".join(errors.values()) or None)

    setattr(create, _SIDEBAR_HOOK, True)
    return create


def _queue_index(items):
    return next((index for index, item in enumerate(items) if item["id"] == TASK_ID), None)


def _remember_selection(config, items):
    """ホストの起動時に消える項目の選択状態と位置を, プラグイン側に保存する。"""
    position = _queue_index(items)
    if position is None:
        return
    value = {"enabled": bool(items[position]["enabled"]), "position": position}
    if config.get(CONF_ROUTINE_SELECTION) == value:
        return
    # 並べ替えや選択の UI 操作から, 既存の保存スレッドに書き込みを渡す。
    dict.__setitem__(config, CONF_ROUTINE_SELECTION, value)
    save_config(config).add_done_callback(_selection_saved)


def _selection_saved(future):
    if error := future.exception():
        logger.error(f"日常队列勾选状态或位置保存失败: {error}")


def _selection_method(original):
    """選択, 並べ替え, リセット後の状態をホストの保存結果から取得する。"""
    if getattr(original, _SELECTION_HOOK, False):
        return original

    @wraps(original)
    def set_items(self, items):
        result = original(self, items)
        config = getattr(self, _SELECTION_CONFIG, None)
        if config is not None:
            _remember_selection(config, result)
        return result

    setattr(set_items, _SELECTION_HOOK, True)
    return set_items


def restore_routine_selection(task):
    """プラグイン登録後に選択状態と位置を戻し, 再読込時は設定の参照も更新する。"""
    host = importlib.import_module("src.tasks.daily.DailyRoutineTask")
    routine = task.get_task_by_class(host.DailyRoutineTask)
    if not isinstance(routine, host.DailyRoutineTask):
        return
    config = getattr(task, "_queue_user_config", task.config)
    saved = config.get(CONF_ROUTINE_SELECTION, {})
    if not isinstance(saved, dict):
        saved = {}
    items = routine.normalize_items()
    current_index = _queue_index(items)
    if current_index is None:
        return
    # 旧設定には位置がないため, その場合は現在の位置を引き継ぐ。
    # 選択状態の False と先頭位置の 0 も, 保存済みの値として扱う。
    enabled = saved.get("enabled")
    if isinstance(enabled, bool):
        items[current_index]["enabled"] = enabled
    position = saved.get("position")
    if type(position) is int and position >= 0 and position != current_index:
        items.insert(position, items.pop(current_index))
    setattr(routine, _SELECTION_CONFIG, config)
    routine.set_items(items)


def install_task_integration(task_class):
    """日常一覧に登録し, 再読込時は重複させずクラス参照を更新する。"""
    try:
        host = importlib.import_module("src.tasks.daily.DailyRoutineTask")
        from ok.ui.qt.plugins.imported_tabs import ImportedTabs

        if not isinstance(task_class, type) or not getattr(
            task_class, "_daily_queue_plugin", False
        ):
            raise TypeError("日常队列任务缺少插件标识")

        original_config = host.DailyRoutineTask.daily_task_config
        original_create = ImportedTabs._create
        original_set_items = host.DailyRoutineTask.set_items
        _check_parameters(original_config, ("self", "task_id", "task", "schema"))
        _check_parameters(original_create, ("self", "namespace", "entry"))
        _check_parameters(original_set_items, ("self", "items"))
        config_method = _shared_config_method(original_config)
        sidebar_method = _inline_sidebar_method(original_create)
        selection_method = _selection_method(original_set_items)
        new_entry = host.DailyRoutineEntry(
            TASK_ID, task_class, enabled_by_default=False, daily_config=False
        )

        # クラス参照の更新時も位置を維持し, 他のタスクの順序と設定を変えない。
        previous_entries = host.DAILY_ROUTINE_ENTRIES
        entries = []
        inserted = False
        for entry in previous_entries:
            if entry.task_id != TASK_ID:
                entries.append(entry)
            elif not inserted:
                entries.append(new_entry)
                inserted = True
        if not inserted:
            entries.insert(0, new_entry)
    except Exception as error:
        logger.warning(f"日常队列挂接未启用, 保留原有入口: {error}")
        return False

    try:
        host.DAILY_ROUTINE_ENTRIES = tuple(entries)
        host.DailyRoutineTask.daily_task_config = config_method
        ImportedTabs._create = sidebar_method
        host.DailyRoutineTask.set_items = selection_method
    except Exception as error:
        # 代入に失敗した場合は今回の変更を戻し, 中途半端な状態を残さない。
        host.DAILY_ROUTINE_ENTRIES = previous_entries
        host.DailyRoutineTask.daily_task_config = original_config
        ImportedTabs._create = original_create
        host.DailyRoutineTask.set_items = original_set_items
        logger.warning(f"日常队列挂接失败, 已恢复原接口: {error}")
        return False
    return True
