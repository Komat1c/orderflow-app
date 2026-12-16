# Sourced by .github/workflows/backtest.yml in every job: turns the run's inputs (env vars)
# into the backtest's command-line "args" and a report-name TAG. Inputs are validated here
# because the app (or anyone with the token) types them.
set -euo pipefail
[[ "$SYMBOLS" =~ ^[A-Z0-9]+(,[A-Z0-9]+)*$ ]] || { echo "bad symbols: $SYMBOLS"; exit 1; }
[[ "$DAYS" =~ ^[0-9]{1,4}$ ]] || { echo "bad days: $DAYS"; exit 1; }
args=(--symbols "$SYMBOLS" --days "$DAYS" --download)
for d in "$START" "$END"; do
  [[ -z "$d" || "$d" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "bad date: $d"; exit 1; }
done
[ -n "$START" ] && args+=(--start "$START")
[ -n "$END" ] && args+=(--end "$END")
case "${SOURCE:-}" in
  "") ;;
  binance|bybit) args+=(--source "$SOURCE") ;;
  *) echo "bad source: $SOURCE"; exit 1 ;;
esac
if [ -n "$ACCOUNT" ]; then
  [[ "$ACCOUNT" =~ ^[0-9.,]+$ ]] || { echo "bad account: $ACCOUNT"; exit 1; }
  args+=(--account "$ACCOUNT")
fi
TAG="$PROFILE"
if [ -n "${RECONCILE:-}" ]; then
  # The app's demo trades, compared trade by trade with a replay of the same strategies
  # under the app's own settings.
  [[ "$RECONCILE" =~ ^reconcile/[A-Za-z0-9_.-]+\.json$ ]] || { echo "bad reconcile: $RECONCILE"; exit 1; }
  [[ "$PROFILE" =~ ^[a-z0-9_]+(,[a-z0-9_]+)*$ ]] || { echo "reconcile needs the strategy list"; exit 1; }
  args+=(--strategies "$PROFILE" --reconcile "data/$RECONCILE")
  [ -f data/app-overrides.yaml ] && args+=(--overrides data/app-overrides.yaml)
  [ -f data/app-instruments.json ] && args+=(--instruments data/app-instruments.json)
  TAG="demo-check"
elif [[ "$PROFILE" == "all" || "$PROFILE" == *,* ]]; then
  [[ "$PROFILE" =~ ^[a-z0-9_,]+$ ]] || { echo "bad strategy list: $PROFILE"; exit 1; }
  args+=(--strategies "$PROFILE")   # one replay, every listed strategy
  [[ "$PROFILE" == *,* ]] && TAG="multi"
elif [ -n "$PROFILE" ]; then
  [[ "$PROFILE" =~ ^[a-z0-9_]+$ ]] || { echo "bad profile name: $PROFILE"; exit 1; }
  f="config/profiles/$PROFILE.yaml"
  [ -f "$f" ] || f="config/research/$PROFILE.yaml"   # research-only (e.g. short_highs)
  [ -f "$f" ] || { echo "no profile $PROFILE"; exit 1; }
  args+=(--overrides "$f")
fi
[ "${SOURCE:-}" = "bybit" ] && [ "$TAG" != "demo-check" ] && TAG="${TAG:+$TAG-}bybit"
echo "backtest args: ${args[*]}"
