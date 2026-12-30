# Kemet Mobile Agent — A/B Test Sandbox

Пісочниця для порівняння двох версій мобільного скілла **Kemet** на однакових запитах:
- **Версія A (`deployed`)** — те, що вже задеплоєно: береться з `mobile/deployment/kemet-skill.zip` (або з зафіксованого знімка `sandbox-testing/baseline/kemet-skill.zip`, якщо викликали `freeze`).
- **Версія B (`local`)** — ваші поточні локальні зміни: береться напряму з `mobile/SKILL.md` + `kb/00..07.md` за тими самими правилами, що й `mobile/build.ps1`.

## Що в Git, а що в `.gitignore`
- У Git лежать тільки перевикористовувані інструменти: `README.md`, `.env.example`, `sandbox.ps1`, `prepare_sandboxes.py`, `run_ab.py`, `evaluate_run.py`, `lib/`, `prompts/suite.json`.
- У `.gitignore` (локальні/тимчасові): `.env`, `sandboxes/` (розпаковані пісочниці), `runs/` (звіти прогонів), `baseline/` (локально заморожений zip), `artifacts/` (`kemet2-skill.zip`).

## Швидкий старт (PowerShell з кореня `kemet/`)
- Підготувати ізольовані пісочниці й перевірити ліміти Gemini Skills:
  `.\sandbox-testing\sandbox.ps1 prepare`
- Подивитися точний diff між `deployed` і `local`:
  `.\sandbox-testing\sandbox.ps1 diff`
- Перевірити пайплайн офлайн (без API-ключа і без витрати квоти):
  `.\sandbox-testing\sandbox.ps1 dry-run`
- Зафіксувати поточний `mobile/deployment/kemet-skill.zip` у `baseline/` (корисно, якщо плануєте перезбирати `kemet-skill.zip`, але хочете й далі порівнювати зі старою версією):
  `.\sandbox-testing\sandbox.ps1 freeze`
- Зняти фіксацію baseline (знову порівнювати напряму з `mobile/deployment/kemet-skill.zip`):
  `.\sandbox-testing\sandbox.ps1 unfreeze`

## Спосіб 1: Автоматична симуляція через Gemini API (основний)
1. Скопіюйте `sandbox-testing\.env.example` у `sandbox-testing\.env` і впишіть `GEMINI_API_KEY` (ключ із Google AI Studio).
2. Проженіть увесь тестовий набір (`prompts/suite.json`):
   `.\sandbox-testing\sandbox.ps1 run`
3. Корисні прапорці:
   - `--mode full` (за замовчуванням) — `SKILL.md` + усі `kb/*.md` у контексті (1 швидкий виклик на хід).
   - `--mode tools` — агентна симуляція: модель бачить лише список `kb/` і сама викликає `read_kb_file(...)`; у звіті видно, які саме файли `kb/` відкрила версія A і версія B.
   - `--tag human_clarity` або `--cases setup_2p_ua,tile_image_request_ru` — вибірковий прогін.
   - `--model gemini-3.5-flash-lite` або `--model gemini-pro-latest` — перевірка на іншій моделі.
   - `--judge` — додаткове автоматичне порівняння A vs B від Gemini за 4 критеріями.
4. Один довільний запит (із фото або без):
   `.\sandbox-testing\sandbox.ps1 ask "Поясни простою мовою крок 3.5.4 у бою"`
   `.\sandbox-testing\sandbox.ps1 ask "Що порадиш на цей хід?" --image user-in/карта1.jpg`
5. Інтерактивний режим A vs B у терміналі (можна прикріплювати фото командою `/image шлях`):
   `.\sandbox-testing\sandbox.ps1 interactive`

Кожен прогін зберігає `runs/<timestamp>/results.json` і готовий звіт `runs/<timestamp>/report.md` з diff-ом, відповідями A та B, автоперевірками (мова, без Markdown-таблиць, без сирих ID зон типу `DELTA_TEMPLE`, перевірка ключових фактів, кількість слів) і полем для вашого вердикту.

## Спосіб 2: Без Gemini API-ключа (прямо в Antigravity)
- Запустіть `.\sandbox-testing\sandbox.ps1 prepare` — отримаєте дві чисті ізольовані папки `sandbox-testing/sandboxes/deployed/` та `sandbox-testing/sandboxes/local/`.
- Створіть заготовку прогону: `.\sandbox-testing\sandbox.ps1 init-manual antigravity`.
- Попросіть агента в Antigravity запустити два ізольовані субагенти (А читає тільки `sandboxes/deployed/`, B читає тільки `sandboxes/local/`) на промптах із `prompts/suite.json`, записати відповіді в `results.json` і прогнати `.\sandbox-testing\sandbox.ps1 eval <шлях-до-results.json>`.

## Спосіб 3: Живий A/B на телефоні в Gemini (`kemet` vs `kemet2`)
- Зібрати паралельний тестовий пакет `sandbox-testing/artifacts/kemet2-skill.zip` (змінює лише `name: kemet` → `name: kemet2`, не чіпаючи бойовий `mobile/deployment/kemet-skill.zip`):
  `.\sandbox-testing\sandbox.ps1 build-kemet2`
- Завантажити `kemet2-skill.zip` у `gemini.google.com` → **Menu > Customize > Skills > Add skill > Upload skill**.
- Тестувати поруч на телефоні (`@kemet` проти `@kemet2`), а коли нова версія виграє — перезібрати бойовий пакет через `mobile/build.ps1` і оновити `kemet`.
