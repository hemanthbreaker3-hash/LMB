"""Interactive pre-download track extract menu for the -te flag (exact -vt Extract flow)."""
from asyncio import Event, wait_for
from secrets import token_hex

from pyrogram.filters import regex, user
from pyrogram.handlers import CallbackQueryHandler

from bot.helper.telegram_helper.button_build import ButtonMaker
from bot.helper.telegram_helper.message_utils import delete_message, send_message

TE_EXTRACT_OPTIONS = [
    ("audio", "🎵 Audio"),
    ("subs", "💬 Subtitles"),
    ("video", "🎬 Video Only"),
    ("all", "📦 Everything"),
]

TE_EXTRACT_LABELS = {
    "audio": "Audio",
    "subs": "Subtitles",
    "video": "Video Only",
    "all": "Everything",
}

TE_VALID_KINDS = {"audio", "subs", "video", "all"}


async def choose_te_extract_kinds(client, message, user_id, timeout=900):
    """Show the exact -vt Extract selection menu before download and return selected kinds list or None."""
    event = Event()
    token = token_hex(4)
    state = {"selected": [], "done": False, "cancel": False, "reply": None}

    def _ordered_selected():
        sel = set(state["selected"])
        return [k for k, _ in TE_EXTRACT_OPTIONS if k in sel]

    def _render_text():
        sel = _ordered_selected()
        if sel:
            sel_str = ", ".join(TE_EXTRACT_LABELS.get(k, k) for k in sel)
        else:
            sel_str = "<i>None selected yet</i>"
        return (
            "<b>🧩 Track Extract (-te)</b>\n\n"
            f"<blockquote><b>Extract:</b> <b>{sel_str}</b>\n\n"
            "Select what to extract (Audio, Subtitles, Video Only, or Everything), then press <b>✅ Done</b>.</blockquote>"
        )

    def _build_markup():
        buttons = ButtonMaker()
        selected_ek = set(state["selected"])
        for k, lbl in TE_EXTRACT_OPTIONS:
            mark = "✅ " if k in selected_ek else ""
            buttons.data_button(f"{mark}{lbl}", f"temenu {token} kind {k}")
        buttons.data_button("❌ Cancel", f"temenu {token} cancel", "footer")
        buttons.data_button("✅ Done", f"temenu {token} done", "footer")
        return buttons.build_menu(2, f_cols=2)

    async def callback(_, query):
        data = (query.data or "").split()
        if len(data) < 3 or data[1] != token:
            await query.answer()
            return
        action = data[2]
        if action == "kind" and len(data) >= 4:
            kind = data[3]
            if kind in TE_VALID_KINDS:
                if kind == "all":
                    state["selected"] = [] if state["selected"] == ["all"] else ["all"]
                else:
                    if "all" in state["selected"]:
                        state["selected"].remove("all")
                    if kind in state["selected"]:
                        state["selected"].remove(kind)
                    else:
                        state["selected"].append(kind)
                try:
                    await state["reply"].edit_text(_render_text(), reply_markup=_build_markup())
                except Exception:
                    pass
                await query.answer(f"Extract: {', '.join(TE_EXTRACT_LABELS.get(k, k) for k in _ordered_selected()) or 'None'}")
                return
        elif action == "done":
            if not state["selected"]:
                await query.answer("Select at least one extract option first!", show_alert=True)
                return
            state["done"] = True
            event.set()
            await query.answer("Confirmed! Starting task...")
            return
        elif action == "cancel":
            state["cancel"] = True
            event.set()
            await query.answer("Cancelled")
            return
        await query.answer()

    handler = client.add_handler(
        CallbackQueryHandler(callback, filters=regex(rf"^temenu {token}\b") & user(user_id)),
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
