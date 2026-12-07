# `selfdrive/controls/` — 跨模块契约（横向 / 纵向控制边界）

> 本文件是契约文档，不是使用教程。它把 AOL（Independent lateral and longitudinal
> control）体系中**跨模块的边界规则**沉淀到本仓，供 controls 层各模块自查。
>
> 来源：StarPilot `openpilot/starpilot/aol/`（MIT, comma 2018 血统；见 `NOTICE.md`）。
> 本仓当前**没有** AOL 实现，本文件记录的是它暴露出的**设计护栏**，不是移植进度。
>
> 单模块的负面清单见各文件自己的 README（如
> `lib/latcontrol_vehicle_tunes.README.md`）。

## 一、轴与信号：七信号不可混淆

AOL 把「控制轴是否在工作」拆成**七个彼此独立的信号**。任何一层把其中两个
当成同一个事实，就是把「选中了模式」写成了「车在动」。

| 信号 | 含义 | 不可推出 |
|---|---|---|
| `request` | 有人请求该轴工作 | 不可推出已授权 |
| `permission` | 原生件（Panda/车型）授予该轴权限 | 不可推出已生效 |
| `effective` | 该轴在控制律里实际生效 | 不可推出在发指令 |
| `command_active` | 有实际执行器指令（解出 CAN 指令） | 不可推出安全允许 |
| `blocking_fault` | 该轴被策略/故障阻断 | — |
| `input_fresh` | 该轴输入未过期 | — |
| `displayed_active` | UI 上显示为工作中 | 不可推出真实生效 |

**规则**：`permission` 与 `effective` 不可由 `request` 推出；`command_active`
不可由 `effective` 推出；`displayed_active` **永不**可推出任何真实状态。
「收到中性 CAN 包」或「safety 允许列表判定通过」**都不**构成指令活动证据。

来源：`E:/StarPilot/openpilot/starpilot/validation/control_modes.py:15-16`
（`AXIS_SIGNALS` / `EXPECTED_SIGNALS`）。

## 二、缺失观测 = 未知，不是「未工作」

- 观测缺失（null / 缺字段）只能记为 **unknown**，不得推断为 inactive。
- **控制 CAN 未观测到** 时，不能推断「没有发出指令」。
- 安全反馈过期时同理。

这条对 sp 尤其重要：sp 近期修过 commIssue，链路上多处用「没消息」近似
「没在工作」，在证据语境下这是错的（对比 `selfdrived` 的
`SubMaster.valid` 语义：发布方停发后 `valid` 冻结为最后值）。

来源：`control_modes.py:155-158`（`control CAN not observed; no-command cannot be inferred`）。

## 三、新鲜度边界（数值以 StarPilot 为准，移植时按本仓实际时基复核）

| 常量 | 值 | 含义 |
|---|---|---|
| `INTENT_MAX_AGE_NS` | 30 ms | 用户意图消息最大存活时间 |
| `AXIS_MAX_AGE_NS` | 30 ms | 轴状态消息最大存活时间 |
| `SAFETY_MAX_AGE_NS` | 200 ms | 原生安全确认最大存活时间 |

来源：`E:/StarPilot/openpilot/starpilot/aol/runtime.py:16-18`。
判定一律用**单调钟**（本仓 `time.monotonic_ns()`），host 与 pandad 必须同钟。

**规则**：过期即视为不可用（fail-closed），不得「沿用最后已知值」继续授权。

## 四、权限不可由偏好授予

- **保存的偏好不授予任何能力**。设置里把某个开关打开，不等于获得了转向或
  纵向权限——权限来自原生件确认，与偏好是两套独立事实。
- **配置不全 = 无能力**，而不是「按默认能力」。未知或畸形的车型配置拿到的是
  **零能力**，不是宽松默认。
- 「设置可用」「意图被准入」「普通运行时支持」是**三件独立的事**，不能互相
  推导。

来源：`E:/StarPilot/openpilot/starpilot/aol/README.md`（"a saved preference
cannot grant steering or longitudinal permission"、"Unknown or malformed
configurations receive no capability"）。

## 五、会话与确认

- 新的轴会话**先协商一个已确认的零轴请求**，再谈其他轴。
- CAN 无效或按键所有权转移会**取消**未完成的 hold；司机主动的轴暂停则**保持
  锁存**，直到司机改变。
- 轴暂停与「故障恢复」不是一回事：故障恢复规则来自**具名的、带哈希的车型
  策略**，不由模块自行推断。

来源：`E:/StarPilot/openpilot/starpilot/aol/README.md`。

## 六、选中了模式 ≠ 当前在动

- 「选择了哪个模式」与「这一瞬间请求了什么」「安全是否允许」「host 是否实际
  生效」「解出的控制指令是什么」「UI 显示什么」是**五个不同的事实**。
- 一个 all-inactive 的 trace **不能**证明某个主动模式可用——必须观测到该模式下
  的实际活动样本。

来源：`E:/StarPilot/openpilot/starpilot/validation/README.md`（"Selection is
distinct from instantaneous request, safety permission, effective host state,
decoded active commands and displayed state"）。

## 七、证据与资格边界

- 通过控制模式证据校验（`tools/ci/check_control_trace.py`）**只说明录制的
  证据符合声明的契约**；它**不**建立车辆资格、**不**建立发布资格。
- 校验器输出固定带 `vehicle_qualification: not_established`。
- synthetic 证据**不能**满足覆盖门禁；即使 recorded 覆盖完整，也不等于实车验证。
- 本文件任何条款都**不构成**可上车判断。

来源：`control_modes.py:201-206, 209-229`；`E:/sp/tools/ci/check_control_trace.py`。

## 八、与本仓现状的差距（自陈，非 TODO）

| AOL 护栏 | sp 现状 | 备注 |
|---|---|---|
| 七信号分离 | 未在 controls 层显式建模 | sp 的证据链目前用 `carOutput`/`deviceState` 等间接字段 |
| 缺失=未知 | 部分违背（见第二节） | sp 近期 commIssue 加固引入的「豁免」语义需与本条对齐 |
| 30ms/200ms 新鲜度 | 未统一 | sp 各处自定时基 |
| 偏好不授予权限 | 部分成立 | `safe_mode` 与 UI 黑名单是不同层的东西 |
| 配置不全=无能力 | 有零散对应 | 未系统化 |
| 会话先协商零轴 | 无对应实现 | 属 AOL 范畴 |
| 校验器不授予资格 | 已具备 | `tools/ci/check_control_trace.py` |

## 自我限定

本文件记录的是**边界规则**，不是实现。任何一条被改写都必须同时回答：
这条规则守护的**真实失效模式**是什么、去掉它会**新增**哪一类静默失败、
以及**用什么可复算的检查**证明新规则仍然成立。按 `docs/validation-artifacts.md`
口径，本文件属代码层证据（≤L4），行车结论需 ≥8 级。
