# cp / StarPilot → sp 深度借鉴清单

> 生成：2026-12-06　证据口径：`docs/validation-artifacts.md`（静态最高 L2/L4，**不构成可上车判断**）  
> 方法：三仓符号级对照（进程清单 / 模块导出 / 文件路径 / commit 历史），先找写入方再判读取方，禁止仅凭命名或 grep 命中数下结论。  
> 三仓：`E:/sp`（master `6c0222d2da`）、`E:/cp`（carrot-wip `abbe9fa52`）、`E:/StarPilot`（testing `d4ddf420a5`）。

## 结论先行

1. **大部分看起来"缺"的能力其实已经移植**：radar_motion、recovery、FLM 核心、upstream_sync 脚本、validation 校验器、视觉限速决策、smartDSU 基础检测都已到位。旧文档 `starpilot-vs-sp-comparison.md` 的 P0/P1 行动清单已过期。
2. **真正值得继续借鉴的只有 4 项**（见下表），其中 3 项需 controls-safety / 许可裁决，1 项可低成本直接落地。
3. **明确不建议搬**：Soloist / Galaxy / Uniden / Spotify（娱乐与手机生态）、V-ASM spot_monitor（AGPL-3.0 许可）、AOL 全量（依赖全车系 adapter + panda safety 改造，成本高风险高）。

## 一、值得借鉴清单（按优先级）

### P1 · StarPilot 控制模式证据校验器 `validation/control_modes.py`（可低成本借鉴，不需控车改动）

- **能力**：校验"横向/纵向 4 模式 × 14 场景 × 每轴 7 信号"的控制轴行为证据；配置身份含 CarParams/schema/settings/safety binary/firmware/policy/adapter/device/harness 的哈希。
- **sp 现状**：只有 `tools/ci/check_validation_artifacts.py`——校验**证据文档**（等级/结果/基线 SHA），不校验**控制轴行为**。两者互补，非覆盖。
- **证据**：
  - `E:/StarPilot/openpilot/starpilot/validation/control_modes.py`（全文，`MODES`/`SCENARIOS`/`AXIS_SIGNALS`/`configuration_id`）
  - `E:/StarPilot/openpilot/starpilot/validation/control-trace.schema.json`
  - `E:/sp/tools/ci/check_validation_artifacts.py:1-20`（docstring 明示只校验 `_validation.json`）
- **建议落地**：作为 `tools/ci/check_control_trace.py` 移植纯逻辑部分；**只做证据校验器，不做模式选择/不接控车**（与该模块自身的负面清单一致）。价值：把"控制模式切换"验证从人工描述变成可复算门禁。
- **风险**：低（纯校验器，不进控车链路）。证据等级 L2（静态精读）。

### P2 · Toyota RAV4H / EPS5 smartDSU 精确所有权判定（需 controls-safety 裁决）

- **能力**：`rav4h_filter.py` 用白名单 `EPS5_SDSU_CARS`（RAV4H/Highlander/Sienna/Lexus NX/RX/Avalon）+ 多总线 0x2FF/0x2AA/0x343/0x4CB 指纹门 + EPS/fwdCamera/fwdRadar 固件校验，精确判定 smartDSU 所有权；配套 `test_toyota_secoc_aol.py`、`test_toyota_rav4h_filter.py`、`test_rav4h_pedal_*`、DBC `toyota_secoc_pt.dbc`。
- **sp 现状**：有基础 smartDSU 检测（`opendbc_repo/opendbc/car/toyota/interface.py:185` 用 `0x2FF`）与 `toyota_secoc_pt_generated` DBC（`values.py:164`），但**无精确 filter、无配套 safety 测试**；sp 另有 SecOC 知识工具（`ai/skills/secoc-toyota`）。
- **证据**：
  - `E:/StarPilot/opendbc_repo/opendbc/car/toyota/rav4h_filter.py:1-25`
  - `E:/StarPilot/opendbc_repo/opendbc/safety/tests/test_toyota_rav4h_filter.py`
  - `E:/sp/opendbc_repo/opendbc/car/toyota/interface.py:183-186`
- **建议落地**：**不直接搬代码**。先由 controls-safety-engineer 裁决 sp 现有宽松检测在目标车型上是否存在误判；若需要，按 opendbc safety 100% 覆盖要求移植 filter + 正反测试。
- **风险**：高（panda safety 域）。证据等级 L2。**未经安全裁决与安全测试不得上车**。

### P3 · StarPilot 视觉限速 producer（US 模型，需场景适配评估）

- **能力**：`speed_limits/vision/producer.py`（480 行）+ 5 个 ONNX（限速牌检测/数值分类/停车牌等），自己从摄像头跑视觉限速。
- **sp 现状**：`sunnypilot/selfdrive/controls/lib/speed_limit/vision_limit.py`（107 行）是**决策规则**（消费上游 modeld 视觉限速读数，带大偏差需连续支持/低压制/只降不升三道误读防护），不是自己的生产者。
- **证据**：
  - `E:/StarPilot/openpilot/starpilot/speed_limits/vision/producer.py`
  - `E:/sp/openpilot/sunnypilot/selfdrive/controls/lib/speed_limit/vision_limit.py:1-20`
- **建议落地**：**先评估再决定**。StarPilot 模型是 US 限速牌，中国场景适用性未验证；且引入模型资产有体积/许可/推理成本。sp 现有决策规则已足够消费上游读数，**不建议优先搬**。
- **风险**：中（模型资产 + 场景适配）。证据等级 L2。

### P4 · StarPilot AOL 的设计思想（只借鉴文档护栏，不搬代码）

- **能力**：AOL（独立横向/纵向控制）把"意图/轴仲裁/原生权限/新鲜度"分离：意图与轴消息 30ms 新鲜度、原生确认 200ms、会话先协商零轴、权限不能由偏好授予、配置不全则无能力。
- **sp 现状**：无 AOL 全量（依赖全车系 `starpilot/car/<brand>/aol.py` adapter + panda safety 改造）。
- **sp 现状补充**：`openpilot/selfdrive/controls/lib/latcontrol_vehicle_tunes.README.md` 已经是"模块契约（负面清单式）"，第 19 行即有"这个模块**不做**什么"——该思想**已部分落地**（覆盖了最大的 4902 行文件）。
- **建议落地**：把 AOL 的**新鲜度边界**（意图/轴 30ms、原生确认 200ms、会话先协商零轴、权限不可由偏好授予）补进现有 controls 契约 README，并推广到其他 controls 模块。**不搬代码**。
- **风险**：低（文档）。证据等级 L2。

## 二、看起来缺失、实则已有（禁止重复移植）

| 候选                                                 | sp 等价物                                                                                         | 证据                                                 |
| -------------------------------------------------- | ---------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| cp `radar_motion`（17 文件）                           | `sunnypilot/carrot/radar_motion`（18 文件，`__init__.py` 导出与 cp 逐字一致，另多 cutin_alert/cutin_helpers） | 两仓 `__init__.py` 符号级对比                             |
| cp `recovery`                                      | `sunnypilot/carrot/recovery/server.py`                                                         | 文件路径一致                                             |
| cp `cluster`/`xiaoge`/`bluetooth`/`web`            | `sunnypilot/carrot/` 同名目录                                                                      | 目录对照                                               |
| StarPilot FLM                                      | `sunnypilot/flm`（56 文件）+ `flm_workspace.py`（3808 行），`flmanalysisd` 常驻 + ProfileOwner 安全门       | `process_config.py:475`、`latcontrol_torque.py:138` |
| StarPilot `steerlearnerd`                          | sp `flmanalysisd`（等价 offroad 分析器）                                                              | 进程对照                                               |
| StarPilot `sentry_motion`                          | `sunnypilot/sentry/`（sentryd/policy/notifications）                                             | 目录对照                                               |
| 9 个 upstream_sync 脚本                               | `.github/scripts/upstream_sync_*.sh`（9 个齐全）+ `upstream-sync.json`                              | 文件存在性                                              |
| validation 制度校验器                                   | `tools/ci/check_validation_artifacts.py`                                                       | 文件存在性                                              |
| `test_canpacket_abi.py` / `test_mutation_infra.py` | `opendbc_repo/opendbc/safety/tests/`                                                           | 文件存在性                                              |

## 三、明确不建议搬

| 项                                                                             | 理由                                                                             |
| ----------------------------------------------------------------------------- | ------------------------------------------------------------------------------ |
| Soloist / Galaxy / galaxy_bluetooth / companion / spotify / starport / uniden | 与驾驶安全无关的手机生态/娱乐/外设，`starpilot-vs-sp-comparison.md:143-144` 已排除                 |
| `spot_monitor`（V-ASM）                                                         | 模型元数据显示 AGPL-3.0/Ultralytics；`starpilot-vs-sp-comparison.md:170` 明确"我们不该碰这个模型" |
| AOL 全量 344 文件 flm 全量                                                          | 同源演化关系，全量移植等于把 sp 已演化的实现换回他 fork 版本                                            |
| cp 独有进程 `bridge`/`webjoystick`/`beep`                                         | 均为 `notcar` 调试或 C3 Lite 提示音，价值低                                                |

## 四、验证命令（可复算）

```bash
# 进程清单差异
python -c "import re; p=lambda f:set(re.findall(r'(?:PythonProcess|NativeProcess|DaemonProcess)\(\s*[\"\x27]([^\"\x27]+)',open(f,encoding='utf-8',errors='ignore').read()));print(sorted(p('E:/StarPilot/openpilot/system/manager/process_config.py')-p('E:/sp/openpilot/system/manager/process_config.py')))"

# radar_motion 文件差异（应只有 sp 多 2 文件）
python -c "import os; a=set(os.listdir('E:/cp/openpilot/selfdrive/carrot/radar_motion'));b=set(os.listdir('E:/sp/openpilot/sunnypilot/carrot/radar_motion'));print('cp only',a-b,'sp only',b-a)"

# 行动项落地检查
for f in test_canpacket_abi.py test_mutation_infra.py check_validation_artifacts.py; do find E:/sp -name "$f" | head -1; done
```

## 五、未验证项与门槛

- 全部结论为 L2/L4 静态证据；**未实跑 safety 套件**（需 Linux + scons）、未做实车验证。
- P2（RAV4H filter）涉及 safety 域，必须经 controls-safety-engineer 裁决 + 100% safety 覆盖测试后才可考虑。
- P3（视觉限速模型）需中国场景适用性验证 + 许可核对。
- 本清单不构成"可上车"判断。

