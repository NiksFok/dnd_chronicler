#!/usr/bin/env bash
# Проверяет здоровье Летописца. Перезапускает сервисы, если:
#  - сессии/процесса claude нет;
#  - опрос Telegram «тихо умер» (getUpdates НЕ отдаёт 409 - значит никто не слушает).
export PATH="$HOME/.bun/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"
SESSION="${TMUX_SESSION:-chronicler}"
ENVF="$HOME/.claude/channels/telegram/.env"
TOKEN=$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' "$ENVF" 2>/dev/null)

restart() { systemctl --user restart chronicler; exit 0; }

# 1) жив ли claude в сессии
tmux has-session -t "$SESSION" 2>/dev/null || restart
pgrep -x claude >/dev/null 2>&1 || restart

# 2) жив ли опрос Telegram: активный поллер (tg_bridge) держит getUpdates -> нам прилетит 409
[ -n "$TOKEN" ] || exit 0
for i in 1 2 3; do
  r=$(curl -s --max-time 8 "https://api.telegram.org/bot${TOKEN}/getUpdates?timeout=0")
  case "$r" in *409*) exit 0 ;; esac   # 409 = опрос жив, всё ок
  sleep 2
done
# три попытки без 409 -> опрос мёртв
systemctl --user restart chronicler-tg-bridge
exit 0
