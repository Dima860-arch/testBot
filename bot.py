"""
Telegram ChatGPT Bot (telebot) — с кнопками, голосом->текст->ChatGPT,
стриминговыми ответами, распознаванием аудио (Whisper) и обработкой изображений (Vision).

ВНИМАНИЕ:
 - Настройте переменные окружения TELEGRAM_TOKEN и OPENAI_API_KEY
 - Доступ к некоторым моделям / фичам (GPT-5/GPT-4o/vision/audio streaming) может требовать
   разрешений или новых версий OpenAI SDK / учетной записи.
 - См. комментарии в коде.
"""

import os
import tempfile
import threading
import time
import requests
import telebot
from telebot import types

# Используем официальный клиент OpenAI (новая структура)
from openai import OpenAI

TELEGRAM_TOKEN = '8058320165:AAGUQjQxcVeRoYct3eUaFqUwDGjC-cO1Woo'
OPENAI_API_KEY = 'pmpt_691cf13c3a608195b8687e3f5a95473104216b75b5b05c30'
if not TELEGRAM_TOKEN or not OPENAI_API_KEY:
    raise RuntimeError("Set TELEGRAM_TOKEN and OPENAI_API_KEY in environment")

bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode='HTML')
openai = OpenAI(api_key=OPENAI_API_KEY)

# Простая per-user сессия для контекста
SESSIONS = {}  # {chat_id: [ {"role":"system"/"user"/"assistant", "content": "..."} ] }

# ---- UI: клавиатуры ----
def main_keyboard():
    kb = types.ReplyKeyboardMarkup(resize_keyboard=True)
    kb.row(types.KeyboardButton("💬 Чат с GPT"), types.KeyboardButton("🎤 Отправить голос"))
    kb.row(types.KeyboardButton("📷 Отправить фото"), types.KeyboardButton("🧹 Очистить контекст"))
    return kb

def inline_cancel_button():
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("Отменить", callback_data="CANCEL"))
    return kb

# ---- Хелперы для работы с сессиями ----
def ensure_session(chat_id):
    if chat_id not in SESSIONS:
        SESSIONS[chat_id] = [{"role":"system", "content": "Ты — дружелюбный помощник. Отвечай кратко и поддерживающе."}]
    return SESSIONS[chat_id]

def clear_session(chat_id):
    SESSIONS.pop(chat_id, None)

# ---- Обработчики команд ----
@bot.message_handler(commands=["start","help"])
def cmd_start(msg):
    bot.send_message(msg.chat.id,
                     "Привет! Я бот с интеграцией ChatGPT. Можешь писать текст, отправлять голосовые сообщения или фото.\n\n"
                     "Кнопки ниже помогают начать.",
                     reply_markup=main_keyboard())

@bot.message_handler(func=lambda m: m.text and m.text.strip().lower() == "🧹 очистить контекст")
def cmd_clear(msg):
    clear_session(msg.chat.id)
    bot.reply_to(msg, "Контекст очищен.", reply_markup=main_keyboard())

# ---- Обработка простых текстовых сообщений (режим чат) ----
@bot.message_handler(func=lambda m: m.content_type == 'text')
def handle_text(message):
    text = message.text.strip()
    chat_id = message.chat.id

    # Команды-условия
    if text.lower() in ("🎤 отправить голос", "отправить голос", "/voice"):
        bot.reply_to(message, "Пришлите голосовое сообщение (voice note) — я распознаю и отвечу.")
        return
    if text.lower() in ("📷 отправить фото", "отправить фото", "/photo"):
        bot.reply_to(message, "Пришлите фото, которое нужно проанализировать.")
        return

    # Сохраняем в историю
    session = ensure_session(chat_id)
    session.append({"role":"user", "content": text})

    # Отправляем запрос в OpenAI — используем streaming, чтобы эмулировать потоковый вывод.
    # Подсказка: некоторые SDK версии возвращают итератор при stream=True.
    bot_msg = bot.send_message(chat_id, "Генерирую ответ…")
    try:
        # Пример использования Chat Completions (streaming). Обратись к docs если API у тебя другой.
        stream = openai.chat.completions.create(
            model="gpt-4o-mini",            # можно заменить на 'gpt-5' / 'gpt-4o' при наличии доступа
            messages=session,
            stream=True,                   # включаем потоковый режим
            max_tokens=800
        )

        # собираем ответ «по частям» и редактируем сообщение, чтобы показать поток
        full_answer = ""
        for event in stream:
            # формат events зависит от версии SDK; часто части приходят в event.choices[0].delta.content
            delta = None
            try:
                delta = event.choices[0].delta.get("content", "")
            except Exception:
                # fallback: если структура иная — игнорируем
                delta = getattr(event.choices[0].delta, "content", "")
            if not delta:
                continue
            full_answer += delta
            # редактируем сообщение каждый N символов, чтобы не перегружать API Telegram
            if len(full_answer) % 20 == 0:
                try:
                    bot.edit_message_text(chat_id=chat_id, message_id=bot_msg.message_id,
                                          text=full_answer)
                except Exception:
                    pass

        # финальное обновление
        bot.edit_message_text(chat_id=chat_id, message_id=bot_msg.message_id, text=full_answer)
        session.append({"role":"assistant", "content": full_answer})

    except Exception as e:
        # Если streaming недоступен — делаем обычный вызов
        print("Streaming failed or unavailable:", e)
        resp = openai.chat.completions.create(
            model="gpt-4o-mini",
            messages=session,
            max_tokens=800
        )
        answer = resp.choices[0].message["content"]
        bot.edit_message_text(chat_id=chat_id, message_id=bot_msg.message_id, text=answer)
        session.append({"role":"assistant", "content": answer})

# ---- Обработка голосовых сообщений (voice notes) ----
@bot.message_handler(content_types=["voice", "audio"])
def handle_voice(message):
    chat_id = message.chat.id
    bot.reply_to(message, "Получил голос — распознаю...")

    # Получаем file_id -> скачиваем
    file_info = bot.get_file(message.voice.file_id if message.content_type == "voice" else message.audio.file_id)
    file_url = f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_info.file_path}"

    # скачиваем во временный файл
    with tempfile.NamedTemporaryFile(suffix=".oga", delete=False) as tf:
        r = requests.get(file_url, stream=True)
        for chunk in r.iter_content(chunk_size=8192):
            tf.write(chunk)
        tmp_path = tf.name

    # Транскрибируем через OpenAI Speech-to-text (Whisper)
    try:
        with open(tmp_path, "rb") as af:
            # В зависимости от версии SDK метод может называться differently; ниже — пример:
            transcript = openai.audio.transcriptions.create(
                model="whisper-1",
                file=af
            )
        text = transcript.get("text") if isinstance(transcript, dict) else transcript.text
        bot.send_message(chat_id, f"Распознано: {text}\nОтправляю в ChatGPT...")
        # дальше отправляем как обычный текст
        session = ensure_session(chat_id)
        session.append({"role":"user", "content": text})

        # вызов ChatGPT (нет стриминга здесь для простоты)
        resp = openai.chat.completions.create(model="gpt-4o-mini", messages=session, max_tokens=600)
        answer = resp.choices[0].message["content"]
        session.append({"role":"assistant", "content": answer})
        bot.send_message(chat_id, answer)

    except Exception as e:
        print("Transcription error:", e)
        bot.send_message(chat_id, "Не удалось распознать аудио. Попробуйте ещё раз (когда фон тише).")

# ---- Обработка изображений (фото) ----
@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    chat_id = message.chat.id
    bot.reply_to(message, "Фото получено — анализирую...")

    # Берём лучший (самый большой) размер
    file_info = bot.get_file(message.photo[-1].file_id)
    file_url = f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_info.file_path}"

    # скачиваем
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
        r = requests.get(file_url, stream=True)
        for chunk in r.iter_content(chunk_size=8192):
            tf.write(chunk)
        img_path = tf.name

    # Отправляем изображение в модель Vision-capable (примерный вызов)
    try:
        with open(img_path, "rb") as f:
            # Пример: использование Responses API / Vision. Точная сигнатура может отличаться
            response = openai.responses.create(
                model="gpt-4o",   # или vision-enabled model: 'gpt-4o-mini' с поддержкой vision
                input=[{
                    "role": "user",
                    "content": "Проанализируй это изображение: опиши, что на нём, и предложи ресурсы если там тревога."
                }],
                files=[{"file": f}]
            )
        # В зависимости от формата ответа извлекаем текст
        answer = None
        try:
            answer = response.output_text
        except Exception:
            # fallback
            answer = str(response)

        bot.send_message(chat_id, f"Результат анализа:\n{answer}")
    
    except openai.PermissionDeniedError as e:
        if "unsupported_country_region_territory" in str(e):
            bot.send_message(chat_id,
                "❌ OpenAI заблокировал доступ из-за региона/IP.\n"
                "Нужно запустить бота с IP из поддерживаемой страны (например, Германия).")
            return
        raise e
    
    except Exception as e:
        print("Vision error:", e)
        bot.send_message(chat_id, "Не удалось обработать изображение через Vision. Убедитесь, что у аккаунта есть доступ к vision-моделям.")

# ---- Inline callback (отмена) ----
@bot.callback_query_handler(func=lambda call: True)
def callback_query(call):
    if call.data == "CANCEL":
        bot.edit_message_text("Отменено.", call.message.chat.id, call.message.message_id)

# ---- Запуск бота ----
if __name__ == "__main__":
    print("Bot started")
    bot.infinity_polling(timeout=60, long_polling_timeout=60)
