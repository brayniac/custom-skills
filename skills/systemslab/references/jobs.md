# Scheduling, exclusivity and barriers

How SystemsLab places jobs on hosts, what a placed job can rely on, and how two
jobs in one experiment meet. These hold on any instance; which hosts and tags
exist is the instance's, and `list_hosts` says what they are.

## Placement

**A job runs where its tags are a subset of the host's.** Tags are ANDed:
two class tags that no single host carries together match nothing, and the
job stays `pending`. The server's unschedulable timeout defaults to 6 h, but
no experiment on the instance this was written against was seen to end in
`timeout` from it (next section).

**A subset-matching scheduler cannot express exclusion.** There is no "not
X": a host stays out of a pool only by lacking a tag, so a tag's
absence can be what keeps a host out of a pool, and absence is invisible when
you read the tag instead of the roster. Before replacing a tag with what looks
like an equivalent capability, count the hosts matching before and after.
Translating one pool tag to two capability tags read as a faithful rewrite
and widened the pool by several hosts, because both capability tags were also
true of hosts the pool tag had kept out.

**Ask for the capability, not the machine.** `host:<name>` tags exist because
the `host` object accepts `tags` and nothing else, so identity is otherwise
inexpressible. In a measurement spec a `host:` tag says where to run rather
than what the run needs. Use it to arrange a deliberate same-host comparison
(`specs.md`, "A study with more than one arm", beside this file), not to get
a job placed.

## Two jobs in one experiment need two distinct hosts

Each job needs a host of its own, and an experiment starts only when every job
has one. So an experiment with two jobs tagged for a class with one host, or two
jobs under one `host:<name>` tag, is unsatisfiable even when the host has room
for both. It does not fail at submit: it stays `pending`, indistinguishable from
an ordinary queue. Neither observed case ended in `timeout`: an experiment with
three jobs under a single-host tag was cancelled still `pending` after 14 h 44
min, and one with two small jobs under another single-host class after 6 h 37
min. Cancel such an experiment and resubmit each job as its own experiment.

A host that is `locked`, `draining` or `drained` still counts toward whether an
experiment can be scheduled: when a class has two hosts and one of them is out,
an experiment that needs both stays `pending` until the host is reactivated or
the queue timeout (7 days by default) ends it. Read `state` in `systemslab host
list` before submitting.

## Exclusivity is already guaranteed

**SystemsLab runs one job per host.** If your job is running, you have the
machine: there is no co-tenant and nothing to drain. `state: busy` means
another job owns the host; you wait for it.

One job per host means no concurrent access. It does not stop a later run from
destroying an earlier one's data on the same host (`specs.md`, "Destructive
steps").

On a cloud-backed instance the guarantee covers scheduling and not the
hardware: you get the whole instance and still not the whole network pipe
(`bench`'s `environment.md`).

## Two jobs that must meet: a barrier

A rendezvous between jobs in one experiment is a `barrier` step or it is a bug.
The barrier is the only construct that propagates one job's failure to its
peers: when a run reaches a terminal state its runner cancels every barrier it
has not yet arrived at, and a peer blocked on that barrier returns `cancelled`
within seconds. The experiment workflow does not cancel siblings when a job
fails; it waits for every run to finish. So a hand-rolled rendezvous (socket
handshake, marker file, poll loop) holds its peer's host until a timeout once
the other side dies. That cost one host 34 minutes: a client
failed 200 ms in, at creating its guest, and the server sat in its `accept()`
until a person cancelled it.

A barrier step runs on the host's runner. Work that runs inside something the
step creates (a guest, a container) can never reach one.

- The **long-lived** side (the server) runs its work in a step with
  `background = true`, then a `barrier` step. The runner is then free to wait
  at the barrier while the server runs. A cancel ends the run, and the runner
  SIGTERMs the background step.
- The **short-lived** side (the client) reaches the same barrier as its
  **last** step, after its uploads, so every way it can fail leaves the
  barrier unreached.
- Keep a handshake between the two **as well**, for the happy path only: it
  lets the server's step return 0 by itself. A background step still running
  when the run ends is SIGTERMed and exits 75, which marks the run
  `cancelled`: right for a real failure, wrong for a good one.
- Give teardown room. The runner SIGKILLs a background step 10 s after its
  SIGTERM. A `shell` step with `sleep 20` after the barrier is enough for a
  step that has a guest to tear down.
- The two names must match **exactly**. A barrier is built from the steps that
  name it, so a typo does not error: it makes two one-job barriers, each
  satisfied the instant its own job arrives, and the jobs never meet.
- `timeout` on a barrier is a literal: `[params]` substitution is
  string-only.
- When the server cannot signal readiness to the host (it runs inside a
  guest), the client retries the connection; readiness is not the barrier's
  job then.

The server job's tail:

```toml
[[jobs.steps]]
type = "barrier"
name = "benchmark-complete"
timeout = 3600

[[jobs.steps]]
type = "shell"
run = "sleep 20; echo 'teardown room before the SIGKILL'"
```

and the client job's, after its uploads:

```toml
[[jobs.steps]]
type = "systemslab/upload-artifact"
path = "results.json"         # no `name =` here: it would RENAME the artifact

[[jobs.steps]]
type = "barrier"              # LAST: any earlier failure leaves it unreached
name = "benchmark-complete"
timeout = 3600
```

What each failure does:

| what happens | handshake only | with the barrier |
| --- | --- | --- |
| client fails before its work starts | server holds its host for the full wait | server released in seconds, run `cancelled` |
| client dies mid-run | same | same |
| both succeed | server exits on the handshake | unchanged; both runs `complete` |
| server never becomes reachable | client retries, then fails | same, then both end |

A fixed address for the server is a `[params]` value both jobs read: a
DHCP lease on one host is not knowable to the job on the other.
