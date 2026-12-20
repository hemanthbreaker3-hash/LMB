from ..helper.ext_utils.bot_utils import sync_to_async, new_task
from ..helper.ext_utils.links_utils import is_gdrive_link
from ..helper.mirror_leech_utils.gdrive_utils.delete import GoogleDriveDelete
from ..helper.telegram_helper.message_utils import auto_delete_message, send_message


@new_task
async def delete_file(_, message):
    args = (message.text or message.caption or "").split()
    user = message.from_user or message.sender_chat
    if not user:
        return
    if len(args) > 1:
        link = args[1]
    elif reply_to := message.reply_to_message:
        raw_reply = (reply_to.text or reply_to.caption or "").strip()
        link = raw_reply.split(maxsplit=1)[0].strip() if raw_reply else ""
    else:
        link = ""
    if is_gdrive_link(link):
        msg = await sync_to_async(GoogleDriveDelete().deletefile, link, user.id)
        msg = f"<blockquote>{msg}</blockquote>"
    else:
        msg = (
            "<blockquote>Send Google Drive link along with command or reply to a message containing the link.</blockquote>"
        )
    reply_message = await send_message(message, msg)
    await auto_delete_message(message, reply_message)
