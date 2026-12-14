from asyncio import TimeoutError as AsyncTimeout
from html import escape
from urllib.parse import quote
from xml.etree import ElementTree as ET

from aiohttp import ClientSession, ClientTimeout

from .. import LOGGER
from ..core.config_manager import Config
from ..helper.ext_utils.bot_utils import new_task
from ..helper.ext_utils.status_utils import get_readable_file_size
from ..helper.ext_utils.telegraph_helper import telegraph
from ..helper.telegram_helper.button_build import ButtonMaker
from ..helper.telegram_helper.message_utils import edit_message, send_message


def _get_hydra_config():
    hydra_ip = (getattr(Config, "HYDRA_IP", "") or "").strip().rstrip("/")
    hydra_key = (getattr(Config, "HYDRA_API_KEY", "") or "").strip()
    if hydra_ip and not hydra_ip.startswith(("http://", "https://")):
        hydra_ip = f"http://{hydra_ip}"
    return hydra_ip, hydra_key


@new_task
async def hydra_search(_, message):
    if Config.DISABLE_NZB:
        await send_message(message, "SABnzbd is currently disabled by the Bot Owner.")
        return

    key = message.text.split()
    if len(key) == 1:
        await send_message(
            message,
            "Please provide a search query. Example: `/nzbsearch movie title`.",
        )
        return

    hydra_ip, hydra_key = _get_hydra_config()
    if not hydra_ip or not hydra_key:
        await send_message(
            message,
            "❌ <b>NZBHydra is not configured!</b>\n"
            "Please set <code>HYDRA_IP</code> and <code>HYDRA_API_KEY</code> in Bot Settings.",
        )
        return

    query = " ".join(key[1:]).strip()
    message = await send_message(message, f"Searching for '{escape(query)}'...")
    try:
        items, err = await search_nzbhydra(query)
        if err:
            await edit_message(message, f"<b>Search failed:</b>\n<code>{escape(err)}</code>")
            return
        if not items:
            await edit_message(message, "No results found.")
            LOGGER.info(f"No results found for search query: {query}")
            return

        page_url = await create_telegraph_page(query, items)
        buttons = ButtonMaker()
        buttons.url_button("Results", page_url)
        button = buttons.build_menu()
        await edit_message(
            message,
            f"Search results for '{escape(query)}' are available here",
            button,
        )
    except Exception as e:
        LOGGER.error(f"Error in hydra_search: {e!s}")
        await edit_message(message, "Something went wrong.")


async def search_nzbhydra(query, limit=50):
    hydra_ip, hydra_key = _get_hydra_config()
    if not hydra_ip:
        return None, "HYDRA_IP is not configured in Bot Settings."
    if not hydra_key:
        return None, "HYDRA_API_KEY is not configured in Bot Settings."

    search_url = f"{hydra_ip}/api"
    params = {
        "apikey": hydra_key,
        "t": "search",
        "q": query,
        "limit": limit,
    }

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    }

    async with ClientSession(timeout=ClientTimeout(total=20)) as session:
        try:
            async with session.get(
                search_url,
                params=params,
                headers=headers,
            ) as response:
                content = await response.text()
                if response.status != 200:
                    LOGGER.error(
                        f"Failed to search NZBHydra. Status Code: {response.status}: {content[:300]}"
                    )
                    return None, f"NZBHydra returned HTTP {response.status}"

                root = ET.fromstring(content)
                error = root.find("error")
                if error is not None:
                    desc = error.get("description", "Unknown NZBHydra error")
                    LOGGER.error(f"NZBHydra error: {desc}")
                    return None, desc

                return root.findall(".//item"), None
        except ET.ParseError:
            LOGGER.error("Failed to parse NZBHydra XML response.")
            return None, "Invalid XML response from NZBHydra"
        except AsyncTimeout:
            LOGGER.error(f"NZBHydra connection timed out: {search_url}")
            return None, "NZBHydra connection timed out"
        except Exception as e:
            LOGGER.error(f"Error in search_nzbhydra: {e!s}")
            return None, str(e)


async def create_telegraph_page(query, items):
    content = "<b>Search Results:</b><br><br>"

    def _item_size(item):
        sz_el = item.find("size")
        if sz_el is not None and sz_el.text:
            try:
                return int(sz_el.text.strip())
            except ValueError:
                return 0
        return 0

    sorted_items = sorted(
        [(_item_size(item), item) for item in items[:100]],
        reverse=True,
        key=lambda x: x[0],
    )

    for idx, (size_bytes, item) in enumerate(sorted_items, 1):
        title_el = item.find("title")
        link_el = item.find("link")
        title = escape((title_el.text or "").strip()) if title_el is not None and title_el.text else "No Title Available"
        download_url = (link_el.text or "").strip() if link_el is not None and link_el.text else ""
        size = get_readable_file_size(size_bytes)
        safe_url = escape(download_url, quote=True)
        share_url = f"http://t.me/share/url?url={quote(download_url, safe='')}" if download_url else "#"

        content += (
            f"{idx}. {title}<br>"
            f"<b><a href='{safe_url}'>Download URL</a> | <a href='{share_url}'>Share Download URL</a></b><br>"
            f"<b>Size:</b> {size}<br>"
            f"━━━━━━━━━━━━━━━━━━━━━━<br><br>"
        )

    response = await telegraph.create_page(
        title=f"Search Results for '{query}'",
        content=content,
    )
    LOGGER.info(f"Telegraph page created for search: {query}")
    return f"https://telegra.ph/{response['path']}"
