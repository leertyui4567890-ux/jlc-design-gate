"""Unit tests for JLC-DesignGate PCB 2D Zero-Collision, Datasheet Gate, Silkscreen Fixer & SVG."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jlc_design_gate.pcb_gate import audit_pcb_snapshot, render_pcb_svg


class TestPcbGateAndAutofix(unittest.TestCase):
    def _clean_tp4056_snapshot(self) -> dict:
        return {
            "project": {"friendlyName": "Clean_TP4056_Demo"},
            "drcPassed": True,
            "ratlineCount": 0,
            "pourCount": 2,
            # Top-left ['R', 1000, 2000, 1000, 800, 0, 0] -> X:[1000..2000], Y:[1200..2000]
            "polylines": [{"id": "ol1", "layer": 11, "width": 10, "source": ["R", 1000, 2000, 1000, 800, 0, 0]}],
            "components": [
                {
                    "id": "u1",
                    "designator": "U1",
                    "name": "TP4056_C725790",
                    "mpn": "TP4056",
                    "layer": 1,
                    "x": 1500,
                    "y": 1600,
                    "rotation": 0,
                    "pads": [
                        {"id": "p3", "owner": "U1", "padNumber": "3", "net": "GND", "layer": 1, "x": 1525, "y": 1485, "rotation": 0, "padShape": ["RECTANGLE", 24, 60, 0], "hole": None},
                        {"id": "p4", "owner": "U1", "padNumber": "4", "net": "VBUS_5V", "layer": 1, "x": 1575, "y": 1485, "rotation": 0, "padShape": ["RECTANGLE", 24, 60, 0], "hole": None},
                        {"id": "p5", "owner": "U1", "padNumber": "5", "net": "VBAT", "layer": 1, "x": 1575, "y": 1715, "rotation": 0, "padShape": ["RECTANGLE", 24, 60, 0], "hole": None},
                        {"id": "p9", "owner": "U1", "padNumber": "9", "net": "GND", "layer": 1, "x": 1500, "y": 1600, "rotation": 0, "padShape": ["RECTANGLE", 100, 130, 0], "hole": None},
                    ],
                },
                {
                    "id": "c1",
                    "designator": "C1",
                    "name": "10uF",
                    "layer": 1,
                    "x": 1610,
                    "y": 1360,
                    "rotation": 0,
                    "pads": [
                        {"id": "c1_1", "owner": "C1", "padNumber": "1", "net": "VBUS_5V", "layer": 1, "x": 1580, "y": 1360, "rotation": 0, "padShape": ["RECTANGLE", 35, 45, 0], "hole": None},
                        {"id": "c1_2", "owner": "C1", "padNumber": "2", "net": "GND", "layer": 1, "x": 1640, "y": 1360, "rotation": 0, "padShape": ["RECTANGLE", 35, 45, 0], "hole": None},
                    ],
                },
                {
                    "id": "c2",
                    "designator": "C2",
                    "name": "10uF",
                    "layer": 1,
                    "x": 1610,
                    "y": 1840,
                    "rotation": 0,
                    "pads": [
                        {"id": "c2_1", "owner": "C2", "padNumber": "1", "net": "VBAT", "layer": 1, "x": 1580, "y": 1840, "rotation": 0, "padShape": ["RECTANGLE", 35, 45, 0], "hole": None},
                        {"id": "c2_2", "owner": "C2", "padNumber": "2", "net": "GND", "layer": 1, "x": 1640, "y": 1840, "rotation": 0, "padShape": ["RECTANGLE", 35, 45, 0], "hole": None},
                    ],
                },
            ],
            "freePads": [],
            # Pure 135-degree obtuse route
            "lines": [
                {"id": "l1", "net": "VBUS_5V", "layer": 1, "x1": 1575, "y1": 1485, "x2": 1575, "y2": 1365, "width": 14},
                {"id": "l2", "net": "VBUS_5V", "layer": 1, "x1": 1575, "y1": 1365, "x2": 1580, "y2": 1360, "width": 14},
            ],
            # 2 thermal GND vias inside U1.9 EPAD (allowed by IPC-4761 & required by TP4056 profile!)
            "vias": [
                {"id": "v1", "net": "GND", "x": 1485, "y": 1600, "hole": 12, "diameter": 22},
                {"id": "v2", "net": "GND", "x": 1515, "y": 1600, "hole": 12, "diameter": 22},
            ],
            "strings": [
                {"id": "s1", "text": "U1", "layer": 3, "x": 1480, "y": 1785, "fontSize": 28, "rotation": 0},
            ],
        }

    def test_clean_board_passes_datasheet_and_renders_svg(self) -> None:
        snap = self._clean_tp4056_snapshot()
        rep = audit_pcb_snapshot(snap)
        self.assertTrue(rep["signoff_passed"], msg=rep["summary"])
        self.assertTrue(rep["datasheet_gate"]["gate_passed"])
        self.assertEqual(rep["datasheet_gate"]["score_pct"], 100.0)

        with tempfile.TemporaryDirectory() as td:
            svg_file = Path(td) / "clean.svg"
            render_pcb_svg(rep, svg_file)
            svg_txt = svg_file.read_text(encoding="utf-8")
            self.assertIn("Signoff: PASS", svg_txt)
            self.assertIn("TOP VIEW", svg_txt)

    def test_catches_overlap_acute_viainpad_datasheet_and_plans_silkscreen_fix(self) -> None:
        snap = self._clean_tp4056_snapshot()
        # 1. Remove EPAD thermal vias -> fails TP4056 datasheet thermal via rule!
        snap["vias"] = [
            # Drill an illegal via right inside C1.1 regular SMD pad!
            {"id": "v_bad", "net": "VBUS_5V", "x": 1580, "y": 1360, "hole": 12, "diameter": 24},
        ]
        # 2. Move C2 right on top of C1 -> physical same-net GND pad overlap!
        snap["components"][2]["x"] = 1615
        snap["components"][2]["y"] = 1362
        snap["components"][2]["pads"][0]["x"], snap["components"][2]["pads"][0]["y"] = 1585, 1362
        snap["components"][2]["pads"][1]["x"], snap["components"][2]["pads"][1]["y"] = 1645, 1362
        # 3. Add a 45-degree acute acid-trap track!
        snap["lines"].extend([
            {"id": "la", "net": "VBAT", "layer": 1, "x1": 1200, "y1": 1500, "x2": 1300, "y2": 1500, "width": 10},
            {"id": "lb", "net": "VBAT", "layer": 1, "x1": 1200, "y1": 1500, "x2": 1270, "y2": 1570, "width": 10},
        ])
        # 4. Put silkscreen string s1 directly over U1.5 pad (1575, 1715)!
        snap["strings"][0]["x"] = 1565
        snap["strings"][0]["y"] = 1725

        rep = audit_pcb_snapshot(snap)
        self.assertFalse(rep["signoff_passed"])
        self.assertFalse(rep["datasheet_gate"]["gate_passed"])
        self.assertGreaterEqual(rep["summary"]["critical_component_overlaps"], 1)
        self.assertGreaterEqual(rep["summary"]["acute_angle_errors"], 1)
        self.assertGreaterEqual(rep["summary"]["via_in_smd_pad_errors"], 1)
        self.assertEqual(rep["summary"]["silkscreen_pad_overlaps"], 1)
        self.assertEqual(len(rep["findings"]["silkscreen_fix_plan"]), 1)

    def test_catches_track_to_unconnected_pad_short_and_3d_housing_overlap(self) -> None:
        snap = self._clean_tp4056_snapshot()
        # Add an unconnected adjacent pad B8 (`net=""`) and run VBUS_5V track diagonally right across B8!
        snap["components"][0]["pads"].append(
            {"id": "p_b8", "owner": "U1", "padNumber": "B8", "net": "", "layer": 1, "x": 1555, "y": 1450, "rotation": 0, "padShape": ["RECTANGLE", 16, 40, 0], "hole": None}
        )
        snap["lines"].append(
            {"id": "l_short_b8", "net": "VBUS_5V", "layer": 1, "x1": 1575, "y1": 1485, "x2": 1545, "y2": 1435, "width": 10}
        )
        # Give C1 a large connector plastic housing `fpBodyBBox` that swallows C2!
        snap["components"][1]["fpBodyBBox"] = {"minX": -150, "minY": -100, "maxX": 150, "maxY": 550}

        rep = audit_pcb_snapshot(snap)
        self.assertFalse(rep["signoff_passed"])
        self.assertGreaterEqual(rep["summary"]["copper_clearance_errors"], 1)
        self.assertTrue(any("B8(UNCONNECTED)" in e.get("pad", "") for e in rep["findings"]["copper_clearance_errors"]))
        self.assertTrue(any(o["pair"] == ["C1", "C2"] for o in rep["findings"]["component_overlaps"]))


if __name__ == "__main__":
    unittest.main()
