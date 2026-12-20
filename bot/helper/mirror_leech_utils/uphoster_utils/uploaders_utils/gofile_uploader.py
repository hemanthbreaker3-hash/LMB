from json import JSONDecodeError
from logging import getLogger
from os import path as ospath
from os import walk as oswalk

from aiofiles.os import path as aiopath
import socket
from aiohttp import ClientSession, ClientTimeout, FormData, TCPConnector
from aiohttp.client_exceptions import ContentTypeError
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from bot.core.config_manager import Config
from bot.helper.ext_utils.bot_utils import sync_to_async

from ..base import BaseUpload
from ..common import ProgressFileReader

LOGGER = getLogger(__name__)

_UPLOAD_TIMEOUT = ClientTimeout(total=None, sock_connect=30, sock_read=300)
_API_TIMEOUT = ClientTimeout(total=20, sock_connect=10, sock_read=15)

def _ipv4_session(timeout=_API_TIMEOUT):
    return ClientSession(timeout=timeout, connector=TCPConnector(family=socket.AF_INET))


class GoFileUpload(BaseUpload):
    SERVICE_NAME = "GoFile"
    _TOKEN_KEY = "GOFILE_TOKEN"
    _CONFIG_KEY = "GOFILE_API"
    _ALT_CONFIG_KEY = "GOFILE_API_KEY"

    def __init__(self, listener, path, folder_name=""):
        super().__init__(listener, path, folder_name)
        self.api_url = "https://api.gofile.io/"
        self.upload_url = "https://upload.gofile.io/uploadfile"
        from bot import user_data

        user_dict = user_data.get(self.listener.user_id, {})
        self.folder_id = (
            user_dict.get("GOFILE_FOLDER_ID") or Config.GOFILE_FOLDER_ID or ""
        )
        self.auto_create = (
            user_dict.get("GOFILE_AUTO_CREATE_FOLDER")
            if "GOFILE_AUTO_CREATE_FOLDER" in user_dict
            else Config.GOFILE_AUTO_CREATE_FOLDER
        )

    @staticmethod
    async def is_goapi(token):
        if not token:
            return False
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            _ipv4_session(_API_TIMEOUT) as session,
            session.get(
                "https://api.gofile.io/accounts/getid", headers=headers
            ) as resp,
        ):
            res = await resp.json(content_type=None)
            return res.get("status") == "ok"

    async def __resp_handler(self, response):
        if (api_resp := response.get("status", "")) == "ok":
            return response["data"]
        raise Exception(
            api_resp.split("-", 1)[1]
            if "error-" in api_resp
            else f"GoFile API error: {response}"
        )

    async def _get_upload_urls(self):
        urls = [self.upload_url]
        try:
            async with _ipv4_session(_API_TIMEOUT) as session:
                async with session.get(f"{self.api_url}servers") as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        if data.get("status") == "ok":
                            for srv in (data.get("data") or {}).get("servers") or []:
                                name = srv.get("name")
                                if name:
                                    u = f"https://{name}.gofile.io/contents/uploadfile"
                                    if u not in urls:
                                        urls.append(u)
        except Exception as e:
            LOGGER.warning(f"GoFile server list lookup failed: {e}")
        return urls

    async def __create_guest_account(self):
        try:
            async with (
                _ipv4_session(_API_TIMEOUT) as session,
                session.post(f"{self.api_url}accounts", json={}) as resp,
            ):
                data = await self.__resp_handler(await resp.json(content_type=None))
                self.token = str(data.get("token", "") or "").strip()
                return data
        except Exception as e:
            LOGGER.warning(f"GoFile guest account creation failed ({e}); using anonymous upload")
            self.token = ""
            return {}

    async def __getAccount(self, check_account=False):
        if not self.token:
            if check_account:
                return False
            return await self.__create_guest_account()
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            async with _ipv4_session(_API_TIMEOUT) as session:
                async with session.get(
                    f"{self.api_url}accounts/getid", headers=headers
                ) as id_resp:
                    id_res = await id_resp.json(content_type=None)
                    if check_account:
                        return id_res.get("status") == "ok"
                    id_data = await self.__resp_handler(id_res)
                    account_id = id_data["id"]
                async with session.get(
                    f"{self.api_url}accounts/{account_id}", headers=headers
                ) as resp:
                    res = await resp.json(content_type=None)
                    return await self.__resp_handler(res)
        except Exception as e:
            if check_account:
                return False
            LOGGER.warning(f"GoFile token failed ({e}); falling back to guest account")
            self.token = ""
            self.folder_id = ""
            return await self.__create_guest_account()

    async def __setOptions(self, contentId, option, value):
        if not self.token:
            raise Exception("GoFile API token not found!")
        if option not in [
            "name",
            "description",
            "tags",
            "public",
            "expiry",
            "password",
        ]:
            raise Exception(f"Invalid GoFile Option Specified: {option}")
        if option == "public" and isinstance(value, str):
            value = value.lower() == "true"
        headers = {"Authorization": f"Bearer {self.token}"}
        async with (
            _ipv4_session(_API_TIMEOUT) as session,
            session.put(
                url=f"{self.api_url}contents/{contentId}/update",
                json={"attribute": option, "attributeValue": value},
                headers=headers,
            ) as resp,
        ):
            return await self.__resp_handler(await resp.json(content_type=None))

    @retry(
        wait=wait_exponential(multiplier=2, min=4, max=8),
        stop=stop_after_attempt(3),
        retry=retry_if_exception_type(Exception),
    )
    async def upload_aiohttp(self, url, file_path, req_file, data):
        self.last_uploaded = 0
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        with ProgressFileReader(
            filename=file_path, read_callback=self._progress_callback
        ) as file:
            form = FormData()
            for key, value in data.items():
                form.add_field(key, str(value))
            form.add_field(
                req_file, file, filename=ospath.basename(file_path)
            )
            async with _ipv4_session(_UPLOAD_TIMEOUT) as session:
                async with session.post(url, data=form, headers=headers) as resp:
                    if resp.status == 200:
                        try:
                            return await resp.json(content_type=None)
                        except (ContentTypeError, JSONDecodeError):
                            return {
                                "status": "ok",
                                "data": {"downloadPage": "Uploaded"},
                            }
                    else:
                        raise Exception(f"HTTP {resp.status}: {await resp.text()}")
        return None

    async def create_folder(self, parentFolderId, folderName=None, public=True):
        if not self.token:
            raise Exception("GoFile API token not found!")
        headers = {"Authorization": f"Bearer {self.token}"}
        body = {"parentFolderId": parentFolderId, "public": bool(public)}
        if folderName:
            body["folderName"] = folderName
        async with (
            _ipv4_session(_API_TIMEOUT) as session,
            session.post(
                url=f"{self.api_url}contents/createFolder",
                json=body,
                headers=headers,
            ) as resp,
        ):
            return await self.__resp_handler(await resp.json(content_type=None))

    async def upload_file(
        self,
        path: str,
        folderId: str = "",
        description: str = "",
        password: str = "",
        tags: str = "",
        expire: str = "",
    ):
        if password and len(password) < 4:
            raise ValueError("Password Length must be greater than 4")
        req_dict = {}
        if folderId:
            req_dict["folderId"] = folderId
        if self.token:
            req_dict["token"] = self.token
        if self.listener.is_cancelled:
            return None
        last_err = None
        for url in await self._get_upload_urls():
            if self.listener.is_cancelled:
                return None
            try:
                upload_file = await self.upload_aiohttp(
                    url,
                    path,
                    "file",
                    req_dict,
                )
                return await self.__resp_handler(upload_file)
            except Exception as e:
                last_err = e
                LOGGER.warning(f"GoFile upload via {url} failed: {e}")
        raise last_err or ValueError("All GoFile upload servers failed")

    async def _upload_dir(
        self, input_directory, parent_folder_id=None, root_folder_id=None
    ):
        if parent_folder_id is None:
            if self.folder_id:
                parent_folder_id = self.folder_id
                main_folder_code = self.folder_id
            else:
                if root_folder_id is None:
                    account_data = await self.__getAccount()
                    root_folder_id = account_data["rootFolder"]
                folder_data = await self.create_folder(
                    root_folder_id,
                    self.folder_name or ospath.basename(input_directory),
                    public=True,
                )
                parent_folder_id = folder_data.get("id") or folder_data["folderId"]
                main_folder_code = folder_data["code"]
        else:
            main_folder_code = None

        folder_ids = {".": parent_folder_id}
        for root, _dirs, files in await sync_to_async(oswalk, input_directory):
            if self.listener.is_cancelled:
                break
            rel_path = ospath.relpath(root, input_directory)
            current_folder_id = folder_ids.get(
                ospath.dirname(rel_path), parent_folder_id
            )
            if rel_path != ".":
                folder_name = ospath.basename(rel_path)
                curr_folder_data = await self.create_folder(
                    current_folder_id, folder_name, public=True
                )
                curr_folder_id = (
                    curr_folder_data.get("id") or curr_folder_data["folderId"]
                )
                folder_ids[rel_path] = curr_folder_id
                current_folder_id = curr_folder_id
                self.total_folders += 1
            for file in files:
                if self.listener.is_cancelled:
                    break
                file_path = ospath.join(root, file)
                await self.upload_file(file_path, current_folder_id)
                self.total_files += 1
        return main_folder_code

    async def _validate_token(self):
        if not self.token:
            LOGGER.info("GoFile token not configured — creating guest account for upload.")

    async def _upload_process(self):
        try:
            account_data = await self.__getAccount()
        except Exception as e:
            raise Exception(f"GoFile Account Error: {e}") from e

        root_folder = (account_data or {}).get("rootFolder", "")
        if await aiopath.isfile(self._path):
            folder_id = self.folder_id
            folder_code = ""
            if not folder_id and self.auto_create and self.token and root_folder:
                folder_data = await self.create_folder(
                    root_folder, self.folder_name or None, public=True
                )
                folder_id = folder_data.get("id") or folder_data["folderId"]
                folder_code = folder_data.get("code", "")
            else:
                folder_id = folder_id or root_folder
            file_result = await self.upload_file(path=self._path, folderId=folder_id)
            if file_result and file_result.get("downloadPage"):
                link = (
                    f"https://gofile.io/d/{folder_code}"
                    if folder_code
                    else file_result["downloadPage"]
                )
                mime_type = "File"
                self.total_files = 1
            else:
                raise ValueError("Failed to upload file to GoFile")
        elif await aiopath.isdir(self._path):
            folder_code = await self._upload_dir(
                self._path, root_folder_id=root_folder or None
            )
            if folder_code:
                link = f"https://gofile.io/d/{folder_code}"
                mime_type = "Folder"
            else:
                raise ValueError("Failed to upload folder to GoFile")
        else:
            raise ValueError("Invalid file path!")

        if self.listener.is_cancelled:
            return

        LOGGER.info(f"Uploaded To GoFile: {self.listener.name}")
        await self.listener.on_upload_complete(
            link,
            self.total_files,
            self.total_folders,
            mime_type,
            dir_id="",
        )
