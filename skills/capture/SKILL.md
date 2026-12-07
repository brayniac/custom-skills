---
name: capture
description: Record what a device, API, server, or tool actually emits into a committed, timestamped fixture before writing any code that parses it, then question the capture — terminal states, edge versus heartbeat, casing, per-model response shapes, frozen or wrong values, sub-second pulses, what it reports when disconnected — and drive a pure parse layer and its tests from the fixture. Use when integrating a new device, appliance, vendor API, MQTT topic, log format, CLI output, or job-runner state machine; before trusting vendor documentation or remembered state names; and when a parser returns nothing, never matches, or reports a state the thing is not in.
---

# Capture before parsing

Documentation says what a device or service was meant to emit. A capture says
what it emits, and the differences between the two often produce no error: a
parser written from the documentation can parse every message to nothing,
forever.

A watcher checking for `completed`/`failed` never matched SystemsLab's
`success` and reported finished work as running for 40 minutes, twice
(`watch` step 1). A state name taken from memory is a parser written from
documentation.

## Inputs

- The source: device, endpoint, topic, log, or command.
- The states the code will have to handle (for a job runner: queued,
  running, succeeded, failed, cancelled).
- Someone, or something, able to drive the source through those states.

## 1. Capture real output with timestamps

Record raw output to a file while the source is driven through every state
the code must handle: a full cycle, an interrupted cycle, the error case, the
idle state. For a job runner: one job that succeeds, one that fails, one that
is cancelled.

Keep a receive timestamp on every line. Gaps between messages are how you tell
a transition sent once from one sent thirty times, and that cannot be
recovered later.

## 2. Commit the capture as a fixture

Put it under the repository's fixture directory (`tests/fixtures/`), raw, with
timestamps. Trim trailing padding; keep repetition, because repetition may be
part of what the source does. Name it for the source and the scenario
(`<source>_<scenario>.jsonl`).

## 3. Question the capture before designing anything

Ask every question:

| Question | Why it matters |
| --- | --- |
| Is there a terminal state, or does output just stop? | An alert waiting for a terminal state the source never sends waits forever. |
| Does state change once, or repeat as a heartbeat? | One row per message turns a repeated state into many identical rows, and a transition can arrive more than once. |
| Is casing consistent? | Fields of one source can differ in case; correct code then looks like a typo. |
| Does the response shape differ between models or versions? | An accessor written for one shape returns nothing for the other, with no error. |
| Do any values freeze or lie? | A countdown or total the source reports can stall or be wrong; show what you can verify, such as elapsed time. |
| Are there sub-second pulses? | Sampling misses a signal shorter than the interval; store it as an event. |
| What does it report when not connected to what it measures? | A disconnected source can report a plausible state. Find the field that proves the link, never the state itself. |

Write down each answer for this source, including "no".

## 4. Write a pure parse layer driven by the fixture

The parse module takes bytes or strings and returns typed values: no I/O, no
network, no clock. Its tests read the committed fixture, with one explicit
test per finding from step 3 that applies. Apply `verify` step 8 to each:
revert the handling for that finding and confirm its test fails.

## 5. Build outward, reversible steps first

Parser, then the consumer that stores it, then the read API, then the display,
then control, then alerts. Each step is usable alone, and the one that acts on
the physical world comes last.

## 6. Model absence and plurality from the start

- **Never fabricate state.** A source not heard from is absent from the
  snapshot, not given a default state. A field that cannot be determined is
  `null`. "Not heard" and "idle" are different answers.
- **Configure devices as a list** even with one, so a second one costs
  nothing.
- **One status and backoff per device**, so one failing appliance neither
  drops another's samples nor lets the source report `ok`.
- **Never rename an existing metric** to fit a new device's naming; the
  history is lost. Give the new device the prefix and comment the asymmetry.

## Stopping condition

Done when the fixture is committed, every question in step 3 has a written
answer, and each finding that applies has a test that was seen to fail.

## Never

- **Never write a parser from documentation or memory** without a capture.
- **Never apply one casing or shape rule to a whole vendor's devices.**
- **Never sample a signal that can pulse shorter than the sample interval.**
- **Never report a state for a source you have not heard from.**
- **Never strip timestamps from the raw fixture.**
