# Промпт для установки агентом

Предпосылки: вы уже поставили Claude Code, залогинились, склонировали репозиторий в `~/dnd_chronicler`
и запустили `claude` в этой папке. Дальше скопируйте боту промпт целиком (ниже) и отвечайте на его
вопросы. Он будет просить подтверждать команды - это нормально, читайте и подтверждайте.

---

```
Ты устанавливаешь себя как self-hosted агента «Летописец» из этого репозитория (см. README.md).
Действуй по шагам, после каждого шага коротко отчитывайся. Если чего-то не хватает - спроси меня.

1. ПРОВЕРКА ОКРУЖЕНИЯ. Проверь и при необходимости помоги поставить: uv (astral),
   tmux, Python 3.12 (uv скачает сам), git. ОС и пакетный менеджер определи сам.

2. PYTHON-ОКРУЖЕНИЯ. Выполни `uv sync --directory gamemaster-mcp` и `uv sync --directory web`.

3. ПРАВА СЕССИИ. Скопируй deploy/settings.local.json.example в .claude/settings.local.json.
   Убедись, что MCP-сервер gamemaster из .mcp.json подключается (uv run --directory gamemaster-mcp
   gamemaster-mcp должен стартовать без ошибок; если запускается - просто заверши его).

4. TELEGRAM. Спроси у меня токен бота (я создам его у @BotFather) и мой Telegram user_id
   (узнаю у @userinfobot). Создай ~/.claude/channels/telegram/.env с TELEGRAM_BOT_TOKEN (chmod 600)
   и ~/.claude/channels/telegram/access.json с dmPolicy=allowlist, allowFrom=[мой id], groups={}.
   Впиши мой id в vault/registry.yaml -> owner_telegram_id. Напомни мне нажать Start у бота.

5. КЛЮЧИ API. Скопируй web/.env.example в web/.env (chmod 600) и спроси у меня по очереди:
   DEEPGRAM_API_KEY (обязателен для разбора аудио), SETUP_TOKEN и SESSION_SECRET сгенерируй сам
   (openssl rand -hex 32), OPENAI_API_KEY или бэкенд codex (опционально, картинки),
   ELEVENLABS_API_KEY + ELEVENLABS_VOICE_ID (опционально, озвучка). Что я пропущу - оставь пустым
   и скажи, какая функция будет выключена.

6. SYSTEMD. Скопируй deploy/*.service и deploy/*.timer в ~/.config/systemd/user/,
   сделай daemon-reload, включи и запусти: chronicler, chronicler-tg-bridge, chronicler-web,
   chronicler-transcribe, chronicler-watchdog.timer. Выполни loginctl enable-linger $USER.
   ВАЖНО: юниты ожидают проект в ~/dnd_chronicler и uv в ~/.local/bin/uv - если пути другие,
   поправь юниты перед копированием.

7. СМОУК-ТЕСТ. Проверь: (а) systemctl --user status всех пяти юнитов - active;
   (б) journalctl --user -u chronicler-tg-bridge -n 20 - мост поллит как @<имя бота>;
   (в) curl 127.0.0.1:8090/healthz - ok. Попроси меня написать боту в личку «привет» и убедись
   по логам моста, что сообщение прошло гейт и попало в сессию.

8. ПЕРВАЯ КАМПАНИЯ. Спроси у меня название кампании, слаг, состав (игрок -> персонаж), кто ГМ.
   Заведи её в vault/registry.yaml и в gamemaster MCP (create_campaign), создай структуру
   vault/campaigns/<slug>/. Потом объясни мне в двух абзацах: как залить запись сессии
   (веб-морда или scp) и какие команды доступны в Telegram.

Ограничения: не коммить и не выводи в чат содержимое .env и access.json; секреты - только в файлы
с chmod 600. Не запускай второй поллер getUpdates. Если какой-то шаг падает - покажи точную ошибку
и предложи починку, не пропускай шаг молча.
```

---

После установки бот живёт своей жизнью: сервисы перезапускаются сами, watchdog следит за здоровьем.
Обновление: `git pull` в папке проекта и `systemctl --user restart chronicler chronicler-tg-bridge
chronicler-web chronicler-transcribe`.
