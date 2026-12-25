# claude-switcher

Мод для Claude Code: показывает все аккаунты Claude и их лимиты над полем ввода, а чаты автоматически тратят лимиты того аккаунта, в котором они созданы.

## Что умеет

- Плашка со всеми известными аккаунтами, процентами 5-часового и недельного лимитов.
- Точкой и жирным выделен аккаунт, который реально платит за открытый чат.
- Подмена входа на уровне запроса: в чате другого аккаунта мод подставляет его OAuth-токен в `Authorization`, не меняя вход приложения.
- Токен берётся из входа Claude Code и автоматически обновляется.
- Кнопка `+` в плашке запускает вход в новый аккаунт через браузер.
- Чаты синхронизируются между папками аккаунтов.

## Установка

Скопируй папку мода в:

```bash
~/.claude/skills/account-switcher
```

Мод запускается сам в каждом чате Claude Code. Для терминала:

```bash
python3 ~/.claude/skills/account-switcher/bin/claude_two.py login
```

Команда откроет браузер и добавит аккаунт. То же самое можно сделать кнопкой `+` в плашке.

Путь к `claude_two.py` прописан в `hooks/register.tsx` (`const TOOL = ...`) — если ставишь мод в другую папку, поправь его.

## Команды

```bash
python3 ~/.claude/skills/account-switcher/bin/claude_two.py status   # аккаунты и чаты
python3 ~/.claude/skills/account-switcher/bin/claude_two.py sync     # синхронизировать чаты
python3 ~/.claude/skills/account-switcher/bin/claude_two.py login    # добавить аккаунт
```

Данные мода (аккаунты, владельцы чатов, лимиты) лежат в `~/Library/Application Support/claude-two`.

## Проверка

```bash
claude plugin validate ~/.claude/skills/account-switcher
claude plugin test ~/.claude/skills/account-switcher
```
