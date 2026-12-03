# qedup

[English](README.md) · **简体中文**

面向 agent 的 Rust/Lean 验证命令行工具。根据编译后的 Rust 模块生成镜像证明目录，用 Charon/Aeneas 抽取真实函数，用 Lean 检查手写定理，再依据 Git 变更选择单元、解释历史证据。开发者、CI 和技能包共用一套 shell 入口。要求 Python 3.11+ 和 POSIX 环境，Python 运行时无第三方依赖。[MIT 许可证](LICENSE)

## 快速开始

在本仓库内安装命令行工具并列出技能：

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/qedup skills --json
```

[示例项目](examples/store)按独立仓库设计。把该目录复制到新位置，初始化 Git 并提交文件，在新仓库根目录执行已安装的 CLI。编译前按[后端指南](docs/backend.md)准备固定版本的 Rust nightly、Charon、Aeneas、Lean 与 Lake。Python 安装包自身即可进行技能管理，Rust 模块发现需要 nightly 的 rustdoc。

```sh
qedup discover --json
qedup init store::journal --dry-run --json
qedup init store::journal
qedup explain store::journal --json
qedup affected --base HEAD --json
qedup verify --base HEAD
```

示例用真实 Rust 测试检查调用方：历史请求保留当前连接，当前请求执行撤销。Lean 审计确认定理来自 Refines，陈述直接引用实际生成的入口与 Spec 中的谓词，并检查所用公理。性质本身能否表达真实产品需求仍需要评审。

## 验证单元与技能包

```text
src/journal.rs
proofs/store/journal/
  Spec.lean          # 用户能观察到的合同
  Refines.lean       # 连接生成定义的定理
  unit.toml          # 入口、定理、边界及精确测试用例
```

构建产物和回执放入 `.qedup/`。跨单元可声明 `requires`，工具也识别对其他 qedup 单元命名空间的引用。加 `--json` 可读取带版本的结构化输出。退出码 0 表示命令完成，1 表示失败，2 表示检查未完成或查询存在缺口。创建骨架与验证通过分别报告；explain 中的旧回执标为历史证据。

运行 `qedup skills --install /path/to/skills` 可把查询、生成、影响规划、执行验收四个技能安装到指定目录。若同名技能内容不同，会报告冲突并保留原文件。

## 查看前提和调用点

运行 `qedup bounds` 可以查看整仓声明，用 `qedup bounds store::journal --json` 查看一个单元。每条性质都会列出批准的 Lean 命题、Rust 入口、外部合同、依赖性质和调用点前提。尚未提供证明引用的调用点标为缺少证据。历史结果附有当时的候选与状态，使用 `verify` 或 `check` 可以取得本次验收结果。

同一单元可以声明多条 `[[property]]`，各有自己的证明页面，共用 `Approved.lean`。评审时检查完整命题和依赖定义。候选证明增加前提后，仍须能证明原来批准的命题。[多性质与跨模块示例](examples/properties) · [边界和验收规则](docs/backend.md#named-properties-and-bounds)

## 验收一个 PR

以实际评审基线运行以下命令。如果是首次验收干净基线，用 `--base HEAD`。输出会列出实际候选、覆盖变化和每个阶段的执行或复用依据。退出 0 表示已配置检查通过，1 表示失败，2 表示证据不足或覆盖变化需要确认。

```sh
qedup verify --base origin/main
qedup verify --base origin/main --full --json
qedup cache stats --json
qedup cache gc --target-mib 1024 --json
```

默认显示变更、性质结果、复用阶段和待处理问题。在同一个工作树内，按输出的运行编号执行 `qedup report --run <编号> --property '单元#性质'` 可展开一条性质，`qedup report --run <编号> --json` 可读取完整回执。两种读取都不重新验收。若最新记录已被其他运行替换，编号检查会报错。

用 `--pin` 固定干净提交的验收证据。跨次复用要求可信且不可变的 `QEDUP_ENVIRONMENT_ID`。用 `--workers` 设置并行单元上限，用 `--jobs` 设置单元内部线程，可另给 `--memory-mib` 总预算。跨工作树共享由项目启用。缓存回收默认预览，指定 `--apply` 才执行。

当前后端支持库模块和直接自由函数入口。业务规格和外部合同前提由项目提供。[后端、证据与资源说明](docs/backend.md) · [中文设计](docs/design.zh-CN.md)。

验收完成后，`qedup bounds` 从已检查的 Lean 命题列出输入、前提及所属合取分支，并展示登记契约的定义。`qedup verify --base <提交> --json` 的 `coverage.review_groups` 将命题、调用点和构建材料的变化分别列出。是否需要审阅以 `coverage.approval` 为准。[报告字段与版本说明](docs/backend.md#pr-verification-and-pinned-evidence)
