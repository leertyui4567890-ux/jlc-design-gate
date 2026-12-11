"""Unit tests for JLC-DesignGate Schematic Netlist & Quantitative Electrical Auditor."""

from __future__ import annotations

import unittest

from jlc_design_gate.netlist_audit import audit_jlceda_netlist, render_board_pins_header


class TestNetlistElectricalAudit(unittest.TestCase):
    def test_clean_usbc_charger_passes(self) -> None:
        netlist = {
            "projectId": "demo-clean",
            "components": {
                "g1": {
                    "props": {
                        "Designator": "USB1",
                        "Manufacturer Part": "TYPE-C 16PIN",
                        "FootprintName": "USB-C-16P",
                    },
                    "pinInfoMap": {
                        "A1": {"number": "A1", "name": "GND", "net": "GND"},
                        "A4": {"number": "A4", "name": "VBUS", "net": "VBUS_5V"},
                        "A5": {"number": "A5", "name": "CC1", "net": "USB_CC1"},
                        "B5": {"number": "B5", "name": "CC2", "net": "USB_CC2"},
                    },
                },
                "g2": {
                    "props": {"Designator": "R1", "Value": "5.1k"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "USB_CC1"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
                "g3": {
                    "props": {"Designator": "R2", "Value": "5.1k"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "USB_CC2"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
                "g4": {
                    "props": {"Designator": "C1", "Value": "10uF", "Voltage Rated": "16V"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "VBUS_5V"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
                "g5": {
                    "props": {"Designator": "U1", "Manufacturer Part": "TP4056"},
                    "pinInfoMap": {
                        "4": {"number": "4", "name": "VCC", "net": "VBUS_5V"},
                        "3": {"number": "3", "name": "GND", "net": "GND"},
                    },
                },
            },
        }
        report = audit_jlceda_netlist(netlist)
        self.assertTrue(report["passed"], msg=report["findings"])
        self.assertEqual(report["summary"]["single_pin_nets"], [])
        header = render_board_pins_header(report)
        self.assertIn("PIN_USB1_USB_CC1_A5", header)

    def test_catches_derating_highside_pmos_ldo_and_single_pin_traps(self) -> None:
        netlist = {
            "projectId": "demo-defects",
            "components": {
                "u1": {
                    "props": {"Designator": "U1", "Manufacturer Part": "STM32F103C8T6", "FootprintName": "LQFP-48"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "VDD", "net": "VCC_3V3"},
                        "2": {"number": "2", "name": "VSS", "net": "GND"},
                        "10": {"number": "10", "name": "PA0", "net": "PWR_EN_GPIO"},
                        "11": {"number": "11", "name": "PA9", "net": "USART1_TX_TYPO"},
                    },
                },
                "q1": {
                    "props": {"Designator": "Q1", "Manufacturer Part": "AO3401A", "Description": "PMOS 30V"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "G", "net": "PWR_EN_GPIO"},
                        "2": {"number": "2", "name": "S", "net": "VCC_12V"},
                        "3": {"number": "3", "name": "D", "net": "LOAD_12V"},
                    },
                },
                "r_load": {
                    "props": {"Designator": "R10", "Value": "100R"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "LOAD_12V"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
                "c_bad": {
                    "props": {"Designator": "C9", "Value": "10uF 6.3V"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "VCC_12V"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
                "u_ldo": {
                    "props": {"Designator": "U2", "Manufacturer Part": "AMS1117-3.3", "FootprintName": "SOT-223"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "GND", "net": "GND"},
                        "2": {"number": "2", "name": "VOUT", "net": "VCC_3V3"},
                        "3": {"number": "3", "name": "VIN", "net": "VCC_12V"},
                    },
                },
            },
        }
        report = audit_jlceda_netlist(netlist, ldo_loads_ma={"U2": 150.0}, ambient_c=45.0)
        self.assertFalse(report["passed"])
        rules = {f["rule"] for f in report["findings"]}
        self.assertIn("SINGLE_PIN_NET", rules)
        self.assertIn("CAP_OVERVOLTAGE", rules)
        self.assertIn("PMOS_HIGHSIDE_3V3_DIRECT_DRIVE", rules)
        self.assertIn("LDO_THERMAL_OVERBUDGET", rules)

    def test_catches_schematic_title_block_and_wire_label_overlaps(self) -> None:
        netlist = {"projectId": "vis-demo", "components": {}}
        vis = {
            "pageWidth": 1170,
            "pageHeight": 825,
            "showTitleBlock": True,
            "components": [
                {"id": "c_tb", "designator": "J1", "x": 480, "y": 130, "bodyBBox": {"minX": 455, "minY": 110, "maxX": 505, "maxY": 150}, "pins": []},
                {"id": "c_usb", "designator": "USB1", "x": 200, "y": 560, "bodyBBox": {"minX": 175, "minY": 495, "maxX": 225, "maxY": 625}, "pins": [{"num": "A5", "name": "CC1", "x": 165, "y": 585, "side": "left"}]},
            ],
            "wires": [
                {"id": "w1", "net": "USB_CC1", "line": [[165, 585], [140, 585]]},
            ],
        }
        report = audit_jlceda_netlist(netlist, visual_layout=vis)
        self.assertFalse(report["passed"])
        rules = {f["rule"] for f in report["findings"]}
        self.assertIn("SCH_TITLE_BLOCK_COLLISION", rules)
        self.assertIn("SCH_WIRE_LABEL_OVERLAP", rules)


if __name__ == "__main__":
    unittest.main()
