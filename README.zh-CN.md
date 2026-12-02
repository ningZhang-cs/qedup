# ProofUnit

[English](README.md) · **简体中文**

ProofUnit 是一个面向 agent 的通用命令行工具设计，服务于使用 Rust 实现软件、使用 Charon、Aeneas 和 Lean 4 做程序证明的项目。工作单元包含 Rust 模块、实际生产入口，以及支撑某项行为承诺的规格、证明和测试。agent 应能用 shell 找到单元、生成骨架、单独验证，并解释一次变更为什么需要重跑某些检查。

**当前处于设计评审阶段。** 本仓库提供中英文介绍、[中文详细设计](docs/design.zh-CN.md)和 [MIT 许可证](LICENSE)。下列命令和 skills 为拟议接口，CLI 与技能包尚未发布。

## 要解决的问题

假设存储层能认出重放的旧请求，调用方拿到旧结果后却仍执行了一次副作用。存储层的定理仍可能成立，生产行为已经改变。反过来，移动一个 Rust 声明可能只改变源码行号，实际抽取出的行为完全相同。单用整个仓库的指纹，很难判断哪部分需要重新验证。

ProofUnit 的设计保留原始源码、工具身份与证据，再从构建结果发现依赖，分别说明模型、生产调用对应和测试受到了什么影响。

## 验证单元

以 Cargo 包 `store` 的 Rust 模块 `journal::recording` 为例：

```text
crates/store/src/journal/recording.rs
proofs/store/journal/recording/
  Spec.lean              # 人写的用户可观察承诺
  Refines.lean           # 引用实际抽取入口的对应定理
  Counterexamples.lean   # 可选的反例
  unit.toml              # 有歧义或外部边界时补充配置
```

根据真实 Cargo 包和 Rust 模块确定目录，用目标、feature 和工具版本区分构建变体。生成的 Lean 放在构建输出，手写证明可以直接导入。多条业务线可以引用同一个共享合同；横跨调用方、存储和外部效果的承诺，可以独立建立组合单元。

## 拟议的 shell 工作流

| 命令 | agent 得到什么 |
| --- | --- |
| `proofunit discover --json` | 已发现单元、模块和目标，以及无法判定的情况 |
| `proofunit init store::journal::recording --dry-run --json` | 拟建目录和最小配置，供写入前审阅 |
| `proofunit init store::journal::recording` | 单元骨架；保留已有手写证明 |
| `proofunit explain store::journal::recording --json` | 原生产入口、生成声明、定理依赖、外部前提、测试和缺口 |
| `proofunit affected --base origin/main --json` | 按依赖排序的验证计划，逐项解释执行、复用或待确认的原因 |
| `proofunit check store::journal::recording --json` | 该单元及前置任务的实际结果和证据 |

模型定理可以通过，生产调用对应仍可能缺失，工具要分别报告。抽取失败、原始证据缺失或测试选中零条时，均不得给出生产行为已验证的结论。

## 面向 agent 的 skills

计划提供四条工作流：查询和解释项目、生成单元与配置、按 diff 规划验收、执行并解读结果。skills 与开发者及 CI 调用同一 CLI，读取带版本的 JSON。agent 负责写清用户行为、审核外部假设；工具负责解析符号、计算依赖和核验回执。技能文本本身不能签发成功结果。

## 跨项目复用

首个后端面向 Cargo → Charon → Aeneas → Lean/Lake。各仓库自己的路径、工具版本、编译配置和测试目标进入项目配置。后端说明能追踪哪些输入、产物支持哪一类结论。遇到未知依赖，扩大检查范围或保留明确缺口。保留原始产物与反例，便于独立审查。

欢迎通过 issue 讨论设计，附最小目录结构、变更示例和预期执行/复用范围即可。[中文设计稿](docs/design.zh-CN.md)给出了接口边界、结果模型和首版验收案例。
