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
qedup check store::journal --jobs 1 --json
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

## 效率与边界

默认单路执行，复用 Cargo 目标目录和 rustdoc 增量构建，子进程日志直接写文件。每阶段只保留最近一代，受控环境可显式启用跨调用的回执复用。默认对未知工作区依赖保守重验。v0.1 支持库模块和直接自由函数入口；业务性质、外部合同与构建环境的完整性仍由使用者说明。

[后端、配置与资源说明](docs/backend.md) · [中文设计与后续方向](docs/design.zh-CN.md)。报告问题时请附工具版本、命令、最小项目与预期阶段，去除私密日志和凭据。
