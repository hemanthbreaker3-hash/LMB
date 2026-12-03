import os
import re
import shlex
from html import escape
from io import BytesIO

from .. import LOGGER
from ..helper.ext_utils.bot_utils import cmd_exec, new_task
from ..helper.telegram_helper.message_utils import send_file, send_message

_SHELL_ENV = dict(os.environ)
_EXPORT_LINE_RE = re.compile(r"^\s*export\s+(.+)$")
_UNSET_LINE_RE = re.compile(r"^\s*unset\s+(.+)$")


def _apply_shell_env_directives(cmd: str):
    """Parse export/unset directives (with or without quotes) and persist them."""
    exported = []
    unset_keys = []
    only_directives = True

    for raw_line in cmd.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Split chained commands on && or ; only if not quoted
        try:
            segments = re.split(r"(?:&&|;)", line)
        except Exception:
            segments = [line]
        for seg in segments:
            seg = seg.strip()
            if not seg:
                continue
            if m := _EXPORT_LINE_RE.match(seg):
                rest = m.group(1).strip()
                if rest in ("-p", "-n"):
                    only_directives = False
                    continue
                try:
                    tokens = shlex.split(rest)
                except ValueError:
                    tokens = rest.split()
                for tok in tokens:
                    if "=" in tok:
                        k, v = tok.split("=", 1)
                        k = k.strip()
                        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                            _SHELL_ENV[k] = v
                            os.environ[k] = v
                            exported.append(f"{k}={v}")
            elif m := _UNSET_LINE_RE.match(seg):
                try:
                    tokens = shlex.split(m.group(1))
                except ValueError:
                    tokens = m.group(1).split()
                for tok in tokens:
                    k = tok.strip()
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
                        _SHELL_ENV.pop(k, None)
                        os.environ.pop(k, None)
                        unset_keys.append(k)
            else:
                only_directives = False

    return exported, unset_keys, only_directives


@new_task
async def run_shell(_, message):
    cmd = (message.text or "").split(maxsplit=1)
    if len(cmd) == 1:
        await send_message(
            message,
            "<blockquote>No shell command provided. Usage: <code>/shell &lt;cmd&gt;</code></blockquote>",
        )
        return
    cmd = cmd[1]
    exported, unset_keys, only_directives = _apply_shell_env_directives(cmd)
    stdout, stderr, _ = await cmd_exec(cmd, shell=True, env=_SHELL_ENV)
    reply = ""
    if len(stdout) != 0:
        reply += f"<b>Stdout:</b>\n<blockquote expandable>{escape(stdout)}</blockquote>\n"
        LOGGER.info(f"Shell - {cmd} - {stdout}")
    if len(stderr) != 0:
        reply += f"<b>Stderr:</b>\n<blockquote expandable>{escape(stderr)}</blockquote>"
        LOGGER.error(f"Shell - {cmd} - {stderr}")
    if not reply and only_directives and (exported or unset_keys):
        notes = []
        if exported:
            notes.append("<b>Exported:</b>\n<code>" + escape("\n".join(exported)) + "</code>")
        if unset_keys:
            notes.append("<b>Unset:</b> <code>" + escape(", ".join(unset_keys)) + "</code>")
        reply = "\n".join(notes)
    if len(reply) > 3000:
        with BytesIO(str.encode(reply)) as out_file:
            out_file.name = "shell_output.txt"
            await send_file(message, out_file)
    elif len(reply) != 0:
        await send_message(message, reply)
    else:
        await send_message(message, "<blockquote>Command executed with no output.</blockquote>")
