# hamburg-clubnacht

Форк `vasilievyakov/desk-research-ai-public` (курс AI Builders Lab). Сейчас это шаблон «разговоры об AI»,
цель — дайджест клубных событий Гамбурга в Telegram. Работает на своём сервере `hetzner` (`ssh hetzner`, старое имя `finance` тоже работает;
только Tailscale) в `~/projects/hamburg-clubnacht`, `docker-compose.hetzner.yml`, ветка `master`. Схема блоков и запуск — в `README.md`.

## Правила работы

1. **Код только после «утверждаю».** Любое изменение начинается с `SPEC.md`: для кого и зачем, KPI
   (порог / сейчас), что меняем и где, задачи по порядку, открытые вопросы. Пока Kirill не написал
   «утверждаю» под спекой, код не трогать.
   В `SPEC.md` только текущая работа; сделанные спеки и отчёты переезжают в `archive/`.
2. **KPI меряется до и после.** Перед первой задачей замер «до» по реальной базе, после каждой задачи
   замер «после». Цифры записать в `SPEC.md`. Стало хуже, чем «до» → откатить задачу и сказать.
3. **Только то, что в спеке.** Соседние файлы не «улучшать», репо не перестраивать. Заметил проблему
   вне задачи → записать в раздел «Бэклог» спеки и сказать, не чинить молча.
4. **Одна задача = один коммит.** В сообщении коммита номер задачи из спеки (`T1: …`).
5. **Тест на каждую задачу.** Тесты в `tests/`, стандартный `unittest`, без сети и без живой базы
   (страницы площадок — сохранённые файлы в `tests/fixtures/`). Тесты с базой идут только на одноразовом
   Postgres в Docker и пропускаются без `TEST_DATABASE_URL`:
   `docker run -d --rm --name clubnacht-testdb -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:16-alpine`,
   затем `TEST_DATABASE_URL=postgresql://postgres:test@localhost:55432/postgres .venv/bin/python -m unittest discover tests`.
   Красные тесты → не коммитить.
6. **Отклонения от спеки — до коммита.** Пришлось сделать иначе, чем написано → сначала сказать Kirill,
   потом коммит.
7. **Никаких ключей в репо.** `OPENROUTER_API_KEY`, `TELEGRAM_TOKEN`, `DATABASE_URL` живут только
   в `.env` на сервере / локальном `.env` (он в `.gitignore`). Ключи не печатать в чат и в логи.

## Деплой

После зелёных тестов, коммита и `git push` в `master` Claude деплоит сам:
`ssh hetzner 'cd ~/projects/hamburg-clubnacht && git pull -q && docker compose -f docker-compose.hetzner.yml up -d --build'`.
Сбор — cron на сервере в 07:00 (Europe/Berlin), лог `~/projects/hamburg-clubnacht/collector.log`; вручную:
`docker compose -f docker-compose.hetzner.yml exec -T worker python main.py collector`.
База — контейнер `clubnacht-postgres-1`: `docker exec clubnacht-postgres-1 psql -U clubnacht -d desk_research`.
С 15.12.2026 (SPEC часть 14); Coolify курса остановлен, не удалён.
