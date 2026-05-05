"""CLI: одна сводка за период, отправка через бот. Использует уже собранные
сообщения в БД (без Telethon)."""
import argparse
import asyncio
import logging

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties

from aichatseeker import config, db, bot_handlers, period_summary

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--until", default=None)
    args = ap.parse_args()

    db.init()
    summary, chats, msgs, raw, label = await period_summary.build_period_summary(args.since, args.until)
    if not summary:
        print("Nothing to summarize")
        return

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        header = f"<b>📅 Сводка за {label}</b>\nЧатов: {chats} · Сообщений: {msgs} (из {raw})\n\n"
        await bot_handlers.send_long(bot, config.OWNER_CHAT_ID, header + summary)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
