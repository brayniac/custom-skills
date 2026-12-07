# Gate and mechanism queries

These are the PromQL queries behind the gates and the per-request rates in
`sweep.md` (beside this file), as run against a SystemsLab experiment's rezolus
recordings.

```sh
systemslab promql --experiment <experiment-id> --job <job-uuid> --output summary '<query>'
```

`--job` takes the job's UUID from `systemslab api /api/v1/experiment/<id>`
(`.jobs[].id`), not its name. A name fails argument parsing.
`--output json` returns each series with its labels and per-second values,
which a script can parse without matching the summary text.

For a recording downloaded as a file, `rezolus mcp query <file.rez> '<query>'`
runs the same queries. Both engines take a bare metric name in
`histogram_quantile`. Both use metriken-query, which rejects
`histogram_quantile(q, irate(...))` with "histogram_quantile second argument
must be a metric name".

## Gates

| Gate | Query | Reading |
| --- | --- | --- |
| subject saturated | `sum by (id) (irate(scheduler_runqueue_wait[5s])) / 1e9`, summed over the application CPUs | core-equivalents of time spent runnable but not running. Well above 0 means the CPUs are contended. `sweep_report.py`'s default threshold of 1 core admits marginal cells (one ranked on 1.2), so read cells near it by hand |
| subject saturated, event-loop server | `sum(irate(syscall{op="poll"}[5s]))` / throughput | `op="poll"` counts the poll family, including `epoll_wait`, `epoll_pwait`, `epoll_ctl`, `poll`, `ppoll`, `select` and `pselect6`. Near 0 per request, with at least one application CPU at 0.9 or more (`--min-busiest-cpu`) after subtracting that CPU's own `net_rx` softirq share, means each wait returns many ready requests. Only for a server that blocks in poll or epoll when idle: one that never blocks in poll reads near 0 at any load, and one that spins on `epoll_wait` with a zero timeout reads high |
| server-side ceiling | the server's `sum by (id) (irate(softirq_time{kind="net_rx"}[5s])) / 1e9`, max over CPUs, and the busier of the load generator's `rx_bps` and `tx_bps` (bits/s) against the link rate, which applies in each direction | for cells where neither saturation test fires |
| load generator headroom | `histogram_quantile(0.99, scheduler_runqueue_latency) / 1000` on the client | µs. Calibrate on your rig. One client read 3–4 µs when pinned away from the IRQ CPUs, 23–26 µs unpinned and still healthy, and 61 µs when one of its queue CPUs was saturated |
| load generator headroom | `sum by (id) (irate(softirq_time{kind="net_rx"}[5s])) / 1e9` on the client | take the max over CPUs. Near 1.0 means a queue CPU is saturated, whatever the total CPU says |
| load generator headroom | `max(sum by (id) (irate(cpu_usage[5s]))) / 1e9` | the busiest CPU. On a host running polling threads this reads ~1.0 without meaning saturation, so use it with the two rows above. `sweep_report.py` prints it as `c_maxcpu` and does not gate on it |

## Mechanism rates

Divide the per-request rates by the measured throughput.

| Rate | Query |
| --- | --- |
| CPU µs per request | `sum(irate(cpu_usage[5s])) / 1e9` × 1e6 / throughput |
| futex calls per request | `sum(irate(syscall{op="lock"}[5s]))` |
| voluntary switches per request | `sum(irate(scheduler_context_switch{kind="voluntary"}[5s]))` |
| CPU migrations per second | `sum(irate(cpu_migrations{direction="to"}[5s]))`. rezolus records each migration once as `from` and once as `to`, so an unfiltered sum is twice the rate |
| futex latency | `histogram_quantile(0.5, syscall_latency{op="lock"})` and the p99. This metric is host-wide |

## Traps

- **The job's recording spans the whole job.** A query with no `--start`
  and `--end` covers setup, prefill and shutdown. Pass the measured window's
  times, from `MEASURE_START`/`MEASURE_END` lines the client prints
  (`sweep.md` step 2; `sweep_report.py` reads them). A `start-metrics` window
  of the host's own rezolus is tagged `systemslab/metrics/windowed` and left
  out of job-scoped queries, so it does not narrow them. If a sweep ran
  without the markers, report its means as whole-job means, and do not trust
  gate 2 if the prefill could have saturated the server.
- **A filtered or ranked query can return no series.** Through `systemslab
  promql`, `count(expr > 0.9)` and `avg(topk(16, ...))` return no series,
  because the server turns a rejected query into an empty result. `rezolus
  mcp query` rejects both as unsupported. A script that prints 0 for a
  missing result reports a value that was never measured.
  Fetch the per-id series and filter in the script.
- **Host-wide metrics.** `syscall`, `syscall_latency`,
  `scheduler_context_switch`, `softirq` and `cpu_usage` cover every process on
  the host. `cgroup_*` metrics attribute by cgroup, but only for cgroups
  rezolus tracks. A process started by a job step may not get a cgroup of its
  own.
- **A busy CPU is not necessarily doing work.** Polling I/O threads keep a CPU
  near 100% whether or not they have work. Count them before reading a busy
  CPU as saturation.
