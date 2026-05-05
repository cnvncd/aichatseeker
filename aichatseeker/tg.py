"""Telethon wrapper: TRAFF-folder operations + message iteration."""
from telethon import TelegramClient
from telethon.tl.functions.messages import (
    GetDialogFiltersRequest, UpdateDialogFilterRequest,
)
from telethon.tl.types import (
    Channel, Chat, User,
    DialogFilter, DialogFilterChatlist, TextWithEntities,
)

from . import config


def make_client() -> TelegramClient:
    return TelegramClient(config.TG_SESSION, config.TG_API_ID, config.TG_API_HASH)


def _peer_id(p):
    for a in ("user_id", "chat_id", "channel_id"):
        v = getattr(p, a, None)
        if v:
            return v
    return None


def entity_kind(e) -> str:
    if isinstance(e, User):
        return "bot" if e.bot else "user"
    if isinstance(e, Channel):
        return "supergroup" if e.megagroup else "channel"
    if isinstance(e, Chat):
        return "group"
    return "unknown"


def entity_title(e) -> str:
    if isinstance(e, User):
        parts = [p for p in [getattr(e, "first_name", None), getattr(e, "last_name", None)] if p]
        return " ".join(parts) or getattr(e, "username", None) or f"id{e.id}"
    return getattr(e, "title", None) or f"id{e.id}"


def msg_link(chat, msg_id: int) -> str | None:
    un = getattr(chat, "username", None)
    if un:
        return f"https://t.me/{un}/{msg_id}"
    if isinstance(chat, Channel):
        return f"https://t.me/c/{chat.id}/{msg_id}"
    return None


async def get_folder(client: TelegramClient, name: str):
    res = await client(GetDialogFiltersRequest())
    filters = getattr(res, "filters", res)
    for f in filters:
        if not isinstance(f, (DialogFilter, DialogFilterChatlist)):
            continue
        title = getattr(f.title, "text", f.title) if hasattr(f.title, "text") else str(f.title)
        if title == name:
            return f
    return None


async def folder_peer_ids(client: TelegramClient, name: str) -> set[int] | None:
    f = await get_folder(client, name)
    if f is None:
        return None
    ids = set()
    for p in (getattr(f, "include_peers", None) or []) + (getattr(f, "pinned_peers", None) or []):
        pid = _peer_id(p)
        if pid:
            ids.add(pid)
    return ids


async def folder_entities(client: TelegramClient, name: str) -> list:
    ids = await folder_peer_ids(client, name)
    if not ids:
        return []
    entities = []
    async for d in client.iter_dialogs():
        if d.entity.id in ids:
            entities.append(d.entity)
    return entities


async def add_to_folder(client: TelegramClient, name: str, new_entity) -> bool:
    """Add entity to folder. Returns True if added, False if already present."""
    res = await client(GetDialogFiltersRequest())
    filters = getattr(res, "filters", res)
    target: DialogFilter | None = None
    used_ids = set()
    for f in filters:
        if isinstance(f, (DialogFilter, DialogFilterChatlist)):
            used_ids.add(f.id)
            t = getattr(f.title, "text", f.title) if hasattr(f.title, "text") else str(f.title)
            if t == name and isinstance(f, DialogFilter):
                target = f

    new_peer = await client.get_input_entity(new_entity)

    if target is None:
        folder_id = next(i for i in range(2, 256) if i not in used_ids)
        target = DialogFilter(
            id=folder_id,
            title=TextWithEntities(text=name, entities=[]),
            pinned_peers=[],
            include_peers=[new_peer],
            exclude_peers=[],
            contacts=False, non_contacts=False, groups=False,
            broadcasts=False, bots=False,
            exclude_muted=False, exclude_read=False, exclude_archived=False,
        )
        await client(UpdateDialogFilterRequest(id=folder_id, filter=target))
        return True

    existing_ids = {_peer_id(p) for p in (target.include_peers or []) + (target.pinned_peers or [])}
    if new_entity.id in existing_ids:
        return False

    target.include_peers = list(target.include_peers or []) + [new_peer]
    await client(UpdateDialogFilterRequest(id=target.id, filter=target))
    return True


async def remove_from_folder(client: TelegramClient, name: str, entity_id: int) -> bool:
    f = await get_folder(client, name)
    if not isinstance(f, DialogFilter):
        return False
    new_include = [p for p in (f.include_peers or []) if _peer_id(p) != entity_id]
    new_pinned = [p for p in (f.pinned_peers or []) if _peer_id(p) != entity_id]
    if len(new_include) == len(f.include_peers or []) and len(new_pinned) == len(f.pinned_peers or []):
        return False
    f.include_peers = new_include
    f.pinned_peers = new_pinned
    await client(UpdateDialogFilterRequest(id=f.id, filter=f))
    return True
