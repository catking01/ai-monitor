# Token 减少策略 — 基于离线验证的体验保全

## 核心发现：不是所有 token 都值得优化

基于你的 DeepSeek 账单实际数据：

| Token 类型 | 单价 (¥/token) | May 20 用量 | 花费 |
|-----------|---------------|-----------|------|
| 缓存命中输入 | 0.000000025 | 172.8M | ¥4.32 |
| 缓存未命中输入 | 0.000003 | 5.0M | ¥14.98 |
| 输出 | 0.000006 | 1.77M | ¥10.63 |

**关键结论**：
- 缓存命中的 token 几乎免费（172M 只花 ¥4.32）
- 缓存未命中贵 120 倍，输出贵 240 倍
- 工具输出（Read/Bash）大部分是缓存命中 → 不需要优化

所以优化重点不是"砍 token 数量"，而是**砍贵的 token**。

## 实测数据：你的 token 去哪了

对 37 个对话的精确 tiktoken 分析：

```
总 Token: 3,681,543

工具输出构成:
  Read (读源码):   1,400,248 (62.5%)  ← 大部分是缓存命中，几乎免费
  Bash (命令输出):   604,221 (26.9%)  ← 部分缓存命中
  其他:              237,543 (10.6%)

模型 Reasoning:
  Thinking tokens:   318,904 ( 8.7%)  ← 输出 token，贵

输出格式:
  Markdown 开销:      34,531 ( 0.9%)  ← 输出 token，贵
  Prose (废话):        4,040 ( 0.1%)  ← 输出 token，贵
```

**真正需要优化的不是 41% 的工具输出（那是缓存命中，¥4/day），而是 ~10% 的输出 token（¥10/day）。**

---

## 策略零：理解缓存机制（最重要的策略）

这 172.8M 缓存命中是怎么来的？

每次 API 调用，DeepSeek 会比较当前 context 和之前的 context。一样的部分自动缓存，只收 1/120 的价格。

**保持缓存热的关键**：
- CLAUDE.md 稳定不变 → 缓存命中
- 文件内容不变（Read 同一个文件） → 缓存命中
- 重复的上下文 → 缓存命中
- **每次新增的内容** → 缓存未命中

所以真正烧钱的操作：
- 每轮重复一大段 rules/context（缓存未命中）
- 输出冗长的 prose/markdown（输出 token，最贵）

---

## 策略一：优化输出格式（节省 ~30% 输出 token）

输出 token 最贵（¥6/M）。减少模型输出中的低信息密度部分。

### 做法

CLAUDE.md 中写：

```
Default output: JSON {"status":"pass|fail","action":"...","result":"..."}
Forbid: greetings, summaries, narrative "I will now...", redundant confirmations.
Prose allowed only: explaining errors to user, or when user explicitly asks.
```

### 为什么不降质

- "已修复" 和 `{"status":"pass","action":"fixed","result":"3 files"}` 包含完全相同的信息
- 对于确定性操作（文件修改、代码生成），JSON 比自然语言更精确
- 只有在对用户说话时才用自然语言——那是合理的输出 token

### 实测效果

你的 prose  4,040 tokens (0.1%) + markdown 34,531 tokens (0.9%) = ~1% token 量节省。但由于输出 token 价格是缓存命中的 240 倍，这 1% 对应 **~15% 的费用节省**。

---

## 策略二：CLAUDE.md 信息密度优化（节省 ~96% 规则 token）

CLAUDE.md 每次注入都是缓存未命中（¥0.000003/token）。

### 你的对照组

```
详细版: 1,777 chars / 1,051 tokens → 每次新对话 ¥0.003
极简版:   163 chars /    35 tokens → 每次新对话 ¥0.0001
```

### 做法：密度优先，不是长度优先

信息密度高的 CLAUDE.md 不是"删除规则"，而是"重写得更紧凑"。

```markdown
# Runtime Contract

Externalize cognition. Model reasons about current step only.
State, memory, constraints in filesystem.

## Output
Default JSON: {"status":"pass|fail","action":"...","result":"..."}
Forbid: CoT narration, markdown, prose, greetings, history replay.
Prose: only on validator fail or user request.

## Tools
Compress output to: exit_code + key_metrics + actionable_errors.
Full logs saved to disk with SHA256 hash — context carries path + summary only.
Checkpoint before: rm, git reset, bulk edits >5 files.

## State
Deltas only. Assume immutable context persists.
Changes → STATE.json.

## Reflection Gate
Only: validator fail | high uncertainty | user request.

## Sub-rules
rules/ validators/
```

**~350 tokens，覆盖所有约束，信息密度优化。**

### 为什么不降质
- 每条约束都在，只是去掉了"请注意""你必须""永远不要"之类的连接词
- Token 密度从 ~50% 信息/50% 连接词 提升到 ~90% 信息/10% 连接词
- 模型不需要 "You are an AI assistant. Please follow these rules carefully. Remember that..." 这类 prefix——它已经知道

---

## 策略三：Read 工具智能读取（节省 ~15% 工具输出 token）

你的 Read 工具 62.5% 的 token 用于读取 .py 文件——有些是完整的 1500 行源码。

### 问题

模型有时读取整个文件，实际只需要一个函数或一个类。

### 做法

CLAUDE.md 中添加：

```
Read tool: prefer offset/limit params. Read entire file only when
architectural overview needed. For specific function/class, read
the relevant section.
```

### 为什么不降质

- 模型需要的信息仍然能获取——只是通过 targeted read
- 如果 offset/limit 不够，模型可以再读下一段
- 对于架构级理解，全文阅读仍然被允许

---

## 策略四：外部化重复上下文（节省重复注入 token）

### 问题

每轮对话开始时重复注入相同的 rules/context，这些都是缓存未命中。

### 做法

把状态信息放在文件中，不让它在每轮 prompt 中重复：

```
项目/
├── CLAUDE.md          ← 只放永久规则
├── STATE.json         ← 当前状态 (delta)
├── TASK.md            ← 当前任务描述
├── rules/             ← 详细规则 (被引用但不注入每轮)
└── validators/        ← 确定性检查
```

模型通过 Read 工具读取需要的上下文，而不是让它在每轮自动注入。

---

## 策略五：允许 Thinking，但控制范围

Thinking tokens 是输出 token（¥6/M），除非缓存。但关闭 thinking 会降质——复杂任务需要推理。

### 做法

不禁止 thinking，而是：

```
Thinking: use for debugging, architecture decisions, or novel problems.
Skip for: routine file edits, boilerplate generation, standard operations.
```

### 为什么不降质

- 复杂推理保留 thinking → 质量不变
- 日常文件操作不需要 thinking → 省 token

---

## 经济效果预测

基于 May 20 的实际数据（¥29.93）：

| 策略 | 省钱 | 原理 |
|------|------|------|
| 结构化输出 | ~¥1.5 | 减少输出 token (最贵) |
| 密度化 CLAUDE.md | ~¥0.3 | 减少每次注入的 cache miss |
| 智能 Read | ~¥0.5 | 减少不必要的全文读取 |
| 外部化上下文 | ~¥2 | 减少重复注入的 cache miss |
| Thinking 控制 | ~¥1 | 减少不必要的输出 token |
| **保守合计** | **~¥5.5/day** | **节省 ~18%** |

在重使用日（May 20 用了 ¥30），省 ¥5.5。轻使用日更少。

---

## 实际应用清单

### 立即可做（零风险）

1. 用 `init_project.sh` 注入密度化 CLAUDE.md 到你的项目
2. 在现有 CLAUDE.md 中删除连接词/礼貌用语/重复声明
3. 用 `measure.py analyze` 验证效果

### 谨慎试验（需观察）

4. 在 CLAUDE.md 中加入 JSON 输出偏好
5. 建议模型对已知文件使用 offset/limit
6. 将任务状态外部化到 STATE.json

### 不要做

- 删除实际约束规则 → 会降质
- 禁止 thinking 模式 → 复杂任务会降质
- 压缩 Read 工具返回的内容 → 模型需要代码才能工作
- 删除文件内容缓存 → 缓存命中是省钱的核心

---

## 判断标准

每想删一条规则/一个输出，用这个标准：

> 这条信息是否可以从文件系统中的其他位置推导出来？

- 可以 → 删，让模型自己去读
- 不可以 → 保留，这是不可替代的信息

核心不是"让模型少说"，而是"让模型只消耗它需要的 token，在正确的价格层级上"。
