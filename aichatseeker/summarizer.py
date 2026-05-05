"""Build daily summary via OmniRoute (OpenAI-compatible)."""
import asyncio
import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from . import config, db

log = logging.getLogger(__name__)


SYSTEM_PROMPT = """Ты помощник арбитражника трафика (Facebook Ads и TikTok Ads).
Ниже — сообщения за указанный период из арбитражных Telegram-чатов и каналов пользователя.

Твоя задача: сделать практичную, плотную сводку. Фокус на том, что реально может повлиять на работу:
- Баны аккаунтов, БМ, кабинетов, страниц, приложений (массовые волны, новые паттерны, причины)
- Апдейты политик и алгоритмов Facebook Ads и TikTok Ads
- Новые рабочие связки, подходы, крео, ГЕО, вертикали (gambling, betting, nutra, dating, crypto, pwa, ecom)
- Проблемы с антифродом, клоакой, трекерами (Keitaro, Binom и т.п.)
- Платёжки, антики (Dolphin, Indigo, AdsPower, GoLogin), прокси, SIM-карты, домены
- Офферы: новые, изменения условий, проблемы с выплатами, shave/холд
- Важные анонсы владельцев каналов/команд, ивенты, конференции

Правила:
- Пиши на русском.
- Опирайся ТОЛЬКО на приведённые сообщения, не выдумывай.
- Каждый пункт — кратко, по существу, максимум 1-2 предложения.
- После каждого пункта в скобках указывай источник — название канала/чата. Если есть ссылка на сообщение — добавляй её.
- Если в категории ничего нет — пропусти её целиком, не пиши "нет данных".
- НЕ пиши "тихий день" или "важных событий не замечено". Если в сообщениях есть хоть что-то — обсуждения связок, оффера, кейсы с цифрами, вакансии с интересными цифрами, анонсы, ссоры, новости инструментов, скидки, турниры, конференции, инсайды, мемы про шторм FB — всё это выжимай и клади в сводку. Даже если "мелочи" — читатель хочет знать чем жила сфера за сутки.
- В <b>🔥 Главное</b> клади топ-5 самых интересных вещей дня, даже если день нешумный. Минимум 3 пункта.
- Если за день реально был поток объявлений о вакансиях — сведи их в ОДИН пункт с примерами (кто ищет, какие вертикали, примерные чеки), а не перечисляй каждую.

ВАЖНО: Форматирование под Telegram HTML parse_mode. НЕ используй Markdown (никаких ##, **, __, *, _).
Используй ТОЛЬКО эти HTML-теги: <b>жирный</b>, <i>курсив</i>, <code>код</code>, <a href="url">ссылка</a>.
Не вкладывай одни теги в другие. Не используй никакие другие теги.
Для заголовков разделов — только <b>...</b> с эмодзи, каждый на новой строке.
Между пунктами и разделами — пустые строки.

Формат ответа (используй ИМЕННО эти заголовки как жирные строки):

<b>🔥 Главное</b>
(3-5 ключевых тезисов — самое важное за период, каждый с новой строки)

<b>🚫 Баны и антифрод</b>

<b>📢 Апдейты FB / TikTok</b>

<b>💡 Связки и крео</b>

<b>💰 Офферы и партнёрки</b>

<b>🔧 Инструменты (антики / прокси / клоака / трекеры)</b>

<b>📎 Прочее</b>
"""


RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_BACKOFFS = (10, 30, 60)  # seconds; tries = len + 1


def _parse_retry_after(resp: httpx.Response) -> float | None:
    h = resp.headers.get("Retry-After")
    if h:
        try:
            return float(h)
        except ValueError:
            pass
    # OmniRoute encodes upstream hint as "(reset after Ns)" in the JSON body
    try:
        msg = resp.json().get("error", {}).get("message", "")
    except Exception:
        return None
    m = re.search(r"reset after (\d+)s", msg)
    return float(m.group(1)) if m else None


async def _chat_completion(system: str, user: str, max_tokens: int = 4000, temperature: float = 0.3) -> str:
    url = config.OMNIROUTE_BASE_URL.rstrip("/") + "/chat/completions"
    payload = {
        "model": config.OMNIROUTE_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    headers = {"Authorization": f"Bearer {config.OMNIROUTE_API_KEY}"}
    async with httpx.AsyncClient(timeout=180.0) as cli:
        for attempt, backoff in enumerate((*RETRY_BACKOFFS, None)):
            r = await cli.post(url, headers=headers, json=payload)
            if r.status_code not in RETRY_STATUS or backoff is None:
                r.raise_for_status()
                break
            wait = _parse_retry_after(r) or backoff
            log.warning(
                "OmniRoute %d — retry %d/%d in %.0fs",
                r.status_code, attempt + 1, len(RETRY_BACKOFFS), wait,
            )
            await asyncio.sleep(wait)
        data = r.json()
    return data["choices"][0]["message"]["content"].strip()


def _fmt_message(m) -> str:
    parts = []
    dt = m["date"]
    sender = m["sender_name"] or "?"
    un = f" @{m['sender_username']}" if m["sender_username"] else ""
    parts.append(f"[{dt[:16].replace('T',' ')}] {sender}{un}:")
    text = (m["text"] or "").strip()
    if text:
        parts.append(text)
    if m["has_media"] and not text:
        parts.append(f"<{m['media_type'] or 'media'}>")
    if m["link"]:
        parts.append(m["link"])
    return " ".join(parts)


def _build_prompt(messages: list, tz_name: str, period_label: str) -> str:
    by_chat: dict[int, list] = {}
    titles: dict[int, str] = {}
    for m in messages:
        by_chat.setdefault(m["chat_id"], []).append(m)
        titles[m["chat_id"]] = m["chat_title"]

    lines = [f"ПЕРИОД: {period_label} ({tz_name})", f"ВСЕГО СООБЩЕНИЙ: {len(messages)}", ""]
    for chat_id, msgs in by_chat.items():
        lines.append(f"=== {titles[chat_id]} ({len(msgs)} сообщ.) ===")
        for m in msgs:
            lines.append(_fmt_message(m))
        lines.append("")
    return "\n".join(lines)


def _truncate(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    head = text[: max_chars // 2]
    tail = text[-max_chars // 2 :]
    return f"{head}\n\n...[обрезано {len(text) - max_chars} символов]...\n\n{tail}"


MAX_PROMPT_CHARS = 350_000  # ~100k tokens


async def summarize_messages(messages: list, period_label: str) -> str:
    if not messages:
        return f"_За {period_label} сообщений нет._"

    user_text = _build_prompt(messages, config.TZ, period_label)
    user_text = _truncate(user_text, MAX_PROMPT_CHARS)
    return await _chat_completion(SYSTEM_PROMPT, user_text)


DAY_START_HOUR = 6  # окно сводки: 06:00 → 06:00 следующего дня (локальное время TZ)


def day_range_utc(tz_name: str, day_offset: int = -1) -> tuple[str, str, str]:
    """Returns (since_utc_iso, until_utc_iso, label_yyyy_mm_dd) for a day window
    starting at DAY_START_HOUR local time. day_offset=-1 = previous day (vs. current window)."""
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    target = (now_local + timedelta(days=day_offset)).date()
    since_local = datetime.combine(target, datetime.min.time(), tzinfo=tz).replace(hour=DAY_START_HOUR)
    until_local = since_local + timedelta(days=1)
    return (
        since_local.astimezone(ZoneInfo("UTC")).isoformat(),
        until_local.astimezone(ZoneInfo("UTC")).isoformat(),
        target.isoformat(),
    )


def last_hours_range_utc(hours: int) -> tuple[str, str, str]:
    tz = ZoneInfo("UTC")
    until = datetime.now(tz)
    since = until - timedelta(hours=hours)
    return since.isoformat(), until.isoformat(), f"last {hours}h"


async def build_daily_summary(day_offset: int = -1) -> tuple[str, str, int, int]:
    """Summarize a full local day. day_offset=-1 = yesterday.
    Returns (summary_text, for_date, chat_count, message_count)."""
    since, until, for_date = day_range_utc(config.TZ, day_offset)
    msgs = db.messages_in_range(since, until)
    chat_count = len({m["chat_id"] for m in msgs})
    label = f"{for_date} ({DAY_START_HOUR:02d}:00 → next day {DAY_START_HOUR:02d}:00, {config.TZ})"
    summary = await summarize_messages(msgs, label)
    db.save_summary(for_date, chat_count, len(msgs), summary, config.OMNIROUTE_MODEL)
    return summary, for_date, chat_count, len(msgs)


async def build_last_hours_summary(hours: int) -> tuple[str, int, int]:
    since, until, label = last_hours_range_utc(hours)
    msgs = db.messages_in_range(since, until)
    chat_count = len({m["chat_id"] for m in msgs})
    summary = await summarize_messages(msgs, label)
    return summary, chat_count, len(msgs)
