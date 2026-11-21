import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import Update, User

from core.hxp import HxpDecision, router
from config import config


class TestHxp(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot = Bot("123456:fake_test_token")
        self.addAsyncCleanup(self.bot.session.close)
        self.dp = Dispatcher()
        self.dp.include_router(router)
        self.addCleanup(setattr, router, "_parent_router", None)
        self.api = self.enterContext(patch.object(Bot, "__call__", new_callable=AsyncMock))
        self.enterContext(patch.object(config, "is_global_feature_enabled", return_value=True))
        self.enterContext(patch.object(self.bot, "me", AsyncMock(return_value=User(
            id=123456, is_bot=True, first_name="Bot", username="TestBot"
        ))))
        self.chat = {"id": -1001, "type": "supergroup"}
        self.sender = {"id": 1, "is_bot": False, "first_name": "<Alice>", "username": "Alice"}
        self.recipient = {"id": 2, "is_bot": False, "first_name": "Bob"}

    def message(self, message_id, text, user, **kwargs):
        return {
            "message_id": message_id, "date": 1, "chat": self.chat,
            "text": text, "from": user, **kwargs,
        }

    async def send_command(self, text, **kwargs):
        message = self.message(1, text, self.sender, **kwargs)
        await self.dp.feed_update(self.bot, Update.model_validate({"update_id": 1, "message": message}))
        (call,) = self.api.await_args_list
        self.api.reset_mock()
        sent = call.args[0]
        self.assertIsInstance(sent, SendMessage)
        return sent

    async def press(self, message_id, sent, user, column, *, data=None, entities=None, **message_fields):
        keyboard = sent.reply_markup
        await self.dp.feed_update(self.bot, Update.model_validate({
            "update_id": message_id,
            "callback_query": {
                "id": str(message_id), "from": user, "chat_instance": "group",
                "data": data or keyboard.inline_keyboard[0][column].callback_data,
                "message": self.message(
                    message_id, "<Alice> 向 Bob 发起了换新篇请求。",
                    {"id": self.bot.id, "is_bot": True, "first_name": "Bot"},
                    reply_markup=keyboard.model_dump(),
                    entities=entities if entities is not None else [{
                        "type": "text_link", "offset": 0, "length": 7,
                        "url": "tg://user?id=1",
                    }],
                    **message_fields,
                ),
            },
        }))

    async def test_disabled_feature_ignores_request(self):
        with patch.object(config, "is_global_feature_enabled", return_value=False):
            await self.dp.feed_update(self.bot, Update.model_validate({
                "update_id": 100,
                "message": self.message(1, "/hxp@bob", self.sender),
            }))
        self.assertEqual(self.api.await_count, 0)

    async def test_username_forms(self):
        for command in ("/hxp@BoB", "/hxp @BoB", "/hxp@TestBot @BoB"):
            with self.subTest(command=command):
                sent = await self.send_command(command)
                self.assertIn("@bob", sent.text)
                self.assertIn("&lt;Alice&gt;", sent.text)
                buttons = sent.reply_markup.inline_keyboard[0]
                self.assertEqual([button.text for button in buttons], ["同意", "拒绝"])
                self.assertEqual(HxpDecision.unpack(buttons[0].callback_data).target, "@bob")

    async def test_self_request_is_allowed(self):
        sent = await self.send_command("/hxp@Alice")
        self.assertIn("@alice", sent.text)
        buttons = sent.reply_markup.inline_keyboard[0]
        self.assertEqual(HxpDecision.unpack(buttons[0].callback_data).target, "@alice")

        sent = await self.send_command(
            "/hxp@TestBot", reply_to_message=self.message(2, "我", self.sender)
        )
        self.assertIn('href="tg://user?id=1"', sent.text)
        await self.press(50, sent, self.sender, 0)
        edit = self.api.await_args_list[0].args[0]
        self.assertIsInstance(edit, EditMessageText)
        self.assertTrue(edit.text.endswith("换新篇成功，新的<Alice>已产生。"))

    async def test_bot_cannot_be_targeted(self):
        bot_user = {"id": self.bot.id, "is_bot": True, "first_name": "Bot", "username": "TestBot"}
        sent = await self.send_command(
            "/hxp@TestBot", reply_to_message=self.message(2, "你好", bot_user)
        )
        self.assertIn("不能对 Bot", sent.text)
        self.assertIsNone(sent.reply_markup)

    async def test_untargeted_command_shows_usage(self):
        sent = await self.send_command("/hxp")
        self.assertIn("用法", sent.text)
        self.assertIsNone(sent.reply_markup)

    async def test_only_named_user_can_accept(self):
        sent = await self.send_command("/hxp@BoB")
        await self.press(10, sent, self.sender, 0)
        (denied,) = [call.args[0] for call in self.api.await_args_list]
        self.assertIsInstance(denied, AnswerCallbackQuery)
        self.assertIn("只有收到请求的人", denied.text)
        self.api.reset_mock()

        await self.press(10, sent, {**self.recipient, "username": "BOB"}, 0)
        edit, answer = [call.args[0] for call in self.api.await_args_list]
        self.assertIsInstance(edit, EditMessageText)
        self.assertTrue(edit.text.endswith("换新篇成功，新的<Alice>已产生。"))
        self.assertIsNone(edit.reply_markup)
        self.assertIsInstance(answer, AnswerCallbackQuery)

        self.api.reset_mock()
        await self.press(10, sent, {**self.recipient, "username": "BOB"}, 1)
        (already_processed,) = [call.args[0] for call in self.api.await_args_list]
        self.assertIn("已处理", already_processed.text)

    async def test_reply_target_can_reject_without_username(self):
        sent = await self.send_command(
            "/hxp@TestBot", reply_to_message=self.message(2, "你好", self.recipient)
        )
        self.assertIn('href="tg://user?id=2"', sent.text)
        await self.press(20, sent, self.recipient, 1)
        edit = self.api.await_args_list[0].args[0]
        self.assertIsInstance(edit, EditMessageText)
        self.assertTrue(edit.text.endswith("根本就没有这样的操作！你不许换新篇！！！"))

    async def test_fabricated_button_payload_is_not_accepted(self):
        sent = await self.send_command("/hxp@bob")
        await self.press(30, sent, self.sender, 0, data=HxpDecision(target="1", accept=True).pack())
        (answer,) = [call.args[0] for call in self.api.await_args_list]
        self.assertIsInstance(answer, AnswerCallbackQuery)
        self.assertIn("不可用", answer.text)

    async def test_accept_reads_telegram_text_mention(self):
        sent = await self.send_command("/hxp@bob")
        await self.press(
            60, sent, {**self.recipient, "username": "bob"}, 0,
            entities=[{
                "type": "text_mention", "offset": 0, "length": 7,
                "user": self.sender,
            }],
        )
        edit, answer = [call.args[0] for call in self.api.await_args_list]
        self.assertTrue(edit.text.endswith("换新篇成功，新的<Alice>已产生。"))
        self.assertIsNone(edit.parse_mode)
        self.assertEqual(answer.text, "换新篇成功，新的<Alice>已产生。")

    async def test_missing_entity_uses_original_request_sender(self):
        sent = await self.send_command("/hxp@bob")
        await self.press(
            61, sent, {**self.recipient, "username": "bob"}, 0,
            entities=[], reply_to_message=self.message(1, "/hxp@bob", self.sender),
        )
        edit = self.api.await_args_list[0].args[0]
        self.assertTrue(edit.text.endswith("换新篇成功，新的<Alice>已产生。"))

    async def test_missing_requester_does_not_invent_a_name(self):
        sent = await self.send_command("/hxp@bob")
        await self.press(62, sent, {**self.recipient, "username": "bob"}, 0, entities=[])
        (answer,) = [call.args[0] for call in self.api.await_args_list]
        self.assertIsInstance(answer, AnswerCallbackQuery)
        self.assertIn("无法读取发起人的名称", answer.text)

    async def test_concurrent_buttons_only_edit_once(self):
        sent = await self.send_command("/hxp@bob")
        recipient = {**self.recipient, "username": "bob"}
        editing = asyncio.Event()
        release = asyncio.Event()

        async def call_api(method, **kwargs):
            if isinstance(method, EditMessageText):
                editing.set()
                await release.wait()

        self.api.side_effect = call_api
        first = asyncio.create_task(self.press(40, sent, recipient, 0))
        try:
            await asyncio.wait_for(editing.wait(), timeout=2)
            await self.press(40, sent, recipient, 1)
        finally:
            release.set()
            await first
        edits = [call.args[0] for call in self.api.await_args_list if isinstance(call.args[0], EditMessageText)]
        self.assertEqual(len(edits), 1)
        self.assertTrue(edits[0].text.endswith("换新篇成功，新的<Alice>已产生。"))
