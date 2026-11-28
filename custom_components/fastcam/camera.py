"""Native MJPEG proxy, no HLS or re-encoding."""
import asyncio
import aiohttp
from aiohttp import ClientTimeout, web

from homeassistant.components.camera import Camera
from homeassistant.helpers.aiohttp_client import async_aiohttp_proxy_web
from .const import DOMAIN
from .entity import FastCamEntity


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([FastCamCamera(hass.data[DOMAIN][entry.entry_id])])


class FastCamCamera(FastCamEntity, Camera):
    def __init__(self, coordinator):
        Camera.__init__(self)
        FastCamEntity.__init__(self, coordinator, "camera", "Video")

    async def async_camera_image(self, width=None, height=None):
        # Idle snapshot only: no competing video stream or frame cache.
        try:
            return await self.coordinator.api.image()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None

    async def handle_async_mjpeg_stream(self, request):
        api = self.coordinator.api
        stream = api.session.get(api.stream_url, timeout=ClientTimeout(total=None, sock_connect=8, sock_read=8),
                                 allow_redirects=False)
        return await async_aiohttp_proxy_web(self.hass, request, stream)
