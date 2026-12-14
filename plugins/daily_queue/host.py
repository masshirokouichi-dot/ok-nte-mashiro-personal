"""导入新旧宿主版本中的界域和追猎任务。"""

try:
    from src.tasks.onetime.AnomalyHunter import AnomalyHunter
    from src.tasks.onetime.AnomalyTask import AnomalyTask
except ModuleNotFoundError as error:
    # 只有任务模块路径不存在时才回退, 宿主内部缺少依赖时保留原错误。
    if error.name not in {
        "src.tasks.onetime",
        "src.tasks.onetime.AnomalyHunter",
        "src.tasks.onetime.AnomalyTask",
    }:
        raise
    from src.tasks.AnomalyHunter import AnomalyHunter
    from src.tasks.AnomalyTask import AnomalyTask

__all__ = ["AnomalyHunter", "AnomalyTask"]
