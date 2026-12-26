# Klipper Calibration CameraSaver

[![Plugin Tests](https://github.com/Misunderstood-Wookiee/Klipper-Calibration-CameraSaver/actions/workflows/tests.yml/badge.svg?branch=main&event=push)](https://github.com/Misunderstood-Wookiee/Klipper-Calibration-CameraSaver/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![AI-assisted: GitHub Copilot](https://img.shields.io/badge/AI--assisted-GitHub%20Copilot-blue)](#ai-transparency)

A Klipper/Klippy plugin that temporarily stops a camera service during
calibration, then starts it again. It uses
[Moonraker's](https://github.com/Arksine/moonraker) service-control API; it does
**not** require the G-code shell-command extension.

> [!WARNING]
> The original printer-specific version was physically tested with Klipper,
> Moonraker, Crowsnest and a Beacon probe on one printer. This standalone
> version has not yet been hardware validated. Keep the printer attended and
> clear of obstructions when testing operations involving motion.

## What it does

- Pauses an active camera service during the supported calibrations listed
  below. It controls Crowsnest by default, or another systemd camera service
  that Moonraker can control.
- Restores the service after the operation, and waits for a successful webcam
  snapshot before continuing. If the service was already inactive, it leaves
  it inactive.
- Skips automatic suspension when Klipper's `print_stats` reports a print as
  active or paused, unless you explicitly use the print-start commands below.
  External print sources that do not update `print_stats` are not protected by
  this check.
- Tries to restore the service if a command fails or Klipper exits. If recovery
  fails, a separate watchdog keeps retrying; it cannot guarantee recovery if
  the operating system or Moonraker is unavailable.

### Supported calibrations

| Tool | Calibration | Commands |
| --- | --- | --- |
| [Klipper](https://github.com/Klipper3d/klipper) | Z homing without Beacon or Cartographer homing, bed mesh, input shaping and resonance testing | `G28`, `G28.1`, `BED_MESH_CALIBRATE`, `SHAPER_CALIBRATE`, `RESHAPER_CALIBRATE`, `TEST_RESONANCES` |
| [Beacon](https://github.com/beacon3d/beacon_klipper) | Probe calibration | `BEACON_CALIBRATE`, `BEACON_AUTO_CALIBRATE` |
| [Cartographer](https://github.com/Cartographer3D/cartographer-klipper) | Probe calibration, backlash estimation and threshold scanning | `CARTOGRAPHER_CALIBRATE`, `CARTOGRAPHER_ESTIMATE_BACKLASH`, `CARTOGRAPHER_THRESHOLD_SCAN` (also `SCANNER_` equivalents) |
| [Shake&Tune](https://github.com/Frix-x/klippain-shaketune) | Frequency excitation, axes mapping, belt comparison, shaper calibration and vibrations profile | `EXCITATE_AXIS_AT_FREQ`, `AXES_MAP_CALIBRATION`, `COMPARE_BELTS_RESPONSES`, `AXES_SHAPER_CALIBRATION`, `CREATE_VIBRATIONS_PROFILE` |

`RESHAPER_CALIBRATE` is supported when a configuration renames Klipper's
`SHAPER_CALIBRATE` command, as [FreeDi](https://github.com/Phil1988/FreeDi)
does. Shake&Tune commands with a leading underscore are also supported. X-only
or Y-only homing does not pause the camera. Homing also leaves it on when
Beacon's homing helper is enabled, or when Cartographer is the active probe
and `[stepper_z]` uses
`endstop_pin: probe:z_virtual_endstop`. For Cartographer, this supports the
legacy `[cartographer]` module and `[scanner]` configured with
`sensor: cartographer` or `sensor_alt: cartographer`. Bed mesh and the other
listed calibrations still pause it.
An explicit print-start camera pause remains in effect until its `END` marker.
The plugin wraps only listed commands that are registered when Klipper becomes
ready; installing this plugin does not install those tools or enable other
calibration commands.

For manual `BEACON_CALIBRATE`, `CARTOGRAPHER_CALIBRATE` or
`SCANNER_CALIBRATE`, the camera returns while you adjust the nozzle and pauses
again while `ACCEPT` or `NEXT` performs the measurement.

## Requirements

1. A Linux printer host running Klipper with Python 3.9 or newer, Moonraker and
   a configured `[virtual_sdcard]` (which provides Klipper's print state).
2. A systemd-managed camera service, such as
   [Crowsnest](https://github.com/mainsail-crew/crowsnest), that Moonraker can
   control. Stopping the service stops **all** cameras managed by that service.
3. A working snapshot URL accessible from the printer host without interactive
   authentication. The default is `http://127.0.0.1:8080/?action=snapshot`.
4. SSH access to the printer and permission to edit its Klipper configuration.

> [!WARNING]
> Stopping the camera service stops all cameras it manages. Do not rely on
> those cameras for monitoring while the service is stopped.

The example paths below are for a standard installation with Klipper in
`~/klipper` and configuration in `~/printer_data/config`. Substitute the
actual paths for your printer if they differ. The configuration, Klipper,
Moonraker and the camera service must be on the same host for the default
addresses and service control to work.

## Installation

1. Connect to the printer with SSH. Replace the example host and user:

   ```sh
   ssh your-user@your-printer
   ```

2. Get a copy of this repository onto the printer. For a published Git
   repository, replace `<repository-url>` with its actual URL:

   ```sh
   git clone <repository-url> ~/Klipper-Calibration-CameraSaver
   ```

   Alternatively, copy the complete repository folder to
   `~/Klipper-Calibration-CameraSaver`. Do not delete or move it after creating
   the link in the next step.

3. Link the plugin into Klipper. If the destination already exists, stop and
   inspect it instead of overwriting it:

   ```sh
   test ! -e ~/klipper/klippy/extras/calibration_camera.py &&
   test ! -L ~/klipper/klippy/extras/calibration_camera.py &&
   ln -s "$HOME/Klipper-Calibration-CameraSaver/klippy/extras/calibration_camera.py" \
     "$HOME/klipper/klippy/extras/calibration_camera.py"
   ```

4. Copy the example configuration. If the destination already exists, do not
   overwrite it; add or merge the `[calibration_camera]` section manually.

   ```sh
   test ! -e ~/printer_data/config/calibration_camera.cfg &&
   cp ~/Klipper-Calibration-CameraSaver/config/calibration_camera.cfg \
     ~/printer_data/config/calibration_camera.cfg
   ```

5. Add this line to `~/printer_data/config/printer.cfg`:

   ```ini
   [include calibration_camera.cfg]
   ```

6. If needed, edit `~/printer_data/config/calibration_camera.cfg` and uncomment
   the relevant settings:

   | Option | Default | Purpose |
   | --- | --- | --- |
   | `moonraker_url` | `http://127.0.0.1:7125` | Moonraker URL reachable by Klipper. |
   | `snapshot_url` | `http://127.0.0.1:8080/?action=snapshot` | Working camera snapshot URL. |
   | `service` | `crowsnest` | Service name listed by Moonraker. |
   | `watchdog_log` | `~/printer_data/logs/calibration_camera.log` | Watchdog log; its directory must exist and be writable. |

7. Check access from the printer host, using your configured URLs:

   ```sh
   curl -fsS http://127.0.0.1:7125/machine/system_info
   curl -fsS 'http://127.0.0.1:8080/?action=snapshot' -o /dev/null
   ```

   In the first response, find your service under `service_state`. Moonraker
   must allow the local Klipper process to call its service-control API and
   must allow the named service. If either check fails, fix Moonraker or the
   camera setup before continuing. If Moonraker requires API authentication
   from the local host, configure trusted local access; this plugin does not
   send an API key.

8. While the printer is idle, restart the Klipper **service** using
   Moonraker's service controls or, on a standard installation:

   ```sh
   sudo systemctl restart klipper
   ```

   Confirm Klipper returns to **Ready**. A console `RESTART` may leave an older
   version of the Python plugin loaded.

9. With the printer idle and the webcam running, send this command in the
   Klipper console. It does not move the printer:

   ```gcode
   _CALIBRATION_CAMERA_BEGIN
   ```

   Confirm the console reports that the service was paused. Then immediately
   send:

   ```gcode
   _CALIBRATION_CAMERA_END
   ```

   Confirm the console reports that the service was restored and the webcam
   image returns. Always send the `END` command after `BEGIN`, even if the
   camera was already inactive. If restoration fails, follow Troubleshooting.
   To test a real calibration afterwards, make sure the printer is clear,
   properly configured and attended before starting any motion.

## Print-start calibration

Automatic wrapping deliberately skips normal commands while a print is active
or paused. To allow camera suspension during your existing print-start
calibration, put the following markers **around your own calibration commands**
in your existing start G-code or `PRINT_START` macro:

```gcode
; Put your existing G28 homing here, before BEGIN.
_CALIBRATION_CAMERA_BEGIN
; Your existing calibration commands go here.
_CALIBRATION_CAMERA_END
; Purge and print commands must be after the END marker.
```

> [!IMPORTANT]
> Keep the markers paired. Put homing before `BEGIN` to keep the camera on
> during homing, and put purge and print commands after `END`. Do not place
> heating or long waits inside the pair unless you want the webcam off for that
> time. If the service was initially active, `END` waits for it and the
> snapshot to return before subsequent commands, including purge, run. If it
> was already inactive, the plugin leaves it inactive. The commands do not
> perform calibration by themselves.

## Troubleshooting

- **Klipper won't start:** check the symlink, include path, config section and
  Klipper log. Remove the include and restart Klipper if you need to disable
  the plugin.
- **Camera never pauses:** confirm the operation is one of the supported
  commands, the service is active, and the printer is not printing or paused
  outside the explicit print-start markers. Check the Klipper console.
- **Service or snapshot error:** verify step 7, Moonraker's service permissions
  and the configured URL. If restoration fails, calibration or print startup
  stops rather than continuing as if the webcam returned.
- **Service will not restart immediately:** systemd can rate-limit repeated
  starts. The watchdog retries and logs errors to `watchdog_log`; check
  `systemctl status crowsnest` or substitute your service name.
- **Recovery needs attention:** start the service using your usual Moonraker
  interface or system administrator procedure, then verify the snapshot. Do
  not repeatedly issue start/stop commands while the watchdog is recovering.

## Updating and removal

To update, update the repository checkout on the printer, review the changes,
and restart the Klipper service while idle, as in installation step 8. The
symlink points into that checkout, so removing the checkout breaks the plugin.

To remove the plugin, remove the include from `printer.cfg`, remove the
`calibration_camera.cfg` section or file, and restart Klipper while idle. Once
it is ready, remove only the symlink at
`~/klipper/klippy/extras/calibration_camera.py` and the repository checkout if
you no longer need it. Keep your backups.

## Tests

Run the dependency-free unit tests locally from the repository root:

```sh
python -m unittest discover -s tests -v
```

GitHub Actions runs the same tests on Linux when this repository is pushed.
Mocked tests do not replace testing on a real, safely attended printer.

## AI transparency

GitHub Copilot was used to assist with development and documentation.
Automated tests do not guarantee safe or correct operation on every printer.

## License

This project is licensed under the [MIT License](LICENSE).
