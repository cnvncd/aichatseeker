"""Разовый прогон: собрать все сообщения с `--since YYYY-MM-DD` (локальная ТЗ)
по сейчас, сделать per-day сводки через OmniRoute, затем финальную
месячную/периодную сводку и отправить пользователю через бота.

Usage: python -m backfill --since 2026-04-01
"""
import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties

from aichatseeker import config, db, tg, summarizer, bot_handlers
from aichatseeker.fetcher import _sender_fields

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("backfill")


MONTH_SYSTEM = """Ты помощник арбитражника трафика (FB Ads / TikTok Ads).
Ниже — дневные AI-сводки за разные дни месяца из арбитражных Telegram-чатов.

Задача: объединить их в ОДНУ плотную сводку за весь период. Убери шум и повторы,
сгруппируй похожие события (например, несколько упоминаний одной баной-волны — в один пункт).
Упорядочь от самого важного к менее важному.

Формат ответа (Markdown):

## 🗓 Период
(одна строка)

## 🔥 Главные события периода
5-10 ключевых тезисов (баны, крупные апдейты, заметные связки)

## 🚫 Баны и антифрод
## 📢 Апдейты FB / TikTok
## 💡 Связки, крео, подходы
## 💰 Офферы и партнёрки
## 🔧 Инструменты (антики / прокси / клоака / трекеры)
## 📎 Прочее / разное

В скобках указывай дату события (YYYY-MM-DD) и источник, если он понятен.
Пиши на русском, кратко и по существу. Не выдумывай — опирайся только на приведённые дневные сводки.
"""


async def fetch_since(tg_client, entity, since_utc_dt):
    rows = []
    max_seen = db.get_last_msg_id(entity.id)
    try:
        async for m in tg_client.iter_messages(entity, limit=None):
            if m.date is None:
                continue
            mdate_utc = m.date.astimezone(timezone.utc)
            if mdate_utc < since_utc_dt:
                break
            if m.id > max_seen:
                max_seen = m.id
            text = m.message or ""
            if not text and not m.media:
                continue
            try:
                sender = await m.get_sender()
            except Exception:
                sender = None
            sid, sname, suname = _sender_fields(sender)
            rows.append({
                "chat_id": entity.id,
                "msg_id": m.id,
                "date": mdate_utc.isoformat(),
                "sender_id": sid,
                "sender_name": sname,
                "sender_username": suname,
                "text": text,
                "has_media": 1 if m.media else 0,
                "media_type": type(m.media).__name__ if m.media else None,
                "views": getattr(m, "views", None),
                "forwards": getattr(m, "forwards", None),
                "reply_to": getattr(m.reply_to, "reply_to_msg_id", None) if m.reply_to else None,
                "link": tg.msg_link(entity, m.id),
            })
    except Exception as err:
        log.warning("fetch error on %s: %s", tg.entity_title(entity), err)
    db.insert_messages(rows)
    if max_seen > db.get_last_msg_id(entity.id):
        db.set_last_msg_id(entity.id, max_seen)
    return len(rows)


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="YYYY-MM-DD (local TZ)")
    args = ap.parse_args()

    tz = ZoneInfo(config.TZ)
    since_local = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=tz)
    since_utc = since_local.astimezone(timezone.utc)
    now_local = datetime.now(tz)

    db.init()
    tg_client = tg.make_client()
    await tg_client.start(phone=config.TG_PHONE or None)
    me = await tg_client.get_me()
    log.info("Logged in as %s", me.username)

    entities = await tg.folder_entities(tg_client, config.WATCH_FOLDER)
    log.info("Backfilling %d chats since %s", len(entities), since_utc.isoformat())

    total_new = 0
    for i, e in enumerate(entities, 1):
        n = await fetch_since(tg_client, e, since_utc)
        total_new += n
        log.info("[%d/%d] %s: +%d new", i, len(entities), tg.entity_title(e), n)
    log.info("Backfill done: %d new messages stored", total_new)

    daily_summaries = []
    day = since_local.date()
    today_local = now_local.date()
    while day <= today_local:
        day_start = datetime.combine(day, datetime.min.time(), tzinfo=tz)
        day_end = day_start + timedelta(days=1)
        if day_end > now_local:
            day_end = now_local
        msgs = db.messages_in_range(
            day_start.astimezone(timezone.utc).isoformat(),
            day_end.astimezone(timezone.utc).isoformat(),
        )
        if not msgs:
            log.info("  %s: 0 messages, skipping", day)
            day += timedelta(days=1)
            continue
        label = f"{day.isoformat()} ({config.TZ})"
        log.info("  %s: %d messages → summary...", day, len(msgs))
        try:
            summary = await summarizer.summarize_messages(msgs, label)
        except Exception as err:
            log.exception("failed to summarize %s: %s", day, err)
            day += timedelta(days=1)
            continue
        db.save_summary(day.isoformat(), len({m["chat_id"] for m in msgs}), len(msgs), summary, config.OMNIROUTE_MODEL)
        daily_summaries.append((day.isoformat(), len(msgs), summary))
        day += timedelta(days=1)

    if not daily_summaries:
        log.warning("no daily summaries produced")
        await tg_client.disconnect()
        return

    log.info("Building final month summary from %d daily summaries", len(daily_summaries))
    joined = []
    for d, n, s in daily_summaries:
        joined.append(f"========== {d} ({n} сообщ.) ==========\n{s}")
    merged = "\n\n".join(joined)
    merged = summarizer._truncate(merged, summarizer.MAX_PROMPT_CHARS)

    period_label = f"{args.since} → {today_local.isoformat()}"
    user_text = f"ПЕРИОД: {period_label}\n\n{merged}"
    final = await summarizer._chat_completion(MONTH_SYSTEM, user_text, max_tokens=6000)

    bot = Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    header = f"<b>📅 Сводка за период {period_label}</b>\nДней: {len(daily_summaries)} · Чатов в TRAFF: {len(entities)}\n\n"
    await bot_handlers.send_long(bot, config.OWNER_CHAT_ID, header + final)
    await bot.session.close()
    await tg_client.disconnect()
    log.info("Sent month summary to owner")


if __name__ == "__main__":
    asyncio.run(main())
