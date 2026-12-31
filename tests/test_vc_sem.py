import asyncio
import contextlib
import io
import os
import unittest
from unittest.mock import patch


from voltcraft_sem_3600bt import cli as vc_sem

calculate_secret = vc_sem.calculate_secret
parse_clock = vc_sem.parse_clock
split_commands = vc_sem.split_commands
SEM = vc_sem.SEM
SEMState = vc_sem.SEMState


class VCSEMTest(unittest.TestCase):
    def test_calculate_secret(self) -> None:
        self.assertEqual(calculate_secret("D0:39:72:BB:AE:EC"), 851)

    def test_split_commands(self) -> None:
        self.assertEqual(
            split_commands(["on", "off", "--status"]),
            [["on", "off"], ["status"]],
        )
        self.assertEqual(split_commands(["-m", "5"]), [["measure", "5"]])

    def test_measurement_dashboard_averages_and_rendering(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC", "Lamp")
        dashboard = vc_sem.MeasurementDashboard(state, -1)
        first = {
            "power": 1,
            "countdown": 0,
            "voltage": 230.0,
            "ampere": 0.1,
            "watts": 23.0,
            "frequency": 50.0,
            "factor": 0.5,
        }
        second = {**first, "voltage": 232.0, "watts": 25.0}
        dashboard.add(first)
        dashboard.add(second)

        self.assertEqual(dashboard.averages()["voltage"], 231.0)
        self.assertEqual(dashboard.averages()["watts"], 24.0)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            dashboard.render()
        rendered = output.getvalue()
        self.assertIn("Device: Lamp", rendered)
        self.assertIn("MAC:    D0:39:72:BB:AE:EC", rendered)
        self.assertIn("Average:", rendered)
        self.assertIn("Voltage (V)", rendered)
        self.assertIn("min=230.0, avg=231.0, max=232.0", rendered)
        self.assertRegex(rendered, r"\d{2}:\d{2}:\d{2}")
        self.assertIn("\033[36m", rendered)
        self.assertIn("Power factor", rendered)

    def test_dashboard_graph_rolls_to_visible_width(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        dashboard = vc_sem.MeasurementDashboard(state, -1)
        measurement = {
            "power": 1,
            "countdown": 0,
            "voltage": 230.0,
            "ampere": 0.1,
            "watts": 23.0,
            "frequency": 50.0,
            "factor": 0.5,
        }
        for value in range(30):
            dashboard.add({**measurement, "voltage": float(value)})
        now = vc_sem.datetime.now()
        dashboard.timestamps.clear()
        dashboard.timestamps.extend(
            now - vc_sem.timedelta(seconds=29 - value)
            for value in range(30)
        )

        graph = dashboard._graph_lines("Voltage", "voltage", "V", "\033[36m", 10)
        self.assertIn("min=20.0, avg=24.5, max=29.0", graph[0])
        self.assertEqual(graph[-2], "         +---------->")
        self.assertRegex(graph[-1], r"\s\d{2}:\d{2}:\d{2}\s+\d{2}:\d{2}:\d{2}$")

    def test_dashboard_scope_controls_and_averages(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        dashboard = vc_sem.MeasurementDashboard(state, -1)
        self.assertEqual(dashboard.scope, 1)
        dashboard.adjust_scope(-1)
        self.assertEqual(dashboard.scope, 1)
        dashboard.adjust_scope(1)
        self.assertEqual(dashboard.scope, 2)
        dashboard.adjust_scope(100)
        self.assertEqual(dashboard.scope, 24 * 60 * 60)
        dashboard.adjust_scope(-100)
        self.assertEqual(dashboard.scope, 1)

        measurement = {
            "power": 1,
            "countdown": 0,
            "voltage": 230.0,
            "ampere": 0.1,
            "watts": 23.0,
            "frequency": 50.0,
            "factor": 0.5,
        }
        dashboard.add(measurement)
        dashboard.add({**measurement, "watts": 25.0})
        self.assertEqual(dashboard.averages()["watts"], 24.0)

    def test_dashboard_aggregates_measurements_per_scope(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        dashboard = vc_sem.MeasurementDashboard(state, -1)
        dashboard.adjust_scope(1)
        current_bucket = int(vc_sem.time.time()) // dashboard.scope
        bucket_start = vc_sem.datetime.fromtimestamp(
            (current_bucket - 1) * dashboard.scope
        )
        samples = [
            (bucket_start + vc_sem.timedelta(seconds=0.2), {"watts": 1.0}),
            (bucket_start + vc_sem.timedelta(seconds=0.8), {"watts": 3.0}),
            (bucket_start + vc_sem.timedelta(seconds=2.2), {"watts": 5.0}),
            (bucket_start + vc_sem.timedelta(seconds=2.8), {"watts": 7.0}),
        ]
        self.assertEqual(
            dashboard._bucket_values(samples, "watts", 2),
            [2.0, 6.0],
        )

    def test_dashboard_historical_streams_and_panel(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC", "Lamp")
        dashboard = vc_sem.MeasurementDashboard(state, -1)
        dashboard.add({
            "power": 1,
            "countdown": 0,
            "voltage": 230.0,
            "ampere": 0.1,
            "watts": 23.0,
            "frequency": 50.0,
            "factor": 0.5,
        })
        dashboard.mode = "historical"
        dashboard.set_history_data({100: 10.0, 101: 20.0})
        dashboard.adjust_history_stream(1)
        self.assertEqual(dashboard.history_stream, "hour")
        self.assertEqual(dashboard.history_scope, 3600)
        self.assertIn("Mode:   Historical", dashboard._historical_panel_lines())
        self.assertTrue(any(
            line.startswith("Stream: hour")
            for line in dashboard._historical_panel_lines()
        ))
        self.assertEqual(
            sum(line == "Uptime:" for line in dashboard._historical_panel_lines()),
            0,
        )
        self.assertEqual(
            sum(line == "Consumption:" for line in dashboard._historical_panel_lines()),
            0,
        )
        dashboard.move_history_page(-1)
        self.assertGreater(dashboard.history_page_offset, 0)
        dashboard.move_history_page(1)
        self.assertEqual(dashboard.history_page_offset, 0)

    def test_dashboard_can_render_history_before_live_sample(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        dashboard = vc_sem.MeasurementDashboard(state, -1)
        dashboard.mode = "historical"
        dashboard.set_history_data({100: 10.0, 101: 20.0})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            dashboard.render()
        self.assertIn("Historical measurement", output.getvalue())

    def test_measurement_input_decodes_up_arrow_sequence(self) -> None:
        class FakeStdin:
            def __init__(self) -> None:
                self.data = "\x1b[A"
                self.position = 0

            def isatty(self) -> bool:
                return True

            def read(self, size: int) -> str:
                value = self.data[self.position:self.position + size]
                self.position += len(value)
                return value

        stdin = FakeStdin()
        with patch.object(vc_sem.sys, "stdin", stdin), \
                patch.object(vc_sem.select, "select",
                             return_value=([stdin], [], [])):
            input_reader = vc_sem.MeasurementInput()
            self.assertEqual(input_reader.read_key(), "up")

    def test_parse_clock(self) -> None:
        self.assertEqual(parse_clock("23:59"), 1439)
        self.assertEqual(parse_clock("+15"), 15)

    def test_relative_scheduler_times_use_current_and_start(self) -> None:
        calculate_relative_time = vc_sem.calculate_relative_time
        start = calculate_relative_time("+2", "08:00")
        stop = calculate_relative_time("+3", start)
        self.assertEqual(start, "08:02")
        self.assertEqual(stop, "08:05")

    def test_relative_scheduler_times_wrap_at_midnight(self) -> None:
        calculate_relative_time = vc_sem.calculate_relative_time
        start = calculate_relative_time("+30", "23:45")
        stop = calculate_relative_time("+30", start)
        self.assertEqual(start, "00:15")
        self.assertEqual(stop, "00:45")

    def test_absolute_scheduler_times_remain_clock_times(self) -> None:
        calculate_relative_time = vc_sem.calculate_relative_time
        self.assertEqual(calculate_relative_time("23:59", "08:00"), "23:59")
        self.assertEqual(calculate_relative_time("00:01", "23:59"), "00:01")

    def test_countdown_relative_and_absolute_runtime(self) -> None:
        calculate_countdown_runtime = vc_sem.calculate_countdown_runtime
        self.assertEqual(calculate_countdown_runtime("+1"), "00:01")
        self.assertEqual(
            calculate_countdown_runtime(
                "23:59", vc_sem.datetime(2026, 12, 5, 23, 0)),
            "00:59",
        )
        self.assertEqual(
            calculate_countdown_runtime(
                "01:00", vc_sem.datetime(2026, 12, 5, 23, 30)),
            "01:30",
        )

    def test_sameday_weekdays(self) -> None:
        monday = vc_sem.datetime(2026, 11, 30)
        self.assertEqual(vc_sem.sameday_weekdays(monday), "_M_____")

    def test_countdown_request_uses_command_notification(self) -> None:
        sem = object.__new__(SEM)
        sem._notified = 0

        async def wait_notifications(mask):
            sem._notified |= mask
            return sem._notified

        sem.wait_notifications = wait_notifications
        asyncio.run(sem.request_countdown())
        self.assertEqual(sem._notified & vc_sem.NOTIFIED_COUNTDOWN,
                         vc_sem.NOTIFIED_COUNTDOWN)

    def test_toggle_and_status_share_measurement_subscription(self) -> None:
        class FakeSEM:
            pass

        sem = FakeSEM()
        sem.is_connected = True
        sem.subscriptions = []
        sem.current_measurement = {
            "power": 1,
            "countdown": 0,
            "voltage": 230.0,
            "ampere": 0.0,
            "watts": 0.0,
            "frequency": 50.0,
            "factor": 1.0,
        }

        async def sync():
            return None

        async def subscribe(handle):
            sem.subscriptions.append(handle)

        async def capture_measurement():
            return sem.current_measurement

        async def switch(active):
            sem.current_measurement["power"] = 1 if active else 0

        sem.sync = sync
        sem.subscribe = subscribe
        sem.capture_measurement = capture_measurement
        sem.switch = switch

        executor = vc_sem.CommandExecutor(sem)
        asyncio.run(executor.execute(["toggle"]))
        asyncio.run(executor.execute(["status"]))
        self.assertEqual(
            sem.subscriptions.count(vc_sem.HANDLE_SUBSCRIBE_MEASURES),
            1,
        )

    def test_executor_syncs_connection_only_once(self) -> None:
        class FakeSEM:
            is_connected = True

        sem = FakeSEM()
        sem.sync_count = 0

        async def sync():
            sem.sync_count += 1

        sem.sync = sync
        executor = vc_sem.CommandExecutor(sem)

        asyncio.run(executor.init())
        asyncio.run(executor.init())

        self.assertEqual(sem.sync_count, 1)

    def test_countdown_set_and_reset_payloads(self) -> None:
        sem = object.__new__(SEM)
        sem.writes = []

        async def write_command(payload):
            sem.writes.append(payload)

        sem.write_command = write_command
        asyncio.run(sem.set_countdown(False, "00:01"))
        asyncio.run(sem.set_countdown(False, "00:00"))

        self.assertEqual(
            sem.writes,
            [bytes((vc_sem.REQ_COUNTDOWN, 0, 1)),
             bytes((vc_sem.REQ_COUNTDOWN, 0, 0))],
        )

    def test_scheduler_lowercase_weekdays(self) -> None:
        sem = object.__new__(SEM)
        sem.writes = []

        async def write_command(payload):
            sem.writes.append(payload)

        sem.write_command = write_command
        asyncio.run(sem.set_scheduler(
            0, True, "14:58", False, "14:59", True, "smtwtfs"))

        self.assertEqual(
            sem.writes,
            [bytes((vc_sem.REQ_SET_SCHEDULER, 0, 0, 0xFF,
                    14, 58, 0x8E, 59))],
        )

    def test_hourly_data_requests_all_chunks(self) -> None:
        sem = SEMState("D0:39:72:BB:AE:EC")
        fake = object.__new__(SEM)
        fake.state = sem
        fake.writes = []

        async def write_command(payload):
            fake.writes.append(payload)
            count = payload[3]
            shift = payload[1] | payload[2] << 8
            now_bucket = int(vc_sem.datetime.now().timestamp()) // 3600
            for i in range(count):
                sem.data_hours[now_bucket - shift - count + i] = i

        async def wait_notifications(mask):
            fake._notified = mask
            return fake._notified

        fake.write_command = write_command
        fake.wait_notifications = wait_notifications
        fake._notified = 0
        asyncio.run(vc_sem.execute_data(fake, ["hour"]))
        counts = [payload[3] for payload in fake.writes]
        shifts = [
            payload[1] | payload[2] << 8
            for payload in fake.writes
        ]
        self.assertGreaterEqual(len(fake.writes), 3)
        self.assertEqual(counts[:3], [8, 8, 8])
        self.assertEqual(shifts[:3], [0, 8, 16])

    def test_hourly_all_range_is_supported(self) -> None:
        sem = SEMState("D0:39:72:BB:AE:EC")
        fake = object.__new__(SEM)
        fake.state = sem
        fake.writes = []
        fake._notified = 0

        async def write_command(payload):
            fake.writes.append(payload)

        async def wait_notifications(mask):
            fake._notified = mask
            return fake._notified

        fake.write_command = write_command
        fake.wait_notifications = wait_notifications
        asyncio.run(vc_sem.execute_data(fake, ["hour", "all"]))
        self.assertTrue(fake.writes)

    def test_command_notifications_are_not_ignored(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        sem = object.__new__(SEM)
        sem.state = state
        sem._measurement_char = None

        class Characteristic:
            def __init__(self, handle, uuid):
                self.handle = handle
                self.uuid = uuid

        sem._command_char = Characteristic(24, "0000fee1-test")
        sem._notified = 0
        sem._notification_event = asyncio.Event()

        sem._notify(
            sem._command_char,
            bytes((24, 131, 2, 0)),
        )
        self.assertEqual(state.uptime, 643)
        self.assertEqual(sem._notified & vc_sem.NOTIFIED_UPTIME,
                         vc_sem.NOTIFIED_UPTIME)

        sem._notify(
            sem._command_char,
            bytes((23, 89, 59, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 52,
                   83, 6, 0)),
        )
        self.assertEqual(state.consumption, 414516)
        self.assertEqual(sem._notified & vc_sem.NOTIFIED_CONSUMTION,
                         vc_sem.NOTIFIED_CONSUMTION)

    def test_measurement_parser(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        sem = object.__new__(SEM)
        sem.state = state
        sem._notified = 0
        sem._parse_measurement(
            bytes((1, 3, 35, 133, 1, 0, 52, 1, 66, 119,
                   1, 5, 24, 2, 73, 151))
        )
        self.assertEqual(state.measurement["voltage"], 238.5)
        self.assertEqual(state.measurement["ampere"], 34 / 1000)
        self.assertEqual(state.measurement["watts"], 4277 / 1000)
        self.assertEqual(state.measurement["factor"], 518 / 1000)
        self.assertEqual(state.measurement["frequency"], 4997 / 100)

    def test_history_parser_maps_newest_record_to_first_slot(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        sem = object.__new__(SEM)
        sem.state = state
        before = int(vc_sem.datetime.now().timestamp()) // 3600

        sem._parse_data(bytes((
            vc_sem.REQ_DATA_HOUR, 0, 0, 3,
            10, 0, 20, 0, 30, 0,
        )))

        self.assertEqual(state.data_hours[before - 1], 3.0)
        self.assertEqual(state.data_hours[before - 2], 2.0)
        self.assertEqual(state.data_hours[before - 3], 1.0)

    def test_gatt_mapping_uses_vendor_characteristic_uuids(self) -> None:
        class Characteristic:
            def __init__(self, handle, uuid, properties):
                self.handle = handle
                self.uuid = uuid
                self.properties = properties

        class Services:
            characteristics = {
                24: Characteristic(
                    24, SEM.COMMAND_UUID,
                    ["write", "notify"],
                ),
                18: Characteristic(
                    18, SEM.MEASUREMENT_UUID,
                    ["notify"],
                ),
            }

        class TestSEM(SEM):
            @property
            def services(self):
                return Services()

        sem = object.__new__(TestSEM)
        sem._chars_by_handle = {}
        sem._command_char = None
        sem._measurement_char = None
        asyncio.run(sem._map_handles())

        self.assertEqual(sem._command_char.handle, 24)
        self.assertEqual(sem._measurement_char.handle, 18)

    def test_dump_measurement_packet(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        sem = object.__new__(SEM)
        sem.state = state
        sem._notified = 0
        sem._parse_measurement(
            bytes((1, 3, 35, 120, 1, 2, 16, 2, 40, 136,
                   1, 5, 120, 2, 80, 1))
        )
        self.assertEqual(state.measurement["voltage"], 237.8)
        self.assertEqual(state.measurement["ampere"], 0.21)
        self.assertEqual(state.measurement["watts"], 28.88)
        self.assertEqual(state.measurement["factor"], 0.578)
        self.assertEqual(state.measurement["frequency"], 50.01)

    def test_l2cap_notification_parser(self) -> None:
        state = SEMState("D0:39:72:BB:AE:EC")
        sem = object.__new__(vc_sem.SEML2CAP)
        sem.state = state
        sem._notified = 0

        async def parse_notification() -> None:
            sem._notification_event = asyncio.Event()
            sem._notify_handle(
                vc_sem.HANDLE_CMD,
                bytes((vc_sem.REQ_UPTIME, 131, 2, 0)),
            )

        asyncio.run(parse_notification())
        self.assertEqual(state.uptime, 643)
        self.assertEqual(
            sem._notified & vc_sem.NOTIFIED_UPTIME,
            vc_sem.NOTIFIED_UPTIME,
        )

    def test_l2cap_sockaddr_reverses_bluetooth_address(self) -> None:
        address = vc_sem.SEML2CAP.sockaddr("D0:39:72:BB:AE:EC")
        self.assertEqual(address[4:10], bytes.fromhex("ECAEBB7239D0"))

    def test_linux_defaults_to_l2cap_backend(self) -> None:
        if os.name == "posix":
            self.assertEqual(vc_sem.default_transport_backend(), "l2cap")

    def test_keyboard_interrupt_exit_status(self) -> None:
        original_run = asyncio.run
        def interrupted_run(coro):
            coro.close()
            raise KeyboardInterrupt()
        asyncio.run = interrupted_run
        try:
            self.assertEqual(vc_sem.main(), 130)
        finally:
            asyncio.run = original_run


if __name__ == "__main__":
    unittest.main()
