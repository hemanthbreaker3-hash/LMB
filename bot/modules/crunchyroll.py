import os
import re
from contextlib import suppress
from html import escape
from secrets import token_urlsafe

from .. import DOWNLOAD_DIR, LOGGER, bot_loop, user_data
from ..core.config_manager import Config
from ..helper.ext_utils.bot_utils import (
    COMMAND_USAGE,
    arg_parser,
    new_task,
    sync_to_async,
    update_user_ldata,
)
from ..helper.ext_utils.db_handler import database
from ..helper.ext_utils.links_utils import is_crunchyroll_link, is_url
from ..helper.listeners.task_listener import TaskListener
from ..helper.mirror_leech_utils.download_utils.crunchyroll_download import (
    CrunchyrollHelper,
    check_crunchyroll_env,
    cr_episodes_of,
    cr_get_object,
    cr_login,
    cr_parse_link,
    cr_read_mpd,
    cr_release_stream,
    cr_request_stream,
    cr_search,
    cr_seasons_of,
    lang_name,
    mpd_h,
    resolve_crunchyroll_cookie_file,
    resolve_crunchyroll_credentials,
)
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.filters import CustomFilters
from ..helper.telegram_helper.message_utils import (
    delete_message,
    edit_message,
    send_message,
)

_CR_SESSIONS = {}


def _parse_ep_range(expr, episodes):
    numbers = sorted(e["episode"] for e in episodes if e.get("episode") is not None)
    top = numbers[-1] if numbers else len(episodes)
    ans = str(expr or "").strip().lower()
    if ans in ("all", "a"):
        wanted = list(range(1, top + 1))
    elif ans in ("latest", "last"):
        wanted = [top] if top else []
    elif "-" in ans:
        left, right = ans.split("-", 1)
        try:
            wanted = list(range(int(left.strip()), int(right.strip()) + 1))
        except ValueError:
            return []
    elif "," in ans:
        wanted = []
        for part in ans.split(","):
            with suppress(ValueError):
                wanted.append(int(part.strip()))
    else:
        try:
            wanted = [int(ans)]
        except ValueError:
            return []

    ep_map = {e.get("episode"): e for e in episodes if e.get("episode") is not None}
    selected = [ep_map[n] for n in wanted if n in ep_map]
    return selected


class Crunchyroll(TaskListener):
    def __init__(
        self,
        client,
        message,
        is_leech=False,
        same_dir=None,
        bulk=None,
        multi_tag=None,
        options="",
    ):
        if same_dir is None:
            same_dir = {}
        if bulk is None:
            bulk = []
        self.message = message
        self.client = client
        self.multi_tag = multi_tag
        self.options = options
        self.same_dir = same_dir
        self.bulk = bulk
        super().__init__()
        self.is_leech = is_leech

    async def new_event(self):
        text = (self.message.text or self.message.caption or "").split("\n")
        input_list = text[0].split(" ")

        args = {
            "-doc": False,
            "-med": False,
            "-s": False,
            "-z": False,
            "-e": False,
            "-j": False,
            "-bh": False,
            "-hl": False,
            "-am": False,
            "-merge": False,
            "-mv": False,
            "-tm": False,
            "-te": False,
            "-trim": "",
            "-nodump": False,
            "-wvd": False,
            "-i": 0,
            "-sp": 0,
            "link": "",
            "-m": "",
            "-sd": "",
            "-meta": "",
            "-n": "",
            "-id": "",
            "-up": "",
            "-ud": "",
            "-rcf": "",
            "-t": "",
            "-ca": "",
            "-cv": "",
            "-ns": "",
            "-tl": "",
            "-ff": set(),
            "-q": "",
            "-dub": "",
            "-sub": "",
            "-sn": "",
            "-ep": "",
            "-etp": "",
        }
        arg_parser(input_list[1:], args)

        await self.get_tag(text)

        if args.get("-id") and not await self.assign_task_user(args["-id"]):
            return

        if args["-wvd"]:
            if not await CustomFilters.sudo(self.client, self.message):
                await send_message(
                    self.message, f"{self.tag} Only Owner/Sudo can upload a .wvd file."
                )
                return
            reply = self.message.reply_to_message
            if not reply or not reply.document or not str(reply.document.file_name or "").lower().endswith(".wvd"):
                await send_message(
                    self.message,
                    f"{self.tag} Reply to a <code>.wvd</code> Widevine CDM file with <code>/cr -wvd</code>.",
                )
                return
            os.makedirs("LastPerson07", exist_ok=True)
            dest = os.path.join("LastPerson07", "LastPerson07.wvd")
            await reply.download(file_name=dest)
            await send_message(
                self.message,
                f"{self.tag} Widevine CDM saved to <code>{dest}</code>.",
            )
            return

        if args["-etp"]:
            etp_val = str(args["-etp"]).strip()
            update_user_ldata(self.user_id, "CRUNCHYROLL_ETP_RT", etp_val)
            from ..helper.ext_utils.cookie_utils import social_cookie_path
            c_path = social_cookie_path(self.user_id, "crunchyroll")
            os.makedirs(os.path.dirname(c_path), exist_ok=True)
            c_txt = "# Netscape HTTP Cookie File\n" + f".crunchyroll.com\tTRUE\t/\tTRUE\t0\tetp_rt\t{etp_val}\n"
            with open(c_path, "w", encoding="utf-8", newline="\n") as _cf:
                _cf.write(c_txt)
            update_user_ldata(self.user_id, "SOCIAL_COOKIE_FILES", {
                **user_data.get(self.user_id, {}).get("SOCIAL_COOKIE_FILES", {}),
                "crunchyroll": c_path,
            })
            update_user_ldata(self.user_id, "SOCIAL_COOKIE_DATA", {
                **user_data.get(self.user_id, {}).get("SOCIAL_COOKIE_DATA", {}),
                "crunchyroll": c_txt,
            })
            if database.db is not None:
                await database.update_user_data(self.user_id)
            await send_message(
                self.message,
                f"{self.tag} ✅ Crunchyroll <code>etp_rt</code> saved to Cookie Settings (<code>/cookiesettings</code>)!\n"
                "You can now download with <code>/cr</code> or <code>/crl</code>.",
            )
            return

        if Config.DISABLE_CRUNCHYROLL:
            await send_message(
                self.message, f"{self.tag} Crunchyroll downloader is currently disabled."
            )
            return

        self.ffmpeg_cmds = args["-ff"]
        self.name = args["-n"]
        self.up_dest = args["-up"]
        self.dump_dest = args["-ud"]
        self.trim_arg = str(args.get("-trim", "") or "").strip()
        self.no_dump = bool(args.get("-nodump", False))
        self.rc_flags = args["-rcf"]
        self.link = args["link"]
        self.extract = args["-e"]
        self.join = args["-j"]
        self.compress = args["-z"]
        self.buzzheavier = args["-bh"]
        if self.buzzheavier and not self.up_dest:
            self.up_dest = "buzzheavier"
        self.thumb = args["-t"]
        self.split_size = args["-sp"]
        self.convert_audio = args["-ca"]
        self.convert_video = args["-cv"]
        self.name_sub = args["-ns"]
        self.hybrid_leech = args["-hl"]
        self.thumbnail_layout = args["-tl"]
        self.as_doc = args["-doc"]
        self.as_med = args["-med"]
        self.merge_videos = bool(args.get("-mv", False))
        if args.get("-am") or args.get("-merge"):
            self.auto_merge = True
            self.merge_mode = self.user_dict.get("AUTO_MERGE_MODE", "normal")
        if args.get("-tm", False):
            self.track_manager = True
        if args.get("-te", False):
            self.te_requested = True
            from ..helper.video_utils.te_menu import choose_te_extract_kinds
            self.te_extract_kinds = await choose_te_extract_kinds(
                self.client, self.message, self.user_id
            )
            if not self.te_extract_kinds or getattr(self, "is_cancelled", False):
                await send_message(self.message, "<blockquote>Track Extract (-te) cancelled or timed out; download was not started.</blockquote>")
                return
        if not args["-m"] and args.get("-sd"):
            args["-m"] = args["-sd"]
        self.folder_name = f"/{args['-m']}".rstrip("/") if len(args["-m"]) > 0 else ""
        if meta := args.get("-meta"):
            self.metadata_dict = self.metadata_processor.merge_dicts(
                self.default_metadata_dict, self.metadata_processor.parse_string(meta)
            )

        if not self.link and (reply_to := self.message.reply_to_message):
            raw_reply = (reply_to.text or reply_to.caption or "").strip()
            if raw_reply:
                self.link = raw_reply.split("\n", 1)[0].strip()

        # Check raw query if link wasn't parsed as a URL
        raw_query = self.link
        if not raw_query:
            # Extract non-flag words after command
            tokens = input_list[1:]
            query_parts = []
            skip_next = False
            value_flags = {
                "-n", "-m", "-sd", "-up", "-ud", "-trim", "-nodump", "-rcf", "-t", "-ca", "-cv",
                "-ns", "-tl", "-meta", "-id", "-sp", "-i", "-q", "-dub",
                "-sub", "-sn", "-ep", "-etp", "-ff",
            }
            for tok in tokens:
                if skip_next:
                    skip_next = False
                    continue
                if tok in value_flags:
                    skip_next = True
                    continue
                if tok.startswith("-"):
                    continue
                query_parts.append(tok)
            raw_query = " ".join(query_parts).strip()

        if not raw_query:
            missing, wvd = check_crunchyroll_env()
            ck_file = resolve_crunchyroll_cookie_file(self.user_id)
            ck_creds = resolve_crunchyroll_credentials(self.user_id)
            ck_status = (
                "Configured ✅ (Cookie Settings)"
                if ck_file
                else ("Login Configured ✅ (Cookie Settings)" if ck_creds else "Not Set ⚠️ (Use /cookiesettings)")
            )
            env_lines = [
                f"• <b>Cookie Settings:</b> {ck_status}",
                f"• <b>Widevine CDM:</b> {'<code>' + escape(wvd) + '</code>' if wvd else 'Not set (yt-dlp fallback active)'}",
                f"• <b>Missing tools:</b> {', '.join(missing) if missing else 'None (Ready)'}",
            ]
            usage_msg = COMMAND_USAGE.get("cr", [None])[0] or (
                "<b>Crunchyroll Downloader</b>\n\n"
                "<code>/cr link_or_search_query</code> (Mirror)\n"
                "<code>/crl link_or_search_query</code> (Leech to Telegram)\n\n"
                "<b>Flags:</b>\n"
                "• <code>-s</code>: Interactive Dub/Quality/Subtitles menu\n"
                "• <code>-sn 1</code>: Season number\n"
                "• <code>-ep 1-5</code> / <code>all</code>: Episode range\n"
                "• <code>-q 1080</code>: Video quality (1080, 720, 480, best)\n"
                "• <code>-dub ja-JP</code>: Audio dub locale\n"
                "• <code>-sub en-US</code> / <code>all</code> / <code>none</code>: Subtitles\n"
                "• <code>-etp cookie</code>: Save Crunchyroll <code>etp_rt</code> cookie\n"
                "• <code>-wvd</code>: Reply to a <code>.wvd</code> file to install CDM (Sudo)"
            )
            await send_message(self.message, usage_msg + "\n\n" + "\n".join(env_lines))
            return

        missing, _ = check_crunchyroll_env()
        if missing:
            await send_message(
                self.message,
                f"{self.tag} Missing Crunchyroll dependencies:\n• "
                + "\n• ".join(escape(m) for m in missing),
            )
            return

        self._set_mode_engine()
        try:
            await self.before_start()
        except Exception as e:
            await send_message(self.message, str(e))
            return

        opts = {
            "quality": args["-q"] or Config.CRUNCHYROLL_QUALITY,
            "dub": args["-dub"] or Config.CRUNCHYROLL_AUDIO,
            "subs": args["-sub"] or Config.CRUNCHYROLL_SUBS,
            "season": args["-sn"],
            "episodes": args["-ep"],
            "select": bool(args["-s"]),
        }
        path = f"{DOWNLOAD_DIR}{self.mid}{self.folder_name}"

        if is_url(raw_query):
            if not is_crunchyroll_link(raw_query):
                await send_message(
                    self.message,
                    f"{self.tag} Only Crunchyroll <code>/series/</code> or <code>/watch/</code> links are supported here.",
                )
                return
            helper = CrunchyrollHelper(self)
            await helper.add_download_url(path, raw_query, opts)
            return

        try:
            session, token = await sync_to_async(cr_login, self.user_id)
        except Exception:
            await send_message(
                self.message,
                f"{self.tag} Please paste a direct Crunchyroll URL (e.g. <code>/crl https://www.crunchyroll.com/series/...</code>) "
                "or upload your full browser <code>cookies.txt</code> in <code>/cookiesettings</code>.",
            )
            return

        await self._handle_search(session, token, raw_query, path, opts)

    async def _handle_url(self, session, token, url, path, opts):
        try:
            series_id, season_no, ep_no, cid = await sync_to_async(
                cr_parse_link, session, token, url
            )
        except Exception as e:
            await send_message(self.message, f"{self.tag} {escape(str(e))}")
            return

        if cid and season_no is not None and ep_no is not None and not opts.get("episodes"):
            obj = await sync_to_async(cr_get_object, session, token, cid)
            meta = obj.get("episode_metadata", {})
            ep = {
                "id": cid,
                "title": obj.get("title", "Episode"),
                "series": meta.get("series_title", "Unknown"),
                "series_id": meta.get("series_id", series_id),
                "season": meta.get("season_number", season_no),
                "episode": meta.get("episode_number", ep_no),
            }
            if opts.get("select"):
                await self._show_options_menu(session, token, [ep], path, opts)
            else:
                helper = CrunchyrollHelper(self)
                await helper.add_download(path, [ep], opts)
            return

        await self._show_seasons(session, token, series_id, path, opts)

    async def _handle_search(self, session, token, query, path, opts):
        status_msg = await send_message(
            self.message, f"🔍 Searching Crunchyroll for <b>{escape(query)}</b>..."
        )
        try:
            results = await sync_to_async(cr_search, session, token, query)
        except Exception as e:
            await edit_message(status_msg, f"{self.tag} Search failed: <code>{escape(str(e))}</code>")
            return

        if not results:
            await edit_message(
                status_msg, f"{self.tag} No Crunchyroll results for <b>{escape(query)}</b>."
            )
            return

        sid = token_urlsafe(6)
        _CR_SESSIONS[sid] = {
            "user_id": self.user_id,
            "listener": self,
            "session": session,
            "token": token,
            "path": path,
            "opts": opts,
            "results": results[:10],
        }
        buttons = ButtonMaker()
        for idx, item in enumerate(results[:10]):
            buttons.data_button(item["title"][:40], f"cr ser {sid} {idx}")
        buttons.data_button("Cancel", f"cr cancel {sid}", "footer")
        await edit_message(
            status_msg,
            f"<b>Crunchyroll Search:</b> <code>{escape(query)}</code>\nSelect a series:",
            buttons.build_menu(1),
        )

    async def _show_seasons(self, session, token, series_id, path, opts, msg=None, images=None):
        try:
            seasons = await sync_to_async(cr_seasons_of, session, token, series_id)
        except Exception as e:
            txt = f"{self.tag} Failed to fetch seasons: <code>{escape(str(e))}</code>"
            await (edit_message(msg, txt) if msg else send_message(self.message, txt))
            return
        if not seasons:
            txt = f"{self.tag} No seasons found for this series."
            await (edit_message(msg, txt) if msg else send_message(self.message, txt))
            return

        if opts.get("season"):
            match = next(
                (s for s in seasons if str(s["number"]) == str(opts["season"]).strip()),
                None,
            )
            if match:
                await self._show_episodes(
                    session, token, match, path, opts, msg=msg, images=images
                )
                return

        if len(seasons) == 1 and opts.get("episodes"):
            await self._show_episodes(
                session, token, seasons[0], path, opts, msg=msg, images=images
            )
            return

        sid = token_urlsafe(6)
        _CR_SESSIONS[sid] = {
            "user_id": self.user_id,
            "listener": self,
            "session": session,
            "token": token,
            "path": path,
            "opts": opts,
            "seasons": seasons,
            "images": images,
        }
        buttons = ButtonMaker()
        for idx, s in enumerate(seasons[:15]):
            buttons.data_button(
                f"S{s['number']} · {s['title'][:28]} ({s['count']} ep)",
                f"cr ssn {sid} {idx}",
            )
        buttons.data_button("Cancel", f"cr cancel {sid}", "footer")
        txt = "<b>Select a Season:</b>"
        if msg:
            await edit_message(msg, txt, buttons.build_menu(1))
        else:
            await send_message(self.message, txt, buttons.build_menu(1))

    async def _show_episodes(self, session, token, season, path, opts, msg=None, images=None):
        try:
            episodes = await sync_to_async(cr_episodes_of, session, token, season["id"])
        except Exception as e:
            txt = f"{self.tag} Failed to fetch episodes: <code>{escape(str(e))}</code>"
            await (edit_message(msg, txt) if msg else send_message(self.message, txt))
            return
        if not episodes:
            txt = f"{self.tag} No episodes in this season."
            await (edit_message(msg, txt) if msg else send_message(self.message, txt))
            return

        if opts.get("episodes"):
            selected = _parse_ep_range(opts["episodes"], episodes)
            if selected:
                if msg:
                    await delete_message(msg)
                if opts.get("select"):
                    await self._show_options_menu(session, token, selected, path, opts, images=images)
                else:
                    helper = CrunchyrollHelper(self)
                    await helper.add_download(path, selected, opts, images=images)
                return

        sid = token_urlsafe(6)
        _CR_SESSIONS[sid] = {
            "user_id": self.user_id,
            "listener": self,
            "session": session,
            "token": token,
            "path": path,
            "opts": opts,
            "season": season,
            "episodes": episodes,
            "images": images,
        }
        total = len(episodes)
        buttons = ButtonMaker()
        buttons.data_button("Ep 1", f"cr ep {sid} 1")
        if total >= 5:
            buttons.data_button("Ep 1-5", f"cr ep {sid} 1-5")
        if total >= 12:
            buttons.data_button("Ep 1-12", f"cr ep {sid} 1-12")
        buttons.data_button("Latest Ep", f"cr ep {sid} latest")
        buttons.data_button(f"All ({total} eps)", f"cr ep {sid} all")
        # Individual episode buttons if <= 24 episodes
        if total <= 24:
            for e in episodes:
                eno = e.get("episode")
                if eno is not None:
                    buttons.data_button(f"E{eno}", f"cr ep {sid} {eno}")
        buttons.data_button("Cancel", f"cr cancel {sid}", "footer")
        txt = (
            f"<b>{escape(season['title'])}</b> ({total} episodes)\n"
            f"Select episodes to {'Leech' if self.is_leech else 'Mirror'}:"
        )
        if msg:
            await edit_message(msg, txt, buttons.build_menu(4))
        else:
            await send_message(self.message, txt, buttons.build_menu(4))

    async def _show_options_menu(self, session, token, selected_eps, path, opts, msg=None, images=None):
        ep0 = selected_eps[0]
        try:
            stream = await sync_to_async(cr_request_stream, session, token, ep0["id"])
            try:
                videos, _audios, _pssh = await sync_to_async(
                    cr_read_mpd, session, stream["mpd"], mpd_h(token)
                )
            finally:
                await sync_to_async(
                    cr_release_stream, session, token, ep0["id"], stream["token"]
                )
        except Exception as e:
            txt = f"{self.tag} Failed to load stream options: <code>{escape(str(e))}</code>"
            await (edit_message(msg, txt) if msg else send_message(self.message, txt))
            return

        sid = token_urlsafe(6)
        _CR_SESSIONS[sid] = {
            "user_id": self.user_id,
            "listener": self,
            "session": session,
            "token": token,
            "path": path,
            "opts": dict(opts),
            "selected_eps": selected_eps,
            "videos": videos,
            "dubs": stream.get("dubs", []),
            "subs": stream.get("subs", {}),
            "images": images,
        }
        await _render_options_menu(sid, msg)


async def _render_options_menu(sid, msg=None):
    st = _CR_SESSIONS[sid]
    opts = st["opts"]
    buttons = ButtonMaker()
    for v in st["videos"][:5]:
        h = str(v["height"])
        mark = "✓ " if str(opts.get("quality")) == h else ""
        buttons.data_button(f"{mark}{h}p", f"cr optq {sid} {h}")

    for d in st["dubs"][:6]:
        loc = d.get("audio_locale", "?")
        mark = "✓ " if str(opts.get("dub", "")).lower() == loc.lower() else ""
        buttons.data_button(f"{mark}{lang_name(loc)}", f"cr optd {sid} {loc}")

    for sub_opt, label in (("en-US", "Sub: EN"), ("all", "Sub: All"), ("none", "Sub: None")):
        mark = "✓ " if str(opts.get("subs", "")).lower() == sub_opt.lower() else ""
        buttons.data_button(f"{mark}{label}", f"cr opts {sid} {sub_opt}")

    buttons.data_button("🚀 Start Download", f"cr go {sid}", "footer")
    buttons.data_button("Cancel", f"cr cancel {sid}", "footer")

    txt = (
        f"<b>Crunchyroll Options</b> ({len(st['selected_eps'])} episode(s))\n"
        f"• <b>Quality:</b> <code>{escape(str(opts.get('quality')))}p</code>\n"
        f"• <b>Dub:</b> <code>{escape(str(opts.get('dub')))}</code>\n"
        f"• <b>Subtitles:</b> <code>{escape(str(opts.get('subs')))}</code>"
    )
    if msg:
        await edit_message(msg, txt, buttons.build_menu(3))
    else:
        await send_message(st["listener"].message, txt, buttons.build_menu(3))


@new_task
async def crunchy_callback(client, query):
    data = query.data.split()
    if len(data) < 3:
        await query.answer()
        return
    action, sid = data[1], data[2]
    st = _CR_SESSIONS.get(sid)
    if not st:
        await query.answer("Session expired.", show_alert=True)
        return
    if query.from_user.id != st["user_id"]:
        await query.answer("This menu isn't yours.", show_alert=True)
        return
    await query.answer()

    listener = st["listener"]
    if action == "cancel":
        _CR_SESSIONS.pop(sid, None)
        await delete_message(query.message)
        return

    if action == "ser":
        idx = int(data[3])
        chosen = st["results"][idx]
        _CR_SESSIONS.pop(sid, None)
        await listener._show_seasons(
            st["session"],
            st["token"],
            chosen["id"],
            st["path"],
            st["opts"],
            msg=query.message,
            images=chosen.get("images"),
        )
    elif action == "ssn":
        idx = int(data[3])
        season = st["seasons"][idx]
        _CR_SESSIONS.pop(sid, None)
        await listener._show_episodes(
            st["session"],
            st["token"],
            season,
            st["path"],
            st["opts"],
            msg=query.message,
            images=st.get("images"),
        )
    elif action == "ep":
        expr = data[3]
        selected = _parse_ep_range(expr, st["episodes"])
        _CR_SESSIONS.pop(sid, None)
        if not selected:
            await edit_message(query.message, "No matching episodes found.")
            return
        if st["opts"].get("select"):
            await listener._show_options_menu(
                st["session"],
                st["token"],
                selected,
                st["path"],
                st["opts"],
                msg=query.message,
                images=st.get("images"),
            )
        else:
            await delete_message(query.message)
            helper = CrunchyrollHelper(listener)
            await helper.add_download(
                st["path"], selected, st["opts"], images=st.get("images")
            )
    elif action == "optq":
        st["opts"]["quality"] = data[3]
        await _render_options_menu(sid, query.message)
    elif action == "optd":
        st["opts"]["dub"] = data[3]
        await _render_options_menu(sid, query.message)
    elif action == "opts":
        st["opts"]["subs"] = data[3]
        await _render_options_menu(sid, query.message)
    elif action == "go":
        _CR_SESSIONS.pop(sid, None)
        await delete_message(query.message)
        helper = CrunchyrollHelper(listener)
        await helper.add_download(
            st["path"],
            st["selected_eps"],
            st["opts"],
            images=st.get("images"),
        )


async def crunchy_mirror(client, message):
    bot_loop.create_task(Crunchyroll(client, message).new_event())


async def crunchy_leech(client, message):
    bot_loop.create_task(Crunchyroll(client, message, is_leech=True).new_event())
