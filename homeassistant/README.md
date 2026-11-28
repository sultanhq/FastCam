# Home Assistant

## Option A — discovery (recommended)

Install the optional FastCam integration into HA itself. No separate service or Nimbus gateway.

- In HACS add https://github.com/sultanhq/FastCam as a custom Integration repository, then install FastCam (if HACS requires a release, use the manual copy below).
- Alternatively copy custom_components/fastcam from this repo into /config/custom_components/fastcam and restart HA.
- FastCam advertises _fastcam._tcp.local. over mDNS when discovery is enabled. HA Settings → Devices & services should offer a discovered device on the same multicast-capable LAN. If not, Add Integration → FastCam and enter its address.
- Confirm the camera IP/hostname and enter the configured control token. Discovery does not publish credentials.
- Each device exposes a camera, image settings, LED, metrics and restore-defaults button. Settings polls are consolidated to one request per minute; camera connections are on demand. Changes save persistently and disconnect existing video so it can reconnect with new settings. This is intentional.
- A DHCP reservation is recommended. Do not expose camera HTTP ports to the Internet. mDNS may not traverse VLANs.

## Option B — built-in MJPEG and YAML controls

HA removed MJPEG camera YAML configuration in 2022.5. Add the built-in **MJPEG IP Camera** integration from Settings → Devices & services. MJPEG URL: http://CAMERA_IP:81/stream. Leave still-image URL blank (HA may grab a temporary stream; this will not work while Frigate owns the video).

Copy fastcam.yaml into /config/packages/fastcam.yaml. Enable packages under your existing homeassistant section:

    homeassistant:
      packages: !include_dir_named packages

Add to secrets.yaml (substitute your camera address and token):

    fastcam_status_url: "http://CAMERA_IP/api/settings"
    fastcam_led_url: "http://CAMERA_IP/api/led"
    fastcam_token: "YOUR_PRIVATE_TOKEN"

Validate HA configuration before restart. Do not use both Option A and B simultaneously for the same camera; they would duplicate entities and polling. For multiple manual YAML cameras, use distinct names, entity IDs, unique IDs and secrets.

## Frigate

Use the direct HTTP input (no RTSP server), for example:

    cameras:
      fastcam:
        ffmpeg:
          inputs:
            - path: http://CAMERA_IP:81/stream
              input_args: preset-http-mjpeg-generic
              roles:
                - detect

Adapt to your actual Frigate version and recording requirements. JPEG decoding for detection is required; compatible recording/playback may require H.264 encoding in Frigate. That is optional host-side processing, not part of FastCam.

## Single-consumer restriction

One active video consumer. If Frigate is connected, HA can still adjust settings and read status but direct HA video and snapshots will be busy/unavailable. Stop Frigate before opening direct HA video or VLC. The native HA frontend may make still-image requests; these are rejected while streaming, not serviced by another capture. No caching/proxy service on Nimbus. HA's built-in HTTP proxy is used only to present video in HA, without changing its codec.

Integration code is experimental until verified on a running HA installation.
