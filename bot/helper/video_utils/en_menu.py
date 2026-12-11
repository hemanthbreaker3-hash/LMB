"""Interactive multi-select quality menu for the -en encode flag."""
from asyncio import Event, wait_for
from pyrogram.filters import regex, user
from pyrogram.handlers import CallbackQueryHandler

from bot.helper.telegram_helper.button_build import ButtonMaker
from bot.helper.telegram_helper.message_utils import delete_message, send_message

# 12 quality presets (>= 10 required), ordered from 360p to 4K (2160p)
# Each entry: (key, button_label, codec, height, crf, preset)
EN_QUALITIES = [
    ("360px264", "360p x264", "libx264", 360, "25", "faster"),
    ("360px265", "360p x265", "libx265", 360, "27", "faster"),
    ("480px264", "480p x264", "libx264", 480, "24", "faster"),
    ("480px265", "480p x265", "libx265", 480, "26", "faster"),
    ("720px264", "720p x264", "libx264", 720, "23", "faster"),
    ("720px265", "720p x265", "libx265", 720, "25", "faster"),
    ("1080px264", "1080p x264", "libx264", 1080, "22", "faster"),
    ("1080px265", "1080p x265", "libx265", 1080, "24", "faster"),
    ("1440px264", "1440p x264", "libx264", 1440, "21", "faster"),
    ("1440px265", "1440p x265", "libx265", 1440, "23", "faster"),
    ("2160px264", "2160p (4K) x264", "libx264", 2160, "20", "faster"),
    ("2160px265", "2160p (4K) x265", "libx265", 2160, "22", "faster"),
]

EN_QUALITY_MAP = {
    key: {
        "key": key,
        "label": label,
        "codec": codec,
        "height": height,
        "crf": crf,
        "preset": preset,
    }
    for key, label, codec, height, crf, preset in EN_QUALITIES
}


async def choose_en_qualities(client, message, user_id, timeout=900, target_size=0):
    """Show interactive multi-select encode quality menu before download and return selected list or None."""
    event = Event()
    state = {"selected": [], "done": False, "cancel": False, "reply": None}

    def _ordered_selected():
        sel = set(state["selected"])
        return [key for key, *_ in EN_QUALITIES if key in sel]

    def _render_text():
        sel = _ordered_selected()
        if sel:
            sel_str = ", ".join(f"<code>{k}</code>" for k in sel)
        else:
            sel_str = "<i>None selected yet</i>"
        size_line = ""
        if target_size and int(target_size) > 0:
            from bot.helper.ext_utils.status_utils import get_readable_file_size
            size_line = f"<b>Target Output Size:</b> <code>{get_readable_file_size(int(target_size))}</code> per quality\n"
        return (
            "<b>🎞️ LMB · Encode Quality Selector</b>\n\n"
            f"<blockquote>{size_line}<b>Selected ({len(sel)}):</b> {sel_str}\n\n"
            "Tap one or more qualities (single or multiple), then press <b>✅ Done</b>.\n"
            "All selected qualities will be encoded after download and uploaded.</blockquote>"
        )

    def _build_markup():
        buttons = ButtonMaker()
        sel_set = set(state["selected"])
        for key, label, *_ in EN_QUALITIES:
            mark = "✅ " if key in sel_set else ""
            buttons.data_button(f"{mark}{key}", f"enmenu toggle {key}")
        buttons.data_button("All x264", "enmenu group x264", "header")
        buttons.data_button("All x265", "enmenu group x265", "header")
        buttons.data_button("Clear", "enmenu clear", "header")
        buttons.data_button("❌ Cancel", "enmenu cancel", "footer")
        buttons.data_button(f"✅ Done ({len(state['selected'])})", "enmenu done", "footer")
        return buttons.build_menu(2)

    async def callback(_, query):
        data = (query.data or "").split()
        if len(data) < 2:
            await query.answer()
            return
        action = data[1]
        if action == "toggle" and len(data) >= 3:
            q_key = data[2]
            if q_key in EN_QUALITY_MAP:
                if q_key in state["selected"]:
                    state["selected"].remove(q_key)
                else:
                    state["selected"].append(q_key)
                try:
                    await state["reply"].edit_text(_render_text(), reply_markup=_build_markup())
                except Exception:
                    pass
                await query.answer(f"{'Selected' if q_key in state['selected'] else 'Removed'} {q_key}")
                return
        elif action == "group" and len(data) >= 3:
            grp = data[2]
            group_keys = [k for k, *_ in EN_QUALITIES if k.endswith(grp)]
            if all(k in state["selected"] for k in group_keys):
                state["selected"] = [k for k in state["selected"] if k not in group_keys]
            else:
                for k in group_keys:
                    if k not in state["selected"]:
                        state["selected"].append(k)
            try:
                await state["reply"].edit_text(_render_text(), reply_markup=_build_markup())
            except Exception:
                pass
            await query.answer(f"Toggled {grp} presets")
            return
        elif action == "clear":
            state["selected"].clear()
            try:
                await state["reply"].edit_text(_render_text(), reply_markup=_build_markup())
            except Exception:
                pass
            await query.answer("Cleared selection")
            return
        elif action == "done":
            if not state["selected"]:
                await query.answer("Select at least 1 quality first!", show_alert=True)
                return
            state["done"] = True
            event.set()
            await query.answer("Confirmed! Starting download...")
            return
        elif action == "cancel":
            state["cancel"] = True
            event.set()
            await query.answer("Cancelled")
            return
        await query.answer()

    handler = client.add_handler(
        CallbackQueryHandler(callback, filters=regex(r"^enmenu") & user(user_id)),
        group=-9,
    )
    try:
        state["reply"] = await send_message(
            message,
            _render_text(),
            _build_markup(),
            block=False,
        )
        try:
            await wait_for(event.wait(), timeout=timeout)
        except TimeoutError:
            state["cancel"] = True
        return None if state["cancel"] else _ordered_selected()
    finally:
        client.remove_handler(*handler)
        if state.get("reply"):
            try:
                await delete_message(state["reply"])
            except Exception:
                pass
