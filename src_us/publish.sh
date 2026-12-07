#!/usr/bin/env bash
set -euo pipefail
paths=(data/us_daily/ data/us_recalculated/ us_latest_report.md)
if [[ -z "$(git status --porcelain -- "${paths[@]}")" ]]; then
  echo '美股归档与报告无变化' >> "$GITHUB_STEP_SUMMARY"
  exit 0
fi
git add -- "${paths[@]}"
git -c user.name='github-actions[bot]' -c user.email='41898282+github-actions[bot]@users.noreply.github.com' commit -m "更新美股收盘复盘"
for attempt in 1 2 3; do
  git pull --rebase origin "$GITHUB_REF_NAME"
  if git push origin "HEAD:$GITHUB_REF_NAME"; then
    echo "pushed=true" >> "$GITHUB_OUTPUT"
    echo "已发布美股归档 $(git rev-parse --short HEAD)" >> "$GITHUB_STEP_SUMMARY"
    exit 0
  fi
  sleep "$attempt"
done
exit 1
