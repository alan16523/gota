<!---

This file is used to generate your project datasheet. Please fill in the information below and delete any unused
sections.

You can also include images in this folder and reference them in the markdown. Each image must be less than
512 kb in size, and the combined size of all images must be less than 1 MB.
-->

## How it works

Ciudad Juárez, Mexico, is in the Chihuahuan Desert and takes most of its water from aquifers. A toilet
flapper that does not seal, or a pipe that drips after the meter, runs all day and nobody sees it until
the bill arrives. Gota ("drop") watches the pulse output of a water meter and raises a flag when the
water never stops. It is a teaching design made at the IEEE Open Silicon Bootcamp 2026.

The rule is the one used by commercial meter registers (for example the Neptune E-CODER): the day is
split into 96 intervals of 15 minutes, and an interval is *wet* when the meter moved in it. A house
with no leak has many dry intervals every day (the night, the hours when nobody is home).

| Wet intervals in the last 96 | Flag |
|---|---|
| 96 | `LEAK`: continuous leak, the water did not stop for a whole day |
| 50 to 95 | `WARN`: intermittent leak |
| 0 to 49 | none |

What the chip does:

1. **Filters the pulse.** `PULSE` is sampled 256 times per second. Three equal samples (12 ms) change the
   filtered level, and a rising edge of that level is one pulse. A level that is already high at
   power-up only sets the starting point: a meter that rests with its contact closed is not flow.
2. **Marks the interval.** Any pulse sets a *wet* bit (shown on the decimal point). Every 15 minutes
   the bit is shifted into a 96-bit register, the oldest bit falls out, and `TICK` toggles: every
   toggle of `TICK` is one interval recorded.
3. **Counts again from scratch.** The count is not kept by adding and subtracting. After every interval
   the register is rotated once around (96 clock cycles, 3 ms) and its ones are counted in BCD. A count
   corrupted by a glitch is replaced at the next interval, and a wrong bit in the register leaves by
   itself after one day.
4. **Sends the day out.** During that rotation `WIN_VALID` is high and `WIN_DATA` carries the 96 bits,
   oldest first, one per clock cycle (sample it on the falling clock edge). A logger gets the whole
   24-hour picture with two wires; the chip needs no extra logic for it.
5. **Orders a shut-off, if allowed.** With `SHUT_EN` high, a continuous leak latches `CLOSE`. The order
   stays after the flow stops (otherwise the valve would open again) until `CLEAR` is held for one
   second. `SHUT_EN` low always releases `CLOSE`, and a leak that ended while `SHUT_EN` was low does
   not close the valve later.
6. **Starts again on `CLEAR`.** Holding `CLEAR` for one second drops the count, the flags and the
   shut-off order at once, empties the window and discards the interval in progress. If the water is
   still running, the leak needs another full day to be flagged again.

Display (7 segments; the decimal point is the wet bit of the interval in progress):

| `RAW` | `UNITS` | Shown |
|---|---|---|
| 0 | 0 | `F` (fuga: continuous leak), `A` (aviso: intermittent leak), otherwise the tens digit of the count, `0` to `4` |
| 1 | 0 | tens digit of the count, `0` to `9` |
| x | 1 | units digit of the count |

In demo mode (`DEMO` = 1) an interval lasts 1 second instead of 15 minutes, so a day takes 96 seconds.
Everything else is the same logic.

Known limits:

- It cannot tell a leak from a legitimate continuous use. An evaporative cooler with a float valve, drip
  irrigation or an ice maker can make every interval wet. `LEAK` means "go and look", and this is why
  the shut-off order is optional and off by default.
- The smallest leak it sees is one meter pulse every 15 minutes: 4 litres per hour with a meter that
  gives one pulse per litre.
- It is made for the slow pulse output of a water meter. Above about 40 pulses per second pulses are
  lost (at 64 per second none is counted), so a turbine flow sensor with hundreds of pulses per litre
  needs a divider.
- A broken pulse cable looks like "no flow". This is a monitor, not a safety device.
- There is no real-time clock and no non-volatile memory. Intervals are counted from power-up and a
  reset clears the window: after power-up `LEAK` needs a full day, `WARN` at least 12.5 hours.
- A reset or a power cut also releases `CLOSE`: the valve opens again and the leak needs another day.
- A count or a flag corrupted by a glitch heals at the next interval, but a false `LEAK` during that
  time latches the shut-off order if `SHUT_EN` is high.
- `WIN_DATA` shows at what times water is used in a home. Treat a log of it as personal data.

Timing of the inputs: `PULSE` must stay high for at least 12 ms and low for at least 12 ms (up to
40 pulses per second); a single pulse shorter than 7.8 ms is ignored. During the first 12 ms after
reset `PULSE` only sets its starting level. `CLEAR` must be held for 1 second without interruption
(it is taken after 0.75 to 1 s) and does not toggle `TICK`. `DEMO`, `UNITS`, `RAW` and `SHUT_EN` can
change at any time.

## How to test

Clock: 32768 Hz. All `uio` pins are outputs.

**Demo mode (no extra hardware).** With `DEMO` high, send two pulses per second, so that no interval
is left without one: the count goes up by one every second.

```python
import time
from ttboard.demoboard import DemoBoard
tt = DemoBoard.get()
tt.shuttle.tt_um_alan16523_gota.enable()
tt.clock_project_PWM(32768)
tt.uio_oe_pico.value = 0               # the chip drives all uio pins
tt.ui_in.value = 0b000100              # DEMO = 1
tt.reset_project(True); tt.reset_project(False)
time.sleep(0.05)                       # the first 12 ms only set the starting level of PULSE

def pulse():                           # one meter pulse, 30 ms high and 30 ms low
    tt.ui_in.value = 0b000101; time.sleep(0.03)
    tt.ui_in.value = 0b000100; time.sleep(0.03)

for n in range(220):                   # water running for more than a "day"
    pulse(); time.sleep(0.4)
```

Expected: the display counts `0`, `1`, `2`, `3`, `4` (tens of wet intervals), shows `A` after about
50 s and `F` after about 96 s. The decimal point lights with each pulse and goes off when the interval
ends. To set `ui_in` with the DIP switches instead, put the demo board in manual-input mode first.

Other checks:

- Stop the pulses after `F`: within two seconds the display shows `A` (95 wet intervals), and the
  count goes down to 0 over the next 95 seconds.
- Set `RAW` (`ui_in[4]`) to read the tens digit and `UNITS` (`ui_in[3]`) to read the units digit.
- Set `SHUT_EN` (`ui_in[5]`) and reach `F`: `CLOSE` (`uio[3]`) goes high and stays high after the pulses
  stop. Hold `CLEAR` (`ui_in[1]`) for one second: `CLOSE` goes low and the count is 0, even if the
  pulses are still running.
- Hold `PULSE` high for several seconds: it counts as one wet interval only.
- With a logic analyser on `clk`, `WIN_VALID` (`uio[5]`) and `WIN_DATA` (`uio[6]`), read the 96 bits
  after each interval. The last bit is the interval that just ended.
- Field mode (`DEMO` = 0): `TICK` (`uio[4]`) toggles every 15 minutes. `HEARTBEAT` (`uio[7]`) is a 1 Hz
  square wave in both modes.

The cocotb tests in `test/` check this behaviour through the pins: the pulse timing limits, a pulse
that arrives on the very clock cycle that closes an interval, `CLEAR` at every phase and with the
water still running, and 360 random intervals against a Python model.

## External hardware

None for demo mode: the microcontroller and the 7-segment display of the demo board are enough.

For a bench demonstrator: a water meter with a pulse output wired to `PULSE` with 3.3 V levels (a
reed switch to 3.3 V with a pull-down resistor, or an open-collector output with a pull-up; the chip
counts edges, so the polarity does not matter), a push button on `CLEAR`, LEDs on `WARN` and `LEAK`,
and optionally a driver and a motorised shut-off valve on `CLOSE`.
