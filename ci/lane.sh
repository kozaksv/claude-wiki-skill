#!/bin/bash
# Диспетчер ярусу claude-wiki-skill заводу Loomex, контракт `fp_lane`:
#   bash ci/lane.sh --one <індекс> "<команда>"   — з кореня дерева; пише $FP_GATE_TMP/<індекс>.{out,sec,rc}, виходить з 0.
if [ "${1:-}" != --one ]; then echo "usage: lane.sh --one <індекс> \"<команда>\"" >&2; exit 2; fi
idx=${2:-} cmd=${3:-}
case "${FP_GATE_TMP:-}" in /*) ;; *) echo "lane.sh --one: FP_GATE_TMP не абсолютний" >&2; exit 2;; esac
case "$idx" in ''|*[!0-9]*) echo "lane.sh --one: індекс не число" >&2; exit 2;; esac
R=$(cd "$(dirname "$0")/.." && pwd) || exit 2
cd "$R" || exit 2
T0=$(date +%s)
WT=$(mktemp -d "${TMPDIR:-/tmp}/cws-one.XXXXXX") || exit 2
trap 'rm -rf "$WT"' EXIT
body=$WT/body rc=0

run_step() {
  set -o pipefail
  mkdir -p "$WT/repo" "$WT/home" "$WT/tmp" || return 1
  if [ -e "$R/.git" ]; then
    tar -C "$R" -cf - .git | tar -C "$WT/repo" -xf - || return 1
    if git -c "safe.directory=$R" -C "$R" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      git -c "safe.directory=$R" -C "$R" ls-files -z --cached --others --exclude-standard | tar -C "$R" --null -T - -cf - | tar -C "$WT/repo" -xf - || return 1
    else
      tar -C "$R" --exclude='.git' -cf - . | tar -C "$WT/repo" -xf - || return 1
    fi
  else
    tar -C "$R" -cf - . | tar -C "$WT/repo" -xf - || return 1
  fi
  cd "$WT/repo" || return 1
  export HOME="$WT/home" TMPDIR="$WT/tmp" CI=1 NO_COLOR=1 GIT_CONFIG_NOSYSTEM=1
  export GIT_AUTHOR_NAME="fp-gate" GIT_AUTHOR_EMAIL="fp-gate@example.invalid"
  export GIT_COMMITTER_NAME="fp-gate" GIT_COMMITTER_EMAIL="fp-gate@example.invalid"
  case "$1" in
    build-check) python3 scripts/build_skill.py --check;;
    unit) python3 -m unittest discover -s tests -p 'test_*.py' -v;;
    contracts) bash tests/skill-contracts.sh;;
    install) bash tests/install-cross-agent-links.sh;;
    uninstall) bash tests/uninstall.sh;;
    *) echo "lane.sh --one: невідома справа: $1" >&2; return 1;;
  esac
}

set -f; set -- $cmd; set +f
case "${1:-} $#" in
  "build-check 1"|"unit 1"|"contracts 1"|"install 1"|"uninstall 1")
    ( run_step "$1" ) > "$body" 2>&1 || rc=$?;;
  *)
    echo "lane.sh --one: невідома справа: $cmd" > "$body"; rc=1;;
esac

size=$(wc -c < "$body") || exit 2
if [ "$size" -gt 900000 ]; then
  {
    set -o pipefail
    head -c 300000 "$body" | sed '$d' > "$WT/head" &&
    tail -c 600000 "$body" | sed '1d' > "$WT/tail"
  } || exit 2
  cut=$((size - $(wc -c < "$WT/head") - $(wc -c < "$WT/tail"))) || exit 2
  { cat "$WT/head"; echo "обрізано $cut байтів"; cat "$WT/tail"; } > "$FP_GATE_TMP/$idx.out" || exit 2
else
  cp "$body" "$FP_GATE_TMP/$idx.out" || exit 2
fi
echo $(( $(date +%s) - T0 )) > "$FP_GATE_TMP/$idx.sec" || exit 2
echo "$rc" > "$FP_GATE_TMP/$idx.rc.tmp" && mv "$FP_GATE_TMP/$idx.rc.tmp" "$FP_GATE_TMP/$idx.rc" || exit 2
exit 0
