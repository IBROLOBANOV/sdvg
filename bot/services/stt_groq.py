import os
import logging
from aiogram import Bot
from groq import AsyncGroq
from bot.config import config


groq_client = AsyncGroq(api_key=config.GROQ_API_KEY)


class GroqAPIError(Exception):
    pass


async def transcribe_voice(bot: Bot, file_id: str) -> str:
    os.makedirs("temp", exist_ok=True)
    temp_path = f"temp/{file_id}.ogg"
    try:
        file = await bot.get_file(file_id)
        await bot.download_file(file.file_path, temp_path)
        with open(temp_path, "rb") as audio_file:
            transcription = await groq_client.audio.transcriptions.create(
                file=(os.path.basename(temp_path), audio_file.read()),
                model="whisper-large-v3",
                language="ru",
            )
        return transcription.text
    except Exception as e:
        logging.exception("Ошибка транскрибации Groq: %s", e)
        raise GroqAPIError("API error") from e
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)
