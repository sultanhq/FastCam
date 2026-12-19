# Experimental OTA v0.8.21.13

This is an **opt-in, trusted-LAN-only** experiment based on the DVP14
branch. Stock builds remain single-app and do not register OTA routes.
Do not relocate the camera until the actual camera passes the migration,
rollback and streaming checks below.

## Flash layout

4 MiB flash, 1,984 KiB per app slot. The measured v0.8.21.12 image was
approximately 979 KiB; OTA adds code, so check the new actual size.
Preserve the IDF 5.4.2 stock NVS (0x9000, 24 KiB) and PHY (0xf000,
4 KiB) regions. ota_0 starts at the original app offset 0x10000.
ota_1 starts at 0x200000. OTA metadata uses 0x3f0000–0x3f1fff.
There is no factory slot; rollback uses the preceding confirmed app.
The bootloader with rollback enabled initializes the first OTA slot as
valid on blank metadata. Upload is refused unless the running slot is
reported VALID and the inactive slot matches the expected layout.

## One-time USB migration (keep camera accessible)

1. Stop Frigate and any other viewers. Before building or flashing,
   keep a private copy of the current sdkconfig, original binary, bootloader,
   partition table and flash arguments. Check the **actual existing** table
   with the ESP-IDF partition tool:
   `python "$IDF_PATH/components/partition_table/gen_esp32part.py" build/partition_table/partition-table.bin`.
   Only proceed if NVS/PHY and app offsets match the above.
2. Back up the physical 4 MiB flash over serial to a protected local file
   with esptool (`umask 077; esptool.py --port /dev/ttyUSB0 read_flash 0 0x400000 fastcam-before-ota.bin`).
   The backup may contain passwords, token and firmware; never upload it.
   Keep it off Git. Verify the backup length is 4194304 bytes. Record the
   working configuration and camera settings separately.
3. In a fresh disposable ESP-IDF 5.4.2 container working with your existing
   private sdkconfig, undo a previously applied lifecycle patch **before**
   reconfiguring. Apply only `python tools/apply_profile.py ota`; this
   preserves camera/network settings and secrets. Set a new randomly
   generated strong control token in menuconfig (16–127 printable ASCII
   characters; update Frigate/HA control scripts if they use the old token).
   Credentials are compiled into the app, not carried over by OTA. Reuse
   the same private sdkconfig for subsequent updates. Do not use CI firmware.
4. Reconfigure and reapply the same pinned SDK/component patches used for
   your actual DVP14 reference. For the tested profile use:
   ```sh
   idf.py fullclean
   idf.py reconfigure
   python tools/jpeg_buffer.py --percent 200
   python tools/dma_ring.py --ring-kib 56 --block-kib 8
   python tools/camera_diagnostics.py --integrity-detail
   python tools/lwip_newreno.py newreno
   python tools/camera_lifecycle.py lifecycle
   idf.py build
   python tools/camera_lifecycle.py check-lifecycle
   python tools/lwip_newreno.py check-newreno
   python "$IDF_PATH/components/partition_table/gen_esp32part.py" build/partition_table/partition-table.bin
   ls -lh build/esp32_fastcam.bin
   cat build/flash_args
   ```
   If managed sources remain patched, check/restore them in the documented
   order rather than blindly applying another patch. Verify DVP14, camera
   timing diagnostics, DMA56/block8, JPEG200%, TX16/SND32120/BA12, Timer50,
   NewReno and your existing startup seed setting. Confirm the generated
   partition table and flash arguments place bootloader, table and app at
   their expected addresses, and do not write to NVS/PHY. **Do not erase
   all flash.** Initial migration requires blank OTA metadata: after
   backup and only on this exact layout, erase the 8 KiB metadata region
   using `esptool.py --port /dev/ttyUSB0 erase_region 0x3f0000 0x2000`,
   then `idf.py -p /dev/ttyUSB0 -b 115200 flash` (not app-flash).
   If any configured flash argument would overwrite NVS or outside the
   intended partitions, stop. Do not repeat this metadata erase on later
   updates; this is the initial USB migration only.
5. Confirm settings were preserved and the camera is reachable, status
   reports ota_0 and can_update=true, and capture/stream works. Check
   the boot log and compare the heap/stack, JPEG integrity and FPS to the
   non-OTA DVP14 reference. OTA builds do not automatically erase NVS on
   initialization errors; recover with the private backup if necessary.

## Version-aware build and deploy helper

See [versioned deployment](deploy.md) for selecting an exact Git version,
building privately on Nimbus, listing retained firmware artifacts and
initiating a manual-confirmation OTA trial with one command.

## Updating from Nimbus

Stop camera consumers first. Build an OTA-enabled **app-only** binary
with the same private Wi-Fi configuration/token and layout. Do not upload
bootloader.bin, partition-table.bin, a merged flash image, or stock firmware.
The tool prompts for the token or reads FASTCAM_TOKEN; avoid putting it
in shell history.

```sh
python3 tools/ota_update.py 192.168.4.85 status
python3 tools/ota_update.py 192.168.4.85 upload build/esp32_fastcam.bin
```

Upload rejects a busy camera or pending/unverified firmware, an invalid
length, incorrect SHA256, missing OTA marker, wrong project or invalid ESP
image. The inactive slot alone is written. A verified image is selected
for boot and the camera resets. A lost upload response is ambiguous: the
CLI checks the newly running slot and ELF SHA, never retries automatically.
A new image has up to 180 seconds from startup to prove it is working.
Test a short (e.g. 20-second) actual FFmpeg stream and stop all clients,
then run the exact confirmation command printed by the CLI. Confirmation
requires the exact running ELF SHA, ready state and idle camera. Never
confirm merely because the HTTP endpoint responds. Do not change
persistent settings during a trial. If the token or Wi-Fi differs, do
not confirm: allow the deadline or reset rollback.

Keep the first camera accessible and deliberately perform a *different*
OTA build (different ELF hash) without confirming: after approximately
180 seconds expect the old slot/hash to return. Then repeat, verify live
video and confirm. Verify another update works in the opposite direction.
Exercise invalid token, invalid hash, interrupted upload and busy-camera
rejection without changing the selected boot slot. Test power loss/reset
during the pending trial while USB recovery remains available. Compare
idle and active heap/stack (particularly control stack), thermal behavior,
capture FPS and decoded FPS with OTA disabled before relocation. The
deadline task exists only during an unconfirmed boot; a completely hung
application still needs watchdog or power/reset. Rollback does not protect
against corruption of the bootloader, partition table, physical flash or
incompatible NVS schema. No signature/Secure Boot or TLS is configured:
the SHA checks transfer integrity, not publisher authenticity. The marker
helps reject a non-OTA build, not malicious code. Anyone with the token on
an untrusted network could upload arbitrary compatible firmware. Keep the
camera on a trusted isolated LAN, no WAN port forwards.

## Recovery

If OTA fails but camera responds, inspect status; do not erase metadata or
blindly retry. Before confirmation, a reset or unconfirmed-boot deadline
normally returns to the prior valid slot. If bootloader/partition migration
fails, reconnect USB and restore the private exact 4 MiB backup
(`esptool.py --port /dev/ttyUSB0 write_flash 0 fastcam-before-ota.bin`)
or the previous complete USB build/partition table. Restoration writes
the saved NVS state as well. This has not been validated on real hardware
by CI. Keep a serial recovery path until all acceptance checks pass.
