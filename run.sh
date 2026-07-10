#!/usr/bin/env bash
# Запускает живую сессию Claude Code (Летописец) в tmux и держит сервис «живым»,
# пока claude работает. Когда claude падает - выходит, и systemd перезапускает.
set -u
SESSION="${TMUX_SESSION:-chronicler}"
PROJ="${CHRONICLER_HOME:-$HOME/dnd_chronicler}"
export PATH="$HOME/.bun/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
export TERM=xterm-256color

trap 'tmux kill-session -t "$SESSION" 2>/dev/null; exit 0' TERM INT

# единственный экземпляр: снять старую сессию
tmux kill-session -t "$SESSION" 2>/dev/null || true
sleep 2

# Приём Telegram ведёт durable-мост (chronicler-tg-bridge.service) - ЕДИНСТВЕННЫЙ
# поллер getUpdates. Плагин telegram НЕ используется, claude запускаем БЕЗ --channels.
tmux new-session -d -s "$SESSION" -c "$PROJ" "claude"

# Меню slash-команд бота
( sleep 25; "$PROJ/web/set-bot-commands.sh" ) &

# жить, пока claude жив; выйти с ошибкой, когда умрёт -> systemd перезапустит
while tmux has-session -t "$SESSION" 2>/dev/null && pgrep -x claude >/dev/null 2>&1; do
  sleep 10
done

tmux kill-session -t "$SESSION" 2>/dev/null || true
exit 1
