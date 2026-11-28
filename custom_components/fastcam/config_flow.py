"""Manual setup and mDNS discovery with user-confirmed authentication."""
import asyncio
import aiohttp
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import FastCamAPI
from .const import DOMAIN


class FastCamConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_zeroconf(self, discovery_info):
        self._host = str(discovery_info.host)
        try:
            data = await FastCamAPI(async_get_clientsession(self.hass), self._host, "").settings()
            if data.get("stream_port") != 81 or not data.get("id"):
                return self.async_abort(reason="not_fastcam")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
            return self.async_abort(reason="cannot_connect")
        await self.async_set_unique_id(data["id"])
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"host": self._host}
        return await self.async_step_user()

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            host = user_input["host"].strip()
            try:
                data = await FastCamAPI(async_get_clientsession(self.hass), host, user_input["token"]).verify()
            except PermissionError:
                errors["base"] = "invalid_auth"
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
                errors["base"] = "cannot_connect"
            else:
                if self.unique_id is not None and self.unique_id != data["id"]:
                    return self.async_abort(reason="not_fastcam")
                await self.async_set_unique_id(data["id"])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"FastCam {data['id'][-6:]}", data={"host": host, "token": user_input["token"]}
                )
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Required("host", default=getattr(self, "_host", "")): str,
                vol.Required("token"): str,
            }),
            errors=errors,
        )
