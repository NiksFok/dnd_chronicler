#!/usr/bin/env bash
# Ставит меню slash-команд бота. Плагин на старте сбрасывает команды на start/help/status,
# поэтому run.sh вызывает этот скрипт с задержкой ПОСЛЕ старта плагина (переприменение).
TOKEN=$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' "$HOME/.claude/channels/telegram/.env" 2>/dev/null)
[ -n "$TOKEN" ] || exit 0
curl -s --max-time 12 -X POST "https://api.telegram.org/bot${TOKEN}/setMyCommands" \
  -H 'Content-Type: application/json' \
  -d '{"commands":[
    {"command":"recap","description":"Что было в прошлый раз"},
    {"command":"quests","description":"Активные квесты"},
    {"command":"whois","description":"Кто это? (добавь имя)"},
    {"command":"roll","description":"Бросок кубика, напр. d20+5"},
    {"command":"campaign","description":"Текущая кампания / сменить"},
    {"command":"voicerecap","description":"Озвученный рекап в чат партии"}
  ],"scope":{"type":"all_private_chats"}}' >/dev/null 2>&1
