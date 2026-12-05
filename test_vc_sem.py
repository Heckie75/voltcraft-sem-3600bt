import importlib.util
import asyncio
import os
import unittest


spec = importlib.util.spec_from_file_location("vc_sem", "vc-sem.py")
vc_sem = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(vc_sem)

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
        sem._notification_event = asyncio.Event()
        sem._notify_handle(
            vc_sem.HANDLE_CMD,
            bytes((vc_sem.REQ_UPTIME, 131, 2, 0)),
        )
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
