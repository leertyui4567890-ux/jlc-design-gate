# JLC-DesignGate：芯片手册约束、零碰撞摆件与软硬协同签核引擎

#嘉立创EDA AI生态热身赛

**JLC-DesignGate** 是面向 **嘉立创EDA专业版（EasyEDA，v4.1.118+）** 原生 CLI 与 MCP 生态构建的**确定性硬件工程门禁与软硬协同签核工具链（Agent Skill + Python 零依赖校验引擎）**。

它采用 **「大模型电路/布局规划 + 确定性几何/电气/固件引擎门禁」** 双层闭环架构，专门解决纯提示词“一句话 AI 画板”在真实工程落地中的四大硬伤：**原理图缺定量降额与电平核算、原生 DRC 无法拦截同网器件物理重叠、摆件忽视芯片手册闭环与散热过孔规范、硬件改版与嵌入式 C 固件引脚/极性/ADC 分压比脱节**。

---

## 一、架构与核心能力

```text
┌────────────────────┐    MCP (--mcp stdio) / cli_bridge     ┌─────────────────────────┐
│  AI Coding Agent   │ ◄───────────────────────────────────► │  嘉立创EDA专业版 v4.1.118+ │
│ (Codex / Claude /  │   SCH_Source* + 同步屏障 + PCB_Primitive│  (.eprj3 双向同步工程)    │
│  Antigravity / ...)│                                       └───────────┬─────────────┘
└─────────┬──────────┘                                                   │ 实时网表 / 图元快照
          │ 调用确定性工程门禁                                             ▼
          ▼                                                  ┌─────────────────────────┐
┌──────────────────────────────────────────────────────────┐ │   JLC-DesignGate 引擎    │
│ 1. sch-audit : 原理图网表提取 + 耐压降额/PMOS误驱/结温/CC核查│ ◄─────────────────────────┘
│ 2. pcb-audit : 2D零碰撞 + 手册回路&散热孔门禁 + 丝印自愈 + SVG│
│ 3. fw-check  : 原理图网表 <-> 嵌入式 C 固件 6 阶段交叉签核    │
└──────────────────────────────────────────────────────────┘
```

1. **跨平台防丢输出 CLI 通信底座（`cli_bridge.py`）**：
   - 自动探测 Windows / macOS / Linux 下的 `lceda-pro` / `easyeda-pro` 客户端，解决 Windows PowerShell 直接调用 GUI 子系统 `lceda-pro.exe` 丢失 `stdout` 的痛点，并通过临时 `--code-file` 规避 Windows 32KB 命令行长度上限。
2. **原理图网表提取与定量电气审图（`netlist_audit.py` / `sch-audit`）**：
   - 配合 `waitForAllDocsConsistent` 一致性屏障提取 `JLCEDA` 引脚级网表并一键导出 `board_pins.h`；
   - 自动排查重复位号、单端悬空网络（网络标签拼写错误）、**MLCC 电容直流偏置耐压降额（`<= 70%`）**、**高边 PMOS 误用 3.3V 单片机直驱（无法关断陷阱）**、**USB Type-C 双 CC 独立 5.1kΩ 下拉**及 **LDO 热耗散结温（$T_J \le 105^\circ\text{C}$）**。
3. **芯片手册布局门禁、2D 零碰撞与丝印自愈（`pcb_gate.py` / `pcb-audit`）**：
   - **弥补原生 DRC 盲区**：嘉立创原生 `pcb_Drc.check` 对同网络焊盘重叠（如两颗电阻 `GND` 焊盘物理叠放）仍返回 `true`；本引擎通过 2D 旋转焊盘与器件包络几何求交实现 `0` 物理重叠硬门禁；
   - **芯片手册规则库（`datasheet_profiles/*.json`）**：自动核算去耦电容双引脚闭合回流环路长度（`pin_pair_loop`）与底部 `EPAD` 散热地孔阵列数量（`>= 85%` 且 `0` 严重违例才放行签核）；
   - **IPC 走线与丝印原地自愈**：拦截 `<85°` 锐角酸角、非散热普通 SMD 焊盘内打孔（IPC-4761），对压焊盘的位号丝印自动求解 8 方向无碰撞平移坐标并通过 `.toAsync()` 原地修复，输出正反双面对比矢量 `--svg` 预览图。
4. **原理图 ↔ 嵌入式 C 固件交叉签核（`firmware_crosscheck.py` / `fw-check`）**：
   - 自动扫描 STM32 / ESP32 等 C 源码（`.h`/`.c`），比对物理引脚分配（`FW_PIN_MISMATCH`）、串口 `TX-to-TX` 同性接反（`UART_TX_TO_TX_SWAP`）、三极管/MOS 驱动极性反相（`DRIVER_POLARITY_INVERTED`）及 ADC 电阻分压系数 `(R_top + R_bot) / R_bot` 失配（`ADC_DIVIDER_RATIO_MISMATCH`）。

---

## 二、目标验收表

| 验收编号 | 模块与目标项 | 核验标准 | 当前状态 | 验证测试 / 命令 |
| :--- | :--- | :--- | :---: | :--- |
| **G1** | 跨平台 CLI 探测与无头会话安全通信 | Windows PowerShell 零丢包获取 `doctor` / `invoke` JSON，不抢占用户窗口焦点 | 已完成 | `tests/test_live_lceda_e2e.py` |
| **G2** | 原理图网表提取与定量电气审图 | 100% 检出单端网络、MLCC 过压/降额不足、高边 PMOS 3.3V 误驱与 LDO 结温超标 | 已完成 | `tests/test_netlist_audit.py` + 案例 1/2 |
| **G3** | PCB 2D 零碰撞与芯片手册布局门禁 | 检出原生 DRC 漏报的同网器件重叠、45° 锐角酸角、普通 SMD 焊盘内打孔及手册回路/散热孔不足 | 已完成 | `tests/test_pcb_gate_and_autofix.py` |
| **G4** | 丝印压焊盘自动避让与双面 SVG 预览 | 自动求解板框内无碰撞丝印坐标并支持 `.toAsync()` 原地写回，生成 Top/Bottom 双面 SVG | 已完成 | `tests/test_pcb_gate_and_autofix.py` |
| **G5** | 原理图 ↔ 嵌入式 C 固件交叉签核 | 自动检出 GPIO 引脚错位、TX-TX 接反、PNP/PMOS 极性写反、ADC 分压比偏差并生成 `board_pins.h` | 已完成 | `tests/test_firmware_crosscheck.py` + 案例 3 |

---

## 三、安装步骤与快速复现（零第三方依赖）

### 1. 环境要求
- **Python 3.10+**（仅使用 Python 标准库，**无需 `pip install` 任何第三方依赖**）
- **嘉立创EDA专业版桌面客户端 v4.1.118+**（运行实机 CLI / 无头 E2E 测试时按需开启；离线网表/几何/固件单测无需打开客户端即可直接复现）

### 2. 一键运行全套单元与实机回归测试

```powershell
# Windows PowerShell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

```bash
# macOS / Linux / Git Bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

---

## 四、3 个可运行测试案例与预期结果

### 案例 1（正常场景）：Type-C + TP4056 锂电充电原理图定量审查与头文件生成
```powershell
$env:PYTHONPATH = "src"
python -m jlc_design_gate sch-audit `
  --netlist-file examples/case1_clean_usbc_charger_netlist.json `
  --output outputs/case1_audit.json `
  --header outputs/case1_board_pins.h
```
- **预期结果**：退出码 `0`，输出 `"passed": true`，`single_pin_nets: []`，双 CC 5.1kΩ 下拉与 25V/16V 电容降额全部达标，并在 `outputs/case1_board_pins.h` 生成器件引脚宏定义表。

### 案例 2（异常拦截场景）：12V 高边 PMOS 误用 3.3V 直驱 + 电容过压 + LDO 过热拦截
```powershell
$env:PYTHONPATH = "src"
python -m jlc_design_gate sch-audit `
  --netlist-file examples/case2_defective_12v_pmos_netlist.json
```
- **预期结果**：退出码 `2`（门禁拦截），`"passed": false`，精准报告 4 项工程缺陷：
  1. `PMOS_HIGHSIDE_3V3_DIRECT_DRIVE`（12V 高边 `AO3401A` 栅极直连 3.3V MCU，`Vgs_off = -8.7V` 无法关断）；
  2. `CAP_OVERVOLTAGE`（12V 电源轨误用 6.3V 耐压电容）；
  3. `LDO_THERMAL_OVERBUDGET`（SOT-89 `AMS1117-3.3` 从 12V 降压结温超 105℃）；
  4. `SINGLE_PIN_NET`（`UART1_TX_DANGLING` 单端悬空）。

### 案例 3（软硬协同与修复对比场景）：STM32 + RS485 控制板原理图 ↔ C 固件交叉签核
```powershell
$env:PYTHONPATH = "src"
# Step A: 先由原始网表生成标准审计 JSON
python -m jlc_design_gate sch-audit `
  --netlist-file examples/case3_stm32_rs485_firmware/raw_netlist.json `
  --output outputs/case3_netlist.json

# Step B: 对含缺陷的 C 固件执行交叉核对（预期拦截 3 处软硬件失配，退出码 2）
python -m jlc_design_gate fw-check `
  --netlist outputs/case3_netlist.json `
  --firmware-dir examples/case3_stm32_rs485_firmware/fw_buggy

# Step C: 对修正后的 C 固件复核（预期 100% 通过，退出码 0）
python -m jlc_design_gate fw-check `
  --netlist outputs/case3_netlist.json `
  --firmware-dir examples/case3_stm32_rs485_firmware/fw_fixed
```
- **预期结果**：
  - `Step B` 精准揪出 `FW_PIN_MISMATCH`（原理图 `PA8` vs 固件 `PB12`）、`DRIVER_POLARITY_INVERTED`（高边 PNP 低电平有效但固件置高导通）与 `ADC_DIVIDER_RATIO_MISMATCH`（`100k/10k` 真实分压比 `11.0` 被固件误写为 `10.0`）；
  - `Step C` 修复后返回 `"passed": true`、`p0_blockers: 0`、`p1_majors: 0`。

### 附加实机联调命令：对正在运行的嘉立创EDA工程执行 PCB 零碰撞、手册门禁与丝印自愈
```powershell
$env:PYTHONPATH = "src"
# 查看客户端状态与活动会话 ID
python -m jlc_design_gate cli doctor
python -m jlc_design_gate cli session list

# 对指定会话执行覆铜重建、五重几何/手册门禁、丝印自动避让修复并导出双面 SVG 预览
python -m jlc_design_gate pcb-audit `
  --session "<SESSION_ID>" `
  --repour `
  --auto-fix-silkscreen `
  --output outputs/pcb_audit.json `
  --svg outputs/pcb_preview.svg
```

---

## 五、开源协议

本项目基于 [MIT License](LICENSE) 开源。

## 原页重绘预检

从现有页回读生成 before 快照，按原页名称、UUID 和图框实例 ID 填写 target。只把属于本次清理范围的对象 ID 加入 remove。以下为最小测试输入（实际使用时替换为真实回读）：

```json
{"before":{"page":{"projectId":"project","schematicUuid":"sch","pageUuid":"page","pageName":"P1","frameId":"frame"},"objects":{"frame":{"kind":"sheet"},"w1":{"kind":"wire"}},"components":{"U1":"gge1"}},"target":{"projectId":"project","schematicUuid":"sch","pageUuid":"page","pageName":"P1","frameId":"frame"},"grid":[1,0,0],"titleBox":null,"operations":[{"op":"remove","id":"w1"},{"op":"wire","points":[[1,1],[5,1]]}]}
```

运行 `jlc-design-gate sch-redraw-check --plan plan.json`。成功退出 0，拒绝退出 2。该命令仅检查计划，不执行 JS。执行器应只消费已检查的操作；裸 CLI 透传仍由调用者负责。重开后的快照与 before 同结构，传 `--after reopened.json` 再核对页、图框及器件身份。另用网表和 DRC 验证真实连通性。

grid 为 [步距, 原点X, 原点Y]，单位与传入的 Source 坐标一致。titleBox 和 bbox 均为 [xmin,ymin,xmax,ymax]；按模板实测 titleBox，确无禁区时传 null。objects 的 kind 可为 sheet、wire、netLabel、component；待删除的 component 需有 componentType、pcbLinked、designator、uniqueId。components 为所有实物器件的位号到 Unique ID 映射。add/update/replace 需 designator 和最终 bbox；add/replace 需已解析的 name 和 libraryUuid；update/replace 需原 uniqueId。wire 需正交 points；netLabel/netFlag 需 net 和 bbox；noConnect 需 primitiveId 和 pinId。
