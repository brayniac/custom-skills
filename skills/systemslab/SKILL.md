---
name: systemslab
description: Where the SystemsLab guidance lives, and the rules that apply when SystemsLab work is done for an engagement — load the `systemslab` plugin's skills for specs, studies and metrics, keep each engagement on its own instance with a script that refuses the ambient `SYSTEMSLAB_URL`, and keep other engagements and other instances out of context descriptions, notebooks and specs. Use when SystemsLab work starts and the `systemslab:systemslab` skill is not loaded, when more than one SystemsLab instance is in reach, and before writing a description, notebook or spec on an instance that belongs to a client.
---

# SystemsLab

The SystemsLab skills are the `systemslab` plugin in the
iopsystems/systemslab-skills repository. The repository is private for now,
so the install command below works only with access to it.

| Skill | Covers |
| --- | --- |
| `systemslab:systemslab` | The instance, specs, staging inputs, waiting, logs and artifacts; helper scripts `sl-preflight`, `sl-wait`, `sl-study`, `sl-collect` |
| `systemslab:systemslab-study` | Studies of several arms: description, arms, noise floor, ledger, delegation, verdict |
| `systemslab:systemslab-metrics` | Recorded metrics, phases, correlations, rezolus offline, profiling in a job |

Load the one the task needs. If they are not installed:

```sh
claude plugin marketplace add iopsystems/systemslab-skills
claude plugin install systemslab@systemslab
```

and tell the user, since a plugin installed mid-session loads in the next
session. Until then, read the files from a checkout of the repository under
`plugins/systemslab/skills/`.

The rules below are not in the plugin, because they are about consulting
work rather than SystemsLab.

## One engagement, one instance

- Each engagement's work runs on the instance the engagement names. Before
  the first submission of a session, say which instance the CLI and the MCP
  server point at, and stop if either is not the engagement's.
- Scripts in an engagement repository take the URL from a variable named for
  the project and refuse to run without it. They never fall back to
  `SYSTEMSLAB_URL`, which another session's shell may have set to a different
  instance.
- Host names, tags, AMIs, caps and the approval model of an engagement's
  instance go in that engagement's repository or private notes, never in a
  shared skill.

## What goes on a client's instance

- Context descriptions, notebooks, experiment names and spec comments on a
  client's instance name only that client's work. No other client, no other
  instance, and no hardware or results from them.
- Describe comparisons in terms the client can read without context from
  elsewhere: the instance type, the configuration, the build.
- A spec or result carried from one instance to another is rewritten for the
  new one, not copied with its old names and paths.

## Public repositories

Nothing about an engagement goes into a public repository, an issue or a PR.
SystemsLab bugs found during an engagement are filed with the workload
described generically and the reproduction rewritten without the client's
names.
