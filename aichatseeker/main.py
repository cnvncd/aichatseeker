"""Single entrypoint: telethon userbot + aiogram bot + APScheduler in one event loop."""
import asyncio
import logging

from aiogram import Bot, Dispatcher
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from . import config, db, fetcher, summarizer, tg
from . import bot_handlers

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("aichatseeker")


async def fetch_loop(tg_client):
    while True:
        try:
            await fetcher.run_cycle(tg_client)
        except Exception as err:
            log.exception("fetch cycle failed: %s", err)
        await asyncio.sleep(config.FETCH_INTERVAL_MINUTES * 60)


async def daily_job(bot: Bot, tg_client):
    log.info("daily_job: starting")
    try:
        await fetcher.run_cycle(tg_client)
        summary, for_date, chats, msgs = await summarizer.build_daily_summary(day_offset=-1)
    except Exception:
        log.exception("daily_job failed")
        try:
            await bot.send_message(config.OWNER_CHAT_ID, "Сводка не собралась — смотри логи.")
        except Exception:
            pass
        return
    header = f"<b>📊 Сводка за {for_date}</b>\nЧатов: {chats} · Сообщений: {msgs}\n\n"
    await bot_handlers.send_long(bot, config.OWNER_CHAT_ID, header + summary)
    log.info("daily_job: sent summary for %s", for_date)


async def main():
    db.init()
    log.info("DB ready at %s", config.DB_PATH)

    tg_client = tg.make_client()
    await tg_client.start(phone=config.TG_PHONE or None)
    me = await tg_client.get_me()
    log.info("Telethon ready as %s (@%s)", me.first_name, me.username)

    bot = bot_handlers.make_bot()
    dp = Dispatcher()
    bot_handlers.register(dp, tg_client)

    scheduler = AsyncIOScheduler(timezone=config.TZ)
    scheduler.add_job(
        daily_job,
        CronTrigger(hour=config.DAILY_HOUR, minute=0, timezone=config.TZ),
        kwargs={"bot": bot, "tg_client": tg_client},
        id="daily_summary",
        coalesce=True,
        misfire_grace_time=3600,
    )
    scheduler.start()
    log.info("Scheduler: daily summary at %02d:00 %s", config.DAILY_HOUR, config.TZ)

    fetch_task = asyncio.create_task(fetch_loop(tg_client))
    polling_task = asyncio.create_task(dp.start_polling(bot, handle_signals=False))

    try:
        await asyncio.gather(fetch_task, polling_task)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        scheduler.shutdown(wait=False)
        await tg_client.disconnect()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
