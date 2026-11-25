import logging
import re
from datetime import datetime, timedelta, timezone

from aiogram.exceptions import TelegramAPIError
from aiogram.types import Message

from adapters.db.models import PinExpiration
from adapters.scheduler.core import Scheduler


DURATION_PATTERN = re.compile(r"(?:\d+[wdhms])+", re.IGNORECASE)
DURATION_PART = re.compile(r"(\d+)([wdhms])", re.IGNORECASE)
NOTIFY_OPTIONS = {
    "notify": True,
    "true": True,
    "yes": True,
    "silent": False,
    "false": False,
    "no": False,
}


def parse_pin_args(text: str) -> tuple[timedelta | None, bool, str]:
    parts = text.split(maxsplit=1)
    remainder = parts[1] if len(parts) > 1 else ""
    duration = None
    notify = False

    if remainder:
        token, *rest = remainder.split(maxsplit=1)
        if DURATION_PATTERN.fullmatch(token):
            seconds = 0
            units = {"w": 604800, "d": 86400, "h": 3600, "m": 60, "s": 1}
            for amount, unit in DURATION_PART.findall(token):
                seconds += int(amount) * units[unit.lower()]
            if not 0 < seconds <= 365 * 86400:
                raise ValueError("我不能置顶这么长时间")
            duration = timedelta(seconds=seconds)
            remainder = rest[0] if rest else ""

    if remainder:
        token, *rest = remainder.split(maxsplit=1)
        if token.lower() in NOTIFY_OPTIONS:
            notify = NOTIFY_OPTIONS[token.lower()]
            remainder = rest[0] if rest else ""

    return duration, notify, remainder.strip()


async def expire_pin(bot, chat_id: int, message_id: int) -> None:
    try:
        await bot.unpin_chat_message(chat_id=chat_id, message_id=message_id)
    except TelegramAPIError:
        logging.exception("无法自动取消 chat=%s, message=%s 的置顶", chat_id, message_id)
        schedule_pin(bot, chat_id, message_id, datetime.now(timezone.utc) + timedelta(minutes=5))
    else:
        await PinExpiration.filter(chat_id=chat_id, message_id=message_id).delete()


def schedule_pin(bot, chat_id: int, message_id: int, expires_at: datetime) -> None:
    Scheduler.scheduler.add_job(
        expire_pin,
        trigger="date",
        run_date=expires_at,
        args=[bot, chat_id, message_id],
        id=f"pin_{chat_id}_{message_id}",
        replace_existing=True,
        misfire_grace_time=None,
    )


async def recover_pin_jobs(bot) -> None:
    for pin in await PinExpiration.all():
        schedule_pin(bot, pin.chat_id, pin.message_id, pin.expires_at)

async def handle_stronghold_invite(message: Message) -> None:
    await message.bot.pin_chat_message(
        message.chat.id,
        message.message_id,
        disable_notification=True,
    )

    expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    await PinExpiration.create(
        chat_id=message.chat.id,
        message_id=message.message_id,
        expires_at=expires_at,
    )
    schedule_pin(message.bot, message.chat.id, message.message_id, expires_at)

async def handle_pin_command(message: Message) -> None:
    if not message.chat.type in ["group", "supergroup"]:
        await message.reply("很明显，我没办法在这个地方置顶消息")
    if message.from_user and not message.sender_chat:
        try:
            member = await message.chat.get_member(message.from_user.id)
        except TelegramAPIError:
            await message.reply("因为杜叔叔炸了，我没办法置顶这条消息")
            return
        if member.status not in {"creator", "administrator"}:
            await message.reply("你不是群管理员，没办法置顶消息")
            return
    elif not message.sender_chat or message.sender_chat.id != message.chat.id:
        await message.reply("你不是群管理员，没办法置顶消息")
        return

    try:
        duration, notify, addition = parse_pin_args(message.text or "")
    except ValueError as error:
        await message.reply(str(error))
        return

    source = message.reply_to_message
    if not source and not addition:
        await message.reply("请回复一条消息，或在 /p 后填写要置顶的内容。")
        return

    try:
        if source and not addition:
            pinned_id = source.message_id
        elif source and source.text:
            text = source.text + "\n\n" + addition
            copied = await message.bot.send_message(
                message.chat.id, text, entities=source.entities, parse_mode=None
            )
            pinned_id = copied.message_id
        elif source:
            caption = source.caption or ""
            caption += ("\n\n" if caption else "") + addition
            copied = await source.copy_to(
                message.chat.id,
                caption=caption,
                caption_entities=source.caption_entities,
                parse_mode=None,
            )
            pinned_id = copied.message_id
        else:
            copied = await message.bot.send_message(message.chat.id, addition, parse_mode=None)
            pinned_id = copied.message_id

        await message.bot.pin_chat_message(
            message.chat.id, pinned_id, disable_notification=not notify
        )
        if duration:
            expires_at = datetime.now(timezone.utc) + duration
            await PinExpiration.create(
                chat_id=message.chat.id, message_id=pinned_id, expires_at=expires_at
            )
            schedule_pin(message.bot, message.chat.id, pinned_id, expires_at)
    except TelegramAPIError:
        logging.exception("置顶 %s 的消息失败了", message.chat.id)
        await message.reply("置顶失败，请检查 bot 是否有置顶权限，以及消息是否可复制。")
