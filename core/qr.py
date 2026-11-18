import cv2
from aiogram.types import BufferedInputFile, Message
import numpy as np
import zxingcpp


def _image_file_id(message: Message) -> str | None:
    if message.photo:
        return message.photo[-1].file_id
    if message.document and (message.document.mime_type or "").startswith("image/"):
        return message.document.file_id
    return None


def _parse_qr(data: bytes) -> str:
    file_bytes = np.frombuffer(data, dtype=np.uint8)
    image = cv2.imdecode(file_bytes, cv2.IMREAD_COLOR)
    if image is None:
        return ""

    content = zxingcpp.read_barcode(
        image, try_rotate=True, try_downscale=True, try_invert=True
    )
    return content.text if content else ""


async def _reply_with_qr(message: Message, image_message: Message) -> None:
    file_id = _image_file_id(image_message)
    if file_id is None:
        return

    info = await message.bot.get_file(file_id)
    data = await message.bot.download_file(info.file_path)
    text = _parse_qr(data.getvalue())
    if not text:
        return

    if len(text) <= 4000:
        await message.reply(f"解码结果：\n{text}", parse_mode=None)
    else:
        await message.reply_document(
            BufferedInputFile(text.encode("utf-8"), f"{file_id}.txt"),
            caption="解码结果过长，已作为文件发送：",
        )


async def parse_qrcode(message: Message) -> None:
    await _reply_with_qr(message, message)


async def parse_qrcode_in_groups(message: Message) -> None:
    replied_msg = message.reply_to_message
    if not replied_msg:
        await message.reply("请回复一条消息")
    elif replied_msg.document and not (replied_msg.document.mime_type or "").startswith("image/"):
        await message.reply("你回复的原始消息似乎不是一张图片，请重试")
    elif _image_file_id(replied_msg) is None:
        await message.reply("我没有在消息中找到图片，请重试")
    else:
        await _reply_with_qr(message, replied_msg)
