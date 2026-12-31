#!/usr/bin/env python3

import asyncio
import contextlib
from collections import deque
import ctypes
import errno
import json
import os
import re
import select
import shutil
import socket
import struct
import sys
import time
from datetime import datetime, timedelta
from typing import Callable, Optional

if os.name == "posix":
    import termios
    import tty

try:
    from bleak import BleakClient, BleakError, BleakScanner
except ImportError:
    class BleakError(Exception):
        pass

    class BleakClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        is_connected = False

    BleakScanner = None


class SEMException(Exception):
    pass


class Logger:
    LEVELS = {"DEBUG": 0, "INFO": 1, "WARN": 2, "ERROR": 3}

    def __init__(self, level: int = 1) -> None:
        self.level = level

    def log(self, level: int, message: str) -> None:
        if level >= self.level:
            print(f"{self.names[level]}\t{message}", file=sys.stderr)

    names = ("DEBUG", "INFO", "WARN", "ERROR")

    def debug(self, message: str) -> None:
        self.log(Logger.LEVELS["DEBUG"], message)

    def info(self, message: str) -> None:
        self.log(Logger.LEVELS["INFO"], message)

    def warning(self, message: str) -> None:
        self.log(Logger.LEVELS["WARN"], message)

    def error(self, message: str) -> None:
        self.log(Logger.LEVELS["ERROR"], message)


LOGGER = Logger(Logger.LEVELS["WARN"])

HANDLE_MEASURES = 18
HANDLE_SUBSCRIBE_MEASURES = 19
HANDLE_CMD = 24
HANDLE_SUBSCRIBE_CMD = 25

REQ_DATA_HOUR = 1
REQ_DATA_MINUTE = 2
REQ_SYNC = 3
REQ_SWITCH = 4
REQ_COUNTDOWN = 6
REQ_SET_SCHEDULER = 12
REQ_SCHEDULER = 14
REQ_SET_STANDBY = 19
REQ_STANDBY = 20
REQ_SET_OVERLOAD = 21
REQ_OVERLOAD = 22
REQ_CONSUMTION = 23
REQ_UPTIME = 24
REQ_RESET = 25

NOTIFIED_MEASUREMENT = 1
NOTIFIED_SCHEDULER = 2
NOTIFIED_COUNTDOWN = 4
NOTIFIED_OVERLOAD = 8
NOTIFIED_STANDBY = 16
NOTIFIED_UPTIME = 32
NOTIFIED_CONSUMTION = 64
NOTIFIED_DATA = 128

WEEKDAYS = "SMTWTFS"
KNOWN_SEMS_FILE = os.path.expanduser("~/.known_sems")


def calculate_secret(mac: str) -> int:
    mask = (105, 76, 111, 103, 105, 99)
    mac_bytes = [int(part, 16) for part in mac.split(":")]
    secret = 0
    for value, xor_value in zip(reversed(mac_bytes), mask):
        secret += ((value ^ xor_value) & 0xff)
    return secret


def resolve_mac(identifier: str) -> tuple[str, str]:
    if re.fullmatch(r"[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}", identifier):
        return identifier.upper(), ""

    aliases = {}
    if os.path.isfile(Known_sems_path()):
        with open(Known_sems_path(), "r", encoding="utf-8") as handle:
            for line in handle:
                parts = line.strip().split(None, 1)
                if len(parts) == 2:
                    aliases[parts[0].upper()] = parts[1]

    matches = [(mac, name) for mac, name in aliases.items()
               if identifier.lower() in name.lower()]
    if not matches:
        raise SEMException(
            f'Smart-energy-meter "{identifier}" is currently not known. '
            f"Edit {Known_sems_path()} before using aliases.")
    return matches[0]


def Known_sems_path() -> str:
    return KNOWN_SEMS_FILE


class SEMState:
    def __init__(self, mac: str, alias: str = "") -> None:
        self.mac = mac
        self.alias = alias
        self.secret = calculate_secret(mac)
        self.power = -1
        self.countdown = -1
        self.measurement = None
        self.countdown_state = None
        self.scheduler = [None] * 6
        self.overload = None
        self.standby = None
        self.uptime = None
        self.consumption = None
        self.device = {}
        self.data_hours = {}
        self.data_minutes = {}


class SEM(BleakClient):
    VENDOR_SERVICE = "0000fee0-494c-4f47-4943-544543480000"
    MEASUREMENT_UUID = "0000fee1-494c-4f47-4943-544543480000"
    COMMAND_UUID = "0000fee3-494c-4f47-4943-544543480000"
    DEVICE_NAME = "00002a00-0000-1000-8000-00805f9b34fb"
    SERIAL = "00002a25-0000-1000-8000-00805f9b34fb"
    FIRMWARE = "00002a26-0000-1000-8000-00805f9b34fb"
    HARDWARE = "00002a27-0000-1000-8000-00805f9b34fb"
    SOFTWARE = "00002a28-0000-1000-8000-00805f9b34fb"
    VENDOR = "00002a29-0000-1000-8000-00805f9b34fb"

    def __init__(self, address: str, state: SEMState) -> None:
        super().__init__(
            address,
            disconnected_callback=self._disconnected,
            timeout=30.0,
            pair=False,
        )
        self.state = state
        self._chars_by_handle = {}
        self._measurement_char = None
        self._command_char = None
        self._notified = 0
        self._notification_event = asyncio.Event()

    def _disconnected(self, client) -> None:
        LOGGER.warning(f"Device {self.state.mac} disconnected")

    async def connect(self, **kwargs) -> bool:
        LOGGER.info(f"Try to connect to {self.state.mac}")
        last_error = None
        for attempt in range(1, 4):
            try:
                await super().connect(**kwargs)
                LOGGER.info(f"Successfully connected to {self.state.mac}")
                await self._map_handles()
                return self.is_connected
            except BleakError as exc:
                last_error = exc
                LOGGER.warning(
                    f"Connection attempt {attempt}/3 failed: {exc}")
                await asyncio.sleep(1.0)
        raise SEMException(
            f"Could not discover GATT services on {self.state.mac}. "
            f"Verify that the meter is powered, in range, and not already "
            f"connected; BlueZ reported: {last_error}")

    async def disconnect(self) -> None:
        LOGGER.info(f"Disconnect from {self.state.mac}")
        await super().disconnect()

    async def _map_handles(self) -> None:
        services = self.services
        if services is None:
            services = await self.get_services()
        for characteristic in services.characteristics.values():
            self._chars_by_handle[characteristic.handle] = characteristic

        characteristics = {
            characteristic.uuid.lower(): characteristic
            for characteristic in services.characteristics.values()
        }
        self._command_char = characteristics.get(self.COMMAND_UUID)
        self._measurement_char = characteristics.get(self.MEASUREMENT_UUID)
        if self._command_char is None:
            raise SEMException(
                f"Could not find command characteristic {self.COMMAND_UUID}")
        if self._measurement_char is None:
            raise SEMException(
                f"Could not find measurement characteristic "
                f"{self.MEASUREMENT_UUID}")
        if not any(
            name in ("write", "write-without-response")
            for name in self._command_char.properties
        ):
            raise SEMException(
                f"Command characteristic {self.COMMAND_UUID} is not writable")
        if not any(
            name in ("notify", "indicate")
            for name in self._command_char.properties
        ):
            raise SEMException(
                f"Command characteristic {self.COMMAND_UUID} has no "
                "notification property")
        if not any(
            name in ("notify", "indicate")
            for name in self._measurement_char.properties
        ):
            raise SEMException(
                f"Measurement characteristic {self.MEASUREMENT_UUID} has no "
                "notification property")

        for characteristic in (
                self._command_char, self._measurement_char):
            LOGGER.debug(
                f"GATT characteristic handle=0x{characteristic.handle:03x} "
                f"uuid={characteristic.uuid} "
                f"properties={','.join(characteristic.properties)}"
            )

    def _char(self, handle: int):
        characteristic = self._chars_by_handle.get(handle)
        if characteristic is None:
            raise SEMException(
                f"GATT characteristic handle 0x{handle:03x} was not found")
        return characteristic

    def _notify(self, characteristic, data: bytearray) -> None:
        payload = bytes(data)
        handle = characteristic.handle
        LOGGER.debug(
            f"<<< Notification handle = 0x{handle:03x} "
            f"value: {' '.join(f'{b:02x}' for b in payload)}")

        is_measurement = (
            self._measurement_char is not None
            and (
                characteristic.handle == self._measurement_char.handle
                or characteristic.uuid.lower()
                == self._measurement_char.uuid.lower()
            )
        )
        is_command = (
            self._command_char is not None
            and (
                characteristic.handle == self._command_char.handle
                or characteristic.uuid.lower() == self._command_char.uuid.lower()
            )
        )

        if not is_measurement and not is_command:
            LOGGER.debug(
                f"Ignoring notification from unknown characteristic "
                f"0x{handle:03x}")
            return

        if is_measurement and len(payload) == 16:
            self._parse_measurement(payload)
            self._notified |= NOTIFIED_MEASUREMENT
        elif is_command and payload:
            command = payload[0]
            if command == REQ_SCHEDULER and len(payload) == 8:
                self._parse_scheduler(payload)
                self._notified |= NOTIFIED_SCHEDULER
            elif command == REQ_COUNTDOWN and len(payload) == 4:
                self._parse_countdown(payload)
                self._notified |= NOTIFIED_COUNTDOWN
            elif command == REQ_OVERLOAD and len(payload) == 4:
                self._parse_overload(payload)
                self._notified |= NOTIFIED_OVERLOAD
            elif command == REQ_STANDBY and len(payload) == 4:
                self._parse_standby(payload)
                self._notified |= NOTIFIED_STANDBY
            elif command == REQ_UPTIME and len(payload) == 4:
                self.state.uptime = payload[1] | payload[2] << 8 | payload[3] << 16
                self._notified |= NOTIFIED_UPTIME
            elif command == REQ_CONSUMTION and len(payload) == 17:
                self.state.consumption = int.from_bytes(payload[13:17], "little")
                self._notified |= NOTIFIED_CONSUMTION
            elif command in (REQ_DATA_HOUR, REQ_DATA_MINUTE):
                self._parse_data(payload)
                self._notified |= NOTIFIED_DATA
        self._notification_event.set()

    async def subscribe(self, handle: int) -> None:
        if handle == HANDLE_SUBSCRIBE_MEASURES:
            characteristic = self._measurement_char
        else:
            characteristic = self._command_char
        if characteristic is None:
            raise SEMException(
                "Could not find the notification characteristic for the meter")
        await self.start_notify(characteristic, self._notify)

    async def write_command(self, payload: bytes) -> None:
        characteristic = self._command_char
        if characteristic is None:
            raise SEMException(
                "Could not find the writable command characteristic")
        LOGGER.debug(
            f">>> char-write-req 0x{characteristic.handle:03x} "
            f"{payload.hex(' ')}")
        await self.write_gatt_char(characteristic, payload, response=True)
        await asyncio.sleep(0.1)

    async def wait_notifications(self, mask: int, timeout: float = 3.0) -> int:
        end = asyncio.get_running_loop().time() + timeout
        while self._notified & mask != mask:
            self._notification_event.clear()
            remaining = end - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(self._notification_event.wait(), remaining)
            except asyncio.TimeoutError:
                break
        return self._notified

    async def sync(self) -> None:
        now = datetime.now()
        year_low = now.year & 0xff
        year_high = now.year >> 8
        secret = self.state.secret
        payload = bytes((REQ_SYNC, year_low, year_high, now.month,
                         now.day, now.hour, now.minute, now.second,
                         secret & 0xff, secret >> 8))
        await self.write_command(payload)

    async def switch(self, active: bool) -> None:
        await self.write_command(bytes((REQ_SWITCH, 1 if active else 0)))
        self.state.power = 1 if active else 0

    async def capture_measurement(self) -> Optional[dict]:
        self._notified &= ~NOTIFIED_MEASUREMENT
        await self.wait_notifications(NOTIFIED_MEASUREMENT)
        return self.state.measurement

    def _parse_measurement(self, payload: bytes) -> None:
        def value(n_index: int, n100_index: int, digits_index: int) -> float:
            n = int(f"{payload[n_index]:02x}", 10)
            n100 = int(f"{payload[n100_index]:02x}", 10)
            digits = int(f"{payload[digits_index]:02x}", 10)
            return (n100 * 100 + n) / (10 ** (4 - digits))

        self.state.power = payload[0] & 1
        self.state.countdown = (payload[0] & 2) >> 1
        self.state.measurement = {
            "power": self.state.power,
            "countdown": self.state.countdown,
            "voltage": value(3, 2, 1),
            "ampere": value(6, 5, 4),
            "watts": value(9, 8, 7),
            "factor": value(12, 11, 10),
            "frequency": value(15, 14, 13),
        }

    def _parse_scheduler(self, payload: bytes) -> None:
        index = payload[1]
        if not 0 <= index < 6:
            return
        daymask = "".join(
            day if payload[3] & (1 << i) else "_"
            for i, day in enumerate(WEEKDAYS))
        self.state.scheduler[index] = {
            "id": index + 1,
            "active": payload[3] >> 7,
            "start_time": f"{payload[4] & 127:02d}:{payload[5]:02d}",
            "start_action": payload[4] >> 7,
            "stop_time": f"{payload[6] & 127:02d}:{payload[7]:02d}",
            "stop_action": payload[6] >> 7,
            "weekdays": daymask,
        }

    def _parse_countdown(self, payload: bytes) -> None:
        hours = payload[1] & 127
        minutes = payload[2]
        seconds = payload[3]
        self.state.countdown_state = {
            "active": payload[1] != 0 or payload[2] != 0 or payload[3] != 0,
            "action": payload[1] >> 7,
            "remaining": f"{hours:02d}:{minutes:02d}:{seconds:02d}",
        }

    def _parse_overload(self, payload: bytes) -> None:
        self.state.overload = {
            "threshold": payload[2] | payload[3] << 8,
            "turnoff": (payload[1] & 128) >> 7,
            "alarm": (payload[1] & 64) >> 6,
        }

    def _parse_standby(self, payload: bytes) -> None:
        threshold = payload[2] | payload[3] << 8
        self.state.standby = {
            "threshold": threshold / 1000.0,
            "active": (payload[1] & 128) >> 7,
        }

    def _parse_data(self, payload: bytes) -> None:
        if len(payload) < 5:
            return
        command = payload[0]
        record = payload[1] | payload[2] << 8
        count = payload[3]
        if len(payload) < 4 + count * 2:
            return
        now = datetime.now()
        base = int(now.timestamp() // (60 if command == REQ_DATA_MINUTE else 3600))
        for i in range(count):
            # The device returns the newest record pair first at the end of
            # the payload, followed by progressively older pairs.
            pair = 4 + (count - 1 - i) * 2
            value = (payload[pair] | payload[pair + 1] << 8) / 10.0
            index = base - record - i - 1
            if command == REQ_DATA_HOUR:
                self.state.data_hours[index] = value
            else:
                self.state.data_minutes[index] = value

    async def request_scheduler(self, index: int) -> None:
        self._notified &= ~NOTIFIED_SCHEDULER
        await self.write_command(bytes((REQ_SCHEDULER, index, 0, 5)))
        await self.wait_notifications(NOTIFIED_SCHEDULER)

    async def set_scheduler(self, index: int, active: bool, start: str,
                            start_action: bool, stop: str,
                            stop_action: bool, weekdays: str) -> None:
        week = 0
        weekdays = weekdays.upper()
        for i, day in enumerate(WEEKDAYS):
            if i < len(weekdays) and weekdays[i] == day:
                week |= 1 << i
        start_minutes = parse_clock(start)
        stop_minutes = parse_clock(stop)
        payload = bytes((
            REQ_SET_SCHEDULER, index, 0,
            week | (1 if active else 0) << 7,
            (start_minutes // 60) | (1 if start_action else 0) << 7,
            start_minutes % 60,
            (stop_minutes // 60) | (1 if stop_action else 0) << 7,
            stop_minutes % 60,
        ))
        await self.write_command(payload)

    async def set_countdown(self, action: bool, runtime: str) -> None:
        minutes = parse_clock(runtime)
        payload = bytes((
            REQ_COUNTDOWN,
            (minutes // 60) | (1 if action else 0) << 7,
            minutes % 60,
        ))
        await self.write_command(payload)

    async def request_countdown(self) -> None:
        self._notified &= ~NOTIFIED_COUNTDOWN
        await self.wait_notifications(NOTIFIED_COUNTDOWN)

    async def capture_notification(self, mask: int) -> int:
        self._notified &= ~mask
        return self._notified

    async def set_overload(self, threshold: int = 0,
                           turnoff: bool = False, alarm: bool = False) -> None:
        threshold = min(max(threshold, 0), 3699)
        payload = bytes((
            REQ_SET_OVERLOAD,
            (1 if turnoff else 0) << 7 | (1 if alarm else 0) << 6,
            threshold & 0xff,
            threshold >> 8,
        ))
        await self.write_command(payload)

    async def request_overload(self) -> None:
        await self.capture_notification(NOTIFIED_OVERLOAD)
        await self.write_command(bytes((REQ_OVERLOAD,)))
        await self.wait_notifications(NOTIFIED_OVERLOAD)

    async def set_standby(self, threshold: float = 0,
                          active: bool = False) -> None:
        threshold_raw = 0 if threshold <= 0 else min(int(threshold * 1000), 9999)
        payload = bytes((
            REQ_SET_STANDBY,
            (1 if active else 0) << 7,
            threshold_raw & 0xff,
            threshold_raw >> 8,
        ))
        await self.write_command(payload)

    async def request_standby(self) -> None:
        await self.capture_notification(NOTIFIED_STANDBY)
        await self.write_command(bytes((REQ_STANDBY,)))
        await self.wait_notifications(NOTIFIED_STANDBY)

    async def request_uptime(self) -> None:
        await self.capture_notification(NOTIFIED_UPTIME)
        await self.write_command(bytes((REQ_UPTIME,)))
        await self.wait_notifications(NOTIFIED_UPTIME)

    async def request_consumption(self) -> None:
        await self.capture_notification(NOTIFIED_CONSUMTION)
        await self.write_command(bytes((REQ_CONSUMTION,)))
        await self.wait_notifications(NOTIFIED_CONSUMTION)

    async def reset_data(self) -> None:
        await self.write_command(bytes((REQ_RESET,)))
        self.state.uptime = 0
        self.state.consumption = 0

    async def request_device(self) -> None:
        values = (
            ("name", SEM.DEVICE_NAME),
            ("serial", SEM.SERIAL),
            ("firmware", SEM.FIRMWARE),
            ("hardware", SEM.HARDWARE),
            ("software", SEM.SOFTWARE),
            ("vendor", SEM.VENDOR),
        )
        for name, uuid in values:
            raw = await self.read_gatt_char(uuid)
            self.state.device[name] = bytes(raw).split(b"\0", 1)[0].decode(
                "utf-8", errors="replace")


class SEML2CAP(SEM):
    """Raw ATT transport using a fixed-channel L2CAP socket."""

    AF_BLUETOOTH = getattr(socket, "AF_BLUETOOTH", 31)
    BTPROTO_L2CAP = getattr(socket, "BTPROTO_L2CAP", 0)
    ATT_CID = 4
    BDADDR_LE_PUBLIC = 1
    CONNECT_TIMEOUT = 15
    ATT_ERROR = 0x01
    ATT_READ_REQ = 0x0A
    ATT_READ_RSP = 0x0B
    ATT_WRITE_REQ = 0x12
    ATT_WRITE_RSP = 0x13
    ATT_NOTIFY = 0x1B
    ATT_INDICATE = 0x1D
    ATT_CONFIRM = 0x1E
    PERMANENT = (
        errno.EAFNOSUPPORT,
        errno.EPROTONOSUPPORT,
        getattr(errno, "ESOCKTNOSUPPORT", errno.EINVAL),
        errno.EACCES,
        errno.EPERM,
        getattr(errno, "ENODEV", errno.EINVAL),
        errno.EINVAL,
    )

    DEVICE_HANDLES = {
        "name": 3,
        "serial": 32,
        "firmware": 34,
        "hardware": 36,
        "software": 38,
        "vendor": 40,
    }

    def __init__(self, address: str, state: SEMState) -> None:
        self.state = state
        self._sock = None
        self._pending = None
        self._lock = None
        self._notified = 0
        self._notification_event = asyncio.Event()

    @property
    def is_connected(self) -> bool:
        return self._sock is not None

    @classmethod
    def sockaddr(cls, mac: str) -> bytes:
        """Build sockaddr_l2 for BlueZ: little-endian LE Bluetooth address."""
        bdaddr = bytes.fromhex(mac.replace(":", ""))[::-1]
        return struct.pack(
            "=HH6sHBx",
            cls.AF_BLUETOOTH,
            0,
            bdaddr,
            cls.ATT_CID,
            cls.BDADDR_LE_PUBLIC,
        )

    def _open(self) -> socket.socket:
        sock = None
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            sock = socket.socket(
                self.AF_BLUETOOTH,
                socket.SOCK_SEQPACKET,
                self.BTPROTO_L2CAP,
            )
            sock.setsockopt(
                socket.SOL_SOCKET,
                socket.SO_SNDTIMEO,
                struct.pack("ll", self.CONNECT_TIMEOUT, 0),
            )
            for call, mac in (
                (libc.bind, "00:00:00:00:00:00"),
                (libc.connect, self.state.mac),
            ):
                address = self.sockaddr(mac)
                if call(sock.fileno(), address, len(address)) != 0:
                    code = ctypes.get_errno()
                    raise OSError(code, os.strerror(code))
        except OSError as exc:
            if sock is not None:
                sock.close()
            if exc.errno in self.PERMANENT:
                raise SEMException(
                    f"L2CAP socket not usable: {exc.strerror} "
                    f"(errno {exc.errno}). Try --bleak."
                ) from None
            raise exc
        sock.setblocking(False)
        return sock

    async def connect(self, **kwargs) -> bool:
        if self.is_connected:
            return True
        LOGGER.info(f"Try to connect to {self.state.mac}")
        last_error = None
        for attempt in range(1, 4):
            try:
                loop = asyncio.get_running_loop()
                self._lock = asyncio.Lock()
                self._pending = None
                self._sock = await loop.run_in_executor(None, self._open)
                loop.add_reader(self._sock.fileno(), self._readable)
                LOGGER.info(f"Successfully connected to {self.state.mac}")
                return True
            except (SEMException, OSError) as exc:
                last_error = exc
                LOGGER.warning(
                    f"Connection attempt {attempt}/3 failed: {exc}")
                await asyncio.sleep(1.0)
        if isinstance(last_error, SEMException):
            raise last_error
        raise SEMException(
            f"Could not open L2CAP connection to {self.state.mac}: "
            f"{last_error}"
        )

    async def disconnect(self) -> None:
        LOGGER.info(f"Disconnect from {self.state.mac}")
        self._close(None)

    def _close(self, error) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                asyncio.get_running_loop().remove_reader(sock.fileno())
            except RuntimeError:
                pass
            sock.close()
        if self._pending is not None and not self._pending.done():
            self._pending.set_exception(
                SEMException(error or "connection lost"))

    def _readable(self) -> None:
        try:
            pdu = self._sock.recv(512)
        except BlockingIOError:
            return
        except OSError as exc:
            self._close(exc.strerror or str(exc))
            return
        if not pdu:
            self._close("disconnected by device")
            return

        LOGGER.debug(f"<<< ATT {pdu.hex()}")
        operation = pdu[0]
        if operation in (self.ATT_NOTIFY, self.ATT_INDICATE):
            if operation == self.ATT_INDICATE:
                self._sock.send(bytes((self.ATT_CONFIRM,)))
            handle = int.from_bytes(pdu[1:3], "little")
            payload = bytes(pdu[3:])
            LOGGER.debug(
                f"<<< Notification handle=0x{handle:03x} "
                f"value={' '.join(f'{b:02x}' for b in payload)}")
            self._notify_handle(handle, payload)
        elif self._pending is not None and not self._pending.done():
            self._pending.set_result(pdu)
        else:
            LOGGER.warning(f"Unexpected ATT PDU {pdu.hex()}")

    async def _request(self, pdu: bytes, expected: int, what: str) -> bytes:
        if not self.is_connected:
            raise SEMException("not connected")
        async with self._lock:
            loop = asyncio.get_running_loop()
            self._pending = loop.create_future()
            try:
                LOGGER.debug(f">>> ATT {pdu.hex()}")
                self._sock.send(pdu)
                response = await asyncio.wait_for(self._pending, 5.0)
            except asyncio.TimeoutError:
                raise SEMException(f"{what}: no response") from None
            finally:
                self._pending = None
        if response[0] == self.ATT_ERROR:
            code = response[4] if len(response) > 4 else -1
            raise SEMException(f"{what}: ATT error 0x{code:02x}")
        if response[0] != expected:
            raise SEMException(
                f"{what}: unexpected response {response.hex()}")
        return response

    async def write_command(self, payload: bytes) -> None:
        LOGGER.debug(f">>> handle=0x{HANDLE_CMD:03x} {payload.hex(' ')}")
        await self._request(
            bytes((self.ATT_WRITE_REQ,))
            + HANDLE_CMD.to_bytes(2, "little")
            + bytes(payload),
            self.ATT_WRITE_RSP,
            f"write handle {HANDLE_CMD}",
        )
        await asyncio.sleep(0.1)

    async def subscribe(self, handle: int) -> None:
        await self._request(
            bytes((self.ATT_WRITE_REQ,))
            + handle.to_bytes(2, "little")
            + b"\x01\x00",
            self.ATT_WRITE_RSP,
            f"subscribe handle {handle}",
        )

    async def read_gatt_char(self, uuid: str) -> bytes:
        handles = {
            self.DEVICE_NAME: "name",
            self.SERIAL: "serial",
            self.FIRMWARE: "firmware",
            self.HARDWARE: "hardware",
            self.SOFTWARE: "software",
            self.VENDOR: "vendor",
        }
        name = handles.get(uuid)
        handle = self.DEVICE_HANDLES.get(name or "")
        if handle is None:
            raise SEMException(f"L2CAP device characteristic not mapped: {uuid}")
        response = await self._request(
            bytes((self.ATT_READ_REQ,))
            + handle.to_bytes(2, "little"),
            self.ATT_READ_RSP,
            f"read handle {handle}",
        )
        return response[1:]

    async def request_device(self) -> None:
        for name, handle in self.DEVICE_HANDLES.items():
            response = await self._request(
                bytes((self.ATT_READ_REQ,))
                + handle.to_bytes(2, "little"),
                self.ATT_READ_RSP,
                f"read handle {handle}",
            )
            self.state.device[name] = bytes(response[1:].split(b"\0", 1)[0]).decode(
                "utf-8", errors="replace")

    def _notify_handle(self, handle: int, payload: bytes) -> None:
        if handle == HANDLE_MEASURES and len(payload) == 16:
            self._parse_measurement(payload)
            self._notified |= NOTIFIED_MEASUREMENT
        elif handle == HANDLE_CMD and payload:
            command = payload[0]
            if command == REQ_SCHEDULER and len(payload) == 8:
                self._parse_scheduler(payload)
                self._notified |= NOTIFIED_SCHEDULER
            elif command == REQ_COUNTDOWN and len(payload) == 4:
                self._parse_countdown(payload)
                self._notified |= NOTIFIED_COUNTDOWN
            elif command == REQ_OVERLOAD and len(payload) == 4:
                self._parse_overload(payload)
                self._notified |= NOTIFIED_OVERLOAD
            elif command == REQ_STANDBY and len(payload) == 4:
                self._parse_standby(payload)
                self._notified |= NOTIFIED_STANDBY
            elif command == REQ_UPTIME and len(payload) == 4:
                self.state.uptime = payload[1] | payload[2] << 8 | payload[3] << 16
                self._notified |= NOTIFIED_UPTIME
            elif command == REQ_CONSUMTION and len(payload) == 17:
                self.state.consumption = int.from_bytes(payload[13:17], "little")
                self._notified |= NOTIFIED_CONSUMTION
            elif command in (REQ_DATA_HOUR, REQ_DATA_MINUTE):
                self._parse_data(payload)
                self._notified |= NOTIFIED_DATA
        self._notification_event.set()

    async def wait_notifications(self, mask: int, timeout: float = 3.0) -> int:
        end = asyncio.get_running_loop().time() + timeout
        while self._notified & mask != mask:
            self._notification_event.clear()
            remaining = end - asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(
                    self._notification_event.wait(), remaining)
            except asyncio.TimeoutError:
                break
        return self._notified


def parse_clock(value: str) -> int:
    if re.fullmatch(r"\+[0-9]+", value):
        return int(value[1:])
    match = re.fullmatch(r"([0-2][0-9]):([0-5][0-9])", value)
    if not match:
        raise SEMException(f"Invalid time: {value}")
    hours = int(match.group(1))
    minutes = int(match.group(2))
    if hours > 23:
        raise SEMException(f"Invalid time: {value}")
    return hours * 60 + minutes


def split_commands(argv: list[str]) -> list[list[str]]:
    commands = []
    current = []
    for arg in argv:
        if arg == "-m":
            arg = "--measure"
        if arg.startswith("--"):
            if current:
                commands.append(current)
                current = []
            current.append(arg[2:])
        else:
            current.append(arg)
    if current:
        commands.append(current)
    return commands


HELP = {
    "sync": "--sync                             - synchronize time",
    "on": "--on                               - turn on socket",
    "off": "--off                              - turn off socket",
    "toggle": "--toggle                           - toggle socket",
    "status": "--status                           - get status",
    "measure": "-m, --measure [<s>]                - show live/historical measurement graphs",
    "header": "--header <measure|data>            - print a header",
    "uptime": "--uptime                           - query power-on uptime",
    "consumption": "--consumption                      - query power-on consumption",
    "total": "--total                            - query uptime and consumption",
    "data": "--data <hour|min> [range...]       - query recorded data",
    "reset": "--reset                            - reset recorded data",
    "scheduler": "--scheduler [1-6|reset] ...        - query or set a scheduler",
    "countdown": "--countdown [on|off] <time>        - set or query countdown",
    "overload": "--overload [watts] [warn|off]      - set or query overload",
    "standby": "--standby [watts] [warn|off]       - set or query standby",
    "device": "--device                           - request device metadata",
    "print": "--print                            - print gathered information",
    "json": "--json                             - print gathered information as JSON",
    "dump": "--dump                             - request all information",
    "sleep": "--sleep <n>                        - pause for n seconds",
    "verbose": "--verbose                          - enable verbose logging",
    "debug": "--debug                            - enable debug logging",
    "bleak": "--bleak                            - force the Bleak/BlueZ backend",
    "l2cap": "--l2cap                            - force the raw L2CAP backend",
    "help": "--help [command]                   - print help",
}


def print_help(command: Optional[str] = None) -> None:
    if command:
        print(HELP.get(command, f"Unknown command <{command}>."),
              file=sys.stderr)
        return
    print("Usage: <mac/alias> --<command1> [parameters...] --<command2>",
          file=sys.stderr)
    print("\nBasic commands:", file=sys.stderr)
    for name in ("on", "off", "toggle", "status"):
        print(HELP[name], file=sys.stderr)
    print("\nOther commands:", file=sys.stderr)
    for name in ("scheduler", "countdown", "overload", "standby", "uptime",
                 "consumption", "total", "measure", "data", "reset",
                 "device", "sync", "print", "json", "dump", "sleep",
                 "verbose", "debug", "bleak", "l2cap", "help"):
        print(HELP[name], file=sys.stderr)


class CommandExecutor:
    def __init__(self, sem: SEM) -> None:
        self.sem = sem
        self.initialized = False
        self.initialized_notifications = False
        self.initialized_measurement_notifications = False

    async def init(self) -> None:
        if not self.sem.is_connected:
            await self.sem.connect()
        if not self.initialized:
            await self.sem.sync()
            self.initialized = True

    async def init_command_notifications(self) -> None:
        await self.init()
        if not self.initialized_notifications:
            await self.sem.subscribe(HANDLE_SUBSCRIBE_CMD)
            self.initialized_notifications = True

    async def init_measurement_notifications(self) -> None:
        await self.init()
        if not self.initialized_measurement_notifications:
            await self.sem.subscribe(HANDLE_SUBSCRIBE_MEASURES)
            self.initialized_measurement_notifications = True

    async def execute(self, command: list[str]) -> None:
        name = command[0]
        args = command[1:]

        if name == "sync":
            await self.init()
        elif name in ("on", "off"):
            await self.init()
            await self.sem.switch(name == "on")
        elif name == "toggle":
            await self.init_measurement_notifications()
            measurement = await self.sem.capture_measurement()
            if measurement:
                await self.sem.switch(measurement["power"] == 0)
        elif name == "status":
            await self.init_measurement_notifications()
            measurement = await self.sem.capture_measurement()
            if measurement:
                print_measurement(measurement)
        elif name == "measure":
            await self.init_measurement_notifications()
            duration = int(args[0]) if args else -1
            dashboard = MeasurementDashboard(self.sem.state, duration)
            end = time.monotonic() + duration if duration > 0 else None
            with MeasurementInput() as keyboard:
                while True:
                    key = keyboard.read_key()
                    if key == "q":
                        break
                    if key == "up" and dashboard.mode == "live":
                        dashboard.mode = "historical"
                        await self.load_historical(dashboard)
                        dashboard.render()
                        continue
                    if key == "down" and dashboard.mode == "historical":
                        dashboard.mode = "live"
                        dashboard.render()
                        continue
                    if dashboard.mode == "historical":
                        if key in ("pageup", "pagedown"):
                            dashboard.move_history_page(
                                -1 if key == "pageup" else 1)
                            dashboard.render()
                        elif key in ("left", "right"):
                            dashboard.adjust_history_stream(
                                1 if key == "right" else -1)
                            await self.load_historical(dashboard)
                            dashboard.render()
                        elif key in ("+", "-"):
                            dashboard.adjust_scope(
                                1 if key == "+" else -1)
                            await self.load_historical(dashboard)
                            dashboard.render()
                        await asyncio.sleep(0.1)
                        continue
                    if key in ("+", "-"):
                        dashboard.adjust_scope(1 if key == "+" else -1)
                        dashboard.render()
                    capture = asyncio.create_task(
                        self.sem.capture_measurement())
                    switched_to_history = False
                    while not capture.done():
                        key = keyboard.read_key()
                        if key == "q":
                            capture.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await capture
                            return
                        if key == "up":
                            capture.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await capture
                            dashboard.mode = "historical"
                            await self.load_historical(dashboard)
                            dashboard.render()
                            switched_to_history = True
                            break
                        if key in ("+", "-"):
                            dashboard.adjust_scope(1 if key == "+" else -1)
                            dashboard.render()
                        await asyncio.sleep(0.1)
                    if switched_to_history:
                        continue
                    measurement = await capture
                    if measurement:
                        dashboard.add(measurement)
                        dashboard.render()
                    if (duration == 0
                            or (end is not None
                                and time.monotonic() >= end)):
                        break

        elif name == "uptime":
            await self.init_command_notifications()
            await self.sem.request_uptime()
            print_uptime(self.sem.state)
        elif name == "consumption":
            await self.init_command_notifications()
            await self.sem.request_consumption()
            print_consumption(self.sem.state)
        elif name == "total":
            await self.init_command_notifications()
            await self.sem.request_uptime()
            await self.sem.request_consumption()
            print_uptime(self.sem.state)
            print_consumption(self.sem.state)
            print_consumption_summary(self.sem.state)
        elif name == "overload":
            await self.init_command_notifications()
            if not args:
                await self.sem.request_overload()
                print_overload(self.sem.state)
            elif len(args) == 1 and args[0].lower() == "off":
                await self.sem.set_overload(0, False, False)
            elif args:
                threshold = int(args[0])
                action = args[1] if len(args) > 1 else "warn"
                alarm = len(args) > 2 and args[2].lower() == "alarm"
                await self.sem.set_overload(
                    threshold, action == "off", alarm or action == "alarm")
        elif name == "standby":
            await self.init_command_notifications()
            if not args:
                await self.sem.request_standby()
                print_standby(self.sem.state)
            elif args == ["off"]:
                await self.sem.set_standby(0, False)
            elif len(args) == 2:
                await self.sem.set_standby(
                    float(args[0]), args[1].lower() == "off")
        elif name == "countdown":
            await self.init_command_notifications()
            if not args:
                await self.init_measurement_notifications()
                measurement = await self.sem.capture_measurement()
                if measurement and measurement["countdown"]:
                    await self.sem.request_countdown()
                else:
                    self.sem.state.countdown_state = {
                        "active": False,
                        "action": 0,
                        "remaining": "00:00:00",
                    }
                print_countdown(self.sem.state)
            elif args == ["reset"]:
                await self.init()
                await self.sem.set_countdown(False, "00:00")
            elif len(args) == 2:
                await self.init()
                runtime = calculate_countdown_runtime(args[1])
                await self.sem.set_countdown(args[0].lower() == "on", runtime)
        elif name == "scheduler":
            await self.init_command_notifications()
            if not args:
                for i in range(6):
                    await self.sem.request_scheduler(i)
                    print_scheduler(self.sem.state, i)
            elif len(args) == 1 and args[0] == "reset":
                for i in range(6):
                    await self.sem.set_scheduler(
                        i, False, "00:00", False, "00:00", False, "_______")
            elif len(args) >= 1:
                index = int(args[0]) - 1
                if len(args) == 1:
                    await self.sem.request_scheduler(index)
                    print_scheduler(self.sem.state, index)
                elif len(args) == 2:
                    await self.sem.request_scheduler(index)
                    action = args[1].lower()
                    if action not in ("set", "unset", "reset"):
                        raise SEMException(
                            "Usage: --scheduler <n> <set|unset|reset>")
                    if action == "reset":
                        await self.sem.set_scheduler(
                            index, False, "00:00", False, "00:00",
                            False, "_______")
                    else:
                        scheduler = self.sem.state.scheduler[index]
                        if not scheduler:
                            raise SEMException(
                                f"Scheduler {index + 1} is not initialized")
                        await self.sem.set_scheduler(
                            index, action == "set",
                            scheduler["start_time"],
                            scheduler["start_action"],
                            scheduler["stop_time"],
                            scheduler["stop_action"],
                            scheduler["weekdays"])
                elif len(args) >= 5:
                    active = True
                    weekdays = args[5] if len(args) >= 6 else "_______"
                    if weekdays.lower() == "sameday":
                        weekdays = sameday_weekdays()
                    now = datetime.now()
                    now_clock = f"{now.hour:02d}:{now.minute:02d}"
                    start = calculate_relative_time(args[2], now_clock)
                    stop = calculate_relative_time(args[4], start)
                    await self.sem.set_scheduler(
                        index, active,
                        start,
                        args[1].lower() == "on",
                        stop,
                        args[3].lower() == "on",
                        weekdays)
        elif name == "data":
            await self.init_command_notifications()
            await execute_data(self.sem, args)
        elif name == "reset":
            await self.init()
            await self.sem.reset_data()
        elif name == "device":
            await self.init()
            await self.sem.request_device()
            print_device(self.sem)
        elif name == "print":
            print_sem(self.sem)
        elif name == "json":
            print(json.dumps(json_sem(self.sem), indent=2))
        elif name == "dump":
            await self.init_command_notifications()
            if not self.initialized_measurement_notifications:
                await self.sem.subscribe(HANDLE_SUBSCRIBE_MEASURES)
                self.initialized_measurement_notifications = True
            await self.sem.request_device()
            await self.sem.request_uptime()
            await self.sem.request_consumption()
            await self.sem.request_overload()
            await self.sem.request_standby()
            for i in range(6):
                await self.sem.request_scheduler(i)
            await self.sem.capture_measurement()
            print_sem(self.sem)
        elif name == "sleep":
            await asyncio.sleep(int(args[0]) if args else 0)
        elif name == "verbose":
            LOGGER.level = Logger.LEVELS["INFO"]
        elif name == "debug":
            LOGGER.level = Logger.LEVELS["DEBUG"]
        elif name == "header":
            if args and args[0] == "measure":
                print("Timestamp\tPower\tCountdown\tVolt (V)\tAmpere (A)\t"
                      "Watt (W)\tFrequency (Hz)\tPower factor")
            elif args and args[0] == "data":
                print("Timestamp\tWatt (Wh)")
        elif name == "help":
            print_help(args[0] if args else None)
        else:
            print_help()
            raise SEMException(f"Unknown command <{name}>")

    async def load_historical(self, dashboard: "MeasurementDashboard") -> None:
        await self.init_command_notifications()
        await self.sem.request_uptime()
        await self.sem.request_consumption()
        stream = dashboard.history_stream
        unit_seconds = 60 if stream == "minute" else 3600
        max_records = 48 * 60 if stream == "minute" else 89 * 24
        records = min(
            max_records,
            dashboard.history_scope // unit_seconds * dashboard.HISTORY_POINTS,
        )
        data = (
            self.sem.state.data_minutes
            if stream == "minute"
            else self.sem.state.data_hours
        )
        latest_index = int(time.time()) // unit_seconds
        oldest_index = latest_index - max_records + 1
        for index in list(data):
            if index < oldest_index:
                del data[index]

        def show_progress(completed: int, total: int) -> None:
            percentage = completed * 100 // total if total else 100
            print(
                f"\rUpdating {stream} historical data: "
                f"{completed}/{total} ({percentage}%)",
                end="",
                file=sys.stderr,
                flush=True,
            )

        if not data:
            ranges = [(0, records)]
        else:
            refresh_count = min(8, records)
            ranges = [(0, refresh_count)]
            cached_oldest = min(data)
            cached_newest = max(data)
            missing_newer_end = min(
                records, latest_index - cached_newest)
            if missing_newer_end > refresh_count:
                ranges.append((refresh_count, missing_newer_end))
            required_oldest = latest_index - records + 1
            if required_oldest < cached_oldest:
                start_shift = latest_index - cached_oldest + 1
                ranges.append((start_shift, records))

        total_requested = sum(end - start for start, end in ranges)
        show_progress(0, total_requested)
        await request_history_ranges(
            self.sem, stream, ranges, show_progress)
        print(file=sys.stderr)
        dashboard.set_history_data(
            data
        )


def calculate_relative_time(value: str, base: str = "00:00") -> str:
    if value.startswith("+"):
        base_minutes = parse_clock(base)
        minutes = base_minutes + int(value[1:])
        return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"
    return value


def calculate_countdown_runtime(value: str, now: Optional[datetime] = None) -> str:
    if value.startswith("+"):
        runtime_minutes = int(value[1:])
    else:
        current = now or datetime.now()
        target = parse_clock(value)
        current_minutes = current.hour * 60 + current.minute
        runtime_minutes = (1440 + target - current_minutes) % 1440
    return f"{runtime_minutes // 60:02d}:{runtime_minutes % 60:02d}"


def sameday_weekdays(now: Optional[datetime] = None) -> str:
    current = now or datetime.now()
    index = (current.weekday() + 1) % 7
    weekdays = list("_______")
    weekdays[index] = WEEKDAYS[index]
    return "".join(weekdays)


async def execute_data(sem: SEM, args: list[str]) -> None:
    if not args or args[0] not in ("hour", "min"):
        raise SEMException("Usage: --data <hour|min> [range...]")
    scope = REQ_DATA_HOUR if args[0] == "hour" else REQ_DATA_MINUTE
    now = datetime.now()

    if scope == REQ_DATA_HOUR:
        last_complete = int(now.timestamp()) // 3600 * 3600
        if len(args) == 1:
            start = last_complete - 24 * 3600
            end = last_complete
        elif args[1] == "all":
            start = last_complete - 89 * 24 * 3600
            end = last_complete
        elif args[1].startswith("-") and args[1][1:].isdigit():
            start = last_complete + int(args[1]) * 3600
            end = start + 3600
        else:
            raise SEMException("Invalid hourly data range")
        unit_seconds = 3600
    else:
        last_complete = int(now.timestamp()) // 60 * 60
        if len(args) == 1:
            start = last_complete - 60 * 60
            end = last_complete
        elif args[1] == "all":
            start = last_complete - 48 * 3600
            end = last_complete
        elif args[1].startswith("-") and args[1][1:].isdigit():
            start = last_complete + int(args[1]) * 3600
            end = start + 3600
        else:
            raise SEMException("Invalid minute data range")
        unit_seconds = 60

    supported_start = last_complete - (
        89 * 86400 if scope == REQ_DATA_HOUR else 48 * 3600)
    if start < supported_start:
        raise SEMException("Begin is out of supported range")

    units = int((end - start) / unit_seconds)
    chunks = units // 8
    remains = units % 8
    shift = max(0, int((now.timestamp() - end) / unit_seconds))

    for chunk in range(chunks + 1):
        count = remains if chunk == chunks else 8
        if count <= 0:
            break
        data_before = len(
            sem.state.data_hours if scope == REQ_DATA_HOUR
            else sem.state.data_minutes)
        current_shift = chunk * 8 + shift
        sem._notified &= ~NOTIFIED_DATA
        await sem.write_command(bytes((
            scope, current_shift & 0xff,
            (current_shift >> 8) & 0xff, count)))
        await sem.wait_notifications(NOTIFIED_DATA)
        data_after = len(
            sem.state.data_hours if scope == REQ_DATA_HOUR
            else sem.state.data_minutes)
        if data_after == data_before:
            break

    data = sem.state.data_hours if scope == REQ_DATA_HOUR else sem.state.data_minutes
    for index in sorted(data):
        timestamp = index * unit_seconds
        print(f"{datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d %H:%M:%S')}\t"
              f"{data[index]}")


async def request_history_data(
    sem: SEM,
    stream: str,
    records: int,
    progress: Optional[Callable[[int, int], None]] = None,
) -> None:
    data = (
        sem.state.data_minutes
        if stream == "minute"
        else sem.state.data_hours
    )
    data.clear()
    await request_history_ranges(sem, stream, [(0, records)], progress)


async def request_history_ranges(
    sem: SEM,
    stream: str,
    ranges: list[tuple[int, int]],
    progress: Optional[Callable[[int, int], None]] = None,
) -> None:
    scope = REQ_DATA_MINUTE if stream == "minute" else REQ_DATA_HOUR
    total = sum(end - start for start, end in ranges)
    completed = 0
    for start, end in ranges:
        for shift in range(start, end, 8):
            count = min(8, end - shift)
            sem._notified &= ~NOTIFIED_DATA
            await sem.write_command(bytes((
                scope, shift & 0xff, (shift >> 8) & 0xff, count)))
            await sem.wait_notifications(NOTIFIED_DATA)
            completed += count
            if progress is not None:
                progress(completed, total)


def print_measurement(measurement: dict) -> None:
    print("\tStatus:")
    print("\t  Power:\t", "on" if measurement["power"] == 1 else "off")
    print("\t  Countdown:\t", "on" if measurement["countdown"] == 1 else "off")
    print(f"\t  Voltage:\t{measurement['voltage']} VAC")
    print(f"\t  Ampere:\t{measurement['ampere']} A")
    print(f"\t  Watts:\t{measurement['watts']} W")
    print(f"\t  Frequency:\t{measurement['frequency']} Hz")
    print(f"\t  Power factor:\t{measurement['factor']}")


class MeasurementInput:
    def __init__(self) -> None:
        self.enabled = sys.stdin.isatty()
        self._settings = None

    def __enter__(self) -> "MeasurementInput":
        if self.enabled and os.name == "posix":
            self._settings = termios.tcgetattr(sys.stdin)
            tty.setcbreak(sys.stdin.fileno())
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._settings is not None:
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, self._settings)

    def read_key(self) -> Optional[str]:
        if not self.enabled:
            return None
        if os.name == "nt":
            import msvcrt
            if not msvcrt.kbhit():
                return None
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0") and msvcrt.kbhit():
                return {
                    "H": "up", "P": "down", "K": "left", "M": "right",
                    "I": "pageup", "Q": "pagedown",
                }.get(msvcrt.getwch())
            return key.lower()
        readable, _, _ = select.select([sys.stdin], [], [], 0)
        if not readable:
            return None
        key = sys.stdin.read(1)
        if key != "\x1b":
            return key.lower()
        sequence = ""
        deadline = time.monotonic() + 0.1
        while len(sequence) < 5:
            timeout = max(0.0, deadline - time.monotonic())
            readable, _, _ = select.select([sys.stdin], [], [], timeout)
            if not readable:
                break
            sequence += sys.stdin.read(1)
            if sequence[-1] in "ABCDHF~":
                break
        return {
            "[A": "up", "[B": "down", "[C": "right", "[D": "left",
            "[5~": "pageup", "[6~": "pagedown",
            "OA": "up", "OB": "down", "OC": "right", "OD": "left",
        }.get(sequence)


class MeasurementDashboard:
    GRAPH_HEIGHT = 6
    MAX_HISTORY_SECONDS = 24 * 60 * 60
    HISTORY_POINTS = 60
    SCOPES = (
        1, 2, 5, 15, 30, 60, 2 * 60, 5 * 60, 10 * 60, 15 * 60,
        30 * 60, 60 * 60, 2 * 60 * 60, 3 * 60 * 60, 6 * 60 * 60,
        12 * 60 * 60, 24 * 60 * 60,
    )
    HISTORY_SCOPES = {
        "minute": (60, 120, 300, 900, 1800, 3600, 7200, 10800),
        "hour": (3600, 7200, 10800, 21600, 43200, 86400, 172800),
    }
    VALUES = (
        ("Voltage", "voltage", "V", "\033[36m"),
        ("Current", "ampere", "A", "\033[35m"),
        ("Power", "watts", "W", "\033[33m"),
        ("Frequency", "frequency", "Hz", "\033[32m"),
        ("Power factor", "factor", "", "\033[34m"),
    )
    RESET = "\033[0m"

    def __init__(self, state: SEMState, duration: int) -> None:
        self.state = state
        self.duration = duration
        self.started = time.monotonic()
        self.mode = "live"
        self.scope_index = self.SCOPES.index(1)
        self.history_stream = "minute"
        self.history_scope_index = 0
        self.history_page_offset = 0
        self.history_data: dict[int, float] = {}
        self.samples: deque[dict] = deque()
        self.timestamps: deque[datetime] = deque()
        self.sample_count = 0

    def add(self, measurement: dict) -> None:
        self.samples.append(dict(measurement))
        self.timestamps.append(datetime.now())
        self.sample_count += 1
        cutoff = datetime.now() - timedelta(seconds=self.MAX_HISTORY_SECONDS)
        while self.timestamps and self.timestamps[0] < cutoff:
            self.timestamps.popleft()
            self.samples.popleft()
        self.state.measurement = measurement

    @property
    def scope(self) -> int:
        return self.SCOPES[self.scope_index]

    def adjust_scope(self, direction: int) -> None:
        if self.mode == "historical":
            self.history_scope_index = max(
                0,
                min(
                    len(self.HISTORY_SCOPES[self.history_stream]) - 1,
                    self.history_scope_index + direction,
                ),
            )
            self.history_page_offset = 0
            return
        self.scope_index = max(
            0, min(len(self.SCOPES) - 1, self.scope_index + direction))

    @property
    def history_scope(self) -> int:
        return self.HISTORY_SCOPES[self.history_stream][self.history_scope_index]

    def adjust_history_stream(self, direction: int) -> None:
        streams = ("minute", "hour")
        index = streams.index(self.history_stream)
        self.history_stream = streams[max(0, min(1, index + direction))]
        self.history_scope_index = 0
        self.history_page_offset = 0

    def move_history_page(self, direction: int) -> None:
        graph_width = self._historical_graph_width()
        page = max(1, graph_width // 2)
        if direction < 0:
            unit_seconds = 60 if self.history_stream == "minute" else 3600
            records_per_point = self.history_scope // unit_seconds
            latest_index = int(time.time()) // unit_seconds
            if self.history_data:
                max_offset = max(
                    0,
                    (latest_index - min(self.history_data) + 1)
                    // records_per_point
                    - graph_width,
                )
                self.history_page_offset = min(
                    max_offset, self.history_page_offset + page)
            else:
                self.history_page_offset += page
            return
        self.history_page_offset = max(
            0, self.history_page_offset - page)

    def set_history_data(self, data: dict[int, float]) -> None:
        self.history_data = dict(data)

    def visible_samples(self) -> list[tuple[datetime, dict]]:
        current_bucket = int(time.time()) // self.scope
        return [
            (timestamp, sample)
            for timestamp, sample in zip(self.timestamps, self.samples)
            if int(timestamp.timestamp()) // self.scope == current_bucket
        ]

    def averages(self) -> dict[str, float]:
        visible = self.visible_samples()
        if not visible and self.samples:
            visible = [(self.timestamps[-1], self.samples[-1])]
        if not visible:
            return {}
        return {
            key: sum(sample[key] for _, sample in visible) / len(visible)
            for _, key, _, _ in self.VALUES
        }

    def graph_samples(self, width: int) -> list[tuple[datetime, dict]]:
        return list(zip(self.timestamps, self.samples))

    def render(self) -> None:
        if not self.samples and self.mode == "live":
            return
        if self.mode == "historical":
            self._render_historical()
            return
        lines = self._panel_lines()
        width = max(len(line) for line in lines)
        graph_prefix_width = len("         | ")
        panel_gap = 2
        graph_width = max(
            20,
            shutil.get_terminal_size((120, 40)).columns
            - width
            - panel_gap
            - graph_prefix_width,
        )
        graphs = [
            self._graph_lines(label, key, unit, color, graph_width)
            for label, key, unit, color in self.VALUES
        ]
        output = ["\033[H\033[2J", "Live measurement"]
        self._print_layout(output, lines, graphs, width)

    def _render_historical(self) -> None:
        lines = self._historical_panel_lines()
        width = max(len(line) for line in lines)
        graph_width = self._historical_graph_width()
        graphs = [self._historical_graph_lines(graph_width)]
        output = ["\033[H\033[2J", "Historical measurement"]
        self._print_layout(output, lines, graphs, width)

    def _historical_graph_width(self) -> int:
        lines = self._historical_panel_lines()
        width = max(len(line) for line in lines)
        graph_prefix_width = len("         | ")
        return max(
            20,
            shutil.get_terminal_size((120, 40)).columns
            - width
            - 2
            - graph_prefix_width,
        )

    def _print_layout(
        self, output: list[str], lines: list[str],
        graphs: list[list[str]], width: int,
    ) -> None:
        for index in range(max(len(lines), sum(len(graph) for graph in graphs))):
            left = lines[index] if index < len(lines) else ""
            right = ""
            offset = 0
            for graph in graphs:
                if offset <= index < offset + len(graph):
                    right = graph[index - offset]
                    break
                offset += len(graph)
            output.append(f"{left:<{width}}  {right}".rstrip())
        print("\n".join(output), flush=True)

    def _historical_panel_lines(self) -> list[str]:
        uptime = self.state.uptime
        consumption = self.state.consumption
        uptime_text = format_uptime(uptime)
        consumption_text = (
            f"{consumption / 1000.0:.1f} kWh"
            if consumption is not None else "-"
        )
        return [
            f"Device: {self.state.alias or '-'}",
            f"MAC:    {self.state.mac}",
            "Mode:   Historical",
            f"Stream: {self.history_stream} (←/→ to switch)",
            f"Scope:  {format_duration(self.history_scope)} (+/- to change)",
            "PgUp/PgDn: move time, ↓: live, q: quit",
            "",
            "Total:",
            f"  Uptime:       {uptime_text}",
            f"  Consumption:  {consumption_text}",
        ]

    def _historical_graph_lines(self, graph_width: int) -> list[str]:
        unit_seconds = 60 if self.history_stream == "minute" else 3600
        records_per_point = self.history_scope // unit_seconds
        latest_index = int(time.time()) // unit_seconds
        offset = self.history_page_offset
        if not self.history_data:
            points: list[Optional[float]] = [None] * graph_width
        else:
            first_index = (
                latest_index
                - (offset + graph_width) * records_per_point
                + 1
            )
            points = []
            for bucket in range(graph_width):
                start = first_index + bucket * records_per_point
                values = [
                    self.history_data[index]
                    for index in range(start, start + records_per_point)
                    if index in self.history_data
                ]
                points.append(sum(values) / len(values) if values else None)
        first_time = datetime.fromtimestamp(
            (
                latest_index
                - (offset + graph_width) * records_per_point
                + 1
            )
            * unit_seconds
        )
        last_time = datetime.fromtimestamp(
            (latest_index - offset * records_per_point + 1) * unit_seconds
        )
        return self._format_graph(
            "Consumption", "Wh", "\033[33m", points, first_time, last_time)

    def _panel_lines(self) -> list[str]:
        measurement = self.samples[-1]
        averages = self.averages()
        elapsed = max(0, int(time.monotonic() - self.started))
        period = f"{self.duration}s" if self.duration >= 0 else f"{elapsed}s"
        scope = format_duration(self.scope)
        lines = [
            f"Device: {self.state.alias or '-'}",
            f"MAC:    {self.state.mac}",
            "Mode:   Live",
            f"Period: {period}",
            f"Scope:  {scope} (+/- to change)",
            f"Samples: {len(self.visible_samples())}/{self.sample_count}",
            "Press ↑ for history, q to quit",
            "",
            "Current:",
            f"  Power:     {'on' if measurement['power'] else 'off'}",
            f"  Countdown: {'on' if measurement['countdown'] else 'off'}",
        ]
        for label, key, unit, _ in self.VALUES:
            lines.append(f"  {label + ':':<11}{measurement[key]:.1f} {unit}".rstrip())
        lines.append("")
        lines.append("Average:")
        for label, key, unit, _ in self.VALUES:
            lines.append(f"  {label + ':':<11}{averages[key]:.1f} {unit}".rstrip())
        return lines

    def _graph_lines(
        self, label: str, key: str, unit: str, color: str, graph_width: int
    ) -> list[str]:
        visible = self.graph_samples(graph_width)
        points = self._bucket_values(visible, key, graph_width)
        current_bucket = int(time.time()) // self.scope
        first_time = datetime.fromtimestamp(
            (current_bucket - graph_width + 1) * self.scope
        )
        last_time = datetime.fromtimestamp(
            (current_bucket + 1) * self.scope
        )
        return self._format_graph(
            label, unit, color, points, first_time, last_time)

    def _format_graph(
        self, label: str, unit: str, color: str,
        points: list[Optional[float]],
        first_time: datetime, last_time: datetime,
    ) -> list[str]:
        numeric_points = [point for point in points if point is not None]
        if not numeric_points:
            return [f"{color}{label} ({unit}){self.RESET}"]
        minimum = min(numeric_points)
        maximum = max(numeric_points)
        if minimum == maximum:
            minimum -= 1
            maximum += 1
        average = sum(numeric_points) / len(numeric_points)
        columns = [
            (
                None
                if value is None
                else round(
                    (value - minimum)
                    / (maximum - minimum)
                    * (self.GRAPH_HEIGHT - 1)
                )
            )
            for value in points
        ]
        graph = [
            f"{color}{label} ({unit}) "
            f"[min={minimum:.1f}, avg={average:.1f}, max={maximum:.1f}]"
            f"{self.RESET}"
        ]
        for row in range(self.GRAPH_HEIGHT - 1, -1, -1):
            boundary = maximum if row == self.GRAPH_HEIGHT - 1 else (
                minimum if row == 0 else "")
            graph.append(
                f"{boundary:>8.1f} | " if boundary != "" else "         | "
                f"{color}{''.join('*' if point == row else ' ' for point in columns)}"
                f"{self.RESET}"
            )
        graph.append(f"         +{'-' * len(points)}>")
        first_label = first_time.strftime("%H:%M:%S")
        last_label = last_time.strftime("%H:%M:%S")
        graph.append(
            " " * 10
            + first_label
            + " " * max(1, len(points) - len(first_label) - len(last_label))
            + last_label
        )
        return graph

    def _bucket_values(
        self, samples: list[tuple[datetime, dict]], key: str, width: int
    ) -> list[Optional[float]]:
        if not samples:
            return [None] * width
        current_bucket = int(time.time()) // self.scope
        first_bucket = current_bucket - width + 1
        buckets: list[list[float]] = [[] for _ in range(width)]
        for timestamp, sample in samples:
            bucket = int(timestamp.timestamp()) // self.scope - first_bucket
            if 0 <= bucket < width:
                buckets[bucket].append(sample[key])
        return [
            sum(bucket) / len(bucket) if bucket else None
            for bucket in buckets
        ]


def format_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    return f"{seconds // 60}m"


def format_uptime(minutes: Optional[int]) -> str:
    if minutes is None:
        return "-"
    days, remaining = divmod(minutes, 1440)
    return f"{days} days, {remaining // 60:02d}:{remaining % 60:02d}"


def print_scheduler(state: SEMState, index: int) -> None:
    scheduler = state.scheduler[index]
    if not scheduler:
        return
    print(f"\tScheduler {index + 1}:")
    print("\t  Active:\t", "on" if scheduler["active"] else "off")
    print("\t  Begin:\t", scheduler["start_time"],
          "turn", "on" if scheduler["start_action"] else "off")
    print("\t  End:\t", scheduler["stop_time"],
          "turn", "on" if scheduler["stop_action"] else "off")
    print("\t  Weekdays:\t", scheduler["weekdays"])


def print_countdown(state: SEMState) -> None:
    countdown = state.countdown_state
    if countdown:
        print("\tCountdown:", "on" if countdown["active"] else "off")
        print("\t  Action:\t", "on" if countdown["action"] else "off")
        print("\t  Remaining:\t", countdown["remaining"])


def print_overload(state: SEMState) -> None:
    value = state.overload
    if value:
        print("\tOverload:")
        print("\t  Threshold:\t", value["threshold"], "W")
        print("\t  Action:\t", "turn off" if value["turnoff"] else "LED")
        print("\t  Alarm:\t", "yes" if value["alarm"] else "no")


def print_standby(state: SEMState) -> None:
    value = state.standby
    if value:
        print("\tStandby:")
        print("\t  Threshold:\t", value["threshold"], "W")
        print("\t  Action:\t", "turn off" if value["active"] else "LED")


def print_uptime(state: SEMState) -> None:
    if state.uptime is not None:
        days, minutes = divmod(state.uptime, 1440)
        print(f"\tUptime:\t{days} days, {minutes // 60:02d}:{minutes % 60:02d}")


def print_consumption(state: SEMState) -> None:
    if state.consumption is not None:
        print(f"\tConsumption:\t{state.consumption / 1000.0} kWh")


def print_consumption_summary(state: SEMState) -> None:
    if state.consumption is not None and state.uptime:
        avg = round(10 * state.consumption / (state.uptime / 60.0)) / 10.0
        estimated_year = round(525600 * state.consumption / 1000.0 / state.uptime)
        print(f"\tAvg. consumption:\t{avg} Wh")
        print(f"\tEst. per year:\t{estimated_year} kWh")


def print_device(sem: SEM) -> None:
    state = sem.state
    print("\tMac:\t", state.mac)
    for name in ("name", "vendor", "serial", "firmware", "hardware", "software"):
        print(f"\tDevice {name}: \t{state.device.get(name, '')}")
    print(f"\tDevice secret:\t0x{state.secret & 0xffff:04x}")
    print("\tAlias:\t", state.alias)


def json_sem(sem: SEM) -> dict:
    state = sem.state
    return {
        "device": {
            "mac": state.mac,
            "name": state.device.get("name"),
            "vendor": state.device.get("vendor"),
            "serial": state.device.get("serial"),
            "firmware": state.device.get("firmware"),
            "hardware": state.device.get("hardware"),
            "software": state.device.get("software"),
            "secret": f"0x{state.secret & 0xffff:04x}",
            "alias": state.alias,
        },
        "status": state.measurement,
        "uptime": state.uptime,
        "consumption": state.consumption,
        "schedulers": [value for value in state.scheduler if value],
        "countdown": state.countdown_state,
        "overload": state.overload,
        "standby": state.standby,
    }


def print_sem(sem: SEM) -> None:
    state = sem.state
    if state.device:
        print("\tDevice name:\t", state.device.get("name", ""))
    if state.measurement:
        print_measurement(state.measurement)
    print_uptime(state)
    print_consumption(state)
    print_consumption_summary(state)
    for i in range(6):
        print_scheduler(state, i)
    print_countdown(state)
    print_overload(state)
    print_standby(state)


async def find_device(address: str, timeout: float = 5.0):
    if BleakScanner is None:
        raise SEMException(
            "The Bleak backend is unavailable. Install Bleak and try again.")
    LOGGER.info(f"Scanning for {address}")
    found = None

    def callback(device, advertising_data):
        nonlocal found
        if found is None and device.address.upper() == address.upper():
            found = device

    async with BleakScanner(callback) as scanner:
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while found is None and loop.time() < end:
            await asyncio.sleep(0.1)

    device = found
    if device is None:
        raise SEMException(f"Could not find Bluetooth device {address}")
    return device


def default_transport_backend() -> str:
    return "bleak" if os.name == "nt" else "l2cap"


async def async_main(argv: list[str]) -> int:
    argv = list(argv)
    backend = default_transport_backend()
    transport_options = ("--bleak", "--gatt", "--l2cap")
    forced_backend = None
    for option in transport_options:
        while option in argv:
            argv.remove(option)
            if option in ("--bleak", "--gatt"):
                forced_backend = "bleak"
            else:
                forced_backend = "l2cap"
    if forced_backend is not None:
        backend = forced_backend

    if not argv:
        print_help()
        return 1

    if argv[0].startswith("--"):
        if argv[0] == "--help" or argv[0] == "---help":
            print_help(argv[1] if len(argv) > 1 else None)
            return 1

    identifier = argv[0]
    mac, alias = resolve_mac(identifier)
    state = SEMState(mac, alias)

    if backend == "l2cap":
        if os.name == "nt":
            raise SEMException(
                "The raw L2CAP backend is not available on Windows. "
                "Use the default Bleak backend.")
        sem = SEML2CAP(mac, state)
    else:
        ble_device = await find_device(mac)
        sem = SEM(ble_device, state)
    executor = CommandExecutor(sem)

    try:
        for command in split_commands(argv[1:]):
            await executor.execute(command)
    finally:
        if sem.is_connected:
            await sem.disconnect()
    return 0


def main() -> int:
    try:
        return asyncio.run(async_main(sys.argv[1:]))
    except KeyboardInterrupt:
        LOGGER.warning("Interrupted")
        return 130
    except (SEMException, BleakError, OSError, ValueError) as exc:
        LOGGER.error(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
