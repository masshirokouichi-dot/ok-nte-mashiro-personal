"""调试入口直接发现插件源码, 同标识的源码覆盖安装副本。"""

import json
import sys
from functools import wraps
from pathlib import Path

from ok.util.logger import Logger

logger = Logger.get_logger(__name__)
_STATE_ATTRIBUTE = "_nte_source_plugin_state"


def _scan_source_plugins(root):
    """启动时读取清单, 不导入插件代码; 修改清单后重启调试入口即可。"""
    from ok.core.script_packager import validate_plugin_manifest

    if not root.is_dir():
        return {}
    entries = {}
    for folder in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
        if folder.name.startswith(".") or not folder.is_dir():
            continue
        manifest_path = folder / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = validate_plugin_manifest(
                json.loads(manifest_path.read_text(encoding="utf-8-sig")), default_id=folder.name
            )
        except (OSError, ValueError) as error:
            # 无效清单只影响这个源码插件, 不阻止其他插件启动。
            logger.warning(f"跳过源码插件 {folder.name}: {type(error).__name__}")
            continue
        namespace = manifest["file_name"]
        if namespace in entries:
            logger.warning(f"忽略重复的源码插件标识: {namespace}, 目录: {folder.name}")
            continue
        entries[namespace] = {
            "folder": str(folder.resolve()),
            "file_name": namespace,
            "script_name": manifest["script_name"],
            "version": manifest["version"],
            "tasks": manifest.get("tasks"),
            "custom_tabs": manifest.get("custom_tabs", []),
            "has_features": (folder / "assets" / "coco_annotations.json").is_file(),
        }
    return entries


def install_source_plugins_patch(project_root):
    """仅由 main_debug.py 调用, 复用宿主的注册、相对导入和任务实例创建流程。"""
    from ok.core import script_packager
    from ok.feature.FeatureSet import FeatureSet

    sources = _scan_source_plugins(Path(project_root).resolve() / "plugins")
    state = getattr(script_packager.scan_import_folders, _STATE_ATTRIBUTE, None)
    if state is not None:
        # 重复初始化只刷新清单, 不叠加包装函数。
        state["sources"] = sources
    else:
        state = {"sources": sources}
        original_scan = script_packager.scan_import_folders
        original_features = FeatureSet._feature_sources

        @wraps(original_scan)
        def scan_with_sources():
            # 安装版先放入字典, 源码按清单标识覆盖; 其他安装插件继续保留。
            entries = {entry["file_name"]: entry for entry in original_scan()}
            entries.update(state["sources"])
            # 返回新字典, 避免插件页面补充状态时改坏启动时缓存的源码清单。
            return [dict(entry) for entry in entries.values()]

        @wraps(original_features)
        def feature_sources_with_sources(self):
            # 代码与模板必须来自同一副本, 同标识的安装版素材也要被源码替换。
            emitted = set()
            for coco, templates, namespace in original_features(self):
                entry = state["sources"].get(namespace)
                if entry is None:
                    yield coco, templates, namespace
                    continue
                if namespace not in emitted:
                    assets = Path(entry["folder"]) / "assets"
                    yield (
                        str(assets / "coco_annotations.json"), str(assets / "templates"), namespace
                    )
                    emitted.add(namespace)
            for namespace, entry in state["sources"].items():
                if namespace not in emitted:
                    assets = Path(entry["folder"]) / "assets"
                    yield (
                        str(assets / "coco_annotations.json"), str(assets / "templates"), namespace
                    )

        setattr(scan_with_sources, _STATE_ATTRIBUTE, state)
        script_packager.scan_import_folders = scan_with_sources
        FeatureSet._feature_sources = feature_sources_with_sources

    # 此模块可能已被启动补丁提前导入, 同步它保存的函数引用以保持列表一致。
    plugin_page = sys.modules.get("ok.ui.qt.plugins.PluginTab")
    if plugin_page is not None:
        plugin_page.scan_import_folders = script_packager.scan_import_folders
    for namespace in sources:
        logger.info(f"调试入口启用源码插件: {namespace}")
