def main(*, debug: bool = False):
    """启动程序, 调试模式从源码目录加载插件。"""
    import multiprocessing

    multiprocessing.freeze_support()

    import os
    import sys

    if getattr(sys, "frozen", False):
        os.chdir(os.path.dirname(os.path.abspath(sys.executable)))

    from src.runtime.user_data_migration import migrate_user_data

    migrate_user_data()

    from src.config import config
    from src.patches.startup_patches import install_startup_patches

    if debug:
        from pathlib import Path

        from src.patches.source_plugins_patch import install_source_plugins_patch

        config["debug"] = True
        # 在任务和插件页面创建前接入源码目录。
        install_source_plugins_patch(Path(__file__).resolve().parent)
    install_startup_patches()

    import ok

    ok_instance = ok.OK(config)
    ok_instance.start()


if __name__ == "__main__":
    main()
