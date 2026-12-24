#!/usr/bin/env bash
# Walks through the router in four steps.
# Press Enter to run each step.
# Usage:  ./demo.sh
set -euo pipefail

cd "$(dirname "$0")"

BOLD=$'\033[1m'; DIM=$'\033[2m'; GREEN=$'\033[32m'; OFF=$'\033[0m'

beat () {
  printf '\n%s\n' "${DIM}--------------------------------------------------------------------${OFF}"
  printf '%s\n' "${BOLD}${GREEN}$1${OFF}"
  printf '%s\n' "${DIM}$2${OFF}"
  printf '%s' "${DIM}[Enter to run]${OFF}"
  read -r _
  printf '\n'
}

clear 2>/dev/null || true
printf '%s\n' "${BOLD}Relay — autonomous revenue engine${OFF}"
printf '%s\n' "${DIM}Runs fully offline. No API keys, no network calls.${OFF}"

beat "STEP 1 — clean lead, hot score, routed around a rep on vacation" \
     "Exact domain match, hot propensity score. EMEA rep is unavailable, so it skips and audits that."
uv run python -m revenue_engine.demo data/inbound/lead_001.json --fresh --renew

beat "STEP 2 — human approves; the system applies exactly what was shown" \
     "The assignment only fires after a human says yes."
uv run python -m revenue_engine.demo data/inbound/lead_001.json --approve

beat "STEP 3 — messy company name, no domain: AI judgment with a deterministic fallback" \
     "Two candidates tie on fuzzy score. The AI breaks the tie; with no AI available a rule does it instead."
uv run python -m revenue_engine.demo data/inbound/lead_002.json --fresh --renew

beat "STEP 4 — governance: every decision is on the record" \
     "Append-only audit log, one line per decision, inputs hashed."
tail -8 runs/audit.jsonl

printf '\n%s\n\n' "${BOLD}${GREEN}Demo complete.${OFF}"
