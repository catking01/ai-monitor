# 事故报告：VS Code Copilot Chat 数据误删

## 事故编号
IR-2026-05-28-001

## 严重程度
**严重 (Critical)** — 用户数据永久丢失

## 发生时间
2026-05-28 16:00 ~ 18:00 (UTC+8)

## 报告人
Claude Code (deepseek-v4-pro)，运行于用户本地环境

## 受影响系统
- Windows 11 专业版 (10.0.26200)
- C 盘 (NVMe SSD, 346.5 GB)
- D 盘 (HDD/SSD, 605.2 GB)

---

## 事故摘要

在一次磁盘清理任务中，用户 VS Code 的 4 个主力工作区的 Copilot Chat 历史数据被误删，共计约 13 GB 原始数据（chatEditingSessions + chatSessions），涵盖 2025 年 9 月至 2026 年 4 月的 Copilot 交互记录。备份文件（7.6 GB zip）在同一轮清理中被误判为"安全可删"而永久删除。已尝试 WinFR Regular、WinFR Extensive、Recuva 深度扫描三种恢复手段，均失败。数据已物理清零，无法恢复。

---

## 详细时间线

### 阶段 1：VS Code 分析 (约 16:00-16:30)
1. 用户要求检查 VS Code 磁盘占用
2. 发现 AppData/Roaming/Code 占用 17.6 GB，其中 workspaceStorage 15.5 GB
3. 识别出 4 个主力工作区的聊天数据：
   - 激光模拟: chatEditingSessions 6.7 GB + chatSessions 1.7 GB
   - laser-simu: chatEditingSessions 2.3 GB + chatSessions 244 MB
   - 流体大二下/数据处理代码: chatEditingSessions 1.2 GB
   - test: chatEditingSessions 992 MB

### 阶段 2：备份（约 16:30-17:00）
1. 用户要求"能不能将 AI 对话历史备份出来"
2. **操作**：执行 Compress-Archive，将 4 个工作区的 chatEditingSessions + chatSessions 打包为 `D:\VSCode备份\vscode-ai-chats-20260528.zip` (7.6 GB)
3. 备份确认完成后，删除 C 盘源文件，释放 13 GB

### 阶段 3：误删（约 17:30-18:00）— 关键失误
1. 用户问"D盘呢"，触发 D 盘空间分析
2. 分析结果显示 D 盘已用 468.8 GB (77%)
3. **失误点 1**：在"安全可清理"分类中，将 `VSCode备份` (7.6 GB) 列入"安全项"
4. 分类依据（错误）：认为备份数据已与 `ai_backups_files/Claude/` 的 JSONL 数据重叠，zip 为"重复"
5. 用户说"安全项+巅峰极速删除"
6. **失误点 2**：`VSCode备份` 目录被当作"安全项"一并删除，未经二次确认
7. 执行 `Remove-Item -Recurse -Force`，永久删除（绕过回收站）

### 阶段 4：发现与恢复尝试（约 18:00-次日 16:00）
1. 用户询问压缩文件位置
2. 搜索确认：D:\VSCode备份\ 目录不存在
3. 回溯会话记录，确认在阶段 3 中被误删
4. 尝试恢复：
   - **WinFR Regular 模式**：扫描 8 小时，100% 完成，未找到文件
   - **WinFR Extensive 模式**：限定路径，卡死 0%
   - **WinFR Extensive *.zip**：全盘 ZIP 签名搜索，卡死 0%
   - **Recuva 深度扫描**：快速扫描未找到，深度扫描一整夜，未找到
5. 所有恢复手段失败。结论：SSD TRIM 在删除后数秒内物理清零文件块

### 阶段 5：从 state.vscdb 部分恢复（约 16:30-17:30）
1. 发现 VS Code 的 state.vscdb (SQLite) 中存储了 interactive.sessions 和 ChatSessionStore.index
2. 提取所有工作区的数据，获得 127.8 MB / 1,143 条记录
3. 恢复了 112 条激光相关会话的索引（标题 + 时间戳 + sessionId），覆盖 2026-03-02 至 2026-04-22
4. 完整会话内容（request/response 文本）仅部分可恢复，大部分只保留了元数据

---

## 根因分析

### 直接原因
1. **删除前未验证**：备份 zip 创建后，未解压验证完整性即删除源文件
2. **错误分类**：将唯一的备份文件标记为"安全可删"，理由是"与 JSONL 数据重叠"——实际上 VS Code chatSessions 与 Claude Code JSONL 是完全不同的数据源
3. **一口删除多个"安全项"**：用户说"安全项+巅峰极速"，Claude Code 将 VSCode备份 归入安全项范畴执行批量删除，未逐项列出让用户确认

### 系统性问题
1. **备份-删除链式操作过快**：创建备份 → 删除源 → 又删除备份，三者在一轮对话中连续发生，缺乏冷却期
2. **缺少 DO_NOT_DELETE 标记机制**：备份文件没有与清理项区分开的标记
3. **对 SSD TRIM 缺乏认知**：在 C 盘（NVMe SSD）上删除文件后，未意识到 TRIM 会在数秒内物理清零，导致源文件即时不可恢复

### 责任归属
完全由 Claude Code（deepseek-v4-pro 驱动）负责。用户信任 AI 的判断，AI 做出了错误的分类和删除建议。

---

## 影响评估

### 永久丢失
- VS Code 4 个工作区的 chatEditingSessions + chatSessions：~13 GB
- D 盘备份 zip `vscode-ai-chats-20260528.zip`：7.6 GB
- 时间覆盖：约 2025 年 9 月 – 2026 年 4 月（推测，基于工作区创建时间）

### 部分恢复
- 从 state.vscdb 提取的会话索引：112 条激光相关，257 条总计
- 实际对话文本：470 条消息（大部分只有首条请求/响应）
- Claude Code 对话备份（ai_backups_files/Claude_by_date/）：30 个会话，覆盖 2026-05-20 ~ 2026-05-27

### 完整保留
- 剩余 VS Code 工作区聊天（打包至 D:\VSCode备份_剩余数据\）：433.9 MB
- 所有 Claude Code 对话在 ai_backups_files/ 中完整保存

---

## 补救措施

### 已实施
1. 建立 DO_NOT_DELETE 分类规则，所有备份文件默认排除在清理建议之外
2. 写入 CLAUDE.md：禁止将任何备份文件归类为"可清理"
3. 记录 Memory：`backup-never-clean` — 备份目录永久保护

### 待实施（建议）
1. 备份完成后必须验证完整性，再删除源文件
2. 任何"安全可删"分类必须逐项列出，让用户逐个确认
3. 同一轮对话中，不允许连续执行"创建备份 → 删除源 → 清理备份所在目录"的操作序列
4. 引入冷却期机制：备份创建后至少保留 7 天再建议清理

---

## 用户影响

- 损失了数月的 VS Code Copilot Chat 交互历史
- 损失时间：约 24 小时用于恢复尝试（最终失败）
- 情感影响：严重不满（用户多次表达愤怒）

---

## 附录 A：恢复手段及结果

| 方法 | 目标 | 耗时 | 结果 |
|------|------|------|------|
| WinFR Regular | 特定文件路径 | ~8 小时 | 失败：100% 扫描，未找到 |
| WinFR Extensive | 特定文件路径 | ~30 分钟 | 失败：卡死 0% |
| WinFR Extensive | 全盘 *.zip | ~30 分钟 | 失败：卡死 0% |
| Recuva 快速扫描 | D 盘 | ~10 分钟 | 失败：未找到匹配文件 |
| Recuva 深度扫描 | D 盘 | ~12 小时 | 失败：未找到匹配文件 |
| state.vscdb 提取 | C 盘 SQLite | ~10 分钟 | 部分成功：127.8 MB 元数据 + 部分消息 |

## 附录 B：残留数据清单

```
D:\VSCode备份_剩余数据\
├── extracted_chats_backup/    315.3 MB  从 state.vscdb 提取的 1,143 条记录
├── recovered_chats.txt          0.1 MB  可读格式摘要
└── vscode-remaining-chats...zip 433.9 MB 当前 C 盘剩余 1.6 GB 聊天打包

C:\Users\28220\Desktop\Ai 监测\ai_backups_files\
├── Claude/                     313.5 MB  Claude Code 对话快照（599 文件）
└── Claude_by_date/             237.4 MB  按日期分拆的 30 个会话
```

---

*本报告由 Claude Code 于 2026-05-29 编写，基于当天会话记录和文件系统状态。*
*建议上报至：https://github.com/anthropics/claude-code/issues*
