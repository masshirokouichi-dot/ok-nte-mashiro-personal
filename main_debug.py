if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()

    from pathlib import Path
    from src.runtime.user_data_migration import migrate_user_data

    migrate_user_data()

    from src.config import config
    from src.patches.source_plugins_patch import install_source_plugins_patch
    from src.patches.startup_patches import install_startup_patches

    config["debug"] = True
    # 在任务和插件页面创建前接入源码目录, 正常入口继续使用安装副本。
    install_source_plugins_patch(Path(__file__).resolve().parent)
    install_startup_patches(config)

    import ok

    ok_instance = ok.OK(config)
    ok_instance.start()
