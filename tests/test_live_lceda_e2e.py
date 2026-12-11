"""Live headless E2E integration test against running EasyEDA / 嘉立创EDA专业版 desktop client.

Automatically skips when no running EasyEDA desktop bridge is connected (e.g. headless CI),
and executes full headless session + project open + `sch-audit` + `pcb-audit` + `datasheet_gate`
verification when `lceda-pro` / `easyeda-pro` is running locally.
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jlc_design_gate.cli_bridge import LcedaBridge, LcedaCliError
from jlc_design_gate.netlist_audit import run_live_sch_audit
from jlc_design_gate.pcb_gate import run_live_pcb_audit


class TestLiveLcedaEndToEnd(unittest.TestCase):
    def test_live_doctor_and_555_project_signoff_if_available(self) -> None:
        try:
            bridge = LcedaBridge()
            doc = bridge.doctor()
        except (FileNotFoundError, LcedaCliError) as exc:
            self.skipTest(f"EasyEDA desktop client not available: {exc}")
            return

        if not doc.get("connected"):
            self.skipTest("EasyEDA desktop client is installed but not currently running.")
            return

        self.assertTrue(doc.get("versionMatch"), msg=doc)

        demo_proj = Path.home() / "Documents" / "LCEDA-Pro" / "projects" / "AI测试_TypeC锂电555呼吸灯"
        if not demo_proj.is_dir():
            return

        alive_match = next(
            (
                s for s in bridge.list_sessions()
                if s.get("status") == "alive"
                and (
                    demo_proj.name in str(s.get("title") or "")
                    or demo_proj.name in str(s.get("path") or "")
                )
            ),
            None,
        )
        created_headless = False
        if alive_match:
            sid = alive_match["sessionId"]
        else:
            opened = bridge.open_session(project_path=str(demo_proj), headless=True)
            sid = opened["sessionId"]
            created_headless = True

        try:
            sch_rep = run_live_sch_audit(bridge, sid)
            self.assertTrue(sch_rep["passed"], msg=sch_rep["findings"])
            self.assertEqual(sch_rep["summary"]["component_count"], 18)
            self.assertEqual(sch_rep["summary"]["single_pin_nets"], [])

            with tempfile.TemporaryDirectory() as td:
                svg_path = Path(td) / "live_555.svg"
                pcb_rep = run_live_pcb_audit(bridge, sid, repour=True, svg_path=svg_path)
                self.assertTrue(pcb_rep["signoff_passed"], msg=pcb_rep["summary"])
                self.assertTrue(pcb_rep["datasheet_gate"]["gate_passed"], msg=pcb_rep["datasheet_gate"])
                self.assertTrue(svg_path.is_file())
        finally:
            if created_headless:
                bridge.close_session(sid, destroy=True)


if __name__ == "__main__":
    unittest.main()
