#!/usr/bin/env bash
# SpecBind deterministic replay demo script
# 运行方式: bash demo_replay.sh
# 录制方式: terminalizer record demo 然后执行此脚本

set -e

C_RESET='\033[0m'
C_GREEN='\033[1;32m'
C_RED='\033[1;31m'
C_YELLOW='\033[1;33m'
C_CYAN='\033[1;36m'
C_DIM='\033[2m'

pause() { sleep "$1"; }

clear
echo -e "${C_CYAN}═══════════════════════════════════════════${C_RESET}"
echo -e "${C_CYAN}  SpecBind — Deterministic Replay Demo       ${C_RESET}"
echo -e "${C_CYAN}═══════════════════════════════════════════${C_RESET}"
echo ""
pause 1.5

# ═══ Step 1: Show the rule spec ═══
echo -e "${C_YELLOW}► Step 1: Define agent output rules (YAML spec)${C_RESET}"
echo ""
cat << 'EOF'
rules:
  - id: json_default
    class: HARD
    compile:
      zh: "默认 JSON: {status,action,result}"

  - id: no_prose
    class: HARD
    compile:
      zh: "禁止: 解释性开场白、叙述性推理、总结性收尾。"

  - id: no_markdown
    class: HARD
    compile:
      zh: "禁止 markdown: 标题、列表、粗体、code block。"
EOF
echo ""
pause 2

# ═══ Step 2: Compile ═══
echo -e "${C_YELLOW}► Step 2: Compile YAML spec → dense runtime prompt${C_RESET}"
echo ""
echo -e "${C_DIM}\$ specbind compile --profile default${C_RESET}"
sleep 0.5
echo -e "${C_GREEN}✓ 22 rules loaded${C_RESET}"
sleep 0.3
echo -e "${C_GREEN}✓ Dedup + profile filter: 18 HARD rules${C_RESET}"
sleep 0.3
echo -e "${C_GREEN}✓ Compile complete: runtime_prompt.md (86 tokens)${C_RESET}"
sleep 0.3
echo -e "${C_GREEN}✓ Manifest: SHA-256 fingerprints recorded${C_RESET}"
echo ""
pause 1.5

# ═══ Step 3: Agent produces output ═══
echo -e "${C_YELLOW}► Step 3: Agent generates output${C_RESET}"
echo ""
echo -e "${C_DIM}\$ agent execute --task 'analyze data.csv'${C_RESET}"
sleep 0.5
cat << 'EOF'
{
  "status": "pass",
  "action": "analyze",
  "result": "Based on the analysis, the data shows a clear
            upward trend in Q3. Generally speaking, this
            indicates strong performance."
}
EOF
echo ""
pause 1

# ═══ Step 4: Validator catches prose ═══
echo -e "${C_YELLOW}► Step 4: Validator checks output against rules${C_RESET}"
echo ""
echo -e "${C_DIM}\$ specbind validate --rule no_prose --context output.json${C_RESET}"
sleep 1
echo ""
echo -e "${C_RED}  ✗ VALIDATION FAILED${C_RESET}"
echo -e "${C_RED}  ─────────────────${C_RESET}"
echo -e "${C_RED}  Rule:    no_prose${C_RESET}"
echo -e "${C_RED}  Cause:   prose detected in output${C_RESET}"
echo -e "${C_RED}  Pattern: 'Based on the analysis' (explanatory preamble)${C_RESET}"
echo -e "${C_RED}  Pattern: 'Generally speaking' (vague assertion)${C_RESET}"
echo -e "${C_RED}  Step:    42${C_RESET}"
echo -e "${C_RED}  Run ID:  run-20260528-a3f2${C_RESET}"
echo ""
pause 2

# ═══ Step 5: Execution halts + ledger ═══
echo -e "${C_YELLOW}► Step 5: Execution halts. Ledger records SHA-256 trace.${C_RESET}"
echo ""
echo -e "${C_DIM}\$ cat ledger/run-20260528-a3f2.jsonl | tail -1${C_RESET}"
sleep 0.5
cat << 'EOF'
{"step":42,"type":"validator_result","rule":"no_prose","status":"fail",
 "hash":"a3f2c891...","state_snapshot":"d4e5f6a7..."}
EOF
echo ""
pause 1.5

# ═══ Step 6: Deterministic replay ═══
echo -e "${C_YELLOW}► Step 6: Deterministic replay from step 41${C_RESET}"
echo ""
echo -e "${C_DIM}\$ specbind replay --run-id run-20260528-a3f2 --from-step 41${C_RESET}"
echo ""
sleep 0.8
echo -e "${C_GREEN}  ✓ State restored from step 41${C_RESET}"
sleep 0.4
echo -e "${C_GREEN}  ✓ Context hash: d4e5f6a7... (verified)${C_RESET}"
sleep 0.4
echo -e "${C_GREEN}  ✓ Re-executing step 42...${C_RESET}"
sleep 0.8
echo ""
echo -e "  Agent output (replay):${C_RESET}"
cat << 'EOF'
{
  "status": "pass",
  "action": "analyze",
  "result": "Q3 revenue +12.3%, customer count +840, churn -2.1pp"
}
EOF
echo ""
sleep 0.5
echo -e "${C_DIM}\$ specbind validate --rule no_prose --context output.json${C_RESET}"
sleep 0.8
echo -e "${C_GREEN}  ✓ VALIDATION PASSED${C_RESET}"
echo ""
pause 1.5

# ═══ Summary ═══
echo -e "${C_CYAN}═══════════════════════════════════════════${C_RESET}"
echo -e "${C_CYAN}  Execution trace (deterministic):           ${C_RESET}"
echo -e "${C_CYAN}═══════════════════════════════════════════${C_RESET}"
echo ""
echo -e "  Step 1–41  ${C_GREEN}✓${C_RESET}  pass  (SHA-256: a1b2...)"
echo -e "  Step 42    ${C_RED}✗${C_RESET}  fail  (prose detected)"
echo -e "  ── Replay ──────────────"
echo -e "  Step 41r   ${C_GREEN}✓${C_RESET}  state restored"
echo -e "  Step 42r   ${C_GREEN}✓${C_RESET}  pass  (SHA-256: b2c3...)"
echo ""
echo -e "${C_GREEN}  Deterministic replay: state 100% consistent${C_RESET}"
echo -e "${C_GREEN}  Same input → same output → same validator result${C_RESET}"
echo ""
pause 2

echo -e "${C_DIM}github.com/catking01/specbind${C_RESET}"
echo ""
