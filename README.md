# Бот-репостер новостей Йошкар-Олы (Telethon + Groq)

## Локальный запуск
1. `pip install -r requirements.txt`
2. Скопируйте `.env.example` в `.env`, заполните API_ID, API_HASH, TARGET, SOURCES, FOOTER, (GROQ_API_KEY).
3. `python gen_session.py` -> полученную строку вставьте в SESSION_STRING.
4. `python bot.py`

## Деплой: GitHub + Render
1. Создайте **приватный** репозиторий на GitHub и загрузите туда содержимое папки (файл `.env` не загружать, он в `.gitignore`).
2. Render -> New -> **Blueprint** -> выберите репозиторий (подхватится `render.yaml`)
   или New -> **Background Worker** вручную: Build `pip install -r requirements.txt`, Start `python bot.py`.
3. В Environment впишите значения: API_ID, API_HASH, SESSION_STRING, TARGET, SOURCES, FOOTER, GROQ_API_KEY.
4. Deploy. В логах должна появиться строка «Слушаю: ... -> ...».

## Как работает Groq
Одним запросом модель решает: это новость по теме? это реклама? — и переписывает текст.
Если Groq недоступен или ответ подозрительный (потеряны числа), бот публикует оригинал и
фильтрует по KEYWORDS. Без GROQ_API_KEY работает как раньше.

Не публикуйте `.env` и SESSION_STRING (это доступ к аккаунту).
