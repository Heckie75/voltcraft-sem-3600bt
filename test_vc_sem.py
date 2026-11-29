import importlib.util
import asyncio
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
