---
name: systemslab
description: Run work on a SystemsLab instance and read what it produced — check which instance `$SYSTEMSLAB_URL` and the MCP server point at before submitting, write specs that survive the parameter interpolator and the `set -ex` shell, stage inputs on a context, run a study as one experiment per arm in one described context, make two jobs meet at a barrier, and read state, logs, artifacts and metrics through the CLI or the MCP tools. Use when writing, validating, submitting or debugging a SystemsLab spec or experiment; when a spec fails at evaluation or a step behaves differently than locally; when a job stays `pending`, a wait loop runs past the end, or an artifact seems to be missing; when two jobs in one experiment must meet; when creating or describing a context; when more than one SystemsLab instance is in reach; and before reading `submit --wait` or a job's exit status as the work's verdict.
---

# SystemsLab

A SystemsLab job holds one host to itself for its length; an experiment is one
or more jobs; a context groups experiments into a study. A spec is shell inside
TOML inside a parameter interpolator, and each layer has a failure that looks
like the layer below it. Which hosts, tags and extra actions exist belongs to
the instance, so find out before planning.

## 1. Name the instance before submitting

A user may have several instances: a local one, a client's, a cloud-backed
one. The CLI and the MCP server each choose theirs at start, and nothing makes
them agree.

- The CLI uses `--systemslab-url`, else `$SYSTEMSLAB_URL`. Run
  `echo "$SYSTEMSLAB_URL"`; `systemslab context --help` prints the value it
  will use (`[env: SYSTEMSLAB_URL=...]`).
- The MCP server names its instance in its server instructions, and it is
  pinned for the session. An ID from another session that comes back "not
  found" usually means a different instance, not a deleted object.
- Check that the instance is the one the work is for: its URL, `list_hosts`
  (or `systemslab host list`) against the roster you expect, and
  `server_version`. If the CLI and the MCP server name different instances,
  say so and use one of them for the whole study.

Ask when the user has not said which instance the work belongs on and more
than one is configured. A host roster, a threshold or a measurement from one
instance is not a fact about another.

## 2. Find out what exists

Call `list_hosts` and read `state` as well as `tags`. Never plan from a
remembered roster or carry a host name in from a previous session. A fresh
`registeredAt` means the agent re-registered, not that the machine is new.
`list_actions` lists the built-in actions only; an instance can add actions
it does not list. `read_guide` (MCP) is the instance's own explanation of jobs,
barriers, the job environment, metrics and contexts; read it before writing a
first spec against an instance.

## 3. Write and validate the spec

Read `${CLAUDE_SKILL_DIR}/references/specs.md` before writing one. Then:

```sh
systemslab evaluate <spec> -p <each matrix axis>=<value>
```

renders the substituted spec without spending a host. The MCP `validate_spec`
and `submit_experiment` tools parse with the binary the MCP server started
with; after a CLI upgrade, a session started earlier can reject an action the
CLI accepts. Use the CLI then.

Placement, exclusivity and barriers are in
`${CLAUDE_SKILL_DIR}/references/jobs.md`.

## 4. Put the study in a described context

Every study is one context, and every context gets a markdown description:
the goal or hypothesis, what varies, and the baseline. The first paragraph is
shown as the summary. Once results are in, add the findings:

```sh
CTX=$(systemslab context new --name <study> --description-file desc.md \
  --output-format short)
systemslab context describe "$CTX" --file desc.md      # after the results
```

Upload inputs to the context before submitting, and submit each arm into it
(`specs.md`, "Getting a local file into a run" and "A study with more than one
arm"). A matrix submit seals the context.

## 5. Submit, wait, and take the verdict from the state

`submit --wait` exits 0 whether the work succeeded or failed. Poll the
experiment until its state is not `pending`, and read that state
(`specs.md`, "Three things the CLI will not tell you"). A scripted wait
follows `watch`. A job whose work step ends `exit 0` reports success unless a
last step re-raises the recorded status (`specs.md`, "A failed step skips
the uploads after it").

## 6. Read what it produced

Logs, artifacts, and context-attached artifacts:
`${CLAUDE_SKILL_DIR}/references/recipes.md`, "Read results". Metrics
recorded with `systemslab/start-metrics`: `bench`'s `reading-recordings.md`.
Whether a measured number means anything: `bench`.

## What to read

| Task | Read |
| --- | --- |
| Write or fix a spec: the interpolator, reserved step keys, `set -ex`, distro differences, staging a file, a study of several arms, state names, destructive steps | `${CLAUDE_SKILL_DIR}/references/specs.md` |
| Tags and placement, a job that stays `pending`, exclusivity, two jobs that must meet | `${CLAUDE_SKILL_DIR}/references/jobs.md` |
| Test uncommitted work, install a package in a job, read results, make a syscall fail | `${CLAUDE_SKILL_DIR}/references/recipes.md` |

The references name their sibling files as "beside this file"; all of them
are in `${CLAUDE_SKILL_DIR}/references/`.

## MCP tools

The `systemslab` MCP server covers the same ground as the CLI:
`list_hosts`, `validate_spec`, `submit_experiment`, `wait_for_experiment`,
`get_experiment`, `get_logs` (`grep`, `tail`, `offset`/`limit`; 200 events a
call), `download_artifact`, `create_context`, `update_context`,
`get_context_status`, `cancel_experiment`, `list_metrics` and
`query_metrics`. Recordings are read with the rezolus MCP tools
(`bench`'s `reading-recordings.md`).

## Never

- **Never submit before checking which instance** the CLI or the MCP server
  points at (step 1).
- **Never read `submit --wait`'s exit status, or a job's, as the work's
  verdict.**
- **Never upload an input after `submit`.**
- **Never run several arms of a study as steps or a loop inside one job.**
- **Never write a rendezvous between jobs other than a `barrier`.**
- **Never copy a `name =` out of an existing step** without checking what that
  action does with it.
