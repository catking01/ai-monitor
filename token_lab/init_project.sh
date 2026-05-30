#!/usr/bin/env bash
set -euo pipefail

# Inject token_lab minimal runtime into a target project directory.
# v1: Safe by default — dry-run unless --force. Backups with SHA256 manifest.
#
# Usage:
#   ./init_project.sh /path/to/project [project_name]           # dry-run
#   ./init_project.sh /path/to/project --force                  # actual write
#   ./init_project.sh /path/to/project --dry-run                # explicit dry-run
#   ./init_project.sh /path/to/project --rollback               # restore from latest backup
#   ./init_project.sh /path/to/project --force --name "My Proj" # write with custom name

DRY_RUN=true
FORCE=false
ROLLBACK=false
PROJECT_NAME=""

TARGET=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --force)     FORCE=true; DRY_RUN=false ;;
        --dry-run)   DRY_RUN=true ;;
        --rollback)  ROLLBACK=true ;;
        --name)      shift; PROJECT_NAME="$1" ;;
        --*)         echo "Unknown option: $1"; exit 1 ;;
        *)           TARGET="$1" ;;
    esac
    shift
done

if [ -z "$TARGET" ]; then
    echo "Usage: ./init_project.sh <target_dir> [--force|--dry-run|--rollback] [--name <name>]"
    echo ""
    echo "Options:"
    echo "  --force      Actually write files (default is dry-run)"
    echo "  --dry-run    Show what would be done without making changes"
    echo "  --rollback   Restore CLAUDE.md from latest backup"
    echo "  --name       Project name (default: basename of target)"
    echo ""
    echo "Examples:"
    echo "  ./init_project.sh ~/my-project              # dry-run"
    echo "  ./init_project.sh ~/my-project --force       # write"
    echo "  ./init_project.sh ~/my-project --rollback    # undo"
    exit 1
fi

if [ ! -d "$TARGET" ]; then
    echo "ERROR: Target directory does not exist: $TARGET"
    exit 1
fi

TARGET=$(cd "$TARGET" && pwd)
PROJECT_NAME="${PROJECT_NAME:-$(basename "$TARGET")}"

# ── Rollback mode ─────────────────────────────────────

if $ROLLBACK; then
    echo "Rollback mode — restoring CLAUDE.md from latest backup"
    BACKUPS=($(ls -t "$TARGET"/CLAUDE.md.bak.* 2>/dev/null || true))
    if [ ${#BACKUPS[@]} -eq 0 ]; then
        echo "No backups found in $TARGET"
        exit 1
    fi
    LATEST="${BACKUPS[0]}"
    echo "  Restoring from: $LATEST"
    if [ -f "$TARGET/CLAUDE.md" ]; then
        echo "  Current CLAUDE.md will be overwritten"
    fi
    cp "$LATEST" "$TARGET/CLAUDE.md"
    echo "  ✓ CLAUDE.md restored from backup"
    # Clean up manifest if present
    rm -f "$TARGET/CLAUDE.md.manifest.json"
    echo "  ✓ Manifest removed"
    exit 0
fi

# ── Check for existing CLAUDE.md ──────────────────────

EXISTING_CLAUDEMD=""
if [ -f "$TARGET/CLAUDE.md" ]; then
    EXISTING_CLAUDEMD="$TARGET/CLAUDE.md"
    if ! $FORCE; then
        echo "WARNING: $TARGET/CLAUDE.md already exists."
        echo "  Use --force to overwrite (a timestamped backup will be created)."
        echo "  Use --dry-run to see what would be written."
        echo ""
        echo "Dry-run preview of what would be written:"
    fi
fi

# ── Generate content ──────────────────────────────────

CLAUDE_CONTENT=$(cat << 'CLAUDE_EOF'
# Runtime Contract — $PROJECT_PLACEHOLDER

## Core
Externalize cognition. Model does current-step reasoning only.
State, memory, constraints live in filesystem.

## Output
Default JSON: {"status":"pass|fail","action":"...","result":"..."}
Forbidden: CoT narration, markdown decoration, explanatory prose,
           greetings, history replay, self-reflection.
Prose only: validator failure explanation, or explicit user request.

## Tools
Output compressed to: exit_code + key_metrics + actionable_errors.
Full logs saved to disk with SHA256 hash — context carries path + summary only.
Checkpoint before destructive ops (rm, git reset, bulk edit >5 files).

## State
Transmit deltas only. Assume immutable context persists.
Write changes to STATE.json.

## Reflection Gate
Only on: validator failure | uncertainty > threshold | explicit request.

## Sub-rules
rules/ validators/
CLAUDE_EOF
)

# Replace placeholder
CLAUDE_CONTENT=$(echo "$CLAUDE_CONTENT" | sed "s/\$PROJECT_PLACEHOLDER/$PROJECT_NAME/g")

OUTPUT_PROTOCOL_CONTENT=$(cat << 'EOF'
# Output Protocol

Default: {"status":"pass|fail","action":"...","result":"..."}
Forbidden: markdown headings, bullet lists, bold/italic, code-fence-wrapped JSON,
           explanatory preambles, narrative reasoning, summary closings.
EOF
)

TOOL_POLICY_CONTENT=$(cat << 'EOF'
# Tool Policy

Output compression: exit_code + key_metrics + actionable_errors.
Full logs saved to disk + SHA256 hash. Context carries path + summary.
Discard from context (but keep on disk): full logs, tracebacks, HTML, DOM dumps.
Checkpoint before: file deletion, git reset, bulk modifications (>5 files).
EOF
)

TOKEN_POLICY_CONTENT=$(cat << 'EOF'
# Token Policy

State minimization: transmit deltas only. Never replay full history.
No CoT narration. No markdown formatting.
Reflection only on: validator failure | explicit request | high uncertainty.
Tool output in context: path + hash + actionable errors. Raw logs on disk.
EOF
)

VALIDATORS_CONTENT=$(cat << 'EOF'
# Validators

Return: {"status":"pass"} or {"status":"fail","cause":"..."}
Validators are read-only, deterministic, reproducible.
Failure does NOT auto-trigger reflection — caller decides.
EOF
)

STATE_JSON_CONTENT=$(cat << 'EOF'
{
  "task_id": "",
  "phase": "init",
  "steps_completed": [],
  "step_current": "",
  "steps_pending": [],
  "last_error": null,
  "last_validator_result": null,
  "checkpoint_id": null,
  "artifacts": [],
  "metrics": {},
  "updated": ""
}
EOF
)

# ── Dry-run: just print ───────────────────────────────

if $DRY_RUN; then
    echo ""
    echo "=== DRY RUN ==="
    echo "Would write to: $TARGET"
    echo ""
    if [ -n "$EXISTING_CLAUDEMD" ]; then
        echo "Would backup: CLAUDE.md → CLAUDE.md.bak.$(date +%Y%m%d_%H%M%S)"
    fi
    echo ""
    echo "--- CLAUDE.md (~350 tokens) ---"
    echo "$CLAUDE_CONTENT"
    echo ""
    echo "--- Would also create: ---"
    echo "  rules/output_protocol.md"
    echo "  rules/tool_policy.md"
    echo "  rules/token_policy.md"
    echo "  validators/CLAUDE.md"
    echo "  STATE.json"
    echo "  checkpoints/.gitkeep"
    echo "  artifacts/.gitkeep"
    echo ""
    echo "=== END DRY RUN ==="
    echo "Run with --force to apply changes."
    exit 0
fi

# ── Force mode: apply changes ─────────────────────────

echo "Initializing Token Optimization Runtime at: $TARGET"
echo "Project name: $PROJECT_NAME"
echo ""

TIMESTAMP=$(date +%Y%m%d_%H%M%S)

# Backup existing CLAUDE.md
if [ -n "$EXISTING_CLAUDEMD" ]; then
    BACKUP_PATH="$TARGET/CLAUDE.md.bak.$TIMESTAMP"
    cp "$EXISTING_CLAUDEMD" "$BACKUP_PATH"
    echo "  ✓ Backup: $BACKUP_PATH"

    # Compute SHA256 hashes
    OLD_HASH=$(shasum -a 256 "$EXISTING_CLAUDEMD" | cut -d' ' -f1 || echo "unknown")
else
    OLD_HASH="(none — new file)"
fi

# Write CLAUDE.md
echo "$CLAUDE_CONTENT" > "$TARGET/CLAUDE.md"
NEW_HASH=$(shasum -a 256 "$TARGET/CLAUDE.md" | cut -d' ' -f1)
echo "  ✓ CLAUDE.md (~350 tokens)"

# Write manifest
MANIFEST_PATH="$TARGET/CLAUDE.md.manifest.json"
cat > "$MANIFEST_PATH" << MANIFEST_EOF
{
  "installed_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "tool": "token_lab/init_project.sh",
  "target": "$TARGET",
  "project_name": "$PROJECT_NAME",
  "old_hash": "$OLD_HASH",
  "new_hash": "$NEW_HASH",
  "backup_path": "${BACKUP_PATH:-none}",
  "rollback": "cp ${BACKUP_PATH:-CLAUDE.md.bak.$TIMESTAMP} $TARGET/CLAUDE.md"
}
MANIFEST_EOF
echo "  ✓ Manifest: $MANIFEST_PATH"

# Create directories
mkdir -p "$TARGET/rules" "$TARGET/validators" "$TARGET/checkpoints" "$TARGET/artifacts"

# Write sub-rules
echo "$OUTPUT_PROTOCOL_CONTENT" > "$TARGET/rules/output_protocol.md"
echo "$TOOL_POLICY_CONTENT" > "$TARGET/rules/tool_policy.md"
echo "$TOKEN_POLICY_CONTENT" > "$TARGET/rules/token_policy.md"
echo "$VALIDATORS_CONTENT" > "$TARGET/validators/CLAUDE.md"
echo "  ✓ rules/ (output_protocol, tool_policy, token_policy)"
echo "  ✓ validators/"

# Write STATE.json
echo "$STATE_JSON_CONTENT" > "$TARGET/STATE.json"
echo "  ✓ STATE.json"

# Gitkeep
touch "$TARGET/checkpoints/.gitkeep" "$TARGET/artifacts/.gitkeep"

echo ""
echo "Done. Token Optimization Runtime injected."
echo ""
echo "Rollback: ./init_project.sh $TARGET --rollback"
echo "Verify:  python3 $(dirname "$0")/measure.py analyze --project \"$PROJECT_NAME\""
