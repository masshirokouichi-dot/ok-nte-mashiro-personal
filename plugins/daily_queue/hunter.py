"""追猎の対象一覧と旧名称の変換を, 宿主との接点として一か所にまとめる。"""


def get_hunter_targets() -> tuple[str, ...]:
    """宿主と同じ素材名を必要な時に取得し, モジュール読込時には走査しない。"""
    from src.utils.game_templates import WORLDBOSS_ITEM

    return tuple(WORLDBOSS_ITEM.list_names())


def migrate_hunter_target(target: str) -> str:
    """旧 Boss 名を宿主の移行処理で変換し, 不明な対象は勝手に置換しない。"""
    from src.tasks.AnomalyHunter import AnomalyHunter

    return AnomalyHunter.migrate_target(target)
