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


def _remember_selection(config, items):
    """单独保存队列的勾选状态, 避免下次启动时被宿主的列表清理丢弃。"""
    selected = next((item for item in items if item["id"] == TASK_ID), None)
    if selected is None:
        return
    value = {"enabled": bool(selected["enabled"])}
    if config.get(CONF_ROUTINE_SELECTION) == value:
        return
    # 复用队列的后台保存线程, 不在复选框的 UI 回调中额外写文件。
    dict.__setitem__(config, CONF_ROUTINE_SELECTION, value)
    save_config(config).add_done_callback(_selection_saved)


def _selection_saved(future):
    if error := future.exception():
        logger.error(f"日常队列勾选状态保存失败: {error}")


def _selection_method(original):
    """统一捕获单项勾选、全选、取消全选和列表重置, 不改变宿主返回值。"""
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
    """注册完成后恢复上次选择, 热重载时同时换成新任务的配置对象。"""
    host = importlib.import_module("src.tasks.daily.DailyRoutineTask")
    routine = task.get_task_by_class(host.DailyRoutineTask)
    if not isinstance(routine, host.DailyRoutineTask):
        return
    config = getattr(task, "_queue_user_config", task.config)
    saved = config.get(CONF_ROUTINE_SELECTION, {})
    items = routine.normalize_items()
    current = next((item for item in items if item["id"] == TASK_ID), None)
    if current is None:
        return
    # 空字典表示首次升级, 此时沿用当前列表的选择, 不覆盖仍有效的用户记录。
    # 已保存 False 也是明确选择, 不能用真值判断将它当成未保存。
    enabled = saved.get("enabled") if isinstance(saved, dict) else None
    if not isinstance(enabled, bool):
        enabled = current["enabled"]
    setattr(routine, _SELECTION_CONFIG, config)
    routine.set_item_enabled(TASK_ID, enabled)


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
