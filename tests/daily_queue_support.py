"""プラグインのメモリ上の登録をテストごとに隔離する。"""

import importlib

from ok.ui.qt.plugins.imported_tabs import ImportedTabs
from ok.ui.qt.tasks.tasks_page import TaskDetail, TasksPage

from src.ui.DailyRoutineTab import DailyRoutineTab


def isolate_host_integration(test_case):
    """既存のラップ状態とレジストリ内容を, テスト終了時に元に戻す。"""
    host = importlib.import_module("src.tasks.daily.DailyRoutineTask")
    targets = (
        (host, "DAILY_ROUTINE_ENTRIES"),
        (host.DailyRoutineTask, "daily_task_config"),
        (host.DailyRoutineTask, "set_items"),
        (ImportedTabs, "_create"),
        *((TaskDetail, name) for name in ("show_task", "edit_task", "reset_config", "refresh")),
        (TasksPage, "dispose"),
        *((DailyRoutineTab, name) for name in (
            "_bind_task_form", "_replace_form", "reset_config", "_refresh_controls", "dispose",
        )),
    )
    previous = [(owner, name, getattr(owner, name)) for owner, name in targets]
    registry_name = "_daily_queue_ui_registry"
    registry = getattr(TaskDetail, registry_name, None)
    values = dict(registry) if registry is not None else None

    def restore():
        for owner, name, value in previous:
            setattr(owner, name, value)
        if registry is None:
            if hasattr(TaskDetail, registry_name):
                delattr(TaskDetail, registry_name)
        else:
            # ラッパーのクロージャも参照している辞書を直接復元する。
            registry.clear()
            registry.update(values)
            setattr(TaskDetail, registry_name, registry)

    test_case.addCleanup(restore)
