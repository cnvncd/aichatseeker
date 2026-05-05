"""One-shot period summary from messages already in DB (no Telethon needed)."""
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import config, db, summarizer

log = logging.getLogger(__name__)


PERIOD_SYSTEM = """Ты помощник арбитражника трафика (FB Ads / TikTok Ads).
Ниже — сообщения за указанный период из арбитражных Telegram-чатов и каналов пользователя.

Задача: сделать ОДНУ плотную практичную сводку за весь период. Отсекай шум и дубли,
объединяй похожие события (одна бан-волна — один пункт). Упорядочи по важности.

Фокус:
- Баны аккаунтов / БМ / кабинетов / страниц (волны, паттерны, причины)
- Апдейты FB Ads и TikTok Ads (политики, алгоритмы, модерация)
- Рабочие связки, подходы, крео, ГЕО, вертикали
- Антифрод, клоака, трекеры (Keitaro, Binom)
- Платёжки, антики (Dolphin, AdsPower), прокси, SIM, домены
- Офферы (новые, условия, выплаты, shave/холд)
- Важные анонсы, ивенты, переход людей, кейсы с цифрами

ВАЖНО: Форматирование под Telegram HTML parse_mode. НЕ используй Markdown (никаких ##, **, __).
Используй ТОЛЬКО эти HTML-теги: <b>жирный</b>, <i>курсив</i>, <code>код</code>, <a href="url">ссылка</a>.
Не вкладывай теги. Для заголовков — <b>...</b> с эмодзи.

Формат:

<b>🗓 Период</b>
(одна строка)

<b>🔥 Главное за период</b>
5-10 самых важных тезисов

<b>🚫 Баны и антифрод</b>

<b>📢 Апдейты FB / TikTok</b>

<b>💡 Связки, крео, подходы</b>

<b>💰 Офферы и партнёрки</b>

<b>🔧 Инструменты (антики / прокси / клоака / трекеры)</b>

<b>📎 Прочее</b>

В скобках указывай дату (MM-DD) и источник. Ссылки t.me оставляй как есть (НЕ оборачивай в <a>).
Пиши на русском, кратко, не выдумывай. Пустые разделы пропускай.
"""

MIN_TEXT_LEN_FOR_GROUP = 40


def _fmt(m) -> str:
    date = (m["date"] or "")[5:16].replace("T", " ")
    chat = m["chat_title"] or "?"
    text = (m["text"] or "").strip().replace("\n", " ")
    if len(text) > 500:
        text = text[:500] + "…"
    link = m["link"] or ""
    line = f"[{date}] {chat}: {text}"
    if link:
        line += f" {link}"
    return line


def _filter(rows) -> list:
    out = []
    for m in rows:
        kind = m["chat_kind"]
        text = (m["text"] or "").strip()
        if kind == "channel":
            if not text and not m["has_media"]:
                continue
            out.append(m)
        else:
            if len(text) < MIN_TEXT_LEN_FOR_GROUP:
                continue
            out.append(m)
    return out


async def build_period_summary(since_date: str, until_date: str | None = None):
    """Returns (summary_text, chat_count, msgs_after_filter, msgs_raw, period_label)."""
    tz = ZoneInfo(config.TZ)
    since_local = datetime.strptime(since_date, "%Y-%m-%d").replace(tzinfo=tz)
    until_local = (
        datetime.strptime(until_date, "%Y-%m-%d").replace(tzinfo=tz)
        if until_date
        else datetime.now(tz)
    )

    rows_all = db.messages_in_range(
        since_local.astimezone(timezone.utc).isoformat(),
        until_local.astimezone(timezone.utc).isoformat(),
    )
    rows = _filter(rows_all)
    chats = {m["chat_id"] for m in rows}
    log.info("period %s: raw=%d filtered=%d chats=%d", since_date, len(rows_all), len(rows), len(chats))

    if not rows:
        return None, 0, 0, len(rows_all), f"{since_date} → {until_local.date().isoformat()}"

    rows.sort(key=lambda m: (m["chat_title"] or "", m["date"]))
    body = "\n".join(_fmt(m) for m in rows)
    period_label = f"{since_date} → {until_local.date().isoformat()} ({config.TZ})"
    header = f"ПЕРИОД: {period_label}\nЧАТОВ: {len(chats)}  СООБЩЕНИЙ: {len(rows)}\n\n"
    prompt = summarizer._truncate(header + body, summarizer.MAX_PROMPT_CHARS)
    log.info("calling OmniRoute, prompt=%d chars", len(prompt))
    summary = await summarizer._chat_completion(PERIOD_SYSTEM, prompt, max_tokens=6000)
    log.info("got summary %d chars", len(summary))

    db.save_summary(
        for_date=f"period_{since_date}_{until_local.date().isoformat()}",
        chat_count=len(chats),
        message_count=len(rows),
        summary_text=summary,
        model=config.OMNIROUTE_MODEL,
    )
    return summary, len(chats), len(rows), len(rows_all), period_label
