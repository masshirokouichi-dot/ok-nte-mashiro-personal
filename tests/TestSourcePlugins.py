"""验证调试入口直接加载源码, 不覆盖安装文件或重复注册插件。"""

import importlib
import json
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import ok
from ok.core import script_packager
from ok.core.plugins import forget_plugin_modules, import_plugin_class
from ok.core.task_manager import TaskManager
from ok.feature.FeatureSet import FeatureSet
from ok.util.config import Config

from src.patches.source_plugins_patch import install_source_plugins_patch


class TestSourcePlugins(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.installed = self.root / "ok_import"
        self.installed.mkdir()
        self.plugin_folders = []
        self.original_scan = script_packager.scan_import_folders
        self.original_features = FeatureSet._feature_sources
        self.addCleanup(self.restore_runtime)
        replacement = patch.object(
            script_packager, "get_ok_import_folder", return_value=str(self.installed)
        )
        replacement.start()
        self.addCleanup(replacement.stop)

    def restore_runtime(self):
        script_packager.scan_import_folders = self.original_scan
        FeatureSet._feature_sources = self.original_features
        for folder in self.plugin_folders:
            forget_plugin_modules(folder)

    def plugin(self, directory, namespace, *, folder_name=None, version="1.0", features=False):
        folder = directory / (folder_name or namespace)
        folder.mkdir(parents=True)
        manifest = {
            "file_name": namespace, "script_name": namespace, "version": version,
            "tasks": [["task", "ExampleTask"]],
        }
        (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if features:
            assets = folder / "assets"
            assets.mkdir()
            (assets / "coco_annotations.json").write_text("{}", encoding="utf-8")
        self.plugin_folders.append(folder)
        return folder

    def test_source_overrides_installed_by_manifest_id_and_preserves_other_plugins(self):
        self.plugin(self.installed, "queue", version="installed")
        other = self.plugin(self.installed, "other")
        source = self.plugin(
            self.root / "plugins", "queue", folder_name="queue_source", version="source"
        )

        install_source_plugins_patch(self.root)
        entries = script_packager.scan_import_folders()

        self.assertEqual(len(entries), 2)
        by_id = {entry["file_name"]: entry for entry in entries}
        self.assertEqual(by_id["queue"]["folder"], str(source))
        self.assertEqual(by_id["queue"]["version"], "source")
        self.assertEqual(by_id["other"]["folder"], str(other))
        saved = json.loads((self.installed / "queue/manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], "installed")

    def test_source_only_plugin_uses_the_existing_relative_import_loader(self):
        source = self.plugin(self.root / "plugins", "new_plugin")
        (source / "helper.py").write_text('VALUE = "source code"\n', encoding="utf-8")
        (source / "task.py").write_text(
            'from .helper import VALUE\nclass ExampleTask:\n    origin = VALUE\n', encoding="utf-8"
        )
        install_source_plugins_patch(self.root)
        entry = script_packager.scan_import_folders()[0]
        cls = import_plugin_class(entry["folder"], entry["tasks"][0])
        self.assertEqual(cls.origin, "source code")
        self.assertEqual(Path(sys.modules[cls.__module__].__file__).parent, source)

    def test_task_manager_registers_only_the_source_instance_of_an_installed_plugin(self):
        installed = self.plugin(self.installed, "example")
        source = self.plugin(self.root / "plugins", "example", folder_name="source_folder")
        for folder, origin in ((installed, "installed"), (source, "source")):
            (folder / "task.py").write_text(
                'from ok import BaseTask\nclass ExampleTask(BaseTask):\n'
                f'    origin = "{origin}"\n', encoding="utf-8"
            )
        install_source_plugins_patch(self.root)
        executor = Mock(onetime_tasks=[], trigger_tasks=[])
        executor.global_config.get_config.return_value = {}
        manager = TaskManager.__new__(TaskManager)
        manager.task_executor = executor
        manager.app = Mock()
        manager.scene = executor.scene
        manager.task_errors = {}
        manager.task_map = {}
        manager.imported_scripts = {}
        previous_path = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), previous_path))
        # 复用真实任务管理器, 配置写入临时目录, 更新状态通知替换为无副作用的模拟。
        with (
            patch.object(Config, "config_folder", str(self.root / "configs")),
            patch("ok.core.plugin_staging.finish_plugin_update"),
        ):
            manager.load_imported_tasks()
        self.assertEqual(len(executor.onetime_tasks), 1)
        task = executor.onetime_tasks[0]
        self.assertEqual(task.origin, "source")
        self.assertEqual(task.import_namespace, "example")
        self.assertEqual(Path(manager.imported_scripts["example"]["folder"]), source)

    def test_invalid_manifest_and_hidden_folders_do_not_block_valid_plugins(self):
        valid = self.plugin(self.root / "plugins", "valid")
        self.plugin(self.root / "plugins", "hidden", folder_name=".hidden")
        invalid = self.root / "plugins/broken"
        invalid.mkdir()
        (invalid / "manifest.json").write_text("not json", encoding="utf-8")
        (self.root / "plugins/notes.txt").write_text("not a plugin", encoding="utf-8")
        install_source_plugins_patch(self.root)
        entries = script_packager.scan_import_folders()
        self.assertEqual([entry["folder"] for entry in entries], [str(valid)])

    def test_missing_source_directory_retains_normal_installed_discovery(self):
        self.plugin(self.installed, "other")
        expected = self.original_scan()
        install_source_plugins_patch(self.root)
        self.assertEqual(script_packager.scan_import_folders(), expected)

    def test_duplicate_source_ids_are_deterministic_and_only_load_once(self):
        first = self.plugin(self.root / "plugins", "same", folder_name="a")
        self.plugin(self.root / "plugins", "same", folder_name="b")
        install_source_plugins_patch(self.root)
        entries = script_packager.scan_import_folders()
        self.assertEqual([entry["folder"] for entry in entries], [str(first)])

    def test_repeated_install_refreshes_source_metadata_without_stacking_wrappers(self):
        source = self.plugin(self.root / "plugins", "queue")
        install_source_plugins_patch(self.root)
        scanner = script_packager.scan_import_folders
        feature_reader = FeatureSet._feature_sources
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
        manifest["version"] = "edited"
        (source / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        install_source_plugins_patch(self.root)
        self.assertIs(script_packager.scan_import_folders, scanner)
        self.assertIs(FeatureSet._feature_sources, feature_reader)
        self.assertEqual(scanner()[0]["version"], "edited")

    def test_source_metadata_is_cached_and_returned_entries_are_independent(self):
        self.plugin(self.root / "plugins", "queue")
        install_source_plugins_patch(self.root)
        first = script_packager.scan_import_folders()[0]
        first["version"] = "UI changed its own result"
        # 插件页面刷新时直接复用启动阶段的清单, 不重新读取源码清单文件。
        with patch.object(Path, "read_text", side_effect=AssertionError("manifest read")):
            self.assertEqual(script_packager.scan_import_folders()[0]["version"], "1.0")

    def test_plugin_page_imported_before_install_also_gets_source_entries(self):
        self.plugin(self.root / "plugins", "queue")
        page = SimpleNamespace(scan_import_folders=self.original_scan)
        with patch.dict(sys.modules, {"ok.ui.qt.plugins.PluginTab": page}):
            install_source_plugins_patch(self.root)
            self.assertIs(page.scan_import_folders, script_packager.scan_import_folders)
            self.assertEqual(page.scan_import_folders()[0]["file_name"], "queue")

    def test_feature_paths_follow_source_override_and_keep_other_feature_sources(self):
        source = self.plugin(self.root / "plugins", "queue", features=True)
        added = self.plugin(self.root / "plugins", "new", features=True)
        base_sources = [
            ("host.json", "host_templates", None),
            ("ok_tasks/assets/coco_annotations.json", "ok_tasks/assets/templates", None),
            ("installed_queue.json", "installed_queue_templates", "queue"),
            ("other.json", "other_templates", "other"),
        ]

        def feature_sources(instance):
            yield from base_sources

        FeatureSet._feature_sources = feature_sources
        install_source_plugins_patch(self.root)
        result = list(FeatureSet._feature_sources(object()))
        self.assertEqual(result[:2], base_sources[:2])
        self.assertIn(base_sources[3], result)
        for namespace, folder in (("queue", source), ("new", added)):
            expected = (
                str(folder / "assets/coco_annotations.json"),
                str(folder / "assets/templates"),
                namespace,
            )
            self.assertEqual([entry for entry in result if entry[2] == namespace], [expected])
        entries = script_packager.scan_import_folders()
        self.assertTrue(all(entry["has_features"] for entry in entries))

    def test_only_debug_entry_enables_source_plugins_before_the_application_starts(self):
        project = Path(__file__).resolve().parents[1]
        for filename, enabled in (("main_debug.py", True), ("main.py", False)):
            with self.subTest(filename=filename):
                config = {"debug": False}
                events = []
                source_install = Mock(side_effect=lambda root: events.append("source"))
                startup = Mock(side_effect=lambda cfg: events.append("startup"))
                app = SimpleNamespace(start=lambda: events.append("start"))
                modules = {
                    "src.config": SimpleNamespace(config=config),
                    "src.patches.startup_patches": SimpleNamespace(install_startup_patches=startup),
                }
                with (
                    patch.dict(sys.modules, modules),
                    patch(
                        "src.patches.source_plugins_patch.install_source_plugins_patch",
                        source_install,
                    ),
                    patch.object(ok, "OK", return_value=app),
                ):
                    runpy.run_path(str(project / filename), run_name="__main__")
                expected = ["source", "startup", "start"] if enabled else ["startup", "start"]
                self.assertEqual(events, expected)
                self.assertEqual(config["debug"], enabled)
                if enabled:
                    source_install.assert_called_once_with(project)
                else:
                    source_install.assert_not_called()
