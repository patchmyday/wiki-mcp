#!/usr/bin/env bash
set -euo pipefail

# wiki-mcp auto-setup — works on macOS, Linux, WSL
# Usage:
#   ./setup.sh                          # interactive prompts
#   ./setup.sh --vault ~/notes          # specify vault
#   ./setup.sh --vault ~/notes --client claude   # skip client prompt
#   ./setup.sh --vault ~/notes --client cursor
#   ./setup.sh --vault ~/notes --client wibey

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; CYAN='\033[0;36m'; NC='\033[0m'
info()  { echo -e "${CYAN}▸${NC} $*"; }
ok()    { echo -e "${GREEN}✓${NC} $*"; }
warn()  { echo -e "${YELLOW}⚠${NC} $*"; }
fail()  { echo -e "${RED}✗${NC} $*" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VAULT_DIR=""
CLIENT=""

# Parse args
while [[ $# -gt 0 ]]; do
  case $1 in
    --vault)  VAULT_DIR="$2"; shift 2 ;;
    --client) CLIENT="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: $0 [--vault /path/to/notes] [--client claude|cursor|wibey|manual]"
      exit 0 ;;
    *) fail "Unknown arg: $1" ;;
  esac
done

# ── 1. Python check ─────────────────────────────────────────────
info "Checking Python..."
PYTHON=""

# Build candidate list: PATH pythons + uv-managed pythons
CANDIDATES=(python3.13 python3.12 python3.11 python3.10 python3 python)
if command -v uv &>/dev/null; then
  while IFS= read -r line; do
    p=$(echo "$line" | awk '{print $2}')
    [[ -x "$p" ]] && CANDIDATES+=("$p")
  done < <(uv python list --only-installed 2>/dev/null | grep -E 'cpython-3\.(1[0-9])')
fi

for cmd in "${CANDIDATES[@]}"; do
  resolved="$(command -v "$cmd" 2>/dev/null || echo "$cmd")"
  [[ -x "$resolved" ]] || continue
  ver=$("$resolved" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")' 2>/dev/null || echo "0.0")
  major="${ver%%.*}"; minor="${ver#*.}"
  if [[ "$major" -ge 3 && "$minor" -ge 10 ]]; then
    PYTHON="$resolved"
    break
  fi
done
[[ -n "$PYTHON" ]] || fail "Python 3.10+ required. Found: ${ver:-none}. Try: uv python install 3.12"
ok "Python: $PYTHON ($ver)"

# ── 2. Install mcp SDK ──────────────────────────────────────────
info "Checking mcp SDK..."
if "$PYTHON" -c "import mcp" 2>/dev/null; then
  ok "mcp SDK already installed"
else
  # Auto-detect corporate CA bundle (Walmart, Zscaler, etc.)
  PIP_EXTRA=""
  for cert in ~/.certs/walmart-ca-bundle.pem ~/.certs/ca-bundle.pem ~/.certs/cacert.pem "$NODE_EXTRA_CA_CERTS"; do
    [[ -n "$cert" && -f "$cert" ]] && { export PIP_CERT="$cert"; info "Using CA bundle: $cert"; break; }
  done
  info "Installing mcp SDK..."
  if "$PYTHON" -m pip install mcp --break-system-packages 2>/dev/null; then
    ok "mcp SDK installed"
  elif "$PYTHON" -m pip install mcp --user 2>/dev/null; then
    ok "mcp SDK installed (--user)"
  else
    fail "Could not install mcp SDK. Run: PIP_CERT=\$HOME/.certs/walmart-ca-bundle.pem $PYTHON -m pip install mcp --break-system-packages"
  fi
fi

# ── 3. Vault path ───────────────────────────────────────────────
if [[ -z "$VAULT_DIR" ]]; then
  echo ""
  info "Where is your markdown vault?"
  echo "  Examples: ~/Documents/notes, ~/obsidian-vault, ~/wiki"
  read -rp "  Path: " VAULT_DIR
fi
VAULT_DIR="${VAULT_DIR/#\~/$HOME}"
VAULT_DIR="$(cd "$VAULT_DIR" 2>/dev/null && pwd || echo "$VAULT_DIR")"

if [[ ! -d "$VAULT_DIR" ]]; then
  warn "Directory doesn't exist: $VAULT_DIR"
  read -rp "  Create it? [y/N] " yn
  [[ "$yn" =~ ^[Yy] ]] && mkdir -p "$VAULT_DIR" || fail "Vault dir required"
fi
ok "Vault: $VAULT_DIR"

# ── 4. DB path ──────────────────────────────────────────────────
DB_DIR="$HOME/.wiki-mcp"
DB_PATH="$DB_DIR/wiki.db"
mkdir -p "$DB_DIR"
ok "DB: $DB_PATH"

# ── 5. Verify server starts ─────────────────────────────────────
info "Testing server import..."
WIKI_DIR="$VAULT_DIR" WIKI_INDEX_DB="$DB_PATH" \
  "$PYTHON" -c "import sys; sys.path.insert(0,'$SCRIPT_DIR'); import server" 2>/dev/null \
  && ok "Server imports clean" \
  || warn "Server import had issues (may still work)"

# ── 6. Wire into client ─────────────────────────────────────────
if [[ -z "$CLIENT" ]]; then
  echo ""
  info "Which client to configure?"
  echo "  1) claude   — Claude Code (claude mcp add)"
  echo "  2) wibey    — Wibey CLI (wibey mcp add)"
  echo "  3) cursor   — Cursor (~/.cursor/mcp.json)"
  echo "  4) manual   — Just print the commands"
  read -rp "  Choice [1-4]: " choice
  case "$choice" in
    1|claude) CLIENT="claude" ;;
    2|wibey)  CLIENT="wibey" ;;
    3|cursor) CLIENT="cursor" ;;
    *)        CLIENT="manual" ;;
  esac
fi

SERVER_PY="$SCRIPT_DIR/server.py"

case "$CLIENT" in
  claude)
    info "Wiring into Claude Code..."
    if command -v claude &>/dev/null; then
      claude mcp add wiki -- "$PYTHON" "$SERVER_PY" \
        -e WIKI_DIR="$VAULT_DIR" \
        -e WIKI_INDEX_DB="$DB_PATH" \
        && ok "Added 'wiki' MCP server to Claude Code" \
        || fail "claude mcp add failed"
    else
      fail "claude CLI not found. Install Claude Code first."
    fi
    ;;
  wibey)
    info "Wiring into Wibey CLI..."
    MCP_JSON="$HOME/.wibey/mcp.json"
    [[ -f "$MCP_JSON" ]] || fail "wibey not initialized. Run 'wibey' once first."
    "$PYTHON" -c "
import json
p = '$MCP_JSON'
with open(p) as f: cfg = json.load(f)
cfg.setdefault('mcpServers', {})
cfg['mcpServers']['wiki'] = {
    'type': 'stdio',
    'command': '$PYTHON',
    'args': ['$SERVER_PY'],
    'env': {'WIKI_DIR': '$VAULT_DIR', 'WIKI_INDEX_DB': '$DB_PATH'}
}
with open(p, 'w') as f: json.dump(cfg, f, indent=2)
" && ok "Added 'wiki' to $MCP_JSON" || fail "JSON merge failed"
    ;;
  cursor)
    info "Wiring into Cursor..."
    MCP_JSON="$HOME/.cursor/mcp.json"
    mkdir -p "$(dirname "$MCP_JSON")"
    if [[ -f "$MCP_JSON" ]]; then
      # Merge into existing config
      "$PYTHON" -c "
import json, sys
p = '$MCP_JSON'
with open(p) as f: cfg = json.load(f)
cfg.setdefault('mcpServers', {})
cfg['mcpServers']['wiki'] = {
    'command': '$PYTHON',
    'args': ['$SERVER_PY'],
    'env': {'WIKI_DIR': '$VAULT_DIR', 'WIKI_INDEX_DB': '$DB_PATH'}
}
with open(p, 'w') as f: json.dump(cfg, f, indent=2)
print('merged')
" && ok "Updated $MCP_JSON"
    else
      "$PYTHON" -c "
import json
cfg = {'mcpServers': {'wiki': {
    'command': '$PYTHON',
    'args': ['$SERVER_PY'],
    'env': {'WIKI_DIR': '$VAULT_DIR', 'WIKI_INDEX_DB': '$DB_PATH'}
}}}
with open('$MCP_JSON', 'w') as f: json.dump(cfg, f, indent=2)
" && ok "Created $MCP_JSON"
    fi
    ;;
  manual|*)
    echo ""
    echo -e "${CYAN}── Claude Code / Wibey ──${NC}"
    echo "  claude mcp add wiki -- $PYTHON $SERVER_PY \\"
    echo "    -e WIKI_DIR=$VAULT_DIR \\"
    echo "    -e WIKI_INDEX_DB=$DB_PATH"
    echo ""
    echo -e "${CYAN}── Cursor (~/.cursor/mcp.json) ──${NC}"
    cat <<JSONEOF
  {
    "mcpServers": {
      "wiki": {
        "command": "$PYTHON",
        "args": ["$SERVER_PY"],
        "env": {
          "WIKI_DIR": "$VAULT_DIR",
          "WIKI_INDEX_DB": "$DB_PATH"
        }
      }
    }
  }
JSONEOF
    echo ""
    echo -e "${CYAN}── Direct run ──${NC}"
    echo "  WIKI_DIR=$VAULT_DIR WIKI_INDEX_DB=$DB_PATH $PYTHON $SERVER_PY"
    ;;
esac

echo ""
ok "Setup complete! Restart your client to activate wiki-mcp."
