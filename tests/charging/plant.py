# SPDX-License-Identifier: MPL-2.0
# Copyright (c) 2027, JohnsonGee

"""A simulated charger, cable, charge pump, buck charger, battery and fuel gauge.

It answers at the register level of the parts on the board: the SC8585 and the BQ27Z561 on I2C and the charging
firmware on GLINK. The electrical and thermal constants are estimates of the right size, not measurements of a phone.
"""
import math
import struct

MSEC, SEC = 10**6, 10**9
GAUGE, PUMP, BUS = 0x55, 0x6E, 0xA94000
TLMM, PUMP_IRQ = 0x148, 67
SHORT_PIN = 0x6A5, 5  # shorts the connector when it burns
OWNER = 0x800A
READ, WRITE = 1, 2

# Properties of the charging firmware
ONLINE, VBUS, IBUS, REAL_TYPE = 0x20001, 0x20002, 0x20004, 0x2000C
CHARGE_STATUS, CHARGE_TYPE, CHARGE_ENABLE, CHARGE_CURRENT = 0x2001, 0x2002, 0x2003, 0x2005
TERM_CURRENT, TERM_VOLT, INPUT_LIMIT, VSYS = 0x2006, 0x2007, 0x2008, 0x200C
INPUT_SUSPEND, PACK_VBAT, PACK_IBAT, PACK_TBAT = 0x201C, 0x2027, 0x2028, 0x202B
PD_STATE, PDOS, PPS_MAX_CURRENT, PPS_APDO, TYPEC_MODE = 0x2100E, 0x21014, 0x21016, 0x21017, 0x21018
PPS_SELECT, FIXED_VOLT, PPS_STATUS, PPS_MAX_POWER = 0x2101A, 0x2101B, 0x2101C, 0x2101E
TYPE_NONE, TYPE_DCP, TYPE_PPS = 0, 1, 0xB

FIXED, PPS = 0, 3
ADAPTER_100W = [(5000, 5000, 3000, FIXED), (9000, 9000, 3000, FIXED), (15000, 15000, 3000, FIXED),
                (20000, 20000, 5000, FIXED), (3300, 21000, 5000, PPS)]
ADAPTER_65W = [(5000, 5000, 3000, FIXED), (9000, 9000, 3000, FIXED), (15000, 15000, 3000, FIXED),
               (20000, 20000, 3250, FIXED), (3300, 21000, 3000, PPS)]

# Open circuit voltage of a silicon-carbon cell with a 4.53 V limit. The gauge calls it full a little early.
OCV = [(0.0, 3.20), (0.03, 3.45), (0.1, 3.62), (0.2, 3.72), (0.3, 3.79), (0.4, 3.85), (0.5, 3.93), (0.6, 4.03),
       (0.7, 4.14), (0.8, 4.25), (0.9, 4.37), (1.0, 4.515), (1.1, 4.66)]


def interpolate(table, x):
    if x <= table[0][0]:
        return table[0][1]
    for (a, u), (b, v) in zip(table, table[1:]):
        if x <= b:
            return u + (v - u) * (x - a) / (b - a)
    return table[-1][1]


class Plant:
    STEP = 20 * MSEC

    def __init__(self, soc=0.1, temperature=25.0, ambient=25.0, capacity=8.5):
        self.soc, self.temperature, self.ambient, self.capacity = soc, temperature, ambient, capacity
        self.pack_resistance, self.pump_resistance, self.cable_resistance = 0.011, 0.0025, 0.09
        self.heat_capacity, self.cooling = 230.0, 0.22  # J/K and W/K
        self.interrupts, self.supplies_changed, self.last = {}, 0, 0
        self.adapter, self.request = None, (5000, 3000)
        self.vbus = self.ibus = self.ibat = 0.0
        self.pump_current = self.buck_current = 0.0
        self.regs = bytearray(256)
        self.regs[0x6E] = 0x85
        self.properties = {}
        self.writes, self.requests, self.history = [], [], []
        self.gauge_block = bytes(36)
        self.gauge_fast = False
        self.silent = self.pump_dead = self.gauge_dead = False  # faults
        self.pump_events = []
        self.fed = 0
        self.cycles = 20
        self.extra_heat = 0.0
        self.connector = None  # its temperature, when it differs from the battery
        self.missing = set()  # thermal zones that do not answer
        self.fixed_shell = None  # a shell temperature that the board sensors then suggest
        self.false_volt = self.false_kelvin = 0  # what the gauge claims instead
        self.pins = {}
        self.full = False

    def attach(self, machine):
        self.machine = machine

    # Physics

    def voltage(self):
        return interpolate(OCV, self.soc) + self.ibat * self.pack_resistance

    def ratio(self):
        return {1: 4, 2: 2, 3: 1}.get(self.regs[0x0E] & 7, 4)

    def pumping(self):
        return bool(self.regs[0x0B] & 0x80)

    def number(self, name, default):
        value = self.properties.get(name)
        return struct.unpack("<i", value[:4].ljust(4, b"\0"))[0] if value else default

    def solve(self, seconds):
        """Currents for the present requests, and the state after them."""
        open_volt = interpolate(OCV, self.soc)
        self.pump_current = self.buck_current = 0.0
        supply, limit = (self.request[0] / 1000, self.request[1] / 1000) if self.adapter else (0.0, 0.0)
        if not self.adapter:
            self.vbus = 0.0
        else:
            ratio = self.ratio()
            if self.pumping():
                path = self.cable_resistance + ratio * ratio * (self.pack_resistance + self.pump_resistance)
                current = max(0.0, (supply - ratio * open_volt) / path)
                # The pump never conducts backwards. An adapter in current limit lowers its voltage.
                self.pump_current = min(current, limit)
            if self.number(CHARGE_ENABLE, 1) & 1 and not self.number(INPUT_SUSPEND, 0) & 1 and not self.full:
                wanted = self.number(CHARGE_CURRENT, 500) / 1000
                term = self.number(TERM_VOLT, 4450) / 1000
                volt = open_volt + self.ibat * self.pack_resistance
                room = max(0.0, (term - open_volt) / self.pack_resistance - self.pump_current * ratio)
                source = min(self.number(INPUT_LIMIT, 500) / 1000, max(0.0, limit - self.pump_current))
                self.buck_current = min(wanted, room, source * supply * 0.9 / max(volt, 3.0))
                if not self.pump_current and self.voltage() * 1000 > self.number(TERM_VOLT, 4450) - 15 \
                        and self.buck_current * 1000 < self.number(TERM_CURRENT, 200):
                    self.full = True
        self.full = self.full and bool(self.adapter) and self.voltage() * 1000 > self.number(TERM_VOLT, 4450) - 100
        ratio = self.ratio()
        load = 0.25  # the running phone
        buck_input = self.buck_current * self.voltage() / (0.9 * max(supply, 1.0))
        self.ibus = self.pump_current + buck_input
        self.vbus = max(0.0, supply - self.ibus * self.cable_resistance)
        if self.pump_current and self.pump_current >= limit - 1e-6:
            self.vbus = ratio * (open_volt + self.ibat * self.pack_resistance + 0.0025 * self.pump_current * ratio)
        self.ibat = self.pump_current * ratio * 0.985 + self.buck_current - load
        self.soc = min(1.1, max(0.0, self.soc + self.ibat * seconds / 3600 / self.capacity))
        heat = self.ibat ** 2 * self.pack_resistance + 0.03 * self.vbus * self.ibus + self.extra_heat
        self.temperature += (heat - (self.temperature - self.ambient) * self.cooling) * seconds / self.heat_capacity

    def next_event(self):
        return self.last + self.STEP

    def step(self, now):
        while now - self.last >= self.STEP:
            self.last += self.STEP
            self.solve(self.STEP / SEC)
            # The watchdog of the pump. Whether other accesses feed it too is not known.
            limit = (0, 0.2, 0.5, 1, 5, 30, 100, 255)[self.regs[0x0D] & 7]
            if limit and self.pumping() and self.last - self.fed >= limit * SEC:
                self.regs[0x0B] &= 0x7F
                self.pump_events.append((self.last, False))
            if self.last % SEC == 0:
                self.history.append((self.last // SEC, round(self.soc * 100, 2), round(self.voltage() * 1000),
                                     round(self.ibat * 1000), round(self.vbus * 1000), round(self.ibus * 1000),
                                     round(self.temperature, 2), self.pumping()))

    # The firmware

    def plug(self, adapter, real_type=TYPE_PPS):
        self.adapter, self.request = adapter, (5000, 3000)
        self.real_type = real_type
        self.notify(0, struct.pack("<2i", 1, real_type))
        self.notify(2, struct.pack("<i", 1))

    def unplug(self):
        self.adapter = None
        self.real_type = TYPE_NONE
        self.notify(0, struct.pack("<2i", 0, 0))

    def notify(self, number, data):
        self.machine.receive(struct.pack("<4I", OWNER, 2, 0, number) + data.ljust(256, b"\0"))

    def value(self, name, size=4):
        online = self.adapter is not None
        pps = next((p for p in self.adapter or () if p[3] == PPS), None)
        special = {
            ONLINE: online, REAL_TYPE: self.real_type if online else 0, VBUS: self.vbus * 1000, IBUS: self.ibus * 1000,
            CHARGE_STATUS: 0 if not online else 5 if self.full else 3, CHARGE_TYPE: 1 if online else 0,
            VSYS: self.voltage() * 1000, PACK_VBAT: self.voltage() * 1000, PACK_IBAT: self.ibat * 1000,
            PACK_TBAT: self.temperature * 10, PD_STATE: 2, TYPEC_MODE: 1 if online else 0,
            PPS_MAX_CURRENT: pps[2] if pps else 0, PPS_APDO: pps[1] * pps[2] // 1_000_000 if pps else 0,
            PPS_STATUS: int(self.vbus * 50) << 16 | int(self.ibus * 20)}
        if name == PDOS:
            return b"".join(struct.pack("<4i", *p) for p in self.adapter or ())
        if name in special:
            return struct.pack("<i", int(special[name]))
        return self.properties.get(name, b"")

    def glink(self, message):
        owner, kind, operation, name, sequence = struct.unpack_from("<5I", message)
        assert (owner, kind, len(message)) == (OWNER, 1, 0x114)
        data = message[20:]
        if self.silent:
            return 0
        if operation == WRITE:
            self.writes.append((self.machine.now, name, data[:8]))
            self.properties[name] = data
            if name == PPS_SELECT:
                word, = struct.unpack_from("<I", data)
                self.request = ((word >> 16) * 20, (word & 0xFFFF) * 50)
                self.requests.append((self.machine.now, *self.request))
            elif name == FIXED_VOLT:
                volts, = struct.unpack_from("<I", data)
                match = [p for p in self.adapter or () if p[3] == FIXED and p[1] == volts]
                if match:
                    self.request = (volts, match[0][2])
                    self.requests.append((self.machine.now, *self.request))
            data = b""
        else:
            data = self.value(name)
        self.machine.receive(struct.pack("<6I", OWNER, 1, operation, name, 0, sequence) + data[:256].ljust(256, b"\0"))
        return 0

    # I2C

    def i2c(self, bus, address, out, count):
        if bus != BUS:
            return None
        if address == PUMP:
            return None if self.pump_dead else self.pump(out, count)
        if address == GAUGE:
            return None if self.gauge_dead else self.gauge(out, count)
        return None

    def pump(self, out, count):
        start = out[0]
        for i, value in enumerate(out[1:]):
            reg = start + i
            if reg == 0x0B and (self.regs[reg] ^ value) & 0x80:
                self.pump_events.append((self.machine.now, bool(value & 0x80)))
            self.regs[reg] = value
            if reg == 0x0D:
                self.fed = self.machine.now
        online = self.adapter is not None
        volt = self.voltage() * 1000
        self.regs[0x0F] = self.regs[0x0F] & 0x7F | (0x80 if online else 0)
        self.regs[0x10] = (0x31 if online else 0x10)  # VOUT, VBAT and USB present
        self.regs[0x0A] = 0
        channels = [self.pump_current * 1000 / 1.875, self.vbus * 1000 / 6.25, self.vbus * 1000 / 6.25, 0,
                    (volt + self.ibat * 2.5) / 1.25, volt / 1.25, 0, 0, self.temperature * 2 + 10]
        for i, value in enumerate(channels):
            struct.pack_into(">H", self.regs, 0x17 + 2 * i, max(0, min(0xFFFF, int(value))))
        return bytes(self.regs[start:start + count])

    def gauge(self, out, count):
        start = out[0]
        if len(out) >= 3 and start == 0x3E:
            self.command(out[1] | out[2] << 8, out[3:])
        kelvin = int((self.temperature + 273.0) * 10)
        soc = min(self.soc, 1.0)
        remaining = int(soc * self.capacity * 1000)
        full = int(self.capacity * 1000)
        words = {0x00: 0, 0x06: kelvin, 0x08: int(self.voltage() * 1000), 0x0A: 0x0020 if self.full else 0,
                 0x0C: int(self.ibat * 1000) & 0xFFFF, 0x0E: 0, 0x10: remaining, 0x12: full,
                 0x14: int(self.ibat * 1000) & 0xFFFF, 0x16: 0xFFFF, 0x18: 0xFFFF, 0x1E: kelvin, 0x28: kelvin,
                 0x2A: self.cycles, 0x2C: math.ceil(soc * 100), 0x2E: 100, 0x30: 4530, 0x32: 18000, 0x3C: 8500}
        memory = bytearray(256)
        if self.false_volt:
            words[0x08] = self.false_volt
        if self.false_kelvin:
            words[0x06] = self.false_kelvin
        for at, value in words.items():
            struct.pack_into("<H", memory, at, value)
        memory[0x3E:0x3E + 36] = self.gauge_block
        return bytes(memory[start:start + count])

    def command(self, code, data):
        if code == 0x003E:
            self.gauge_fast = True
        elif code == 0x003F:
            self.gauge_fast = False
        answers = {0x0001: b"\x61\x05", 0x0002: bytes([0x01, 0x05, 2, 0, 0x36, 0, 0x10, 0x55, 0x85, 0x85, 0x60]),
                   0x004A: b"MI56@HW56088#000", 0x004B: b"MFB7", 0x004C: b"MI7AC7H5ATL0000000000000000000000",
                   0x0054: struct.pack("<I", 0x80 if self.gauge_fast else 0),
                   0x0071: struct.pack("<16H", *[int(self.voltage() * 1000)] * 2, *[0] * 14),
                   0x0075: struct.pack("<12H", *[0] * 12)}
        body = struct.pack("<H", code) + answers.get(code, bytes(32))[:32]
        checksum = ~sum(body) & 0xFF
        self.gauge_block = body.ljust(34, b"\0") + bytes([checksum, len(body) + 2])

    def gpio(self, controller, pin, request):
        if request:
            self.pins[controller, pin] = request == 2
            return 0
        return int(self.pins.get((controller, pin), (controller, pin) != (0x69D, 4)))

    def adc(self, device, channel):
        if device != "thermal-zones" or channel in self.missing:
            return None
        if channel in ("conn_therm", "conn_therm2"):
            return int((self.connector or self.temperature + 1) * 1000)
        if self.fixed_shell is not None and channel in ("charger_therm", "cpu_therm", "pa_therm1", "pa_therm2",
                                                         "quiet_therm", "wifi_therm"):
            # The top is the hottest side while everything else is equal: 0.05 battery + 0.812 board + 3
            return round((self.fixed_shell - 3 - 0.05 * self.temperature) / 0.812 * 1000)
        over = {"charger_therm": 5 if self.pumping() else 1, "cpu_therm": 3, "pa_therm1": 1, "pa_therm2": 1,
                "quiet_therm": 1, "wifi_therm": 1}.get(channel)
        return None if over is None else int((self.temperature + over) * 1000)

    def changed(self, supply):
        self.supplies_changed += 1
