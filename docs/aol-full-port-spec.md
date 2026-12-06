# AOL 全量移植实施规格（StarPilot → sp）

> 状态：**未完成**。本文是把已取证的事实固化为可执行规格，供后续在 token 配额充足且完成 safety 裁决后执行。
> 取证日期：2026-12-07。证据等级 L2（静态）/ L4（设备单测，仅用于环境验证，未做 AOL 相关实车验证）。

## 1. 为什么不能直接搬

AOL（Authority-On-Loop，原生权限仲裁）不是 Python 层的可选功能，而是**贯穿 host 侧 + panda 固件的权限契约**：

- sp 现状：`openpilot/` 与 `opendbc_repo/` 下 `*aol*.py` **零文件**；`safety.c` 中 5 个 AOL 符号**零命中**。
- StarPilot 现状：host 侧 19 文件 / 4709 行 + 13 品牌 adapter + opendbc 各品牌 `aol.py` + `starpilot.car.*` 支撑模块 + safety C 5 个符号。
- **只搬 host 侧 Python 而不改 safety C = 一套永远拿不到权限的空框架**，违反"不做半拉子/不做静默桩"纪律。

## 2. 精确依赖清单

### 2.1 host 侧核心（E:/StarPilot/openpilot/starpilot/aol/，19 文件）
`__init__.py`, `card_native.py`(32), `defaults.py`(25), `dm.py`(64), `intent.py`(461),
`intent_companion.py`(171), `panda_faults.py`(77), `policy.py`(24), `reverse_intent.py`(155),
`runtime.py`(283), `seatbelt.py`(43), `source_availability.py`(383), `temporary_steering.py`(364),
`transition_diagnostic.py`(265), `transport_pause.py`(1767), `transport_pause_conditions.py`(67),
`transport_pause_session.py`(133), `vehicle.py`(191), `wire.py`(203)。

### 2.2 opendbc 品牌 AOL 模块（sp 全部缺失）
`chrysler/aol_contract.py`, `ford/aol.py`, `gm/aol.py`, `gm/cancel_remap.py`,
`honda/stock_aol.py`, `hyundai/{blended_stock_aol,canfd_angle_aol,canfd_stock_aol,classic_long_aol,classic_scc_aol}.py`,
`mazda/stock_aol.py`, `rivian/stock_aol.py`, `subaru/stock_aol.py`,
`tesla/preap/aol.py`, `volkswagen/{long_aol,stock_aol}.py`。

### 2.3 starpilot.car.* 品牌 adapter（13 品牌）
chrysler, ford（+command_pause/gas_override/physical_pause/reverse_intent）, gm, honda,
hyundai（+aol/settings）, mazda, nissan（+aol）, rivian, subaru（+aol/paused_intent）,
tesla, toyota（+aol）, volkswagen（+aol）, volvo（+aol）。

### 2.4 其他支撑
`starpilot.conditional_mode.manual`, `starpilot.nostalgia`, `starpilot.state_migration`。

## 3. panda safety C 改造（最高风险）

`safety.c` / `safety.h` 需新增符号（StarPilot 有、sp 全无）：
- `aol_get_permission_mask`
- `aol_get_request_mask`
- `aol_rx_healthy`
- `aol_set_host_request`
- `lateral_controls_allowed` / `longitudinal_controls_allowed`
- `safety_uses_camera_slot`
- Toyota 专属钩子：`safety_test_toyota_aol_observe`、`safety_test_toyota_invalid_counter_status`、`safety_test_toyota_rx_summary_invalid`

**这与 sp 的 Toyota 平台改造（P2）耦合**：Toyota AOL 依赖 `ToyotaFlags.AUTO_BRAKE_HOLD`（StarPilot=4096），
而 sp 的 4096 是 `EPS_BYPASS_SECOC`（语义不同：dummy SecOC MAC 接受）。**bit 冲突必须先裁决**。

## 4. 实施顺序（建议，未执行）

1. **前置裁决**：AOL 的 4096 bit 归属；是否接受 panda 固件重编译与刷机；实车验证授权范围。
2. **safety 层**：先移植 safety C 框架 + 100% safety 覆盖测试（用 baseline 对照法），不刷机。
3. **opendbc 品牌层**：按 sp 实际车型优先（Toyota/Lexus → Hyundai → 其余），逐个移植 `aol.py`。
4. **host 框架层**：19 文件导入域改写 `openpilot.starpilot.* → openpilot.sunnypilot.*`；保持所有开关 default-off。
5. **接线**：只有在 1-4 全部通过后才接入 process_config / controlsd；default-off 保持。
6. **验证**：刷机 + 台架 + 实车，每步单独验证。

## 5. 设备环境（已验证）

J3（192.168.2.246）跑 safety 测试必须：
```
TMPDIR=/data/openpilot/.tmp_build SAFETY_UBSAN_TRAP=1 \
PYTHONPATH=/data/openpilot:/usr/local/venv/lib/python3.12/site-packages:/data/.pydeps:/data/openpilot/opendbc_repo \
/usr/local/venv/bin/python3 -m unittest opendbc.safety.tests.test_toyota
```
- `/tmp` 是 150MB tmpfs，`libsafety_py.py:53` 的 `mkstemp(suffix='.so')` 无 `dir=` 会写爆。
- 设备无 UBSan runtime，必须 `SAFETY_UBSAN_TRAP=1`。

## 6. safety baseline（移植前基准，必须保留）

`test_toyota`：1378 tests / 11 failures / 15 errors / 171 skipped。
失败集中在 `test_rx_lagging`（False != True）、`test_rx_quality_flag`（KeyError 'WHEEL_SPEEDS'）——
设备当前 sp 分支既有状态。AOL 移植后必须与本 baseline 做 diff，禁止把既有失败误判为回归。

## 7. 结论

本轮**未实施 AOL**。不是能力问题，是约束问题：改 panda 固件 + safety C + 刷机 + 实车 + bit 冲突裁决，
超出"单干 + 不碰设备 safety"的授权边界。本规格供后续决策使用。
