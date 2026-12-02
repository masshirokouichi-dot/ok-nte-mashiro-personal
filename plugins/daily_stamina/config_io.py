"""由同一个工作线程按顺序保存界面编辑和任务执行时的配置。"""

import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path

# 跨页面重建和任务启动共享同一个保存队列。
CONFIG_WRITER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stamina-config")


def save_config(config):
    """保存前读取最新配置, 避免写入提交任务时的旧快照。"""
    return CONFIG_WRITER.submit(_save_current_config, config)


def _save_current_config(config):
    path = getattr(config, "config_file", None)
    if not path:
        callback = getattr(config, "save_file", None)
        if callable(callback):
            callback()
        return
    snapshot = deepcopy(dict(config))
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target.parent, suffix=".tmp", delete=False
        ) as output:
            temporary = Path(output.name)
            json.dump(snapshot, output, ensure_ascii=False, indent=2)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
