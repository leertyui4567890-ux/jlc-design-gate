"""Unit tests for JLC-DesignGate Schematic <-> Embedded C Firmware Cross-Checker."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from jlc_design_gate.firmware_crosscheck import run_firmware_crosscheck
from jlc_design_gate.netlist_audit import audit_jlceda_netlist


class TestFirmwareCrosscheck(unittest.TestCase):
    def _sample_mcu_netlist_report(self, tx_peer_pin: str = "DI") -> dict:
        raw = {
            "projectId": "fw-crosscheck-demo",
            "components": {
                "u1": {
                    "props": {"Designator": "U1", "Manufacturer Part": "STM32F103C8T6"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "VDD", "net": "VCC_3V3"},
                        "2": {"number": "2", "name": "VSS", "net": "GND"},
                        "10": {"number": "10", "name": "PA0/ADC1_IN0", "net": "VBAT_ADC"},
                        "29": {"number": "29", "name": "PA8", "net": "RS485_DE"},
                        "30": {"number": "30", "name": "PA9/USART1_TX", "net": "RS485_TX"},
                        "41": {"number": "41", "name": "PB5", "net": "BUZZER_EN"},
                    },
                },
                "u2": {
                    "props": {"Designator": "U2", "Manufacturer Part": "MAX3485"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": tx_peer_pin, "net": "RS485_TX"},
                        "3": {"number": "3", "name": "DE", "net": "RS485_DE"},
                    },
                },
                # High-side PNP on 3.3V -> Active-LOW!
                "q1": {
                    "props": {"Designator": "Q1", "Manufacturer Part": "SS8550", "Description": "PNP"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "B", "net": "BUZZER_BASE"},
                        "2": {"number": "2", "name": "E", "net": "VCC_3V3"},
                        "3": {"number": "3", "name": "C", "net": "BUZZER_OUT"},
                    },
                },
                "rb": {
                    "props": {"Designator": "R1", "Value": "4.7k"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "BUZZER_EN"},
                        "2": {"number": "2", "name": "2", "net": "BUZZER_BASE"},
                    },
                },
                # VBAT (4.2V) -> 100k / 10k divider -> exact ratio = (100+10)/10 = 11.0
                "rt": {
                    "props": {"Designator": "R2", "Value": "100k"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "VBAT"},
                        "2": {"number": "2", "name": "2", "net": "VBAT_ADC"},
                    },
                },
                "rbot": {
                    "props": {"Designator": "R3", "Value": "10k"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "VBAT_ADC"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
                "cfilt": {
                    "props": {"Designator": "C1", "Value": "100nF", "Voltage Rated": "25V"},
                    "pinInfoMap": {
                        "1": {"number": "1", "name": "1", "net": "VBAT_ADC"},
                        "2": {"number": "2", "name": "2", "net": "GND"},
                    },
                },
            },
        }
        return audit_jlceda_netlist(raw)

    def test_matching_firmware_passes(self) -> None:
        nl = self._sample_mcu_netlist_report(tx_peer_pin="DI")
        with tempfile.TemporaryDirectory() as td:
            fw_dir = Path(td)
            (fw_dir / "board.h").write_text(
                "\n".join([
                    "#define RS485_DE_GPIO_Port GPIOA",
                    "#define RS485_DE_Pin GPIO_PIN_8",
                    "#define BUZZER_EN_GPIO_Port GPIOB",
                    "#define BUZZER_EN_Pin GPIO_PIN_5",
                    "#define BUZZER_EN_ON() HAL_GPIO_WritePin(GPIOB, GPIO_PIN_5, GPIO_PIN_RESET)",
                    "#define VBAT_ADC_DIV_RATIO 11.0f",
                ]),
                encoding="utf-8",
            )
            rep = run_firmware_crosscheck(nl, fw_dir)
            self.assertTrue(rep["passed"], msg=rep["findings"])

    def test_catches_pin_mismatch_tx_swap_polarity_and_adc_ratio_bugs(self) -> None:
        # Wire MCU TX to transceiver RO (receiver output!) -> TX-to-TX/output collision!
        nl = self._sample_mcu_netlist_report(tx_peer_pin="RO")
        with tempfile.TemporaryDirectory() as td:
            fw_dir = Path(td)
            (fw_dir / "board_buggy.h").write_text(
                "\n".join([
                    "#define RS485_DE_GPIO_Port GPIOB",   # Wrong port! Schematic is PA8
                    "#define RS485_DE_Pin GPIO_PIN_12",
                    "#define BUZZER_EN_GPIO_Port GPIOB",
                    "#define BUZZER_EN_Pin GPIO_PIN_5",
                    "#define BUZZER_EN_ON() HAL_GPIO_WritePin(GPIOB, GPIO_PIN_5, GPIO_PIN_SET)",  # Inverted PNP!
                    "#define VBAT_ADC_DIV_RATIO 10.0f",   # Classic off-by-one R_top/R_bot instead of (R_top+R_bot)/R_bot=11.0!
                ]),
                encoding="utf-8",
            )
            rep = run_firmware_crosscheck(nl, fw_dir)
            self.assertFalse(rep["passed"])
            rules = {f["rule"] for f in rep["findings"]}
            self.assertIn("UART_TX_TO_TX_SWAP", rules)
            self.assertIn("FW_PIN_MISMATCH", rules)
            self.assertIn("DRIVER_POLARITY_INVERTED", rules)
            self.assertIn("ADC_DIVIDER_RATIO_MISMATCH", rules)


if __name__ == "__main__":
    unittest.main()
