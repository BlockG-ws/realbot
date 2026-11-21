import re
from collections import deque

from aiogram import Bot, F, Router, html
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.filters.command import CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import config

router = Router(name="hxp")
USERNAME = re.compile(r"[A-Za-z0-9_]{1,32}")
USAGE = "用法：/hxp@用户名、/hxp @用户名，或回复对方的消息发送 /hxp。"

# Polling handles updates concurrently; keep recent decisions for queued callbacks.
_resolving: set[tuple[int, int]] = set()
_resolved: deque[tuple[int, int]] = deque(maxlen=1024)


class HxpDecision(CallbackData, prefix="hxp"):
    target: str
    accept: bool


@router.message(F.text, Command("hxp", ignore_mention=True))
async def handle_hxp(message: Message, command: CommandObject, bot: Bot) -> None:
    if not config.is_global_feature_enabled("hxp"):
        return
    if message.chat.type not in ("group", "supergroup"):
        await message.reply("请在群里发起换新篇请求。")
        return

    sender = message.from_user
    if sender is None or message.sender_chat is not None:
        await message.reply("请用个人账号发起换新篇请求。")
        return

    suffix = (command.mention or "").lower()
    args = (command.args or "").strip()
    bot_username = ((await bot.me()).username or "").lower() if suffix or args else ""
    username = suffix if suffix != bot_username else ""
    if args:
        if username or not args.startswith("@") or not USERNAME.fullmatch(args[1:]):
            await message.reply(USAGE)
            return
        username = args[1:].lower()
    if username and not USERNAME.fullmatch(username):
        await message.reply(USAGE)
        return

    reply = message.reply_to_message
    recipient = reply.from_user if reply and reply.sender_chat is None else None
    if recipient and username and (recipient.username or "").lower() != username:
        recipient = None

    if recipient:
        if recipient.is_bot:
            await message.reply("不能对 Bot 发起换新篇请求。")
            return
        target = str(recipient.id)
        recipient_label = html.link(html.quote(recipient.full_name), f"tg://user?id={recipient.id}")
    elif username:
        if username == bot_username:
            await message.reply("不能对 Bot 发起换新篇请求。")
            return
        target = recipient_label = f"@{username}"
    else:
        await message.reply(USAGE)
        return

    sender_label = html.link(html.quote(sender.full_name), f"tg://user?id={sender.id}")
    keyboard = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="同意", callback_data=HxpDecision(target=target, accept=True).pack()
        ),
        InlineKeyboardButton(
            text="拒绝", callback_data=HxpDecision(target=target, accept=False).pack()
        ),
    ]])
    await message.reply(
        f"{sender_label} 向 {recipient_label} 发起了换新篇请求。",
        parse_mode="HTML",
        reply_markup=keyboard,
    )


@router.callback_query(HxpDecision.filter())
async def handle_hxp_decision(query: CallbackQuery, callback_data: HxpDecision) -> None:
    message = query.message
    if not isinstance(message, Message) or not message.text:
        await query.answer("这条换新篇请求已不可用。")
        return

    key = (message.chat.id, message.message_id)
    if key in _resolving or key in _resolved or not message.reply_markup:
        await query.answer("这条换新篇请求已处理或正在处理。")
        return
    if not any(
        button.callback_data == query.data
        for row in message.reply_markup.inline_keyboard
        for button in row
    ):
        await query.answer("这条换新篇请求已不可用。")
        return

    user = query.from_user
    targets = {str(user.id)}
    if user.username:
        targets.add(f"@{user.username.lower()}")
    if callback_data.target not in targets:
        await query.answer("只有收到请求的人才能选择同意或拒绝。")
        return

    _resolving.add(key)
    try:
        if callback_data.accept:
            requester_entity = next(
                (
                    entity
                    for entity in message.entities or []
                    if entity.offset == 0
                    and (
                        entity.type == "text_mention"
                        or (
                            entity.type == "text_link"
                            and entity.url
                            and entity.url.startswith("tg://user?id=")
                        )
                    )
                ),
                None,
            )
            if requester_entity:
                encoded_text = message.text.encode("utf-16-le")
                start = requester_entity.offset * 2
                end = start + requester_entity.length * 2
                requester_name = encoded_text[start:end].decode("utf-16-le")
            elif message.reply_to_message and message.reply_to_message.from_user:
                requester_name = message.reply_to_message.from_user.full_name
            else:
                await query.answer("无法读取发起人的名称，请重新发起换新篇请求。")
                return
            status = f"换新篇成功，新的{requester_name}已产生。"
        else:
            status = "根本就没有这样的操作！你不许换新篇！！！"
        await message.edit_text(
            f"{message.text}\n\n{status}",
            entities=message.entities,
            parse_mode=None,
            reply_markup=None,
        )
        _resolved.append(key)
        await query.answer(status)
    finally:
        _resolving.discard(key)
