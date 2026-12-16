# Run by .github/workflows/backtest.yml: data the phone app uploaded.
#   recordings branch:  order-book icebergs and options GEX (runtime/recorder.py)
#   diagnostics branch: reconcile/<file>.json, the app's demo trades and settings for a
#                       demo-vs-backtest check (only when the run's RECONCILE input is set)
set -euo pipefail
mkdir -p data
if git ls-remote --exit-code --heads origin recordings >/dev/null 2>&1; then
  git fetch -q --depth 1 origin recordings
  git archive FETCH_HEAD recordings | tar -x -C data/ || true
  echo "recordings: $(find data/recordings -type f 2>/dev/null | wc -l) files"
else
  echo "no recordings branch yet"
fi
if [ -n "${RECONCILE:-}" ]; then
  [[ "$RECONCILE" =~ ^reconcile/[A-Za-z0-9_.-]+\.json$ ]] || { echo "bad reconcile: $RECONCILE"; exit 1; }
  git fetch -q --depth 1 origin diagnostics
  mkdir -p data/reconcile
  git show "FETCH_HEAD:$RECONCILE" > "data/$RECONCILE"
  python -m orderflow.backtest.reconcile --extract "data/$RECONCILE" \
    --overrides-out data/app-overrides.yaml --instruments-out data/app-instruments.json
fi
