"""Pulls new messages from chats in the WATCH_FOLDER into SQLite."""
import logging
from datetime import timezone

from telethon import TelegramClient
from telethon.tl.types import User

from . import config, db, tg

log = logging.getLogger(__name__)


def _sender_fields(sender):
    if sender is None:
        return None, None, None
    if isinstance(sender, User):
        name = " ".join(p for p in [sender.first_name, sender.last_name] if p) or (sender.username or f"id{sender.id}")
        return sender.id, name, sender.username
    return getattr(sender, "id", None), getattr(sender, "title", None), None


async def sync_active_chats(client: TelegramClient) -> list:
    """Read WATCH_FOLDER, upsert chats in DB, mark others inactive. Returns entities.
    Бот-аккаунты в папке игнорируются — их сообщения обычно спам/уведомления."""
    entities = await tg.folder_entities(client, config.WATCH_FOLDER)
    entities = [e for e in entities if tg.entity_kind(e) != "bot"]
    active_ids = [e.id for e in entities]
    for e in entities:
        db.upsert_chat(
            chat_id=e.id,
            kind=tg.entity_kind(e),
            title=tg.entity_title(e),
            username=getattr(e, "username", None),
        )
    db.deactivate_chats_except(active_ids)
    return entities


async def fetch_chat(client: TelegramClient, entity) -> int:
    """Fetch new messages from one chat since last_msg_id. Returns count stored."""
    last_id = db.get_last_msg_id(entity.id)
    rows = []
    max_seen = last_id
    try:
        async for m in client.iter_messages(entity, min_id=last_id, limit=config.PER_CHAT_FETCH_LIMIT):
            if m.id <= last_id:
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
                "date": m.date.astimezone(timezone.utc).isoformat() if m.date else db.now_iso(),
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
        log.warning("fetch_chat error for %s (%s): %s", tg.entity_title(entity), entity.id, err)
        return 0

    db.insert_messages(rows)
    if max_seen > last_id:
        db.set_last_msg_id(entity.id, max_seen)
    return len(rows)


async def ensure_connected(client: TelegramClient) -> None:
    """Telethon may stop reconnecting after a bad network window — bring it back before each cycle."""
    if not client.is_connected():
        log.warning("Telethon disconnected — reconnecting")
        await client.connect()


async def run_cycle(client: TelegramClient) -> tuple[int, int]:
    """Run one fetch cycle. Returns (chat_count, total_new_messages)."""
    await ensure_connected(client)
    entities = await sync_active_chats(client)
    total = 0
    for e in entities:
        n = await fetch_chat(client, e)
        total += n
    log.info("Fetch cycle done: %d chats, %d new messages", len(entities), total)
    return len(entities), total
