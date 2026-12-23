from aiogram import BaseMiddleware
from aiogram.types import Message
from typing import Callable, Dict, Any, Awaitable

from adapters.db.stats import update_group_stats, update_user_stats
from config import config


class MessageStatsMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Message, Dict[str, Any]], Awaitable[Any]],
        event: Message,
        data: Dict[str, Any]
    ) -> Any:
        # 只统计群组消息
        if not await config.is_feature_enabled('stats', event.chat.id):
            return await handler(event, data)
        if event.chat.type in ['group', 'supergroup']:
            chat_id = event.chat.id
            user_id = event.from_user.id if event.from_user else 0

            username = event.from_user.username if event.from_user else None
            name = 'Unknown'
            if event.sender_chat:
                if event.sender_chat.type in ['group','supergroup']:
                    # 如果是频道/群组匿名管理员消息，使用频道名称
                    name = f"{event.sender_chat.title} [admin]"
                # 如果是频道/群组匿名管理员消息，使用频道名称
                name = f"{event.sender_chat.title} [channel]"
            elif event.from_user:
                name = event.from_user.full_name

            # 更新统计
            await update_group_stats(chat_id, user_id)
            # 更新活跃用户统计
            await update_user_stats(chat_id, user_id, username, name, attr=None)

            # 羡慕、我菜统计
            if event.text and any(keyword in event.text for keyword in ['xm','xmsl','羡慕','羡慕死了']):
                await update_user_stats(chat_id, user_id, username, name, attr='xm_count')

            if event.sticker and event.sticker.file_unique_id in ['AQADhhcAAs1rgFVy']:
                await update_user_stats(chat_id, user_id, username, name, attr='xm_count')

            if event.text and '我菜' in event.text:
                await update_user_stats(chat_id, user_id, username, name, attr='wocai_count')
            if event.sticker and event.sticker.file_unique_id in ['AQAD6AUAAgGeUVZy']:
                await update_user_stats(chat_id, user_id, username, name, attr='wocai_count')

        return await handler(event, data)

