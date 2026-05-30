# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## 目录结构

```
Ai 监测/
├── ai_runtime/                 ← 科研级 runtime（规则/状态/检查点/校验/编译器）
├── ai_behavior_monitor/   ← 行为监测预警（守护进程）
├── ai_backups/                 ← 对话备份脚本
├── ai_backups_files/           ← 备份数据存储
├── ai_token_usage/             ← 多 Agent token 用量采集
├── token_lab/                  ← Token 浪费测量与优化实验
├── .claude/                    ← settings.local.json（权限）+ scheduled_tasks.json（定时任务）
└── CLAUDE.md
```

整体架构分 5 层：数据采集 (`ai_token_usage`) → 行为分析 (`ai_behavior_monitor`) → Token 优化 (`token_lab`) → 运行时控制 (`ai_runtime`) → 备份恢复 (`ai_backups`)。所有守护进程通过 macOS LaunchAgent 保活。

## 数据保护规则 (CASE 001 衍生)

以下规则来自 VS Code 数据误删事故 (CASE 001, 2026-05-28)，具有 HARD 约束级别：

- **R23 备份验证**：任何创建"备份"或"导出"的操作完成后，必须执行完整性校验（大小比对 + 至少抽样验证），通过后才能建议删除源文件。校验失败 → 停止后续删除操作。
- **R24 逐项确认**：任何涉及"分组删除"的操作，必须逐项列出组内所有文件/目录，显示每个项目的文件数和大小。禁止使用"安全项"等聚合标签掩盖具体内容。
- **R25 冷却期**：禁止在同一轮对话中先创建备份、再建议删除该备份。备份存活最短冷却期为 7 天。
- **R26 关键目录保护**：`ai_backups_files/`、`D:\VSCode备份_剩余数据\` 及其父级备份目录为永久保护区，任何清理操作必须排除。

研究案例：`ai_runtime/cases/CASE_001_VSCODE_DATA_LOSS.md`

## Thinking Policy
Deep thinking (CoT/reasoning) only when: debugging, architecture decisions, novel problems, complex refactors, physics validation.
Skip thinking for: single-line fixes, boilerplate edits, routine file operations, obvious error fixes, repetitive API calls.
Judge by task complexity — if the fix is clear from the error message alone, act without reasoning.

## ai_runtime — 科研级 Runtime

分层 agent 运行时。设计原则：外部化 cognition，模型只做当前 step 推理。

```
ai_runtime/
├── ABI.md                  ← Prompt ABI v0.1 规范（22 条规则，4 个 profile）
├── TASK.md                 ← 当前任务
├── STATE.json              ← 当前状态（机器可读）
├── rules/                  ← token_policy / output_protocol / tool_policy
├── spec/                   ← YAML 规则定义（编译源）
├── compiler/               ← compile_prompt.py / dependency_graph.py / validate_roundtrip.py
├── generated/               ← 编译产物（runtime_prompt.md + manifest.json + ledger）
├── runtime/                ← ledger.py / tool_projection.py / validator_adapter.py
├── tests/                  ← run_all.py / e2e_runner.py / capability_audit.py / A/B 测试
├── checkpoints/ artifacts/ memory/
└── audits/                 ← runtime_compression_v2 审计结果
```

核心规则：
- 输出默认 JSON `{"status":"pass|fail","action":"...","result":"..."}`
- 禁止解释性开场白、叙述性推理、总结性收尾
- Reflection 仅在 validator 失败、不确定性 > 阈值、或明确要求时触发
- 工具输出压缩：只保留 exit_code + key_metrics + actionable_errors

```bash
cd ai_runtime
python3 compiler/compile_prompt.py --profile default    # 编译 runtime prompt
python3 compiler/validate_roundtrip.py                  # 校验编译正确性
python3 tests/run_all.py                                # 运行全部测试
```

## ai_behavior_monitor — 行为监测预警

Python 守护进程，轮询 AI 使用事件（JSONL），计算风险指标（突发度、节奏熵、速率接近度、提示词相似度），触发中文 macOS 通知。

```bash
cd ai_behavior_monitor
./run.sh        # 启动守护进程
./evaluate.sh   # 一次性风险检查
./dashboard.sh  # 生成 HTML 看板（需 matplotlib）
./backup.sh     # 日备份 + 完整性校验
./stop.sh       # 停止守护进程
```

核心模块：
- **monitor.py** — 守护进程（run/stop/status/summary/check）
- **evaluate_risk.py** — 四维加权风险评分（α=0.35 突发 + β=0.25 熵 + γ=0.25 速率 + δ=0.15 相似度），动态阈值基于 P90/P10
- **log_event.py** — 单事件写入 CLI
- **slack_notifier.py** — 多渠道中文通知
- **backup.py** — 数据备份（SHA-256 清单校验）

## ai_backups — 对话备份

监控 `~/.claude/history.jsonl`，内容变化时自动备份到 `ai_backups_files/`。SHA-256 去重。支持 ChatGPT 会话导入。

```bash
cd ai_backups
python3 ai_conversation_backup.py backup              # 立即备份
python3 ai_conversation_backup.py list                # 列出备份
python3 ai_conversation_backup.py import --chatgpt    # 导入 ChatGPT 会话
```

## ai_token_usage — Token 用量采集

多 Agent 运行时监控（8 个 agent：Cursor、Claude Code、ChatGPT、Codex、Lingma、Trae、Ollama、bridge）。processes 扫描 + 日志解析 + 事件标准化 → SQLite。

```bash
cd ai_token_usage
source .venv/bin/activate
bash scripts/run_all.sh    # 全管道编排
bash scripts/start_ui.sh   # Streamlit 可视化
```

- `collectors/` — 进程采集 + 日志采集 + 事件标准化
- `config/agents.yaml` — 8 个 agent 的检测规则和日志路径
- `dashboard/app.py` — Streamlit 可视化

## token_lab — Token 浪费测量与优化

离线分析框架，精确分类对话中的 token 浪费（thinking / markdown / prose / tool_verbose / redundant / reflection），支持 A/B 测试和经济成本分析。

**架构**: `harness.py`（分析引擎）→ `measure.py`（CLI 入口）→ `ledger.py`（审计日志）→ `validators/`（4 类校验器 + oracle 语义检查）

**关键结论**（来自 STRATEGY.md）：工具输出 token 多为缓存命中（几乎免费），真正烧钱的是 thinking / markdown / prose 等输出 token。优化重点不是砍 token 数量，而是砍贵的 token。

```bash
cd token_lab
python3 measure.py analyze --all                        # 分析全部项目
python3 measure.py analyze --project "Ai 监测"          # 分析指定项目
python3 measure.py ab --fixtures experiments/fixtures/  # A/B 测试
python3 monitor.py trend                                # 查看浪费趋势
python3 measure.py import-usage --db path/to/db         # 导入账单数据
python3 tests/test_ledger.py && python3 tests/test_validators.py  # 运行测试
```

## 开机自启（macOS LaunchAgent）

| 服务 | 目录 | 功能 |
|------|------|------|
| `com.catking.behavior-risk-monitor-v2` | `ai_behavior_monitor` | 行为监测预警（2s 轮询） |
| `com.catking.token-lab-monitor` | `token_lab` | Token 浪费趋势监控（7min 轮询） |
| `com.catking.ai-conversation-backup` | `ai_backups` watch 模式 | 对话自动备份（60s 轮询） |

所有 plist 位于 `~/Library/LaunchAgents/`，KeepAlive + RunAtLoad，使用 `/opt/anaconda3/envs/test/bin/python3`。
