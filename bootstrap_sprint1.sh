#!/usr/bin/env bash
set -euo pipefail

# Standalone Idempotent Initializer for /home/ubuntu/graphlode
# Usage: Place the downloaded files in their paths, then run: bash bootstrap_sprint1.sh

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

echo "[1/5] Ensuring Git repository on branch 'main' & folder layout..."
mkdir -p docs/archive/v4_0 docs/designs sql/migrations src/graphlode tests
if [ ! -d ".git" ]; then
  git init -b main
fi
git config user.name >/dev/null 2>&1 || git config user.name "Graphlode Founder"
git config user.email >/dev/null 2>&1 || git config user.email "founder@graphlode.com"

echo "[2/5] Resolving Linux case-sensitivity on lowercase agents.md..."
if [ -f "agents.md" ]; then
  if [ -f "AGENTS.md" ]; then
    cp "agents.md" "docs/archive/v4_0/agents_legacy_lowercase.md"
    rm -f "agents.md"
    echo "  -> Backed up lowercase agents.md to docs/archive/v4_0/ and kept uppercase AGENTS.md"
  else
    mv "agents.md" "AGENTS.md"
  fi
fi

echo "[3/5] Archiving stale root v4.0 drafts to docs/archive/v4_0/..."
for stale_file in \
  "graphlode_master_context_technical_moat_v4_0.md" \
  "graphlode_sovereign_technical_stack_methodology_specification_v4_0.md"; do
  if [ -f "$stale_file" ]; then
    mv "$stale_file" "docs/archive/v4_0/$stale_file"
    echo "  -> Archived $stale_file"
  fi
done

if [ -f "idea.md" ] && [ -f "founder/idea.md" ]; then
  mv "idea.md" "docs/archive/v4_0/idea_v4_0.md"
  echo "  -> Archived root idea.md (canonical v4.2 is founder/idea.md)"
fi
if [ -f "brief.md" ] && [ -f "founder/board/brief.md" ]; then
  mv "brief.md" "docs/archive/v4_0/brief_v4_0.md"
  echo "  -> Archived root brief.md (canonical v4.2 is founder/board/brief.md)"
fi

echo "[4/5] Staging aligned v4.3 Governance, SITEMAP, 01 EGM Concepts Brief, and founder/ artifacts..."
git add .gitignore AGENTS.md SITEMAP.md docs/ bootstrap_sprint1.sh
[ -d ".vscode" ] && git add .vscode/settings.json 2>/dev/null || true
[ -d "founder" ] && git add founder/ || true

if ! git diff --cached --quiet; then
  git commit -m "chore(init): align v4.3 AGENTS.md, archive root v4.0 drafts, and add 01 EGM concepts brief"
  echo "  -> Baseline commit created cleanly."
else
  echo "  -> Working tree already clean and committed."
fi

echo "[5/5] Ready! Inside agy CLI, run:"
echo "  /egm:egm-draft docs/designs/01_substrate_and_ledger_concepts_brief.md"