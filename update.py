from asyncio import run
from hashlib import sha256
from importlib import import_module
import json
from logging import ERROR, INFO, FileHandler, StreamHandler, basicConfig, getLogger
from os import environ, path, remove
from os.path import isdir
from pathlib import Path
import re
from shutil import rmtree, which
from subprocess import call as scall
from subprocess import run as srun
from sys import executable as py_exe
from sys import exit

getLogger("pymongo").setLevel(ERROR)

_LOGGER = getLogger("update")
_DB_PARTITION_SALT = b"wzmlx_v3_db_partition_salt"

_VAR_LIST = [
    "BOT_TOKEN",
    "TELEGRAM_API",
    "TELEGRAM_HASH",
    "OWNER_ID",
    "DATABASE_URL",
    "BASE_URL",
    "UPSTREAM_REPO",
    "UPSTREAM_BRANCH",
]


def _get_version():
    try:
        return import_module("bot.version").get_version()
    except Exception:
        return "unknown"


def _setup_logging():
    if path.exists("log.txt"):
        with open("log.txt", "w", encoding="utf-8"):
            pass
    if path.exists("rlog.txt"):
        remove("rlog.txt")
    basicConfig(
        format="[%(asctime)s] [%(levelname)s] - %(message)s",
        datefmt="%d-%b-%y %I:%M:%S %p",
        handlers=[FileHandler("log.txt"), StreamHandler()],
        level=INFO,
    )


def _read_dotenv(env_path=Path(".env")):
    if not env_path.exists():
        return {}
    result = {}
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            if value[0] == '"':
                try:
                    value = json.loads(value)
                except Exception:
                    value = value[1:-1]
            else:
                value = value[1:-1]
        result[key] = str(value)
    return result


def _load_config():
    try:
        settings = import_module("config")
        config_file = {
            key: value.strip() if isinstance(value, str) else value
            for key, value in vars(settings).items()
            if not key.startswith("__")
        }
    except ModuleNotFoundError:
        _LOGGER.info("Config.py file is not Added! Checking .env and ENVs..")
        config_file = {}
    except Exception as e:
        _LOGGER.warning(f"Failed to import config.py ({e}); falling back to .env and ENVs")
        config_file = {}

    dotenv_vals = _read_dotenv()
    for key, val in dotenv_vals.items():
        if val.strip() != "" or key == "CMD_SUFFIX":
            config_file[key] = val.strip()

    env_updates = {
        key: environ[key].strip()
        for key in _VAR_LIST
        if key in environ and environ[key].strip() != ""
    }
    if env_updates:
        _LOGGER.info("Config data is updated with ENVs!")
        config_file.update(env_updates)
    return config_file


def _db_partition_id(bot_id):
    raw = sha256(_DB_PARTITION_SALT + str(bot_id).encode()).hexdigest()
    return f"p_{raw[:24]}"


def _pip_install(args, env=None):
    merged_env = dict(environ)
    merged_env["PYO3_USE_ABI3_FORWARD_COMPATIBILITY"] = "1"
    if env:
        merged_env.update(env)
    if which("uv"):
        parts = args.strip().split(None, 1)
        uv_args = f'{parts[0]} --python "{py_exe}" {parts[1]}' if len(parts) == 2 else f'{args} --python "{py_exe}"'
        res = srun(f"uv pip {uv_args}", shell=True, env=merged_env)
        if res.returncode == 0:
            return 0
        _LOGGER.warning("uv pip command failed; falling back to python -m pip")
    return srun(f'"{py_exe}" -m pip {args}', shell=True, env=merged_env).returncode


async def _fetch_db_config(database_url, db_part, collection="config"):
    try:
        from pymongo import AsyncMongoClient
        from pymongo.server_api import ServerApi
    except ImportError:
        _pip_install("install -U pymongo")
        from pymongo import AsyncMongoClient
        from pymongo.server_api import ServerApi
    conn = AsyncMongoClient(database_url, server_api=ServerApi("1"))
    try:
        return await conn.wzmlx.settings[collection].find_one(
            {"_id": db_part}, {"_id": 0}
        )
    except Exception as e:
        _LOGGER.error(f"Database ERROR: {e}")
        return None
    finally:
        await conn.close()


def _fetch_config_from_db(config_file, db_part):
    database_url = str(config_file.get("DATABASE_URL", "") or "").strip()
    if not database_url:
        return

    db_config = run(_fetch_db_config(database_url, db_part))
    if db_config is None:
        _LOGGER.warning("No saved config found in MongoDB, using defaults")
        return

    old_config = run(_fetch_db_config(database_url, db_part, collection="deployConfig"))
    env_keys = {k: config_file[k] for k in _VAR_LIST if k in environ and environ[k].strip()}

    if old_config is not None and old_config != config_file:
        merged = dict(db_config)
        for k, v in config_file.items():
            if k not in old_config:
                if v is not None:
                    merged.setdefault(k, v)
            elif old_config.get(k) != v and v not in (None, "", [], {}):
                merged[k] = v
        config_file.clear()
        config_file.update(merged)
        _LOGGER.info("Config: config.py changed, takes priority over MongoDB")
    else:
        merged = dict(config_file)
        if db_config:
            merged.update(db_config)
        config_file.clear()
        config_file.update(merged)
        _LOGGER.info(
            "Config imported from MongoDB"
            if old_config is not None
            else "Config: first deploy, config.py fills gaps from MongoDB"
        )
    config_file.update(env_keys)


def _run_update(upstream_repo, upstream_branch, version):
    if not upstream_repo:
        _LOGGER.info("No UPSTREAM_REPO set, skipping git update")
        return
    if not which("git"):
        _LOGGER.warning("git is not installed; skipping git update")
        return

    srun(["git", "config", "--global", "--add", "safe.directory", "*"], capture_output=True)
    lock_file = Path(".git/index.lock")
    if lock_file.exists():
        try:
            lock_file.unlink()
        except Exception:
            pass

    cfg_backup = Path("config.py").read_bytes() if Path("config.py").exists() else None
    env_backup = Path(".env").read_bytes() if Path(".env").exists() else None

    if path.exists(".git"):
        git_cmds = [
            ["git", "remote", "set-url", "origin", upstream_repo],
            ["git", "fetch", "origin", "-q"],
            ["git", "reset", "--hard", f"origin/{upstream_branch}", "-q"],
        ]
    else:
        git_cmds = [
            ["git", "init", "-q"],
            [
                "git",
                "config",
                "--global",
                "user.email",
                "105407900+SilentDemonSD@users.noreply.github.com",
            ],
            ["git", "config", "--global", "user.name", "SilentDemonSD"],
            ["git", "add", "."],
            ["git", "commit", "-sm", "update", "-q"],
            ["git", "remote", "add", "origin", upstream_repo],
            ["git", "fetch", "origin", "-q"],
            ["git", "reset", "--hard", f"origin/{upstream_branch}", "-q"],
        ]

    result = None
    for cmd in git_cmds:
        result = srun(cmd)
        if result.returncode != 0:
            break

    if cfg_backup is not None and not Path("config.py").exists():
        Path("config.py").write_bytes(cfg_backup)
    if env_backup is not None and not Path(".env").exists():
        Path(".env").write_bytes(env_backup)

    display_repo = "/".join(upstream_repo.rstrip("/").split("/")[-2:])
    if result and result.returncode == 0:
        _LOGGER.info("Successfully updated with Latest Updates!")
    else:
        _LOGGER.error("Something went Wrong! Recheck your UPSTREAM_REPO/UPSTREAM_BRANCH details.")
    _LOGGER.info(
        f"UPSTREAM_REPO: {display_repo} | UPSTREAM_BRANCH: {upstream_branch} | VERSION: {version}"
    )


def _ensure_youtube_js_runtime():
    """Install a supported JS runtime on direct VPS deployments."""
    if which("deno"):
        _LOGGER.info("YouTube JS runtime: Deno already available")
        return True

    _LOGGER.warning("YouTube JS runtime: Deno not found; installing to /usr/local/bin")
    if not which("curl"):
        _LOGGER.error("curl is required to install Deno automatically")
        return False

    result = scall(
        "curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh",
        shell=True,
    )
    if result != 0 or not which("deno"):
        _LOGGER.error("Automatic Deno installation failed")
        return False

    _LOGGER.info("YouTube JS runtime: Deno installed successfully")
    return True


MIN_CBGRAM_VERSION = "3.1.11"
MIN_CBCRYPTO_VERSION = "0.8.4"


def _ensure_cbgram_versions():
    """Auto-upgrade cbgram & cbcrypto to latest PyPI release (>=3.1.11 / >=0.8.4) on startup."""
    _LOGGER.info(
        "Checking & auto-upgrading MTProto stack to latest cbgram>=%s & cbcrypto>=%s...",
        MIN_CBGRAM_VERSION,
        MIN_CBCRYPTO_VERSION,
    )
    _pip_install("uninstall pyrogram kurigram pyrofork wzgram wzxpyro")
    _pip_install(f'install -U "cbcrypto>={MIN_CBCRYPTO_VERSION}" "cbgram>={MIN_CBGRAM_VERSION}"')


def _update_packages():
    _pip_install("uninstall pyrogram kurigram pyrofork wzgram wzxpyro")
    if path.exists("requirements.txt"):
        with open("requirements.txt", "r", encoding="utf-8") as fh:
            base_lines = [
                ln for ln in fh
                if not ln.lstrip().startswith(("cbcrypto @", "cbcrypto@", "cbcrypto==", "cbcrypto>=", "cbgram @", "cbgram@", "cbgram==", "cbgram>="))
            ]
        with open("/tmp/lmb-req-base.txt", "w", encoding="utf-8") as fh:
            fh.writelines(base_lines)
        _pip_install("install -U -r /tmp/lmb-req-base.txt")
    _pip_install(f'install -U "cbcrypto>={MIN_CBCRYPTO_VERSION}" "cbgram>={MIN_CBGRAM_VERSION}"')
    has_megasdk = srun([py_exe, "-c", "from mega import MegaApi"], capture_output=True).returncode == 0
    if not has_megasdk:
        _LOGGER.info("MegaSDK not detected in venv; keeping existing Mega configuration")
    _ensure_youtube_js_runtime()
    _pip_install('install -U --pre "yt-dlp[default,curl-cffi]" "yt-dlp-ejs"')
    _LOGGER.info("Successfully Updated all the Packages!")


def _cleanup():
    for d in ["gen_scripts", ".github"]:
        if isdir(d):
            rmtree(d, ignore_errors=True)
    if path.exists("/.dockerenv"):
        for f in ["README.md", "LICENSE", "Dockerfile", "docker-compose.yml"]:
            if path.exists(f):
                remove(f)


def main():
    _setup_logging()
    _ensure_cbgram_versions()
    config_file = _load_config()
    version = _get_version()
    bot_token = str(config_file.get("BOT_TOKEN", "") or "").strip()
    if not bot_token:
        _LOGGER.error("BOT_TOKEN variable is missing! Exiting now")
        exit(1)
    _fetch_config_from_db(config_file, _db_partition_id(bot_token.split(":", 1)[0]))
    upstream_repo = str(config_file.get("UPSTREAM_REPO", "") or "").strip()
    upstream_branch = str(config_file.get("UPSTREAM_BRANCH", "") or "").strip() or "wzv3"
    from sys import argv
    skip_packages = (
        "--skip-packages" in argv
        or str(environ.get("SKIP_PACKAGE_UPDATE", "")).strip().lower() in ("1", "true", "yes")
    )
    _run_update(upstream_repo, upstream_branch, version)
    _cleanup()
    if skip_packages:
        _LOGGER.info("Skipping pip/runtime package updates (--skip-packages / SKIP_PACKAGE_UPDATE=1).")
    else:
        _update_packages()


if __name__ == "__main__":
    main()
