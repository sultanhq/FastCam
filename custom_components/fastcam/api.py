"""Small direct HTTP client; never transcodes video."""
import asyncio

from aiohttp import ClientTimeout
from yarl import URL


class FastCamAPI:
    def __init__(self, session, host, token):
        self.session = session
        self.base = URL.build(scheme="http", host=host)
        self.headers = {"X-FastCam-Token": token}

    @property
    def stream_url(self):
        return str(self.base.with_port(81).with_path("/stream"))

    async def settings(self):
        async with self.session.get(
            self.base.with_path("/api/settings"), timeout=ClientTimeout(total=8),
            allow_redirects=False,
        ) as response:
            response.raise_for_status()
            return await response.json()

    async def verify(self):
        data = await self.settings()
        if not isinstance(data.get("id"), str) or data.get("stream_port") != 81:
            raise ValueError("Not a FastCam device")
        async with self.session.get(
            self.base.with_path("/api/auth"), headers=self.headers,
            timeout=ClientTimeout(total=8), allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise PermissionError("Invalid control token")
        return data

    async def set(self, key, value):
        async with self.session.post(
            self.base.with_path("/api/settings"), headers=self.headers,
            data=f"{key}={int(value)}", timeout=ClientTimeout(total=10),
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"FastCam settings HTTP {response.status}")
            return await response.json()

    async def led(self, value):
        async with self.session.post(
            self.base.with_path("/api/led"), headers=self.headers,
            data=str(int(value)), timeout=ClientTimeout(total=8),
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"FastCam LED HTTP {response.status}")
            return await response.json()

    async def image(self):
        async with self.session.get(
            self.base.with_path("/api/snapshot"), headers=self.headers,
            timeout=ClientTimeout(total=8), allow_redirects=False,
        ) as response:
            if response.status == 409:
                return None  # Another video client owns the sensor.
            response.raise_for_status()
            return await response.read()
