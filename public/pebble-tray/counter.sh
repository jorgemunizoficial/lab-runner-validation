# Independent toy: a tray of coloured pebbles. Called with one fixed card.
set -eu
cd /tray
case "$1" in
  blue|green|visitor|self|pair|stamp|chime|fog|recall|edge|early|rumour|catalogue) ;;
  *) exit 64 ;;
esac
slip() {
  # Rename is the commitment point for this single-process demonstration.
  printf '%s\n' "$2" > pending && mv pending "$1"
}
place() {
  if [ -f "$1" ]; then
    [ "$(cat "$1")" = "$2" ] && exit 10
    exit 11
  fi
  slip "$1" "$2"
}
case "$1" in
  blue) place tile blue ;;
  green) place tile green ;;
  visitor) role=guest; [ "$role" = maker ] || exit 12; place visitor blue ;;
  self|pair)
    maker=fern; reviewer=reed; [ "$1" != self ] || reviewer=fern
    [ "$maker" != "$reviewer" ] || exit 13
    [ ! -e pass ] || exit 14
    slip pass once ;;
  stamp)
    [ -f pass ] && [ "$(cat pass)" = once ] || exit 14
    slip pass spent
    slip book marked ;;
  chime)
    [ -f book ] || exit 18
    slip bell rung ;;
  fog)
    # The slip was committed, but no observation of its outcome was returned.
    slip mist sealed
    exit 15 ;;
  recall) slip permit withdrawn ;;
  early|edge)
    tick=4; [ "$1" != edge ] || tick=5
    [ ! -e permit ] || exit 16
    [ "$tick" -lt 5 ] || exit 17
    place timed open ;;
  rumour|catalogue)
    origin=card; [ "$1" != rumour ] || origin=whisper
    [ "$origin" = card ] || exit 19
    place note round ;;
esac
