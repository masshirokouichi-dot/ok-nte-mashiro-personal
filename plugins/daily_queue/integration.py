"""ホストのソースを変更せず, プラグインを既存のタスク一覧に登録する。"""

import importlib
import inspect
from functools import wraps

from ok.util.logger import Logger

TASK_ID = "daily_queue"
_CONFIG_HOOK = "_daily_queue_shared_config"
_SIDEBAR_HOOK = "_daily_queue_inline_sidebar"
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
        _check_parameters(original_config, ("self", "task_id", "task", "schema"))
        _check_parameters(original_create, ("self", "namespace", "entry"))
        config_method = _shared_config_method(original_config)
        sidebar_method = _inline_sidebar_method(original_create)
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
    except Exception as error:
        # 代入に失敗した場合は今回の変更を戻し, 中途半端な状態を残さない。
        host.DAILY_ROUTINE_ENTRIES = previous_entries
        host.DailyRoutineTask.daily_task_config = original_config
        ImportedTabs._create = original_create
        logger.warning(f"日常队列挂接失败, 已恢复原接口: {error}")
        return False
    return True
