# 0081: A quiet machine is one with idle CPUs, measured directly

- Status: accepted
- Date: 2026-12-22

## Context

The perf stage of `make full` publishes numbers only when the machine is quiet. The guard refused a run when the 1-minute load average was above 1.5, or when another process used more than half of a CPU over 2 seconds.

The load average is a poor test of that. It falls slowly after work ends, it counts tasks that wait for a disk, and the benchmark itself raises it, so the reading after a run could refuse the run that caused it. A window of 2 seconds also misses work that comes in bursts.

## Decision

The guard reads the counters in `/proc` at both ends of three windows: 30 seconds before the benchmark, the benchmark itself, and 30 seconds after it. All three must be quiet. The windows before and after are quiet when

- the CPUs together were idle for at least 85% of the time (`/proc/stat`), and
- no process outside the benchmark's own process tree used more than 20% of one CPU (`/proc/<pid>/stat`), and
- processes that ended meanwhile, which `/proc` no longer lists, did not use more than 20% of one CPU together (the busy time that belongs to no process still there), and
- no local model is loaded, as before.

While the benchmark runs, its own CPU time is set aside: that of its process tree, with the children that ended. The window is quiet when everything else used at most 15% of all CPUs, no other process used more than 20% of one CPU, the processes that ended meanwhile did not use more than that together, and no local model is loaded. This finds work that starts after the earlier reading and ends before the later one.

Details that decide edge cases:

- Before and after the run, waiting for a disk is not idle: the audit log syncs to that disk. During the run it is ignored, because the benchmark's own syncs cannot be told from those of others.
- A process that started in the window counts with all its time.
- Exactly 85% and exactly 20% pass. The idle time is printed rounded down.
- When the machine is not idle enough and no single process is above the limit, the three busiest are named.

The readings (`cpu_idle_percent`, `sample_seconds`, and `others_cpu_percent` for the run) are printed and are in the `guard` of `perf.json`. The new fields are optional in the schema, so older files stay valid. The load average is still recorded and decides nothing.

`make perf-when-quiet` takes readings for up to 30 minutes, prints each time what is busy, and then runs the perf stage. The stage takes its own readings again. If the machine is never quiet, the command says so, ends and leaves the stage without a stamp. The script's exit status is 3, or 130 after Ctrl-C; `make` turns any failure into its own status 2. It stops no other process.

## Consequences

- A run costs one minute more.
- 15% of 6 CPUs is 0.9 of a CPU, so several small processes that keep running, each below its own limit, can still disturb a run. The minimum and maximum over the runs are published for that reason.
- The names of processes that ended are not known, and their limit is for all of them together: many short programs count like one long one. This is stricter than the limit for a process that is still there, which is right for a stage that may be repeated.
- Time that belongs to no process is the busy time of `/proc/stat` less that of every process, so an error in either shows up there. In five readings on the loaded build machine, three of them around one short pass of the benchmark, `/proc/stat` showed 16 to 19% of a CPU less than the scheduler's own count (`/proc/schedstat`). An error in that direction hides a little work and does not refuse a quiet machine. The machine was fully busy, so the size of the error on a quiet one is not known; if the stage is refused for ended processes on a machine that is quiet, measure that before changing the limit.
- Work on the host outside WSL is not in these counters.
- The decision is tested with a recorded busy reading. The quiet reading in the tests is the start of that recording with an end written by hand, because the machine was busy when this was built. `make perf` has not been run with the new check yet.

## Differs from the original specification?

No. It replaces the load check that ADR 0072 mentions.
