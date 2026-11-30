# SPDX-FileCopyrightText: © 2026 Equipo UTCJ - IEEE Open Silicon Bootcamp 2026
# SPDX-License-Identifier: Apache-2.0
"""Tests for Gota.

All tests but the last one use only the pins, so the same file runs on the RTL
and on the gate-level netlist. The two slowest tests and the one that writes
internal registers are skipped in the gate-level run (GATES=yes).

Long waits use a simulator timer instead of counting clock edges in Python:
one day of demo time is 3.1 million clock cycles.
"""

import os
import random
from collections import deque

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge, Timer, ValueChange

GATES = os.environ.get("GATES", "no") == "yes"

# 7-segment patterns, uo_out[6:0] = gfedcba
SEG = {0x3F: "0", 0x06: "1", 0x5B: "2", 0x4F: "3", 0x66: "4", 0x6D: "5",
       0x7D: "6", 0x07: "7", 0x7F: "8", 0x6F: "9", 0x77: "A", 0x71: "F", 0x40: "-"}

# ui_in bits
PULSE, CLEAR, DEMO, UNITS, RAW, SHUT_EN = 1, 2, 4, 8, 16, 32

CLK_NS = 30_000   # simulated clock period; the chip only counts cycles
SEC = 32768       # clock cycles per second
IV = SEC          # clock cycles per interval in demo mode
T4 = SEC // 4     # clock cycles between 4 Hz ticks (CLEAR hold)
DB = 128          # clock cycles between debounce samples (256 Hz)
P0 = 3000         # where in the interval the tests act: far from both ends
N = 96            # intervals in the window
WARN_AT = 50      # wet intervals for the intermittent-leak flag
FIELD_SECONDS = 900


def seg(dut):
    return SEG.get(int(dut.uo_out.value) & 0x7F, "?")


def dp(dut):
    return (int(dut.uo_out.value) >> 7) & 1


def uio(dut, bit):
    return (int(dut.uio_out.value) >> bit) & 1


def pulse_db(dut):
    return uio(dut, 0)


def warn(dut):
    return uio(dut, 1)


def leak(dut):
    return uio(dut, 2)


def close(dut):
    return uio(dut, 3)


def tick(dut):
    return uio(dut, 4)


def win_valid(dut):
    return uio(dut, 5)


def win_data(dut):
    return uio(dut, 6)


def heartbeat(dut):
    return uio(dut, 7)


class Rises:
    """Counts the rising edges of one uio_out bit in the background."""

    def __init__(self, dut, bit):
        self.n = 0
        cocotb.start_soon(self._run(dut, bit))

    async def _run(self, dut, bit):
        last = uio(dut, bit)
        while True:
            await ValueChange(dut.uio_out)
            now = uio(dut, bit)
            self.n += (now == 1 and last == 0)
            last = now


class Sim:
    """Drives ui_in and keeps track of the clock cycles since reset, so tests
    can aim at a position inside an interval. Interval k ends near cycle
    (k + 1) * IV."""

    def __init__(self, dut):
        self.dut = dut
        self.n = 0
        self.ui = 0

    def set(self, bits, on=True):
        """Set or clear ui_in bits. The value is kept here because cocotb
        applies a write later: reading ui_in back right away gives the old one."""
        self.ui = (self.ui | bits) if on else (self.ui & ~bits)
        self.dut.ui_in.value = self.ui

    async def clocks(self, n):
        """Wait exactly n rising edges (call it right after a rising edge)."""
        if n <= 0:
            return
        if n <= 64:
            await ClockCycles(self.dut.clk, n)
        else:
            await Timer((n - 1) * CLK_NS + CLK_NS // 4, unit="ns")
            await RisingEdge(self.dut.clk)
        self.n += n

    async def goto(self, n):
        assert n >= self.n, f"cannot go back in time ({self.n} -> {n})"
        await self.clocks(n - self.n)

    async def start(self, ui=DEMO, reset_cycles=5):
        dut = self.dut
        cocotb.start_soon(Clock(dut.clk, CLK_NS, unit="ns", impl="gpi").start())
        dut.ena.value = 1
        dut.uio_in.value = 0
        self.ui = 0
        self.set(ui)
        dut.rst_n.value = 0
        await ClockCycles(dut.clk, reset_cycles)
        dut.rst_n.value = 1
        self.n = 0
        await self.clocks(P0)

    async def pulse(self, high=4 * DB + 8, low=4 * DB + 8):
        """One meter pulse. The default is long enough to pass the filter."""
        self.set(PULSE)
        await self.clocks(high)
        self.set(PULSE, False)
        await self.clocks(low)

    async def interval(self, wet=False, capture=False):
        """From position P0 of one interval to P0 of the next one.
        With capture=True returns the bits sent on WIN_DATA at the boundary."""
        k = self.n // IV
        if wet:
            await self.pulse()
        bits = None
        if capture:
            await self.goto((k + 1) * IV - 20)
            bits = []
            for _ in range(N + 60):
                await self.clocks(1)
                if win_valid(self.dut):
                    bits.append(win_data(self.dut))
        await self.goto((k + 1) * IV + P0)
        return bits

    async def intervals(self, n, wet=False):
        for _ in range(n):
            await self.interval(wet)

    async def count(self):
        """Read the published count through the display: tens, then units."""
        before = self.ui
        self.set(UNITS, False)
        self.set(RAW)
        await self.clocks(3)
        tens = seg(self.dut)
        self.set(UNITS)
        await self.clocks(3)
        units = seg(self.dut)
        self.ui = before
        self.dut.ui_in.value = before
        await self.clocks(3)
        assert tens.isdigit() and units.isdigit(), f"display shows {tens}{units}"
        return 10 * int(tens) + int(units)

    async def hold_clear(self, clocks):
        self.set(CLEAR)
        await self.clocks(clocks)
        self.set(CLEAR, False)
        await self.clocks(N + 20)        # room for the flush of the window


def status_letter(count):
    """What the display must show in the default view."""
    if count == N:
        return "F"
    if count >= WARN_AT:
        return "A"
    return str(count // 10)


async def check_status(dut, sim, count, where=""):
    got = await sim.count()
    assert got == count, f"{where}: count is {got}, expected {count}"
    assert leak(dut) == (count == N), f"{where}: LEAK wrong at count {count}"
    assert warn(dut) == (WARN_AT <= count < N), f"{where}: WARN wrong at count {count}"
    assert seg(dut) == status_letter(count), f"{where}: display shows {seg(dut)} at count {count}"


@cocotb.test()
async def test_reset_state(dut):
    """After reset: count 0, no flags, all bidirectional pins are outputs."""
    sim = Sim(dut)
    await sim.start()
    assert seg(dut) == "0" and dp(dut) == 0
    assert int(dut.uio_oe.value) == 0xFF
    assert warn(dut) == 0 and leak(dut) == 0 and close(dut) == 0
    assert win_valid(dut) == 0 and win_data(dut) == 0 and pulse_db(dut) == 0
    await check_status(dut, sim, 0, "after reset")
    # the heartbeat is a 1 Hz square wave
    await sim.goto(SEC // 2 - 100)
    assert heartbeat(dut) == 0
    await sim.goto(SEC // 2 + 100)
    assert heartbeat(dut) == 1
    await sim.goto(SEC + 100)
    assert heartbeat(dut) == 0


@cocotb.test()
async def test_interval_tick_in_demo_mode(dut):
    """In demo mode an interval lasts one second and TICK toggles at its end."""
    sim = Sim(dut)
    await sim.start()
    assert tick(dut) == 0
    for k in range(1, 5):
        await sim.goto(k * IV - 40)
        assert tick(dut) == (k - 1) % 2, f"TICK toggled before the end of interval {k - 1}"
        await sim.goto(k * IV + 40)
        assert tick(dut) == k % 2, f"TICK did not toggle at the end of interval {k - 1}"


@cocotb.test()
async def test_debounce(dut):
    """Glitches are ignored, a bouncing contact gives one pulse, a held level counts once."""
    sim = Sim(dut)
    await sim.start()
    # a 6 ms glitch can never fill three 256 Hz samples
    for _ in range(5):
        await sim.pulse(high=200, low=700)
        assert pulse_db(dut) == 0 and dp(dut) == 0, "a short glitch was taken as a pulse"
    # contact bounce, then a stable level: exactly one rising edge of PULSE_DB
    edges = Rises(dut, 0)
    for level, length in [(1, 30), (0, 25), (1, 40), (0, 20), (1, 15), (0, 30), (1, 700)]:
        sim.set(PULSE, bool(level))
        await sim.clocks(length)
    assert edges.n == 1 and dp(dut) == 1, f"bouncing contact gave {edges.n} pulses"
    # the contact stays closed for three whole intervals: still one wet interval
    await sim.goto(IV + P0)
    await check_status(dut, sim, 1, "interval with the pulse")
    assert dp(dut) == 0, "a closed contact without edges is not flow"
    await sim.intervals(2)
    await check_status(dut, sim, 1, "contact still closed")
    # opening and closing again is a new pulse
    sim.set(PULSE, False)
    await sim.clocks(4 * DB + 8)
    await sim.interval(wet=True)
    await check_status(dut, sim, 2, "second pulse")
    assert edges.n == 2


@cocotb.test()
async def test_pulse_timing_limits(dut):
    """Datasheet: 12 ms high and 12 ms low always count, under 7.8 ms never does."""
    sim = Sim(dut)
    await sim.start()
    edges = Rises(dut, 0)
    # 394 clocks = 12.02 ms high and low (41.6 pulses per second), at 8 sampler phases
    for phase in range(0, DB, 16):
        await sim.goto((sim.n // DB + 8) * DB + phase)
        before = edges.n
        for _ in range(40):
            await sim.pulse(high=394, low=394)
        await sim.clocks(6 * DB)
        assert edges.n - before == 40, f"phase {phase}: {edges.n - before} of 40 pulses counted"
    # a 255-clock (7.78 ms) pulse is ignored at every phase
    for phase in range(0, DB, 8):
        await sim.goto((sim.n // DB + 8) * DB + phase)
        before = edges.n
        await sim.pulse(high=255, low=6 * DB)
        assert edges.n == before, f"phase {phase}: a 7.78 ms pulse was counted"
    # a 250-clock (7.6 ms) opening inside a long pulse does not split it in two
    for phase in range(0, DB, 8):
        await sim.goto((sim.n // DB + 8) * DB + phase)
        before = edges.n
        await sim.pulse(high=600, low=250)
        await sim.pulse(high=600, low=6 * DB)
        assert edges.n - before == 1, f"phase {phase}: one pulse with a 7.6 ms gap counted twice"


@cocotb.test()
async def test_closed_contact_at_power_up(dut):
    """A meter that rests with its contact closed at power-up is not flow."""
    sim = Sim(dut)
    await sim.start(ui=DEMO | PULSE)
    assert pulse_db(dut) == 1, "the debounced level must follow the pin"
    assert dp(dut) == 0, "a level that was already high at power-up counted as flow"
    await sim.interval()
    await check_status(dut, sim, 0, "closed contact at power-up")
    sim.set(PULSE, False)
    await sim.clocks(4 * DB + 8)
    await sim.interval(wet=True)
    await check_status(dut, sim, 1, "first real pulse")


@cocotb.test()
async def test_count_follows_the_window(dut):
    """Wet intervals stay in the count for exactly 96 intervals."""
    sim = Sim(dut)
    await sim.start()
    for i in range(1, 11):
        await sim.interval(wet=True)
        assert dp(dut) == 0
        await check_status(dut, sim, i, f"wet interval {i}")
    await sim.intervals(N - 10)
    await check_status(dut, sim, 10, "96 intervals after the first pulse")
    for i in range(9, -1, -1):
        await sim.interval()
        await check_status(dut, sim, i, "wet intervals leaving the window")
    await sim.intervals(3)
    await check_status(dut, sim, 0, "empty window")


@cocotb.test()
async def test_leak_flags_and_shutoff(dut):
    """50 wet intervals: intermittent. 96: continuous. Shut-off is optional and latched."""
    sim = Sim(dut)
    await sim.start()
    await sim.intervals(WARN_AT - 1, wet=True)
    await check_status(dut, sim, WARN_AT - 1, "one below the intermittent limit")
    await sim.interval(wet=True)
    await check_status(dut, sim, WARN_AT, "intermittent limit")
    await sim.intervals(N - WARN_AT - 1, wet=True)
    await check_status(dut, sim, N - 1, "one below continuous")
    await sim.interval(wet=True)
    await check_status(dut, sim, N, "continuous leak")
    assert close(dut) == 0, "shut-off ordered while SHUT_EN is low"
    # display views: letter by default, RAW gives the tens digit, UNITS the units digit
    for bits, shown in ((0, "F"), (RAW, "9"), (UNITS, "6"), (RAW | UNITS, "6")):
        sim.set(RAW | UNITS, False)
        sim.set(bits)
        await sim.clocks(3)
        assert seg(dut) == shown, f"view {bits:#x} shows {seg(dut)}, expected {shown}"
    sim.set(RAW | UNITS, False)
    await sim.intervals(2, wet=True)
    await check_status(dut, sim, N, "leak goes on")
    assert close(dut) == 0

    sim.set(SHUT_EN)
    await sim.clocks(6)
    assert close(dut) == 1, "no shut-off order with SHUT_EN high and a continuous leak"
    # the valve closed: the flow stops, the leak flag drops, the order stays
    await sim.interval()
    await check_status(dut, sim, N - 1, "first dry interval")
    await sim.intervals(3)
    await check_status(dut, sim, N - 4, "four dry intervals")
    assert close(dut) == 1, "the shut-off order must stay latched"
    # SHUT_EN low overrides the order; high again brings it back
    sim.set(SHUT_EN, False)
    await sim.clocks(6)
    assert close(dut) == 0
    sim.set(SHUT_EN)
    await sim.clocks(6)
    assert close(dut) == 1
    # a short press of CLEAR does nothing
    await sim.hold_clear(SEC // 2)
    assert close(dut) == 1
    await check_status(dut, sim, N - 4, "after a short press")
    # a long press clears the order and the whole window
    k = sim.n // IV
    await sim.hold_clear(SEC + SEC // 5)
    assert close(dut) == 0, "CLEAR did not release the shut-off order"
    await check_status(dut, sim, 0, "after CLEAR")
    await sim.goto((k + 3) * IV + P0)
    bits = await sim.interval(capture=True)
    assert bits == [0] * N, "CLEAR left wet intervals in the window"
    await check_status(dut, sim, 0, "interval after CLEAR")
    assert close(dut) == 0


@cocotb.test()
async def test_clear_while_the_leak_is_active(dut):
    """CLEAR releases the shut-off order even if the water is still running."""
    sim = Sim(dut)
    await sim.start(ui=DEMO | SHUT_EN)
    await sim.intervals(N - 1, wet=True)
    assert close(dut) == 0 and leak(dut) == 0 and warn(dut) == 1
    await sim.interval(wet=True)
    assert close(dut) == 1 and leak(dut) == 1 and warn(dut) == 0 and seg(dut) == "F"
    sim.set(CLEAR)
    stop = sim.n + SEC + SEC // 5
    while sim.n < stop:
        await sim.pulse()                # the meter keeps turning while the button is held
    sim.set(CLEAR, False)
    await sim.clocks(N + 20)
    assert close(dut) == 0, "the shut-off order came back right after CLEAR"
    assert leak(dut) == 0 and warn(dut) == 0
    assert await sim.count() == 0, "CLEAR did not empty the window"
    # the leak is still there: it needs another full day to be flagged again
    await sim.goto((sim.n // IV + 1) * IV + P0)
    await sim.intervals(N - 2, wet=True)
    assert close(dut) == 0 and leak(dut) == 0
    await sim.intervals(2, wet=True)
    assert close(dut) == 1 and leak(dut) == 1


@cocotb.test()
async def test_no_retroactive_shutoff(dut):
    """A leak that ended while SHUT_EN was low does not close the valve later."""
    sim = Sim(dut)
    await sim.start()
    await sim.intervals(N, wet=True)
    assert leak(dut) == 1 and close(dut) == 0
    await sim.intervals(2)
    assert leak(dut) == 0 and warn(dut) == 1
    sim.set(SHUT_EN)
    await sim.clocks(6)
    assert close(dut) == 0, "shut-off ordered for a leak that ended while SHUT_EN was low"


@cocotb.test()
async def test_clear_hold_time(dut):
    """CLEAR: 0.74 s never clears, 1 s always does, an interrupted press does nothing."""
    sim = Sim(dut)
    await sim.start()
    await sim.interval(wet=True)
    await check_status(dut, sim, 1, "one wet interval")

    async def press(phase, length):
        await sim.goto((sim.n // T4 + 1) * T4 + phase)   # 4 Hz ticks fall just after k * T4
        await sim.hold_clear(length)

    for phase in (T4 - 100, 50, T4 // 2):
        await press(phase, int(0.74 * SEC))
        assert await sim.count() == 1, f"a 0.74 s press cleared the window (phase {phase})"
    for _ in range(10):                  # 2 s of CLEAR with nine drop-outs of one clock
        sim.set(CLEAR)
        await sim.clocks(SEC // 5)
        sim.set(CLEAR, False)
        await sim.clocks(1)
    await sim.clocks(N + 20)
    assert await sim.count() == 1, "an interrupted press cleared the window"
    for phase in (T4 - 100, 50, T4 // 2):
        await sim.goto((sim.n // IV + 1) * IV + P0)
        await sim.interval(wet=True)
        assert await sim.count() >= 1
        await press(phase, SEC + 40)
        assert await sim.count() == 0, f"a 1 s press did not clear the window (phase {phase})"


@cocotb.test()
async def test_clear_discards_the_interval_in_progress(dut):
    """Flow seen before CLEAR in the same interval is forgotten; no telemetry frame for the flush."""
    sim = Sim(dut)
    await sim.start()
    await sim.intervals(2, wet=True)
    k = sim.n // IV + 1
    await sim.goto(k * IV + T4 + 500)
    sim.set(CLEAR)                       # the fourth 4 Hz tick comes 0.25 s into interval k + 1
    await sim.goto((k + 1) * IV + P0)
    await sim.pulse()
    assert dp(dut) == 1
    await sim.goto((k + 1) * IV + T4 - 30)
    valid = 0
    for _ in range(N + 80):
        await sim.clocks(1)
        valid += win_valid(dut)
    sim.set(CLEAR, False)
    assert dp(dut) == 0, "the wet bit of the interval in progress survived CLEAR"
    assert valid == 0, f"WIN_VALID was high for {valid} clocks while CLEAR flushed the window"
    await sim.goto((k + 2) * IV + P0)
    await check_status(dut, sim, 0, "interval in progress at CLEAR")


@cocotb.test()
async def test_clear_on_the_interval_end(dut):
    """CLEAR on the very clock that ends an interval: it wins and no interval is recorded."""
    sim = Sim(dut)
    await sim.start()
    await sim.intervals(12, wet=True)
    await check_status(dut, sim, 12, "before CLEAR")
    # press so that the fourth 4 Hz tick of the hold lands on an interval end
    k = sim.n // IV
    before = tick(dut)
    await sim.goto((k + 1) * IV - 3 * T4 - 200)
    sim.set(CLEAR)
    await sim.goto((k + 1) * IV + 400)
    sim.set(CLEAR, False)
    assert tick(dut) == before, "TICK toggled although CLEAR discarded the interval"
    await check_status(dut, sim, 0, "CLEAR on the interval end")
    await sim.goto((k + 2) * IV + P0)
    await sim.interval(wet=True)
    await sim.interval()
    bits = await sim.interval(capture=True)
    assert sum(bits) == 1, f"window after CLEAR holds {sum(bits)} wet intervals"
    await check_status(dut, sim, 1, "after CLEAR and one pulse")


@cocotb.test()
async def test_window_telemetry(dut):
    """The recount sends the 96 window bits on WIN_DATA, oldest first."""
    sim = Sim(dut)
    await sim.start()
    history = deque([0] * N, maxlen=N)
    pattern = [1, 0, 1, 1, 0, 0, 1, 0, 1, 1, 1, 0]
    for i, wet in enumerate(pattern):
        bits = await sim.interval(wet=bool(wet), capture=True)
        history.append(wet)
        assert len(bits) == N, f"WIN_VALID lasted {len(bits)} clocks"
        assert bits == list(history), f"interval {i}: WIN_DATA does not match the history"
    assert win_valid(dut) == 0 and win_data(dut) == 0
    await check_status(dut, sim, sum(pattern), "after the pattern")


@cocotb.test()
async def test_pulse_at_the_interval_boundary(dut):
    """A pulse accepted on the very clock that closes an interval is counted once."""
    sim = Sim(dut)
    await sim.start()
    # find the exact clock at which TICK is first seen toggled
    await sim.goto(IV - 30)
    while tick(dut) == 0:
        await sim.clocks(1)
        assert sim.n < IV + 30, "TICK never toggled"
    b0 = sim.n
    count, k, both = 0, 2, set()
    # the filter accepts a pulse 3 to 4 samples after the pin rises: sweep the
    # rising edge across that range before the boundary, and a little around it
    for d in list(range(-5 * DB - 20, -3 * DB + 40, 11)) + [-2, 0, 3]:
        await sim.goto(b0 + k * IV + d)
        sim.set(PULSE)
        await sim.clocks(4 * DB + 8)
        sim.set(PULSE, False)
        await sim.goto(b0 + k * IV + P0)
        c1 = await sim.count()
        await sim.goto(b0 + (k + 1) * IV + P0)
        c2 = await sim.count()
        assert (c1 - count, c2 - c1) in ((1, 0), (0, 1)), \
            f"pulse {d} clocks from the boundary: count went {count}, {c1}, {c2}"
        both.add(c1 - count)
        count, k = c2, k + 2
    assert k < N, "the first pulses must still be inside the window"
    assert both == {0, 1}, "the sweep did not cross the boundary"


@cocotb.test()
async def test_demo_switched_while_running(dut):
    """DEMO can change at any time: the interval ends at the next 1 Hz tick and nothing is lost."""
    sim = Sim(dut)
    await sim.start(ui=0)
    await sim.pulse()
    await sim.goto(2 * SEC + SEC // 2)
    assert tick(dut) == 0 and dp(dut) == 1
    sim.set(DEMO)
    await sim.goto(3 * SEC + 200)
    assert tick(dut) == 1 and dp(dut) == 0, "the interval did not end one tick after DEMO rose"
    await check_status(dut, sim, 1, "pulse seen in field mode, interval closed in demo mode")
    sim.set(DEMO, False)
    await sim.goto(8 * SEC + 200)
    assert tick(dut) == 1, "an interval ended in field mode after 5 s"
    sim.set(DEMO)
    await sim.pulse()
    await sim.goto(9 * SEC + 200)
    assert tick(dut) == 0
    await check_status(dut, sim, 2, "second interval")


@cocotb.test()
async def test_reset_in_the_middle_of_the_recount(dut):
    """rst_n falls between clock edges, 40 bits into a telemetry frame; the chip restarts clean."""
    sim = Sim(dut)
    await sim.start(ui=DEMO | SHUT_EN)
    await sim.intervals(3, wet=True)
    await sim.pulse()
    k = sim.n // IV
    await sim.goto((k + 1) * IV - 20)
    sent = 0
    while sent < 40:
        await sim.clocks(1)
        sent += win_valid(dut)
        assert sim.n < (k + 1) * IV + 300, "no telemetry frame"
    await Timer(CLK_NS // 3, unit="ns")
    dut.rst_n.value = 0
    await Timer(100, unit="ns")
    assert int(dut.uio_out.value) & 0x7F == 0, f"uio_out = {int(dut.uio_out.value):#x} in reset"
    assert int(dut.uo_out.value) == 0x3F, "the display must show 0 in reset"
    await Timer(3 * CLK_NS + CLK_NS // 5, unit="ns")
    dut.rst_n.value = 1
    await RisingEdge(dut.clk)
    sim.n = 1
    await sim.goto(P0)
    await check_status(dut, sim, 0, "after the reset")
    bits = await sim.interval(wet=True, capture=True)
    assert bits == [0] * (N - 1) + [1], "the window is not clean after an asynchronous reset"
    await check_status(dut, sim, 1, "first interval after the reset")


@cocotb.test(skip=GATES)
async def test_random_history_against_model(dut):
    """360 random intervals: count, flags, display and telemetry match a Python model."""
    sim = Sim(dut)
    await sim.start()
    rng = random.Random(2026)
    history = deque([0] * N, maxlen=N)
    plan = [(100, 0.3), (100, 0.9), (100, 1.0), (60, 0.5)]
    i = 0
    for length, p in plan:
        for _ in range(length):
            wet = rng.random() < p
            bits = await sim.interval(wet=wet, capture=(i % 8 == 0))
            history.append(int(wet))
            if bits is not None:
                assert bits == list(history), f"interval {i}: telemetry differs from the model"
            await check_status(dut, sim, sum(history), f"interval {i}")
            i += 1
    assert sum(history) < N


@cocotb.test(skip=GATES)
async def test_field_interval_is_15_minutes(dut):
    """Without DEMO an interval lasts 900 s, counted from power-up or from CLEAR."""
    sim = Sim(dut)
    await sim.start(ui=0)
    await sim.pulse()
    assert dp(dut) == 1
    # CLEAR held from second 5: its fourth 4 Hz tick falls on second 6 and restarts the interval
    await sim.goto(5 * SEC + 100)
    await sim.hold_clear(SEC + SEC // 5)
    assert dp(dut) == 0
    await sim.pulse()
    assert dp(dut) == 1
    await sim.goto(FIELD_SECONDS * SEC + 200)
    assert tick(dut) == 0, "CLEAR did not restart the interval"
    await sim.goto((FIELD_SECONDS + 6) * SEC - 100)
    assert tick(dut) == 0, "the interval ended before 15 minutes"
    assert dp(dut) == 1
    await sim.goto((FIELD_SECONDS + 6) * SEC + 200)
    assert tick(dut) == 1, "the interval did not end 15 minutes after CLEAR"
    assert dp(dut) == 0
    await check_status(dut, sim, 1, "after 15 minutes")
    # the next interval is also 15 minutes long, not one second
    for extra in (1, 2, 3):
        await sim.goto((FIELD_SECONDS + 6 + extra) * SEC + SEC // 2)
        assert tick(dut) == 1, "the second interval ended after a few seconds"


@cocotb.test(skip=GATES)
async def test_corrupted_count_heals(dut):
    """Wrong values in the published count and flags are replaced at the next interval."""
    sim = Sim(dut)
    await sim.start()
    await sim.intervals(3, wet=True)
    await check_status(dut, sim, 3, "before the upset")
    dut.user_project.tens.value = 9
    dut.user_project.units.value = 6
    dut.user_project.leak.value = 1
    await sim.clocks(4)
    assert leak(dut) == 1 and await sim.count() == N, "the upset was not applied"
    await sim.interval(wet=True)
    await check_status(dut, sim, 4, "one interval after the upset")
    # a stray "flush" flag must not wipe the window at the next recount
    dut.user_project.flush.value = 1
    await sim.clocks(4)
    await sim.interval(wet=True)
    await check_status(dut, sim, 5, "one interval after the stray flush flag")
