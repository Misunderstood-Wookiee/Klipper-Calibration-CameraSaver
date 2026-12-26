import importlib.util
import http.server
import json
import os
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


PATH = Path(__file__).resolve().parents[1] / "klippy" / "extras" / "calibration_camera.py"
spec = importlib.util.spec_from_file_location("calibration_camera", PATH)
camera = importlib.util.module_from_spec(spec)
spec.loader.exec_module(camera)


class CommandError(Exception):
    pass


class FakeReactor:
    def __init__(self):
        self.time = 0

    def monotonic(self):
        return self.time

    def pause(self, until):
        self.time = until


class FakeGCode:
    def __init__(self):
        self.commands = {}
        self.scripts = []

    def register_command(self, name, handler):
        if handler is None:
            return self.commands.pop(name, None)
        self.commands[name] = handler

    def run_script_from_command(self, script):
        self.scripts.append(script)

    def respond_info(self, message):
        pass


class FakePrinter:
    command_error = CommandError

    def __init__(self):
        self.reactor = FakeReactor()
        self.gcode = FakeGCode()
        self.state = "standby"
        self.beacon = None
        self.objects = {}

    def get_reactor(self):
        return self.reactor

    def register_event_handler(self, event, handler):
        pass

    def lookup_object(self, name, default=None):
        if name == "gcode":
            return self.gcode
        if name == "print_stats":
            return self
        if name == "beacon":
            return self.beacon
        return self.objects.get(name, default)

    def get_status(self, eventtime):
        return {"state": self.state}


class FakeConfig:
    def __init__(self, printer, options=None, sections=None):
        self.printer = printer
        self.options = options or {}
        self.sections = sections or {}

    def get_printer(self):
        return self.printer

    def get(self, name, default=None):
        return self.options.get(name, default)

    def has_section(self, name):
        return name in self.sections

    def getsection(self, name):
        return FakeConfig(self.printer, self.sections[name])


class FakeCommand:
    def __init__(self, **params):
        self.params = params

    def get(self, name, default=None):
        return self.params.get(name, default)


class CalibrationCameraTests(unittest.TestCase):
    def setUp(self):
        self.printer = FakePrinter()
        self.guard = camera.CalibrationCamera(FakeConfig(self.printer))
        self.actions = []
        self.reader = None
        self.fail_action = None
        self.active = True
        self.guard.control = self.control

    def tearDown(self):
        self.guard.close_watchdog()
        if self.reader is not None:
            os.close(self.reader)

    def control(self, action):
        self.actions.append(action)
        if action == self.fail_action:
            raise CommandError("camera control failed")
        if action == "status":
            return "active" if self.active else "inactive"
        return ""

    def launch_watchdog(self, args, **kwargs):
        self.reader = os.dup(int(args[-2]))
        os.write(int(args[-1]), b"1")

        class Child:
            def poll(self):
                return None

        return Child()

    @patch.object(camera.subprocess, "Popen")
    def test_nested_calibration_restores_camera_only_after_last_operation(self, popen):
        popen.side_effect = self.launch_watchdog
        self.assertTrue(self.guard.begin(startup=True))
        self.assertTrue(self.guard.begin())
        self.guard.end()
        self.assertEqual(self.actions, ["status", "stop"])
        self.guard.end()
        self.assertEqual(self.actions, ["status", "stop", "start"])
        self.assertEqual(os.read(self.reader, 1), b"1")

    def test_active_print_or_paused_print_does_not_disable_camera(self):
        for state in ("printing", "paused"):
            with self.subTest(state=state):
                self.printer.state = state
                self.assertFalse(self.guard.begin())
        self.assertEqual(self.actions, [])

    def test_camera_already_off_is_left_off(self):
        self.active = False
        self.assertFalse(self.guard.begin())
        self.guard.end()
        self.assertEqual(self.actions, ["status"])

    def test_camera_in_transition_does_not_start_calibration(self):
        self.guard.control = lambda action: "deactivating"
        with self.assertRaisesRegex(CommandError, "deactivating"):
            self.guard.begin(startup=True)

    def test_missing_print_state_is_reported(self):
        original_lookup = self.printer.lookup_object
        self.printer.lookup_object = lambda name, default=None: (
            None if name == "print_stats" else original_lookup(name, default)
        )
        with self.assertRaisesRegex(CommandError, "virtual_sdcard"):
            self.guard.begin()

    @patch.object(camera.subprocess, "Popen")
    def test_restart_failure_propagates_and_signals_watchdog(self, popen):
        popen.side_effect = self.launch_watchdog
        self.guard.begin(startup=True)
        self.fail_action = "start"
        with self.assertRaises(CommandError):
            self.guard.end()
        self.assertEqual(os.read(self.reader, 1), b"")
        self.assertIsNone(self.guard.watchdog_fd)

    @patch.object(camera.subprocess, "Popen")
    def test_stop_failure_signals_watchdog_and_stops_calibration(self, popen):
        popen.side_effect = self.launch_watchdog
        self.fail_action = "stop"
        with self.assertRaises(CommandError):
            self.guard.begin(startup=True)
        self.assertEqual(os.read(self.reader, 1), b"")
        self.assertIsNone(self.guard.watchdog_fd)

    @patch.object(camera.subprocess, "Popen")
    def test_command_error_during_print_start_restores_camera(self, popen):
        popen.side_effect = self.launch_watchdog
        self.guard.begin(startup=True)
        self.guard.on_error()
        self.assertEqual(self.actions, ["status", "stop", "start"])
        self.assertEqual(os.read(self.reader, 1), b"1")
        self.assertEqual(self.guard.depth, 0)

    @patch.object(camera.subprocess, "Popen")
    def test_shutdown_leaves_recovery_to_watchdog(self, popen):
        popen.side_effect = self.launch_watchdog
        self.guard.begin(startup=True)
        self.guard.on_shutdown()
        self.assertEqual(os.read(self.reader, 1), b"")
        self.assertEqual(self.guard.depth, 0)

    @patch.object(camera.subprocess, "Popen")
    def test_calibration_failure_restores_camera(self, popen):
        popen.side_effect = self.launch_watchdog

        def fail(gcmd):
            raise CommandError("calibration failed")

        self.printer.gcode.commands["BED_MESH_CALIBRATE"] = fail
        self.guard.wrap_commands()
        with self.assertRaisesRegex(CommandError, "calibration failed"):
            self.printer.gcode.commands["BED_MESH_CALIBRATE"](None)
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_homing_only_pauses_camera_for_z(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.gcode.commands["G28"] = lambda gcmd: None
        self.printer.gcode.commands["G28.1"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand(X="0"))
        self.printer.gcode.commands["G28.1"](FakeCommand(Y="0"))
        self.assertEqual(self.actions, [])
        self.printer.gcode.commands["G28"](FakeCommand(Z="0"))
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_homing_without_axis_pauses_camera(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.gcode.commands["G28"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_beacon_homing_keeps_camera_on_but_bed_mesh_pauses_it(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.beacon = SimpleNamespace(homing_helper=object())
        calls = []

        def home_all(gcmd):
            calls.append("G28")
            self.printer.gcode.commands["G28.1"](FakeCommand(Z="0"))

        self.printer.gcode.commands["G28"] = home_all
        self.printer.gcode.commands["G28.1"] = lambda gcmd: calls.append("G28.1")
        self.printer.gcode.commands["BED_MESH_CALIBRATE"] = lambda gcmd: calls.append("mesh")
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand())
        self.printer.gcode.commands["G28.1"](FakeCommand(Z="0"))
        self.assertEqual(self.actions, [])
        self.assertEqual(calls, ["G28", "G28.1", "G28.1"])
        self.printer.gcode.commands["BED_MESH_CALIBRATE"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_beacon_homing_keeps_explicit_print_start_guard_active(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.beacon = SimpleNamespace(homing_helper=object())
        self.printer.gcode.commands["G28"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.guard.begin(startup=True)
        self.printer.gcode.commands["G28"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop"])
        self.guard.end()
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_beacon_without_homing_helper_still_pauses_for_z_homing(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.beacon = SimpleNamespace(homing_helper=None)
        self.printer.gcode.commands["G28"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand(Z="0"))
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_cartographer_homing_keeps_camera_on_and_mesh_still_pauses(self, popen):
        popen.side_effect = self.launch_watchdog
        cartographer = object()
        self.printer.objects.update({
            "cartographer": cartographer,
            "probe": SimpleNamespace(cartographer=cartographer),
        })
        self.guard = camera.CalibrationCamera(FakeConfig(self.printer, sections={
            "stepper_z": {"endstop_pin": "probe:z_virtual_endstop"},
        }))
        self.guard.control = self.control
        self.printer.gcode.commands["G28"] = lambda gcmd: None

        def calibrate_mesh(gcmd):
            self.printer.gcode.commands["G28"](FakeCommand(Z="0"))
            self.assertEqual(self.actions, ["status", "stop"])

        self.printer.gcode.commands["BED_MESH_CALIBRATE"] = calibrate_mesh
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand())
        self.assertEqual(self.actions, [])
        self.printer.gcode.commands["BED_MESH_CALIBRATE"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_cartographer_scanner_homing_keeps_camera_on(self, popen):
        popen.side_effect = self.launch_watchdog
        for sensor, sensor_alt in (("cartographer", "scanner"), ("scanner", "cartographer")):
            with self.subTest(sensor=sensor, sensor_alt=sensor_alt):
                scanner = SimpleNamespace(sensor=sensor, sensor_alt=sensor_alt)
                self.printer.objects.update({
                    "scanner": scanner,
                    "probe": SimpleNamespace(scanner=scanner),
                })
                self.guard = camera.CalibrationCamera(FakeConfig(self.printer, sections={
                    "stepper_z": {"endstop_pin": "probe:z_virtual_endstop"},
                }))
                self.guard.control = self.control
                self.printer.gcode.commands["G28.1"] = lambda gcmd: None
                self.guard.wrap_commands()
                for state in ("standby", "printing"):
                    self.printer.state = state
                    self.printer.gcode.commands["G28.1"](FakeCommand(Z="0"))
                    self.assertEqual(self.actions, [])

    @patch.object(camera.subprocess, "Popen")
    def test_non_cartographer_scanner_still_pauses_for_homing(self, popen):
        popen.side_effect = self.launch_watchdog
        scanner = SimpleNamespace(sensor="idm", sensor_alt=None)
        self.printer.objects.update({
            "scanner": scanner,
            "probe": SimpleNamespace(scanner=scanner),
        })
        self.guard = camera.CalibrationCamera(FakeConfig(self.printer, sections={
            "stepper_z": {"endstop_pin": "probe:z_virtual_endstop"},
        }))
        self.guard.control = self.control
        self.printer.gcode.commands["G28"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand(Z="0"))
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_cartographer_with_physical_endstop_still_pauses_for_homing(self, popen):
        popen.side_effect = self.launch_watchdog
        cartographer = object()
        self.printer.objects.update({
            "cartographer": cartographer,
            "probe": SimpleNamespace(cartographer=cartographer),
        })
        self.guard = camera.CalibrationCamera(FakeConfig(self.printer, sections={
            "stepper_z": {"endstop_pin": "mcu:z_endstop"},
        }))
        self.guard.control = self.control
        self.printer.gcode.commands["G28"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["G28"](FakeCommand(Z="0"))
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_manual_cartographer_calibration_pauses_during_final_measurement(self, popen):
        popen.side_effect = self.launch_watchdog
        events = []

        def calibrate(gcmd):
            self.printer.gcode.register_command("ACCEPT", lambda gcmd: events.append("accept"))

        self.printer.gcode.commands["CARTOGRAPHER_CALIBRATE"] = calibrate
        self.guard.wrap_commands()
        self.printer.gcode.commands["CARTOGRAPHER_CALIBRATE"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])
        self.actions.clear()
        os.close(self.reader)
        self.reader = None
        self.printer.gcode.commands["ACCEPT"](FakeCommand())
        self.assertEqual(events, ["accept"])
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_scanner_calibration_alias_pauses_camera(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.objects["scanner"] = SimpleNamespace(
            sensor="cartographer", sensor_alt="scanner"
        )
        self.printer.gcode.commands["SCANNER_CALIBRATE"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["SCANNER_CALIBRATE"](
            FakeCommand(SKIP_MANUAL_PROBE="1")
        )
        self.assertEqual(self.actions, ["status", "stop", "start"])

    @patch.object(camera.subprocess, "Popen")
    def test_manual_scanner_calibration_pauses_on_next(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.objects["scanner"] = SimpleNamespace(
            sensor="cartographer", sensor_alt="scanner"
        )
        self.printer.gcode.commands["SCANNER_CALIBRATE"] = lambda gcmd: (
            self.printer.gcode.register_command("NEXT", lambda next_gcmd: None)
        )
        self.guard.wrap_commands()
        self.printer.gcode.commands["SCANNER_CALIBRATE"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])
        self.actions.clear()
        os.close(self.reader)
        self.reader = None
        self.printer.gcode.commands["NEXT"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])

    def test_non_cartographer_scanner_calibration_is_not_wrapped(self):
        self.printer.objects["scanner"] = SimpleNamespace(sensor="idm", sensor_alt="scanner")
        self.printer.gcode.commands["SCANNER_CALIBRATE"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["SCANNER_CALIBRATE"](FakeCommand())
        self.assertEqual(self.actions, [])

    @patch.object(camera.subprocess, "Popen")
    def test_cartographer_threshold_scan_pauses_camera(self, popen):
        popen.side_effect = self.launch_watchdog
        self.printer.gcode.commands["CARTOGRAPHER_THRESHOLD_SCAN"] = lambda gcmd: None
        self.guard.wrap_commands()
        self.printer.gcode.commands["CARTOGRAPHER_THRESHOLD_SCAN"](FakeCommand())
        self.assertEqual(self.actions, ["status", "stop", "start"])

    def test_service_configuration_is_passed_to_subprocesses(self):
        guard = camera.CalibrationCamera(FakeConfig(self.printer, {
            "moonraker_url": "http://127.0.0.1:7126/",
            "snapshot_url": "http://127.0.0.1:8081/snapshot",
            "service": "crowsnest2",
            "watchdog_log": "/tmp/camera.log",
        }))
        self.assertEqual(guard.environment["CALIBRATION_CAMERA_MOONRAKER_URL"],
                         "http://127.0.0.1:7126")
        self.assertEqual(guard.environment["CALIBRATION_CAMERA_SNAPSHOT_URL"],
                         "http://127.0.0.1:8081/snapshot")
        self.assertEqual(guard.environment["CALIBRATION_CAMERA_SERVICE"], "crowsnest2")
        self.assertEqual(guard.environment["CALIBRATION_CAMERA_LOG"], "/tmp/camera.log")

    @patch.object(camera.subprocess, "Popen")
    def test_control_passes_configured_environment(self, popen):
        process = popen.return_value
        process.poll.return_value = 0
        process.returncode = 0
        process.communicate.return_value = (b"active\n", None)
        self.assertEqual(camera.CalibrationCamera.control(self.guard, "status"), "active")
        self.assertEqual(
            popen.call_args.kwargs["env"]["CALIBRATION_CAMERA_SERVICE"], "crowsnest"
        )

    @patch.object(camera.subprocess, "Popen")
    def test_manual_beacon_finalization_pauses_camera(self, popen):
        popen.side_effect = self.launch_watchdog
        events = []

        def calibrate(gcmd):
            self.printer.gcode.register_command("ACCEPT", lambda gcmd: events.append("accept"))

        self.printer.gcode.commands["BEACON_CALIBRATE"] = calibrate
        self.guard.wrap_commands()
        self.printer.gcode.commands["BEACON_CALIBRATE"](FakeCommand())
        self.actions.clear()
        os.close(self.reader)
        self.reader = None
        self.printer.gcode.commands["ACCEPT"](FakeCommand())
        self.assertEqual(events, ["accept"])
        self.assertEqual(self.actions, ["status", "stop", "start"])


class CameraServiceTests(unittest.TestCase):
    @patch.object(camera, "SERVICE", "camera2")
    @patch.object(camera, "request")
    def test_configured_service_is_used_for_state_and_control(self, request):
        request.side_effect = (
            {},
            {"system_info": {"service_state": {
                "camera2": {"active_state": "inactive"},
            }}},
        )
        camera.change_camera("stop")
        self.assertEqual(request.call_args_list[0].args, (
            "/machine/services/stop", {"service": "camera2"},
        ))

    @patch.object(camera.time, "sleep")
    @patch.object(camera, "request")
    def test_stop_waits_until_crowsnest_is_inactive(self, request, sleep):
        states = iter(("deactivating", "inactive"))

        def fake_request(path, data=None):
            if data is not None:
                return {}
            return {"system_info": {"service_state": {
                "crowsnest": {"active_state": next(states)},
            }}}

        request.side_effect = fake_request
        camera.change_camera("stop")
        sleep.assert_called_once_with(0.5)

    @patch.object(camera, "request")
    def test_failed_service_is_reported(self, request):
        request.side_effect = (
            {},
            {"system_info": {"service_state": {
                "crowsnest": {"active_state": "failed"},
            }}},
        )
        with self.assertRaisesRegex(RuntimeError, "failed state"):
            camera.change_camera("start")

    @patch.object(camera, "change_camera")
    @patch.object(camera.logging, "basicConfig")
    def test_watchdog_recovers_when_parent_pipe_closes(self, logging_config, change):
        read_fd, write_fd = os.pipe()
        ready_read, ready_write = os.pipe()
        os.close(write_fd)
        try:
            camera.watchdog(read_fd, ready_write)
            self.assertEqual(os.read(ready_read, 1), b"1")
            change.assert_called_once_with("start")
        finally:
            os.close(ready_read)

    @patch.object(camera, "change_camera")
    @patch.object(camera.logging, "basicConfig")
    def test_watchdog_does_not_restart_after_success_acknowledgement(
        self, logging_config, change
    ):
        read_fd, write_fd = os.pipe()
        ready_read, ready_write = os.pipe()
        os.write(write_fd, b"1")
        os.close(write_fd)
        try:
            camera.watchdog(read_fd, ready_write)
            self.assertEqual(os.read(ready_read, 1), b"1")
            change.assert_not_called()
        finally:
            os.close(ready_read)


class ControlProcessTests(unittest.TestCase):
    def test_control_process_uses_configured_api_and_snapshot(self):
        class FakeMoonraker(http.server.BaseHTTPRequestHandler):
            state = "active"
            snapshot_calls = 0

            def log_message(self, format, *args):
                pass

            def reply(self, body, content_type):
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/snapshot":
                    type(self).snapshot_calls += 1
                    self.reply(b"image", "image/jpeg")
                elif self.path == "/machine/system_info":
                    body = json.dumps({"result": {"system_info": {"service_state": {
                        "camera2": {"active_state": self.state},
                    }}}}).encode()
                    self.reply(body, "application/json")
                else:
                    self.send_error(404)

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                data = json.loads(self.rfile.read(length))
                if data != {"service": "camera2"}:
                    self.send_error(400)
                    return
                if self.path == "/machine/services/stop":
                    type(self).state = "inactive"
                elif self.path == "/machine/services/start":
                    type(self).state = "active"
                else:
                    self.send_error(404)
                    return
                self.reply(b'{"result":"ok"}', "application/json")

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeMoonraker) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                address = "http://127.0.0.1:%s" % server.server_port
                environment = os.environ.copy()
                environment.update({
                    "CALIBRATION_CAMERA_MOONRAKER_URL": address,
                    "CALIBRATION_CAMERA_SNAPSHOT_URL": address + "/snapshot",
                    "CALIBRATION_CAMERA_SERVICE": "camera2",
                })
                for action, expected in (("stop", "inactive"), ("start", "active")):
                    subprocess.run(
                        [sys.executable, str(PATH), "--control", action],
                        env=environment, check=True, capture_output=True, timeout=10,
                    )
                    self.assertEqual(FakeMoonraker.state, expected)
                self.assertEqual(FakeMoonraker.snapshot_calls, 1)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
