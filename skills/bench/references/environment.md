# The environment, and what a number from it means

Getting work onto a SystemsLab instance is the `systemslab:systemslab`
skill's subject (the `systemslab` plugin), including specs, placement and
barriers. This file covers only what bears on whether a *measurement* from a
given host means anything.

## Find the fleet, do not remember it

```
list_hosts                    # systemslab MCP; no arguments
list_hosts(tag: "<tag>")      # filter by tag substring
```

Read `state` as well as `tags`. Registration times are recent because agents
re-register; a fresh `registeredAt` does not mean a fresh machine.

**`list_hosts` answers for the deployment you are pointed at, and there may be
more than one.** A finding from another SystemsLab instance — a different
roster, cloud instances, different hardware entirely — is not a fact about this
one. Check the roster (`systemslab:systemslab` steps 1-2) before carrying a
number or a threshold across.

## Host classes are comparability classes

A class is a set of hosts whose numbers can be compared: the same
microarchitecture, memory and devices. Tags name classes, and numbers do not
cross them.

- **Two microarchitectures are two machines.** A number from one is not a
  baseline for the other, and a desktop part and a server part of one
  generation differ too.
- **A host can be kept out of a pool only by lacking the pool's tag.** A run
  that lands on such a host belongs to that host, not to the pool. Replacing
  a pool tag with capability tags can silently widen the pool
  (`systemslab:systemslab`'s `references/jobs.md`, "Placement").
- **A host that also runs other services or VMs is not a measurement host.**
  It shares its CPUs and memory with them. Probes and builds belong
  there; numbers do not.
- **Ask for the capability, not the machine.** A `host:<name>` tag in a
  measurement spec says where to run rather than what the run needs. Use it to
  arrange a deliberate same-host comparison, not to get a job placed.

## Exclusivity is already guaranteed — do not manage it

**SystemsLab runs one job per host.** That is the isolation: if your job is
running, you have the machine. There is no co-tenant to measure alongside, and
there is nothing to drain. `state: busy` means another job owns the host; you
wait for it, you do not measure next to it.

**That guarantee is about scheduling, not about the hardware, and it does not
carry to a cloud instance.** On an EC2-backed deployment you get the whole
instance and still not the whole pipe: a hypervisor-level shaper you cannot see
from inside clips the network, and its allowance is a credit bucket whose state
depends on what ran recently. Nothing surfaces it as contention — `list_hosts`
shows the host idle and the job has it to itself. So before treating a cloud
host as exclusive:

- **Audit the platform's own throttle counters** in the server recording, not
  just the server's. On EC2 that is `network_ena_bandwidth_allowance_exceeded`
  and `network_ena_pps_allowance_exceeded`. A run with them firing is a lower
  bound, not a measurement — and because a shaper makes latency rise before
  achieved throughput falls, an environment cap and a server limit both surface
  at the load generator as "latency exceeded". The counters are the only thing
  that separates them.
- **Treat any credit-metered resource as a hidden variable**: burst network
  allowance, CPU credits, burst IOPS. Interleaving does not rescue these —
  A/B/A/B spreads the depletion across arms instead of removing it, and total
  sweep length silently becomes part of the experiment. A short run is a
  burst-rate number and a long one is a baseline number; both are real, and
  they are not the same measurement. Say which one you are reporting.

A capacity error from a job that has the host is never ordinary contention.
Rule out the spec first (a constraint that disagrees with the host it landed
on can be reported as a capacity error), then the instance (a leftover guest
or a slot that was never released). Do not retry around it, and never treat a
number obtained after a retry as clean.

What still applies from measuring anywhere else: if `user` + `sys` come back far
below `real`, the process was waiting rather than running, and something in the
setup — not a co-tenant on the host — is responsible.

## Which image to measure in

The image carries the kernel and the distribution's defaults, and two of those
change results outright:

- **`kernel.io_uring_disabled` differs by distribution.** It can be 0 on one
  distribution's image and 2 on another's (Rocky 10 sets 2). An io_uring
  measurement on the second is measuring a different code path, not a slower
  one.
- **Kernel version travels with the image.** A comparison across images is a
  comparison across kernels.

An image that exists on more than one class lets a cross-image comparison land
on different hosts: pin both arms to one `host:` tag.

## Where devices are passed through, measure in a VM

On a host that passes its NIC ports and GPU through to guests, default to a VM
for every measurement. Not as a trade-off against bare metal — bare metal there
is the worse environment, because the hardware worth measuring is not on the
host.

A GPU or NIC passed through to a guest is not available to the host, so a
bare-metal `shell` step cannot measure the network or the GPU at all. It is not
a less isolated view of the same machine; it is a different, poorer one — and
the more of the hardware a measurement actually cares about, the less a
bare-metal step can see of it.

A plain `shell` step on such a host is the right tool only when there is a
**named performance question that requires it** — a suspected virtualization
overhead, or something in the host kernel. "To avoid verifying fidelity" is not
such a question. When you do it, say in the report that it was bare metal and
which devices were therefore unavailable.

## Hosts that run work directly

A job with no guest step runs the work on the host's own OS. The fidelity
section below does not apply. Different concerns replace it:

- **A thermally limited host makes run order matter.** Back-to-back runs on
  it are not independent samples, and a long A/B on one such host drifts.
  Interleave, and say the host throttles.
- **Hosts of one model are not identical.** Per-unit variation and cooling
  differences are real, so a comparison that changes host between sides has
  host variance in it. Pin both sides to one host, or run enough hosts to
  measure the spread and report it.
- **A host someone also uses interactively is not exclusive.** Treat its
  number as indicative and never as the basis for a regression verdict.
- **Metric coverage differs by platform.** rezolus's samplers are
  Linux-centric, so confirm with `describe_metrics` what a given host's
  recording actually contains rather than assuming parity with a Linux guest.

Throttling slows a guest on a thermally limited host too.

## VM fidelity: what to verify, and where

A VM is a usable measurement environment through properties in the libvirt
domain XML. Whatever builds the VM may or may not set them, depending on its
version, and nothing in the guest announces their absence.

| Property | Why a measurement needs it | Element |
| --- | --- | --- |
| emulator + iothread pinned to reserved host CPUs | QEMU's own threads otherwise run on the vCPUs under measurement | `<emulatorpin cpuset=…>`, `<iothreadpin iothread='1' cpuset=…>` outside the guest's `<vcpupin>` set |
| guest memory strict-bound to the allocated NUMA node | otherwise memory latency and bandwidth are whatever the host chose | `<numatune><memory mode='strict' nodeset=…/>` |
| `migratable='off'` | libvirt strips invtsc from a *migratable* host-passthrough CPU, costing the guest a usable TSC clocksource. Without it, fine-grained timing in the guest is untrustworthy | `<cpu mode='host-passthrough' check='none' migratable='off'>` |
| `host-passthrough` + cache passthrough | the guest sees the real CPU model and real cache sizes, so a cache-sized working set behaves as on metal | the `<cpu>` block above, plus `<cache mode='passthrough'/>` |

**Verify from the host, not from the guest.** `virsh dumpxml <domain>` on the
host is the authoritative answer, run as a `shell` job pinned to that host. A
guest's own `lscpu`, `numactl --hardware`, and `/proc/cpuinfo` report what it
was *told*, which is the thing under question — they are a useful cross-check
and are not evidence on their own.

The one guest-side reading worth taking at face value is a negative:

```sh
cat /sys/devices/system/clocksource/clocksource0/current_clocksource
```

If that is not `tsc`, the guest does not have a usable TSC regardless of what the
XML says, and every sub-millisecond timing from it is unusable. Say so rather
than adjusting for it.
