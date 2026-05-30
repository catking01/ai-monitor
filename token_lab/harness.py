#!/usr/bin/env python3
"""Token 浪费分类引擎。

对 Claude Code JSONL 对话进行精确 token 计数，按 7 类浪费源分类：
  thinking / markdown / prose / tool_verbosity / redundant / reflection / essential

核心原理：信息熵 — 找出低信息密度的 token 占比。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import tiktoken

_enc = tiktoken.get_encoding("cl100k_base")

# ── 检测模式 ─────────────────────────────────────────

MARKDOWN_RE = re.compile(
    r"^#{1,6}\s|^\*{1,2}.*\*{1,2}|^[\-\*]\s|^\d+\.\s|^>|\*\*|\*{1,2}(?!\s)|`{1,3}|^---+$|^\|",
    re.MULTILINE,
)

PROSE_RE = re.compile(
    r"(?:^|\n)\s*"
    r"(Let me|I will|First,?|Next,?|Then,?|Now,?|"
    r"I need to|We need to|The reason|Because|"
    r"I think|I believe|In conclusion|Therefore|However|"
    r"To summarize|As you can see|Note that|It is worth|"
    r"首先|接下来|然后|因此|所以|总之|我们需要|"
    r"让我|我会|我认为|这表示|"
    r"Here.{1,30}(?:is|are) the|I.{1,10}(?:going to|will now|shall)|"
    r"Based on the|After (?:careful |)analysis)",
    re.MULTILINE,
)

REFLECTION_RE = re.compile(
    r"(I should have|let me reconsider|looking back|I realize|"
    r"upon reflection|on second thought|that was wrong|"
    r"I apologize|my mistake|I made an error|"
    r"let me (?:try again|rethink|re-evaluate))",
    re.IGNORECASE,
)


# ── 数据结构 ──────────────────────────────────────────

@dataclass
class WasteProfile:
    thinking: int = 0
    markdown: int = 0
    prose: int = 0
    tool_verbose: int = 0
    redundant: int = 0
    reflection: int = 0
    essential: int = 0

    @property
    def total(self) -> int:
        return self.thinking + self.markdown + self.prose + self.tool_verbose + self.redundant + self.reflection + self.essential

    @property
    def waste(self) -> int:
        return self.thinking + self.markdown + self.prose + self.tool_verbose + self.redundant + self.reflection

    @property
    def waste_pct(self) -> float:
        t = self.total
        return self.waste / t * 100 if t else 0

    def to_dict(self) -> dict:
        return {
            "thinking": self.thinking,
            "markdown": self.markdown,
            "prose": self.prose,
            "tool_verbose": self.tool_verbose,
            "redundant": self.redundant,
            "reflection": self.reflection,
            "essential": self.essential,
            "waste_total": self.waste,
            "total": self.total,
            "waste_pct": round(self.waste_pct, 1),
        }


@dataclass
class ConversationReport:
    session_id: str
    project: str
    message_count: int
    profile: WasteProfile = field(default_factory=WasteProfile)
    tool_call_names: list = field(default_factory=list)
    exit_codes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "project": self.project,
            "message_count": self.message_count,
            "profile": self.profile.to_dict(),
            "tool_calls": len(self.tool_call_names),
            "unique_tools": sorted(set(self.tool_call_names)),
        }


# ── Token 计数 ────────────────────────────────────────

TOOL_VERBOSE_THRESHOLD = 500


def count_tokens(text: str) -> int:
    if not text:
        return 0
    return len(_enc.encode(text))


def classify_text(text: str) -> tuple[int, int, int, int]:
    """分类文本 token: (essential, markdown_overhead, prose, reflection)"""
    if not text:
        return 0, 0, 0, 0

    total = count_tokens(text)

    # Markdown 检测
    md_matches = MARKDOWN_RE.findall(text)
    md_tokens = sum(count_tokens(m) for m in md_matches) if md_matches else 0
    if md_tokens > total:
        md_tokens = 0

    # Prose 检测
    prose_matches = PROSE_RE.findall(text)
    p_tokens = 0
    for m in prose_matches:
        # 取匹配行到句号为止
        idx = text.find(m)
        if idx >= 0:
            end = text.find("\n", idx)
            if end < 0:
                end = min(idx + 300, len(text))
            sentence = text[idx:end]
            p_tokens += count_tokens(sentence) // 2  # 标记整句的 50% 为 prose 浪费

    # Reflection 检测
    refl_matches = REFLECTION_RE.findall(text)
    r_tokens = 0
    for m in refl_matches:
        idx = text.find(m)
        if idx >= 0:
            start = max(0, idx - 50)
            end = min(len(text), idx + len(m) + 300)
            r_tokens += count_tokens(text[start:end]) // 2

    # Non-essential total
    waste = md_tokens + p_tokens + r_tokens
    essential = max(0, total - waste)

    return essential, md_tokens, p_tokens, r_tokens


def classify_block(block: dict) -> tuple[int, int, int, int, int, int, int]:
    """分类单个 content block: (essential, thinking, markdown, prose, tool_v, redundant, reflection)"""
    bt = block.get("type", "")

    if bt == "thinking":
        text = block.get("thinking", "") or ""
        tok = count_tokens(text)
        return 0, tok, 0, 0, 0, 0, 0  # all thinking = waste

    if bt == "text":
        text = block.get("text", "") or ""
        essential, md, prose, refl = classify_text(text)
        return essential, 0, md, prose, 0, 0, refl

    if bt == "tool_use":
        inp = block.get("input", {})
        inp_str = json.dumps(inp, ensure_ascii=False) if inp else ""
        tok = count_tokens(inp_str) + 20
        return tok, 0, 0, 0, 0, 0, 0  # tool calls = essential

    if bt == "tool_result":
        result_content = block.get("content", "")
        if isinstance(result_content, list):
            result_str = ""
            for rc in result_content:
                if isinstance(rc, dict) and rc.get("type") == "text":
                    result_str += rc.get("text", "")
        elif isinstance(result_content, str):
            result_str = result_content
        else:
            result_str = ""

        tok = count_tokens(result_str)
        if tok > TOOL_VERBOSE_THRESHOLD:
            # 超过阈值：阈值内是 essential，超过部分是可压缩浪费
            return TOOL_VERBOSE_THRESHOLD, 0, 0, 0, tok - TOOL_VERBOSE_THRESHOLD, 0, 0
        return tok, 0, 0, 0, 0, 0, 0

    return 0, 0, 0, 0, 0, 0, 0


# ── 消息解析 ──────────────────────────────────────────

def extract_message_content(msg: dict) -> WasteProfile:
    """解析一条 message，返回 WasteProfile。"""
    profile = WasteProfile()
    content = msg.get("content", "")

    if isinstance(content, str):
        essential, md, prose, refl = classify_text(content)
        profile.essential += essential
        profile.markdown += md
        profile.prose += prose
        profile.reflection += refl
        return profile

    if not isinstance(content, list):
        return profile

    for block in content:
        if not isinstance(block, dict):
            continue
        e, th, md, pr, tv, rd, rf = classify_block(block)
        profile.essential += e
        profile.thinking += th
        profile.markdown += md
        profile.prose += pr
        profile.tool_verbose += tv  # FIXED: was wrong field
        profile.redundant += rd
        profile.reflection += rf

    return profile


# ── 对话分析 ──────────────────────────────────────────

def _detect_tool_calls(msg: dict) -> list[str]:
    """提取 tool_use 名称列表。"""
    names = []
    content = msg.get("content", "")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_use":
                names.append(block.get("name", "unknown"))
    return names


def _detect_exit_codes(msg: dict) -> list[int]:
    """提取 tool_result 中可能包含的 exit_code。"""
    codes = []
    content = msg.get("content", "")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                rc = block.get("content", "")
                if isinstance(rc, list):
                    # 在文本中查找 "exit_code": 0 模式
                    for item in rc:
                        if isinstance(item, dict) and item.get("type") == "text":
                            text = item.get("text", "")
                            m = re.search(r'"exit_code"\s*:\s*(\d+)', text)
                            if m:
                                codes.append(int(m.group(1)))
    return codes


def analyze_conversation(jsonl_path: Path) -> Optional[ConversationReport]:
    """分析单个 JSONL 文件，返回 ConversationReport。"""
    entries = []
    with open(jsonl_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    if not entries:
        return None

    sid = ""
    project = ""
    profile = WasteProfile()
    tool_names = []
    exit_codes = []

    for entry in entries:
        msg = entry.get("message", {})
        if not sid:
            sid = entry.get("sessionId", "") or msg.get("session_id", "")
        if not project:
            project = entry.get("cwd", "") or "unknown"

        p = extract_message_content(msg)
        profile.thinking += p.thinking
        profile.markdown += p.markdown
        profile.prose += p.prose
        profile.tool_verbose += p.tool_verbose
        profile.redundant += p.redundant
        profile.reflection += p.reflection
        profile.essential += p.essential

        tool_names.extend(_detect_tool_calls(msg))
        exit_codes.extend(_detect_exit_codes(msg))

    return ConversationReport(
        session_id=sid,
        project=project,
        message_count=len(entries),
        profile=profile,
        tool_call_names=tool_names,
        exit_codes=exit_codes,
    )


# ── 全量分析 ──────────────────────────────────────────

def analyze_all_projects(
    projects_dir: str = "~/.claude/projects",
    limit: int = 0,
    min_tokens: int = 0,
    project_filter: str = "",
) -> tuple[list[ConversationReport], WasteProfile]:
    """扫描所有 project JSONL，返回报告列表和汇总 profile。"""
    base = Path(projects_dir).expanduser()
    if not base.exists():
        return [], WasteProfile()

    reports = []
    aggregate = WasteProfile()

    for project_dir in sorted(base.iterdir()):
        if not project_dir.is_dir():
            continue
        if project_filter and project_filter not in project_dir.name:
            continue

        for jsonl_file in sorted(project_dir.rglob("*.jsonl")):
            report = analyze_conversation(jsonl_file)
            if report is None:
                continue
            if min_tokens and report.profile.total < min_tokens:
                continue

            reports.append(report)
            for k in ("thinking", "markdown", "prose", "tool_verbose", "redundant", "reflection", "essential"):
                setattr(aggregate, k, getattr(aggregate, k) + getattr(report.profile, k))

            if limit and len(reports) >= limit:
                break

        if limit and len(reports) >= limit:
            break

    return reports, aggregate


# ── 规则对比 ──────────────────────────────────────────

def compare_rule_files(control_path: str, minimal_path: str) -> dict:
    """对比两个规则文件的 token 差异。"""
    ctrl = Path(control_path).read_text()
    mini = Path(minimal_path).read_text()

    ctrl_tok = count_tokens(ctrl)
    mini_tok = count_tokens(mini)

    return {
        "control_path": control_path,
        "control_tokens": ctrl_tok,
        "control_chars": len(ctrl),
        "minimal_path": minimal_path,
        "minimal_tokens": mini_tok,
        "minimal_chars": len(mini),
        "savings_tokens": ctrl_tok - mini_tok,
        "savings_pct": round((ctrl_tok - mini_tok) / ctrl_tok * 100, 1) if ctrl_tok else 0,
    }
