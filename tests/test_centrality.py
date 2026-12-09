"""Unit tests for pure in-memory group betweenness and harmonic centrality."""

from __future__ import annotations

import math

from centrality.calculate import compute_group_centralities
from shared.topology import TopologyGraph


def test_group_centrality_line_with_internal_transfer_no_double_counting() -> None:
    # 3 station groups in a line: G10(node 1) --100s-- G20(node 2a --50s-- node 2b) --100s-- G30(node 3)
    # Shortest path G10 -> G30 takes 100 + 50 + 100 = 250s and passes through BOTH 2a and 2b in G20.
    # Boundary-entry Brandes must count G20 EXACTLY ONCE (not twice!).
    topo = TopologyGraph.from_edges(
        node_to_group={1: 10, 2: 20, 3: 20, 4: 30},
        rail_edges=[
            (1, 2, 100.0, 1),
            (2, 1, 100.0, 2),
            (3, 4, 100.0, 3),
            (4, 3, 100.0, 4),
        ],
        transfer_edges=[(2, 3, 50.0), (3, 2, 50.0)],
        scope="line3",
    )
    bc, hc = compute_group_centralities(topo, time_cutoff_s=7200.0, show_progress=False)

    # Normalized BC denominator = (3-1)*(3-2) = 2.
    # Ordered pairs passing through G20: (G10,G30) and (G30,G10) -> raw=2 -> normalized=1.0
    assert math.isclose(bc[10], 0.0, abs_tol=1e-8)
    assert math.isclose(bc[20], 1.0, abs_tol=1e-8)
    assert math.isclose(bc[30], 0.0, abs_tol=1e-8)

    # HC: G10 has d(G10,G20)=100, d(G10,G30)=250 -> (1/100 + 1/250)/2 = 0.007
    #     G20 has d(G20,G10)=100, d(G20,G30)=100 -> (1/100 + 1/100)/2 = 0.010
    assert math.isclose(hc[10], 0.007, abs_tol=1e-8)
    assert math.isclose(hc[20], 0.010, abs_tol=1e-8)
    assert math.isclose(hc[30], 0.007, abs_tol=1e-8)


def test_group_centrality_respects_time_cutoff() -> None:
    # Same 3-group line, but cutoff = 150s excludes the 250s G10<->G30 pair.
    topo = TopologyGraph.from_edges(
        node_to_group={1: 10, 2: 20, 3: 20, 4: 30},
        rail_edges=[
            (1, 2, 100.0, 1),
            (2, 1, 100.0, 2),
            (3, 4, 100.0, 3),
            (4, 3, 100.0, 4),
        ],
        transfer_edges=[(2, 3, 50.0), (3, 2, 50.0)],
        scope="line3_cutoff",
    )
    bc, hc = compute_group_centralities(topo, time_cutoff_s=150.0, show_progress=False)
    # No pair passes through G20 within 150s -> BC all 0
    assert bc == {10: 0.0, 20: 0.0, 30: 0.0}
    # G10 only reaches G20 (100s) -> (1/100)/2 = 0.005
    assert math.isclose(hc[10], 0.005, abs_tol=1e-8)
    assert math.isclose(hc[20], 0.010, abs_tol=1e-8)
