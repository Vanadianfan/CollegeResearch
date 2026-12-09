"""Unit tests verifying fast Dynamic SPT detour metrics match naive full recomputation."""

from __future__ import annotations

import math

from detour.calculate import compute_detour_metrics
from detour.validate import (
    _init_val_worker,
    _naive_baseline_all_pairs,
    _naive_evaluate_one_group,
)
from shared.metrics import compute_all_topology_metrics
from shared.topology import TopologyGraph


def _build_rich_test_topology() -> TopologyGraph:
    """Build a synthetic graph exercising every detour scenario at once:
    - Multi-stop hub group (G20 has stops 2 & 3 with internal transfer)
    - Finite detour within cutoff (ring G10-G20-G30-G40 with slower bypass G10-G40)
    - Cutoff-exceeded detour (long bypass G10-G50-G40 exceeding 500s cutoff)
    - Single-track branch disconnection (G30 -> G60 -> G70)
    - Rapid skip-stop pass-through edge (edge 99: 1 -> 4 passing physically through G20)
    """
    return TopologyGraph.from_edges(
        node_to_group={1: 10, 2: 20, 3: 20, 4: 30, 5: 40, 6: 50, 7: 60, 8: 70},
        rail_edges=[
            # Main line: 1(G10) <-> 2(G20) and 3(G20) <-> 4(G30)
            (1, 2, 100.0, 1),
            (2, 1, 100.0, 2),
            (3, 4, 100.0, 3),
            (4, 3, 100.0, 4),
            # Rapid skip-stop edge 99/100 physically traversing G20
            (1, 4, 150.0, 99),
            (4, 1, 150.0, 100),
            # Medium detour route via G40 (1 <-> 5 <-> 4: total 320s <= 500s cutoff)
            (1, 5, 160.0, 5),
            (5, 1, 160.0, 6),
            (5, 4, 160.0, 7),
            (4, 5, 160.0, 8),
            # Very slow bypass via G50 (causes cutoff-exceeded > 500s when G40 & G20 removed)
            (1, 6, 300.0, 9),
            (6, 1, 300.0, 10),
            (6, 4, 300.0, 11),
            (4, 6, 300.0, 12),
            # Dead-end branch line: 4(G30) <-> 7(G60) <-> 8(G70)
            (4, 7, 100.0, 13),
            (7, 4, 100.0, 14),
            (7, 8, 100.0, 15),
            (8, 7, 100.0, 16),
        ],
        transfer_edges=[(2, 3, 40.0), (3, 2, 40.0)],
        group_passthrough_edges={20: {99, 100}},
        scope="rich_detour_test",
    )


def test_dynamic_spt_detour_matches_naive_exact_on_all_groups() -> None:
    topo = _build_rich_test_topology()
    cutoff_s = 500.0

    fast = compute_detour_metrics(
        topo, time_cutoff_s=cutoff_s, workers=1, show_progress=False
    )

    baseline = _naive_baseline_all_pairs(topo, cutoff_s)
    _init_val_worker(topo, baseline, cutoff_s)
    naive = {}
    for gidx in range(topo.num_groups):
        gid, metrics = _naive_evaluate_one_group(gidx)
        naive[gid] = metrics

    for gid in topo.group_ids:
        f = fast[gid]
        n = naive[gid]
        assert math.isclose(f.efficiency_loss, n.efficiency_loss, abs_tol=1e-7)
        assert math.isclose(f.detour_time_s, n.detour_time_s, abs_tol=1e-4)
        assert math.isclose(f.detour_ratio, n.detour_ratio, abs_tol=1e-6)
        assert math.isclose(f.cutoff_loss_ratio, n.cutoff_loss_ratio, abs_tol=1e-7)
        assert math.isclose(f.disconnect_ratio, n.disconnect_ratio, abs_tol=1e-7)

    # Removing G20 must block rapid edges 99/100 and force detour via G40 (320s vs 150s)
    assert fast[20].efficiency_loss > 0.0
    assert fast[20].detour_time_s > 0.0
    assert fast[20].disconnect_ratio == 0.0

    # Removing G60 severs dead-end G70 -> strictly positive topological disconnect ratio
    assert fast[60].disconnect_ratio > 0.0
    assert fast[60].efficiency_loss > 0.0

    # Removing dead-end leaf G70 affects no other pair -> strictly zero impact
    assert fast[70].efficiency_loss == 0.0
    assert fast[70].disconnect_ratio == 0.0


def test_unified_topology_metrics_bundle() -> None:
    topo = _build_rich_test_topology()
    bundle = compute_all_topology_metrics(
        topo, time_cutoff_s=500.0, workers=1, show_progress=False
    )
    assert bundle.scope == "rich_detour_test"
    assert set(bundle.betweenness.keys()) == set(topo.group_ids)
    assert set(bundle.harmonic.keys()) == set(topo.group_ids)
    assert set(bundle.detour.keys()) == set(topo.group_ids)
