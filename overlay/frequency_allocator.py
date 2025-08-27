"""
frequency_allocator.py
同時≤6ターゲットに対して周波数を割り当てる。
デフォルト順序: 10,12,15,20,7.5,6 Hz （60Hz整数フレーム）
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence

DEFAULT_FREQS: List[float] = [10.0, 12.0, 15.0, 20.0, 7.5, 6.0]


def allocate_frequencies(
    target_ids: Sequence[str],
    requested_freqs: Optional[Iterable[float]] = None,
    max_targets: int = 6,
) -> Dict[str, float]:
    """
    target_ids の順に周波数を割り当てて返す。
    requested_freqs が与えられたらそれを（必要数だけ）優先、足りなければデフォルトで補う。
    """
    ids = list(target_ids)[:max_targets]
    assigned: Dict[str, float] = {}

    pool: List[float] = []
    if requested_freqs:
        pool.extend([float(f) for f in requested_freqs])
    # 追加で既定プールを埋める
    for f in DEFAULT_FREQS:
        if f not in pool:
            pool.append(f)

    for i, tid in enumerate(ids):
        assigned[tid] = pool[i]

    return assigned
