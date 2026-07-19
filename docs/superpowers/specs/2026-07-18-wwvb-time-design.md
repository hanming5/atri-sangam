# WWVB Time Channel — Design

**Status:** Approved (brainstorming complete, decisions settled). Pending: spec review → `writing-plans` → TDD. Not yet implemented.
**Date:** 2026-07-18

## Goal

Add a **WWVB radio-time channel**: an independent UTC reference decoded from the 60 kHz WWVB signal (Fort Collins), giving a time check that a GPS spoof cannot move and that works with no network. It is coarse (~1 s), so it catches *gross* time spoofing/outage, complementing the finer GPS and NTP channels. This is the highest-value hardware channel from the roadmap and the "genuinely independent references" tier of the deployment guide.

## Decisions (settled)

1. **Implement our own auditable frame decoder** (not a black-box smart-module abstraction). A dependency-free WWVB time-code decoder, in the spirit of `collectors/nmea.py` — works with cheap "dumb" modules (C-Max CMMR-6P, Canaduino) that emit only the demodulated envelope, and is fully unit-testable with crafted symbol frames.
2. **v1 scope = the offline-testable core.** Pulse→symbol mapping, the frame decoder, a marker-syncing receiver, the collector, detector defaults, spec, and tests. **Deferred** to a follow-up: the real GPIO/serial edge-capture adapter (platform-specific, not offline-testable) and the runner periodic thread + `--wwvb-*` CLI flags (mirrors how NTP was wired as a separate PR).
3. **Channel is a time-offset residual** — `wwvb_time_offset = WWVB-decoded UTC − local clock`, seconds, exactly analogous to `ntp_time_offset`.

## Channel

`CH_WWVB_TIME = "wwvb_time_offset"` — seconds: WWVB-decoded UTC minus the local clock at the frame's on-time reference.

## Module `collectors/wwvb.py` (stdlib-only, auditable)

### Symbols

WWVB transmits one symbol per second by reducing carrier power for part of that second (amplitude modulation). The **duration of the reduction** (the "low" portion of the envelope) encodes the symbol:

| Low duration | Symbol   |
| ------------ | -------- |
| ~200 ms      | `ZERO`   |
| ~500 ms      | `ONE`    |
| ~800 ms      | `MARKER` |

```python
class Symbol(Enum):  # ZERO, ONE, MARKER
def symbol_from_low_ms(low_ms: float, *, tolerance_ms: float = 100.0) -> Symbol
```
Nearest of 200/500/800 within `tolerance_ms`; otherwise raise `WwvbDecodeError`.

### Frame decode

A WWVB minute is 60 symbols. **Markers** appear at seconds **0, 9, 19, 29, 39, 49, 59**. The full amplitude-modulated time code (`0`/`1` are data bits, `M` markers, `-` reserved zeros):

```
sec: content                         sec: content
 0 : M  frame reference               30: doy   8
 1 : min 40                           31: doy   4
 2 : min 20                           32: doy   2
 3 : min 10                           33: doy   1
 4 : -  (reserved 0)                  34: -  (reserved 0)
 5 : min  8                           35: -  (reserved 0)
 6 : min  4                           36: DUT1 sign +
 7 : min  2                           37: DUT1 sign -
 8 : min  1                           38: DUT1 sign +
 9 : M  (P1)                          39: M  (P4)
10 : -                                40: DUT1 0.8
11 : -                                41: DUT1 0.4
12 : hr 20                            42: DUT1 0.2
13 : hr 10                            43: DUT1 0.1
14 : -                                44: -  (reserved 0)
15 : hr  8                            45: yr 80
16 : hr  4                            46: yr 40
17 : hr  2                            47: yr 20
18 : hr  1                            48: yr 10
19 : M  (P2)                          49: M  (P5)
20 : -                                50: yr  8
21 : -                                51: yr  4
22 : doy 200                          52: yr  2
23 : doy 100                          53: yr  1
24 : -                                54: -  (reserved 0)
25 : doy 80                           55: leap-year indicator
26 : doy 40                           56: leap-second warning
27 : doy 20                           57: DST bit 1
28 : doy 10                           58: DST bit 2
29 : M  (P3)                          59: M  (P0, minute end)
```

```python
def decode_frame(symbols: Sequence[Symbol]) -> datetime
```
Validation and extraction:
- Length must be exactly 60; markers must be `MARKER` at 0,9,19,29,39,49,59; the reserved positions (4,10,11,14,20,21,24,34,35,44,54) must be `ZERO`. Any violation → `WwvbDecodeError`.
- `minute = 40·s1 + 20·s2 + 10·s3 + 8·s5 + 4·s6 + 2·s7 + 1·s8`
- `hour   = 20·s12 + 10·s13 + 8·s15 + 4·s16 + 2·s17 + 1·s18`
- `doy    = 200·s22 + 100·s23 + 80·s25 + 40·s26 + 20·s27 + 10·s28 + 8·s30 + 4·s31 + 2·s32 + 1·s33`
- `year   = 2000 + (80·s45 + 40·s46 + 20·s47 + 10·s48 + 8·s50 + 4·s51 + 2·s52 + 1·s53)`
- Range-check: `minute ≤ 59`, `hour ≤ 23`, `1 ≤ doy ≤ 366` — else `WwvbDecodeError`.
- Build UTC: `datetime(year, 1, 1, tzinfo=utc) + timedelta(days=doy-1, hours=hour, minutes=minute)` (second = 0). This is the **top of the minute the frame encodes** — the on-time reference at second 0.
- DUT1 (sub-second), DST, and leap bits are **not needed** for the offset (they are below our precision or are local-display metadata) and are not decoded in v1.

**Known-frame test anchor:** 2026-07-18 12:00:00 UTC → day-of-year 199, so `minute=0, hour=12, doy=199, year=26`; the plan builds the exact 60-symbol list from the table above and asserts `decode_frame(...) == datetime(2026,7,18,12,0,tzinfo=utc)`.

### Receiver (marker sync)

```python
class SymbolFrameReceiver:
    def frames(self, symbols: Iterable[Symbol]) -> Iterator[list[Symbol]]
```
Consume a continuous symbol stream and emit aligned 60-symbol frames. The minute boundary is the **consecutive markers at second 59 and second 0** — the receiver syncs on that double-marker, then collects the next 60 symbols as a frame. Symbols before the first sync are discarded. Fully offline-testable with a crafted stream (junk + sync + one clean minute → one frame).

### Collector

```python
@dataclass(frozen=True, slots=True)
class WwvbReading:  # utc: datetime, local_unix_time: float

class WwvbCollector:
    channel = CH_WWVB_TIME
    def __init__(self, receiver, *, time_func=time.time)
    def collect(self) -> Sample
```
Mirrors `NtpCollector`. `receiver.read() -> WwvbReading` (or raises `WwvbDecodeError`/`CollectorTimeout`). `collect()` returns `Sample(CH_WWVB_TIME, reading.local_unix_time, reading.utc.timestamp() - reading.local_unix_time)`. **No fabricated data** — decode/timeout failures propagate; staleness covers the gap.

## Detector defaults (`config.py`)

`CH_WWVB_TIME` → `DetectorConfig(step=StepConfig(threshold=1.0), cusum=CusumConfig(k=0.05, h=1.0), max_sample_age_s=150.0)`. Rationale: WWVB decoded time is ~1 s resolution (a coarse independent check); one frame per minute, so 150 s tolerates ~2 missed minutes before staleness fires.

## Exceptions

`WwvbDecodeError(CollectorError)` — bad pulse width, wrong frame length, marker/reserved-position violation, or out-of-range BCD field.

## Files

- **Add:** `src/atri_sangam/collectors/wwvb.py`, `openspec/specs/wwvb-time/spec.md`, `tests/test_wwvb.py`.
- **Modify:** `models.py` (+`CH_WWVB_TIME`), `exceptions.py` (+`WwvbDecodeError`), `config.py` (+ default detector bundle for `CH_WWVB_TIME`), `README.md` (roadmap: WWVB channel decoder landed; note capture adapter + runner wiring still to come).

## Testing (TDD)

- `symbol_from_low_ms`: 200/500/800 → correct symbol; out-of-band (e.g. 350 ms) → `WwvbDecodeError`.
- `decode_frame`: the known 2026-07-18 12:00 UTC frame decodes exactly; structural failures each raise `WwvbDecodeError` (wrong length, a data bit where a marker belongs, a `ONE` in a reserved-zero slot, out-of-range hour/doy).
- `SymbolFrameReceiver`: a stream of leading junk + a sync boundary + one clean minute yields exactly one 60-symbol frame aligned at the reference marker.
- `WwvbCollector`: a fake receiver returning a `WwvbReading` yields a `Sample` on `CH_WWVB_TIME` with the correct offset and timestamp; a receiver that raises `WwvbDecodeError` propagates it (no sample).
- All offline, deterministic — no radio, no GPIO.

## Out of scope (v1)

- Real GPIO/serial edge-capture adapter (turns hardware envelope edges into `low_ms` values) — platform-specific, not offline-testable.
- Runner periodic WWVB thread + `--wwvb-*` CLI flags — follow-up PR, as NTP was.
- DUT1 / propagation-delay correction (~ms), DST/leap decoding.

## Related

- Deployment guide (Tier 2 "independent references") names the WWVB receiver as the best value-per-dollar independent time source: artifact https://claude.ai/code/artifact/dc74918e-0c68-4972-b932-07225bc98592
- Parallels: `collectors/nmea.py` (auditable decoder + typed errors), `collectors/ntp.py` (`SntpClient` injectable I/O + `NtpCollector` → `Sample`).
