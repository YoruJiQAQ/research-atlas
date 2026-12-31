---
name: atlas-compute-ops
description: Optional Research Atlas companion skill for atomic hardware lease scheduling and zero-token job watching across local CPUs, GPUs, remote workstations, and HPC clusters via atlas-ctl.mjs compute-*. Enable only when optional_modules.compute_ops is enabled.
---

# Research Atlas — Compute Ops Companion Skill (`atlas-compute-ops`)

This optional skill is active only when you opt in to the **Compute Ops (`compute_ops`)** module in Research Atlas Settings and install with `--with-compute`.

Hardware lease arbitration operates through `atlas-ctl.mjs compute-*` (keeping the MCP server lean with zero extra tool-schema tokens in non-compute chats), backed by atomic SQLite `BEGIN IMMEDIATE` leases (`compute_jobs` + `compute_leases`) and visualized in the Dashboard (`http://127.0.0.1:8765`).

## Standardized Resource Pools & Local Hardware Profile

Four standardized target keys are supported:
- `desktop_cpu`: Local workstation CPU cores (supports exclusive core-affinity masks).
- `desktop_gpu`: Exclusive single-owner local GPU lock.
- `remote_cpu`: Optional secondary/remote workstation CPU pool.
- `hpc_cluster`: Optional Slurm/HPC cluster partition and quota budget.

By default, Research Atlas auto-detects local machine defaults (`socket.gethostname()`, `os.cpu_count()`). Machine-specific labels, IPs, core layouts, and cluster partitions stay strictly local in `<ATLAS_HOME>/compute_profile.json` (`%LOCALAPPDATA%\ResearchAtlas\compute_profile.json` or `~/.research-atlas/compute_profile.json`) — never commit hardware profiles or credentials to git. Store any local-only operational SSH/cluster instructions in archived guides (`atlas_guides`).

## 5-Step Lease-Protected Execution Protocol

Before launching any multi-core (`>= 2` workers), GPU, remote, or long-running (`> 2 min`) compute job:

1. **Inspect Live Pools**:
   ```bash
   node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" compute-status
   ```
2. **Optional Placement Recommendation**:
   ```bash
   node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" compute-recommend --type batch_short_sweep --hours 0.8 --tasks 32
   ```
3. **Acquire Atomic Lease (`compute-claim`)**:
   - On HTTP 409 / exit code `2` conflict, pivot to an available pool or queue cleanly — never double-book an exclusive GPU or core lease.
   ```bash
   node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" compute-claim --title "Parameter sweep" --target desktop_cpu --cores 2 --budget-hours 4 --progress-file "/tmp/job.progress.json"
   ```
4. **Update Progress & Watch with Zero Token Burn (`compute-update` / `compute-watch`)**:
   - Launch `compute-watch` in the background (`WaitMsBeforeAsync=500`) and end your turn (0 LLM tokens while waiting) so the system wakes you reactively on `completed`, `eta_overrun`, or `error`.
   ```bash
   node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" compute-update <job_id> --status running --pct 35 --eta-hours 2.4 --heartbeat
   node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" compute-watch <job_id> --budget-hours 4 --max-eta-multiplier 2.0 --progress-file "/tmp/job.progress.json" --poll 3 --timeout 3600
   ```
5. **Always Release Lease on Exit (`compute-release`)**:
   ```bash
   node --no-warnings "<SKILL_DIR>/scripts/atlas-ctl.mjs" compute-release <job_id> --status completed --message "Verified outputs"
   ```
