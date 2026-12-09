"""Unit tests for shared transfer impedance, TopologyGraph, and preflight guards."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from shared.params import DEFAULT_PARAMS, classify_pref_region
from shared.preflight import (
    check_detour_calc_inputs,
    check_residents_build_inputs,
)
from shared.topology import TopologyGraph
from shared.transfer import calculate_transfer_cost, fast_distance_m


def test_transfer_cost_and_region_classification() -> None:
    # Same-coordinate transfer still incurs fixed 180s penalty
    walk_s, total_s = calculate_transfer_cost(0.0, params=DEFAULT_PARAMS)
    assert walk_s == 0.0
    assert total_s == 180.0

    # 400m * 1.2 / (80/60) = 360s walk + 180s fixed = 540s
    walk_400, total_400 = calculate_transfer_cost(400.0, params=DEFAULT_PARAMS)
    assert math.isclose(walk_400, 360.0, rel_tol=1e-9)
    assert math.isclose(total_400, 540.0, rel_tol=1e-9)

    # 1 degree of latitude is ~111.3 km
    d_lat = fast_distance_m(139.7, 35.0, 139.7, 36.0)
    assert 111_000.0 < d_lat < 111_500.0

    assert classify_pref_region("13") == "tokyo"
    assert classify_pref_region("27") == "kinki"
    assert classify_pref_region("1") is None
    assert classify_pref_region(None) is None


def test_topology_graph_from_edges_generates_transfers_and_passthrough() -> None:
    # Nodes 1 & 2 are 100m apart (within 600m -> bidirectional transfer auto-added);
    # Node 3 is ~2.2km away (outside 600m -> no transfer).
    topo = TopologyGraph.from_edges(
        node_to_group={1: 10, 2: 20, 3: 30},
        rail_edges=[(1, 3, 120.0, 101), (3, 1, 120.0, 102)],
        node_coords={
            1: (139.7000, 35.6800),
            2: (139.7000, 35.6809),
            3: (139.7250, 35.6800),
        },
        group_passthrough_edges={20: {101}},
        scope="unit_test",
    )
    assert topo.num_nodes == 3
    assert topo.num_groups == 3

    idx1 = topo.node_id_to_idx[1]
    idx2 = topo.node_id_to_idx[2]
    idx3 = topo.node_id_to_idx[3]

    # Transfer edge (eid == -1) exists between 1 and 2, not between 1 and 3
    assert any(v == idx2 and eid == -1 for v, _c, eid in topo.adj[idx1])
    assert any(v == idx1 and eid == -1 for v, _c, eid in topo.adj[idx2])
    assert not any(v == idx3 and eid == -1 for v, _c, eid in topo.adj[idx1])

    # Pass-through rapid edge 101 (1->3) is properly recorded for intermediate group 20
    g20 = topo.group_id_to_idx[20]
    assert 101 in topo.group_passthrough_edges[g20]
    assert g20 in topo.passthrough_edge_to_groups[101]


def test_preflight_silent_on_pass_and_exits_on_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Missing DB -> SystemExit(1) with Taiwan Traditional Chinese error on stderr
    with pytest.raises(SystemExit) as exc_info:
        check_detour_calc_inputs(tmp_path / "missing.sqlite")
    assert exc_info.value.code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "前置資料檢查未通過" in captured.err

    # Present ZIP directory -> completely silent pass
    raw_dir = tmp_path / "res_raw"
    raw_dir.mkdir()
    (raw_dir / "tblT001142Q5339.zip").write_bytes(b"placeholder")
    check_residents_build_inputs(raw_dir)
    captured_ok = capsys.readouterr()
    assert captured_ok.out == ""
    assert captured_ok.err == ""
