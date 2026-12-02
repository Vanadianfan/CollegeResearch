"""centrality - 鉄道ネットワーク構造中心性（駅グループ単位）計算・感度分析パッケージ"""

__all__ = ["calculate_and_update_centrality", "compute_group_centralities"]


def calculate_and_update_centrality(*args, **kwargs):
    from .calculate import calculate_and_update_centrality as _calc
    return _calc(*args, **kwargs)


def compute_group_centralities(*args, **kwargs):
    from .calculate import compute_group_centralities as _comp
    return _comp(*args, **kwargs)
