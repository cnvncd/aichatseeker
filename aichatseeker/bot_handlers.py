"""aiogram handlers for owner commands."""
import asyncio
import logging

from aiogram import Bot, Dispatcher, F, html
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties

from . import config, db, fetcher, summarizer, tg

log = logging.getLogger(__name__)


def make_bot() -> Bot:
    return Bot(token=config.BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))


def split_for_telegram(text: str, limit: int = 3800) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    buf = ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > limit:
            parts.append(buf)
            buf = ""
        buf += line
    if buf:
        parts.append(buf)
    return parts


async def send_long(bot: Bot, chat_id: int, text: str, parse_mode: str | None = None):
    for chunk in split_for_telegram(text):
        kwargs: dict = {"disable_web_page_preview": True}
        if parse_mode is not None:
            kwargs["parse_mode"] = parse_mode
        await bot.send_message(chat_id, chunk, **kwargs)
        await asyncio.sleep(0.1)


def register(dp: Dispatcher, tg_client):
    dp.message.filter(F.from_user.id == config.OWNER_CHAT_ID)

    @dp.message(Command("start"))
    async def cmd_start(message: Message):
        db.set_state("owner_chat_id", str(message.chat.id))
        await message.answer(
            "Привет. Я слежу за папкой <b>TRAFF</b> и каждый день в "
            f"{config.DAILY_HOUR:02d}:00 ({config.TZ}) присылаю сводку за вчера.\n\n"
            "Команды:\n"
            "/now — сводка за последние 24 часа прямо сейчас\n"
            "/yesterday — сводка за вчерашние сутки\n"
            "/list — какие чаты/каналы слушаются\n"
            "/add @username — добавить в TRAFF\n"
            "/remove @username — убрать из TRAFF\n"
            "/stats — сколько сообщений в БД"
        )

    @dp.message(Command("stats"))
    async def cmd_stats(message: Message):
        with db.conn() as c:
            row = c.execute(
                "SELECT COUNT(*) AS msgs, COUNT(DISTINCT chat_id) AS chats FROM messages"
            ).fetchone()
            active = c.execute("SELECT COUNT(*) FROM chats WHERE active=1").fetchone()[0]
            last = c.execute("SELECT MAX(date) FROM messages").fetchone()[0]
        await message.answer(
            f"Активных чатов: <b>{active}</b>\n"
            f"Сообщений в БД: <b>{row['msgs']}</b> из <b>{row['chats']}</b> чатов\n"
            f"Последнее сообщение: <code>{last or '—'}</code>"
        )

    @dp.message(Command("list"))
    async def cmd_list(message: Message):
        chats = db.get_active_chats()
        if not chats:
            await message.answer("Папка TRAFF пуста или ещё не просканирована.")
            return
        lines = [f"<b>Слежу за {len(chats)} диалогами:</b>", ""]
        for c in chats:
            un = f" @{c['username']}" if c["username"] else ""
            lines.append(f"• [{c['kind']}] {html.quote(c['title'])}{un}")
        await send_long(message.bot, message.chat.id, "\n".join(lines), parse_mode=ParseMode.HTML)

    @dp.message(Command("add"))
    async def cmd_add(message: Message, command: CommandObject):
        arg = (command.args or "").strip().lstrip("@")
        if not arg:
            await message.answer("Формат: <code>/add username</code> или <code>/add https://t.me/...</code>")
            return
        try:
            entity = await tg_client.get_entity(arg)
            added = await tg.add_to_folder(tg_client, config.WATCH_FOLDER, entity)
        except Exception as err:
            await message.answer(f"Не получилось: <code>{html.quote(str(err))}</code>")
            return
        label = tg.entity_title(entity)
        if added:
            await message.answer(f"Добавил <b>{html.quote(label)}</b> в TRAFF. Подхвачу на следующем цикле.")
        else:
            await message.answer(f"<b>{html.quote(label)}</b> уже в TRAFF.")

    @dp.message(Command("remove"))
    async def cmd_remove(message: Message, command: CommandObject):
        arg = (command.args or "").strip().lstrip("@")
        if not arg:
            await message.answer("Формат: <code>/remove username</code>")
            return
        try:
            entity = await tg_client.get_entity(arg)
            ok = await tg.remove_from_folder(tg_client, config.WATCH_FOLDER, entity.id)
        except Exception as err:
            await message.answer(f"Не получилось: <code>{html.quote(str(err))}</code>")
            return
        if ok:
            await message.answer(f"Убрал <b>{html.quote(tg.entity_title(entity))}</b> из TRAFF.")
        else:
            await message.answer("Этого не было в TRAFF.")

    @dp.message(Command("now"))
    async def cmd_now(message: Message):
        await message.answer("Собираю сводку за последние 24 часа...")
        await fetcher.run_cycle(tg_client)
        summary, chats, msgs = await summarizer.build_last_hours_summary(24)
        header = f"<b>📊 Сводка за последние 24ч</b>\nЧатов: {chats} · Сообщений: {msgs}\n\n"
        await send_long(message.bot, message.chat.id, header + summary)

    @dp.message(Command("yesterday"))
    async def cmd_yesterday(message: Message):
        await message.answer("Собираю сводку за вчера...")
        summary, for_date, chats, msgs = await summarizer.build_daily_summary(day_offset=-1)
        header = f"<b>📊 Сводка за {for_date}</b>\nЧатов: {chats} · Сообщений: {msgs}\n\n"
        await send_long(message.bot, message.chat.id, header + summary)
