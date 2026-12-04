#!/bin/sh
# Claude Code status line: model | context tokens | % of the window | cost | continuity phase.
# Input: the status-line JSON on stdin. Needs jq and python3. It also saves the plan limits for the coordinator
# board (tools/ceo.py) when this build of Claude Code supplies them.
here=$(cd "$(dirname "$0")" && pwd)
root=${MAD_PROJECT:-$(cd "$here/../.." && pwd)}
state=${MAD_STATE:-$root/.mad}
in=$(cat)
command -v jq >/dev/null 2>&1 || { echo 'mad status line: install jq'; exit 0; }
if [ -d "$state/ceo" ]; then
  tmp="$state/ceo/.claude-limits.$$"
  printf '%s' "$in" | jq -c 'select(.rate_limits != null) | {rate_limits, at: now}' > "$tmp" 2>/dev/null
  if [ -s "$tmp" ]; then mv "$tmp" "$state/ceo/claude-limits.json"; else rm -f "$tmp"; fi
fi
model=$(printf '%s' "$in" | jq -r '.model.display_name // .model.id // "?"')
ctx=$(printf '%s' "$in" | jq -r '(.context_window.current_usage // {}) as $u | (($u.input_tokens // 0) + ($u.cache_creation_input_tokens // 0) + ($u.cache_read_input_tokens // 0))')
ctx=${ctx:-0}
pct=$(printf '%s' "$in" | jq -r '.context_window.used_percentage // empty')
cost=$(printf '%s' "$in" | jq -r '.cost.total_cost_usd // empty')
flag=$(printf '%s' "$in" | python3 "$here/session.py" statusline 2>/dev/null)
line="$model | ctx $((ctx / 1000))k"
[ -n "$pct" ] && line="$line (${pct%.*}%)"
[ -n "$cost" ] && line="$line | \$$(printf '%.2f' "$cost")"
printf '%s%s\n' "$line" "$flag"
