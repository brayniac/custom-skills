# Measuring through SystemsLab and rezolus

Two systems, one loop: **SystemsLab** picks the machine and runs the work, and
**rezolus** is what you read the numbers out of. Most wrong numbers here come
from the handoffs between them, not from the workload.

**Getting work onto an instance is the `systemslab:systemslab` skill's
subject** (the `systemslab` plugin): spec mechanics, placement, barriers and
staging files on a context. Querying the recorded metrics is
`systemslab:systemslab-metrics`. This file starts where those leave off:
choosing an environment whose numbers mean something, and deciding whether a
difference between two of them is real.

**A number is not a result until you can say what produced it, on what hardware,
with what else running.**

## Step 1 — Choose the environment, and say which one

Call `list_hosts` first, on the instance you checked (`systemslab:systemslab`
step 1, "Name the instance"). Never assume the fleet, and never carry a host
name in from a previous session.

The tags are the classes, and **numbers do not cross them**. Two hosts of
different microarchitectures give two facts about two machines, not a
comparison. `environment.md` (beside this file) has what makes a class and
the image differences that change results.

**Exclusivity is already guaranteed: SystemsLab runs one job per host.** If your
job is running, you have the machine — there is no co-tenant and nothing to
drain. So `busy` means another job owns the host and you wait for it, and a
capacity error from a job that holds the host is never ordinary contention:
read it as a fault in the spec or the instance, not as a reason to retry. A
number obtained after retrying around one is not a clean number.

## Step 2 — Measure in a VM where devices are passed through; verify fidelity

On a host that passes its NICs or GPU through to guests, every measurement
happens inside a VM. Bare metal there is not a cleaner alternative: the
devices worth measuring belong to the guest, so a bare-metal `shell` step
cannot measure network or GPU at all. Reach for bare metal only when a named
performance question requires it — a suspected virtualization overhead,
something in the host kernel — and never to avoid verifying fidelity.

Work run directly on a host with no VM layer is outside this step; see
`environment.md` (beside this file), "Hosts that run work directly".

### Verify fidelity

A VM is a valid measurement environment only when its domain is built to be
one. Four properties carry that:

1. **emulator and iothread pinned to reserved host CPUs** — otherwise QEMU's own
   threads land on the vCPUs you are measuring;
2. **guest memory bound to the allocated NUMA node** — otherwise memory
   bandwidth and latency are whatever the host felt like;
3. **`migratable='off'`** — libvirt strips invtsc from a migratable
   host-passthrough CPU, costing the guest a usable TSC clocksource. Without it,
   fine-grained timing inside the guest is not trustworthy at all;
4. **`host-passthrough` and `<cache mode='passthrough'/>`** — the guest sees the
   real CPU model and real cache sizes, so a cache-sized working set behaves as
   it does on metal.

**Record the version of whatever builds the VM, as deployed on the host.**
What its source repository says it does is not evidence of what the host
runs.

**Verify from the host, with `virsh dumpxml`, not from inside the guest.** A
guest's `lscpu` and `/proc/cpuinfo` report what it was told, which is the thing
under question. The one exception is a negative: if
`/sys/.../current_clocksource` is not `tsc`, the guest has no usable TSC
whatever the XML claims. `environment.md` (beside this file) has
both sets of checks.

## Step 3 — Run it, recording as you go

The runner records the host's rezolus metrics for the whole of every job,
with no step needed (artifact `metrics.rez`, `metrics.dendro` with rezolus 6,
or `metrics.parquet` before rezolus 5.19, tagged `systemslab/metrics`). Print
a UTC timestamp at each phase boundary, and pass the measured interval as
`--start`/`--end` to `systemslab promql` (or `start`/`end` to the MCP metrics
tools) so setup, warm-up and teardown stay out of the number.

Add `systemslab/start-metrics` and `stop-metrics` only for a window that needs
its own recording: another interval, another rezolus endpoint, or a recording
you will read offline per cell. Name it after the thing being measured, and
put anything you will select on in `metadata`. The `source` field of
`start-metrics` is a rezolus endpoint address, not a label, and a word there
fails the step. `reading-recordings.md` (beside this file) has the exact
mapping.

For anything with a client and a server, `systemslab/barrier` is what makes the
measured window the same window on both hosts. Without it you are averaging over
one side's startup.

**Keep cells apart in time or in recordings.** Offline, a recording cannot be
sliced by time — `recording filter` trims columns, and rezolus's MCP `query`
has no window arguments — so an arm that loops over several message sizes
inside one bracketed recording can never attribute CPU or syscalls to any one
of them there. Either print a timestamp per cell and slice the job-wide
recording with `systemslab promql --start/--end`, or bracket each cell with
its own `start-metrics`/`stop-metrics` pair. A long-lived detached server
that is never re-bracketed gets one recording for its whole life, idle
included. How arms map onto experiments is `systemslab:systemslab-study`.

**Choose the loop before you run, and name it in the report.** A closed-loop
arm holds N requests in flight and lets throughput fall out; an open-loop arm
offers a fixed rate and lets latency fall out; an SLO search finds the highest
offered rate that still meets a latency target. They answer different questions
and are not interchangeable.

The closed-loop trap is that it *looks* like a throughput measurement.
Throughput there is `N / E[R]` by construction — the same identity Step 5 uses
to validate the arm — so against any shared ceiling every configuration
converges on the ceiling and reports it as its own number. Measured on one rig:
three server read paths landed within 2% of each other in closed loop, while
the server-side CPU cost of the cheapest and the dearest differed by 1.8x — and
an SLO search on the same builds separated the two by **1.63x** (21,614 against
13,278 achieved rps at p99 < 5 ms). The closed-loop throughput figures were a
property of the link; the CPU cost and the SLO separation were properties of
the servers. **Closing Little's law does not rescue this** — all
three arms closed it cleanly, and that is precisely why their throughput
comparison was worthless. It validates the arm; it does not make the number mean
what "throughput" implies.

So: closed loop for per-request cost at a fixed concurrency; open loop or an SLO
search for any throughput claim. Make the latency target CO-honest, measured
against offered time rather than service time, or the search finds the ceiling
again.

**Analysis you attach to a running measurement is part of the measurement.**
Before computing anything on the measured node, read
`analysis-placement.md` (beside this file): it splits the analysis
techniques in this library into what is cheap enough to run in the measurement
path, what belongs off the measured cores while the run is live, and what has to
wait for the recording. The cost that matters there is perturbation, not cycles.

## Step 4 — Read the recording, not the console

`reading-recordings.md` (beside this file) has the chain and the
traps. The short form:

`download_artifact` → `describe_recording` (which recordings exist) →
`describe_metrics` (**what type each metric is**) → `query`.

The type matters more than anything else in this step. A counter queried without
`rate()` returns a monotonically rising number that looks like a plausible
metric and means nothing. `detect_anomalies` needs exactly one series, so
aggregate with `sum()` before handing it a query.

Never invent a label selector. `describe_metrics` lists the labels that exist;
one that does not silently matches nothing, and an empty result reads like a
quiet zero.

## Step 5 — Decide whether the difference is real

- **Interleave, same session, at least four runs per side.** Not A-then-B in
  separate sessions: thermal state and cache warmth drift between them, and on
  thermally limited hosts thermal drift is the dominant term. On SystemsLab,
  either submit one experiment per arm per repetition in a shuffled or rotated
  order (`sl-study submit --order`), on the same pinned hosts, or run the arms
  as rotated rounds inside one job on a reserved host;
  `systemslab:systemslab-study` has the decision table. Record each
  experiment's or round's start time, and treat another job that ran between
  two arms as a confound.
- **Interleaving does not rescue a credit-based resource.** Where the platform
  meters with a token bucket — "up to X Gbps" network, burst CPU credits, burst
  IOPS — every run after the first draws on a bucket the earlier runs drained.
  A/B/A/B spreads the depletion evenly instead of removing it, and total sweep
  length becomes a hidden variable. The tell is visible inside a single arm: on
  one such fleet the shaping counter climbed an order of magnitude across a 180
  s window at constant offered concurrency, and a 300 s arm offered 11,000 rps
  achieved 2,702 — 75.4% of offered load dropped, at 1.24 Gbps. A short run is a
  burst-rate number and a long one is a baseline number; neither is wrong and
  they are not the same measurement. Interleave anyway — but say which regime
  the figure came from, and treat run order as a confound whenever arms run
  serially against shared hardware.
  `environment.md` (beside this file) has the counters.
- **Price against the right baseline.** A win against a stale baseline is a
  measurement of the baseline.
- **Report the distribution, not one number.** If the spread of one side covers
  the difference, there is no difference yet — say that, rather than reporting a
  mean with a confident sign.
- **Use `detect_anomalies` and `analyze_correlation` to find the mechanism**,
  not to decide the verdict. A correlation tells you where to look next; it is
  not evidence that a change caused an effect.
- **Predict before you compute, in writing.** Put the expected direction and
  size in the spec or the journal before submitting, with what result would
  refute it and what you would look at next for each outcome. A delta you did
  not expect is information; one you did expect and got is not confirmation on
  its own. A prediction written after the result is a story fitted to it
  (`debug` step 3).
- **Carry a control cell shared with the last published run.** One
  configuration every arm repeats from the previous report lets a disturbed
  run be identified rather than argued about: a crossover probe that repeated
  the prior run's 8k cell, with two reps agreeing within 0.1 s at every cell,
  let a loaded-machine start (a background job) be dismissed. Start
  each arm from the same state (one server per arm, caches empty).
- **Keep the same-configuration pairs.** Interleaving produces A-vs-A
  comparisons as a byproduct — four runs a side gives six — and those pairs are
  the null distribution for every threshold you will ever set on this source.
  `interpret`'s `calibrate.md` turns them into one; most labs compute them and
  throw them away.
- **Close Little's law before believing a closed-loop arm.** `N = X · E[R]` is
  an identity in closed loop, so a violation indicts the *measurement* —
  coordinated omission, mis-counted operations, a stalled arm — not the system.
  Real arms closed it to 0.1–0.3%. It needs the **mean**, not p50: on
  a mildly skewed latency distribution p50 gave 5.6% error where the mean gave
  1.4%, and a tolerance loose enough to admit that p50 is loose enough to admit
  genuinely broken arms. In-flight work is `connections × pipeline_depth`;
  dropping the depth term rejects every pipelined arm.
- **Validate a gate against real arms, not fabricated fixtures.** A detector
  built to fixtures encodes what you imagined the failure looks like. A
  single-core-funnel detector got it wrong twice, each time caught only by real
  data: *hottest-vs-median* rejected every healthy arm, because a
  thread-per-core runtime is supposed to saturate its workers and leave the rest
  idle (8 workers on 24 cores = 8 at 100%, 16 at ~0%) and that is
  indistinguishable by that rule from one core doing everything;
  *busy-cores-vs-worker-count* then rejected every lightly loaded arm, and
  passed the anomalous runtime while failing the correctly-idle ones — exactly
  backwards. What survived: a funnel is **concentration**, so compare the
  hottest core's share of total busy CPU, and only where there is enough total
  load for the question to mean anything. The fixtures had four moderately-busy
  cores, which is nothing like a pinned thread-per-core server, and that is
  precisely why they passed a broken gate.
- **When the spread will not settle, ask what color it is.** If more runs are not
  tightening the interval, the noise is not white and `1/√N` does not apply. The
  `interpret`'s `noise.md` turns the series into an Allan deviation curve, which
  says whether averaging helps at all, how long a run has to be, and what
  timescale the confounder lives on.

## Step 6 — Report what you actually did

State: the exact command or experiment, the host and its tag, whether it was a
VM or bare metal and whether fidelity was verified, what else was running, how
many runs per side, and the spread. Separate the measured part from the inferred
part explicitly, and never state an inference at the confidence of the part you
executed.

## Never

- **Never compare across host classes.** Numbers from two microarchitectures
  are two facts about two machines.
- **Never report a VM timing without saying whether fidelity was verified**, and
  never assume it from the source repository of whatever builds the VM.
- **Never choose bare metal on a host that passes its devices through, to
  sidestep fidelity verification.** The NIC and GPU are not on the host, so it
  answers less, not more. Bare metal needs a named question that requires it.
- **Never work on a SystemsLab host outside a job**, and never report a number
  from a run that needed a retry past a capacity error.
- **Never cite a guest's own topology report as hardware fact.** Corroborate on
  the host.
- **Never hand-roll a CPU sampler beside a recording that already has CPU
  data.** `/proc/stat` busy sums count iowait, which is not busy — it read an
  idle io_uring server as 806% against tokio's 33%, and it biases against
  io_uring specifically rather than adding noise evenly. Use `cpu_usage` or
  `task_cpu_usage`; `reading-recordings.md` (beside this file) has
  the breakdown.
- **Never report a per-operation figure below the floor the protocol requires.**
  An echo server cannot read less than once per operation. A number under the
  structural floor means the window is wrong, not that the runtime is clever.
- **Never pipe a run through `tail` or `head` and reason about what survived** —
  write it to a file and grep the file. The line you want is
  disproportionately the one you cut.
- **Never report a single run as a result**, and never quote a figure measured
  earlier under conditions you are no longer certain of.
