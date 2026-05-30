---
name: runtime-dev
description: ai_runtime 开发循环——编译 prompt、校验正确性、运行测试，一键或分步
---

# Runtime Dev Skill

ai_runtime 科研级 runtime 的开发工作流。

## 工作目录

```
/Users/catking/Desktop/Ai 监测/ai_runtime
```

## 标准开发循环

### 步骤 1: 编译 prompt
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 compiler/compile_prompt.py --profile default
```

可选 profile: `minimal`, `default`, `verbose`

### 步骤 2: 校验编译正确性（roundtrip）
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 compiler/validate_roundtrip.py
```

### 步骤 3: 运行全部测试
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 tests/run_all.py
```

### 全流程一键执行
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 compiler/compile_prompt.py --profile default && python3 compiler/validate_roundtrip.py && python3 tests/run_all.py
```

## 其他常用操作

### 语义漂移检查
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 tests/semantic_drift.py --old generated/manifest.json --new generated/manifest.json
```

### 查看 manifest
```bash
python3 -m json.tool "/Users/catking/Desktop/Ai 监测/ai_runtime/generated/manifest.json"
```

### A/B 对比测试
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 tests/ab_compare.py
```

### 能力审计
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 tests/capability_audit.py
```

### 端到端测试
```bash
cd "/Users/catking/Desktop/Ai 监测/ai_runtime" && python3 tests/e2e_runner.py
```

## 关键文件

| 文件 | 用途 |
|---|---|
| `compiler/compile_prompt.py` | 编译 YAML 规则 → runtime prompt |
| `compiler/validate_roundtrip.py` | 校验编译产物完整性 |
| `compiler/dependency_graph.py` | 规则依赖图 |
| `spec/` | YAML 规则定义（编译源） |
| `generated/` | 编译产物（prompt + manifest + ledger） |
| `tests/run_all.py` | 全部测试入口 |
| `ABI.md` | Prompt ABI v0.1 规范 |

## 使用规则

- 用户说"编译"/"compile" → 执行步骤 1
- 用户说"校验"/"validate" → 执行步骤 2
- 用户说"测试"/"test" → 执行步骤 3
- 用户说"完整循环"/"full cycle" → 一键执行全流程
- 用户说"切换 profile" → 重新编译指定 profile
- 编译失败时检查 YAML 源文件语法
- 测试失败时读取失败输出，定位具体用例
