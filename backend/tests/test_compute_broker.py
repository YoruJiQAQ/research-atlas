"""Comprehensive unit, concurrency, API, and CLI tests for the Compute Ops Broker."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from fastapi.testclient import TestClient

from research_atlas.api import create_app
from research_atlas.cli import main as cli_main
from research_atlas.compute_broker import (
    LAN_COMPUTE_CACHE_DIR,
    claim_compute_job,
    get_broker_state,
    is_compute_ops_enabled,
    parse_worker_p_cores,
    recommend_compute_target,
    release_compute_job,
    watch_compute_job,
)
from research_atlas.schema import get_connection, init_db

_MOCK_HPC_BASE_DIR = "/data/home/researcher/work"
_MOCK_P_CORE_HEX = {
    "P0": "0x3",
    "P1": "0xC",
    "P2": "0x30",
    "P3": "0xC0",
    "P4": "0x300",
    "P5": "0xC00",
    "P6": "0x3000",
    "P7": "0xC000",
}


def _mock_compute_profile() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "scheduler": {"default_host": "192.0.2.10", "default_port": 8786, "dashboard_port": 8787},
        "desktop_cpu": {
            "label": "本机 CPU",
            "node": "workstation-a",
            "ip": "192.0.2.10",
            "cpu_model": "Demo 8P Workstation CPU",
            "l3_warn_threshold": 4,
            "p_core_specs": [
                [cid, int(hx, 16), hx] for cid, hx in _MOCK_P_CORE_HEX.items()
            ],
        },
        "desktop_gpu": {
            "enabled": True,
            "label": "本机 GPU",
            "node": "workstation-a",
            "gpu_model": "Demo GPU 12GB",
            "vram_gb": 12,
            "resource_key": "DEMO_GPU",
        },
        "remote_cpu": {
            "enabled": True,
            "label": "Worker-B CPU",
            "short_label": "Worker-B",
            "node": "Worker-B",
            "host_key": "worker-b",
            "ip": "192.0.2.20",
            "cpu_model": "Demo 16-Core Remote CPU",
            "total_cores": 16,
            "recommended_max_cores": 12,
            "thermal_warn_c": 95.0,
        },
        "hpc_cluster": {
            "enabled": True,
            "label": "Demo HPC Cluster",
            "short_label": "Demo HPC",
            "account": "researcher",
            "qos_group": "standard",
            "base_dir": _MOCK_HPC_BASE_DIR,
            "quota_soft_mb": 10240,
            "quota_hard_mb": 51200,
            "default_quota_mb": 512,
            "partition_order": ["debug", "parallel_pub_4core_3h", "teaching", "serial"],
            "partitions": {
                "debug": {
                    "name": "debug",
                    "short_label": "debug",
                    "nodes": "debug nodes",
                    "max_jobs": 1,
                    "max_cores_per_job": 76,
                    "max_hours": 0.5,
                    "priority": "high",
                    "note": "Short batch burst",
                },
                "parallel_pub_4core_3h": {
                    "name": "parallel_pub_4core_3h",
                    "short_label": "cpu4",
                    "nodes": "parallel nodes",
                    "max_jobs": 1,
                    "max_cores_per_job": 4,
                    "max_hours": 3.0,
                    "priority": "normal",
                    "note": "Medium 4-core",
                },
                "teaching": {
                    "name": "teaching",
                    "short_label": "teaching",
                    "nodes": "compute nodes",
                    "max_jobs": 1,
                    "max_cores_per_job": 8,
                    "max_hours": 6.0,
                    "priority": "high",
                    "note": "Medium 6h",
                },
                "serial": {
                    "name": "serial",
                    "short_label": "serial",
                    "nodes": "serial nodes",
                    "max_jobs": 1,
                    "max_cores_per_job": 1,
                    "max_hours": 3.0,
                    "priority": "low",
                    "note": "Serial 3h",
                },
            },
        },
        "project_inference_rules": [],
        "legacy_pool_aliases": {},
    }


@contextlib.contextmanager
def _isolated_compute_home(
    tmp_dir: Path,
    *,
    enable_compute_ops: bool = True,
    with_profile: bool = True,
) -> Iterator[Path]:
    atlas_home = tmp_dir / "atlas_home"
    atlas_home.mkdir(parents=True, exist_ok=True)
    settings = {
        "optional_modules": {
            "mineru": False,
            "zotero": False,
            "deepseek": False,
            "compute_ops": enable_compute_ops,
            "fastembed": False,
            "libreoffice": False,
        }
    }
    (atlas_home / "settings.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    if with_profile:
        (atlas_home / "compute_profile.json").write_text(
            json.dumps(_mock_compute_profile(), indent=2), encoding="utf-8"
        )
    prev = os.environ.get("RESEARCH_ATLAS_HOME")
    os.environ["RESEARCH_ATLAS_HOME"] = str(atlas_home)
    try:
        yield atlas_home
    finally:
        if prev is None:
            os.environ.pop("RESEARCH_ATLAS_HOME", None)
        else:
            os.environ["RESEARCH_ATLAS_HOME"] = prev


def _write_fake_lan_compute(tmp_dir: Path, *, remote_exec: int = 0, remote_temp: float = 58.0) -> Path:
    lc = tmp_dir / "lan-compute"
    (lc / "handoffs").mkdir(parents=True, exist_ok=True)
    state = {
        "jobId": "demo_batch_stage2_run_20261223",
        "title": "Demo Batch Simulation Stage 2",
        "status": "running",
        "scheduler": "tcp://192.0.2.10:8786",
        "dashboardUrl": "http://192.0.2.10:8787",
        "startedAt": "2026-12-29T14:28:19+08:00",
        "updatedAt": "2026-12-30T16:09:43+08:00",
        "diskCache": {"label": "Stage 1 PASS | Stage 2: 22/25"},
        "steps": [
            {"id": "stage1_done", "title": "Stage 1", "status": "done", "doneCount": 1, "totalCount": 1, "pct": 100.0},
            {"id": "stage2_run", "title": "Stage 2", "status": "in_progress", "doneCount": 22, "totalCount": 25, "pct": 88.0},
        ],
        "workers": [
            {"host": "worker-b", "ip": "192.0.2.20", "processes": 16, "threads": 16, "executing": remote_exec},
            {"host": "desktop", "ip": "192.0.2.10", "processes": 12, "threads": 12, "executing": 3},
        ],
        "activeTasks": [
            {"key": "demo_case_s0", "host": "desktop"},
            {"key": "demo_case_s1", "host": "desktop"},
            {"key": "demo_case_s2", "host": "desktop"},
        ],
    }
    live_tasks = [
        {
            "worker": "desktop-8P (0xc00)",
            "host": "desktop",
            "key": "demo_case_s2",
            "label": "demo_case_s2",
            "pctEst": 34.75,
            "etaHours": 314.48,
        },
        {
            "worker": "desktop-8P (0x300)",
            "host": "desktop",
            "key": "demo_case_s1",
            "label": "demo_case_s1",
            "pctEst": 34.43,
            "etaHours": 319.13,
        },
        {
            "worker": "desktop-8P (0xc)",
            "host": "desktop",
            "key": "demo_case_s0",
            "label": "demo_case_s0",
            "pctEst": 34.11,
            "etaHours": 322.13,
        },
    ]
    for idx in range(remote_exec):
        live_tasks.append(
            {
                "worker": f"worker-b-{idx}",
                "host": "worker-b",
                "key": f"remote_case_{idx}",
                "label": f"remote_case_{idx}",
                "pctEst": 50.0,
                "etaHours": 6.0,
            }
        )
    telemetry = {
        "updatedAt": "2026-12-30T16:09:43+08:00",
        "hosts": {
            "worker-b": {
                "node": "Worker-B",
                "cpuModel": "Demo 16-Core Remote CPU",
                "cpuPct": 7.4,
                "cpuTempC": remote_temp,
                "auxTempC": 43,
                "cpuPowerW": 150,
                "ramPct": 71.0,
            },
            "desktop": {
                "node": "workstation-a",
                "cpuModel": "Demo 8P Workstation CPU",
                "cpuPct": 26.8,
                "ramPct": 81.2,
            },
        },
        "liveTasks": live_tasks,
    }
    handoff = {
        "jobId": "demo_batch_stage2_run_20261223",
        "title": "Demo Batch Simulation Stage 2",
        "handoffDir": "C:\\fake\\sample-project\\stage2",
        "opsConversationId": "11111111-2222-3333-4444-555555555555",
    }
    (lc / "state.json").write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    (lc / "telemetry.json").write_text(json.dumps(telemetry, ensure_ascii=False), encoding="utf-8")
    (lc / "handoffs" / "stage2.json").write_text(json.dumps(handoff, ensure_ascii=False), encoding="utf-8")
    return lc


class TestComputeBroker(unittest.TestCase):
    def test_parse_worker_p_cores(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with _isolated_compute_home(Path(td)):
                self.assertEqual(parse_worker_p_cores("desktop-8P (0xc00)"), ["P5"])
                self.assertEqual(parse_worker_p_cores("desktop-8P (0x300)"), ["P4"])
                self.assertEqual(parse_worker_p_cores("desktop-8P (0xc)"), ["P1"])
                self.assertEqual(parse_worker_p_cores("desktop-8P (0x3)"), ["P0"])
                self.assertEqual(parse_worker_p_cores("desktop-8P (0x33)"), ["P0", "P2"])
                self.assertEqual(_MOCK_P_CORE_HEX["P7"], "0xC000")

    def test_compute_ops_disabled_returns_lightweight_state(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path, enable_compute_ops=False, with_profile=False):
                db_path = init_db(tmp_path / "atlas_disabled.db")
                lc_dir = _write_fake_lan_compute(tmp_path)
                conn = get_connection(db_path, read_only=False)
                try:
                    state = get_broker_state(conn, lan_compute_dir=lc_dir)
                    self.assertFalse(state["enabled"])
                    self.assertEqual(state["resource_pools"], {})
                    self.assertEqual(state["jobs"], [])
                finally:
                    conn.close()

    def test_live_lan_compute_ingestion_and_conflict_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas.db")
                lc_dir = _write_fake_lan_compute(tmp_path)
                conn = get_connection(db_path, read_only=False)
                try:
                    state = get_broker_state(conn, lan_compute_dir=lc_dir)
                    dcpu = state["resource_pools"]["desktop_cpu"]
                    self.assertEqual(dcpu["occupied_core_ids"], ["P1", "P4", "P5"])
                    self.assertEqual(dcpu["free_core_ids"], ["P0", "P2", "P3", "P6", "P7"])
                    self.assertEqual(dcpu["used_p_cores"], 3)
                    self.assertEqual(dcpu["free_p_cores"], 5)

                    # Requesting P4 must be atomically REJECTED citing the running batch job
                    rej = claim_compute_job(
                        conn,
                        title="Conflicting P4 job",
                        target="desktop_cpu",
                        p_cores=["P4"],
                        lan_compute_dir=lc_dir,
                    )
                    self.assertFalse(rej["ok"])
                    self.assertTrue(rej["conflict"])
                    self.assertEqual(rej["conflicts"][0]["resource_key"], "P4")
                    self.assertIn("demo_batch_stage2", rej["conflicts"][0]["owner_job_id"])
                    self.assertTrue(
                        any(a["target"] == "desktop_cpu" and "P0" in a["suggested_p_cores"] for a in rej["alternatives"])
                    )

                    # Auto-picking 2 free P-cores must pick P0, P2 (mask 0x33) and warn >4 P-cores (3 + 2 = 5)
                    ok_res = claim_compute_job(
                        conn,
                        job_id="auto_pick_2p",
                        title="Auto-picked 2P run",
                        target="desktop_cpu",
                        cores=2,
                        session_id="conversation://test-sess-1",
                        lan_compute_dir=lc_dir,
                    )
                    self.assertTrue(ok_res["ok"])
                    self.assertEqual(ok_res["assigned_p_cores"], ["P0", "P2"])
                    self.assertEqual(ok_res["affinity_mask_hex"], "0x33")
                    self.assertTrue(bool(ok_res["warnings"]))

                    # External lan-compute job cannot be force-released
                    ext_rel = release_compute_job(conn, "demo_batch_stage2_run_20261223")
                    self.assertFalse(ext_rel["ok"])
                    self.assertTrue(ext_rel["managed_externally"])

                    # Agent job releases cleanly
                    rel = release_compute_job(conn, "auto_pick_2p", status="completed")
                    self.assertTrue(rel["ok"])
                    self.assertEqual(rel["released_leases"], 2)
                    after = get_broker_state(conn, lan_compute_dir=lc_dir)
                    self.assertEqual(after["resource_pools"]["desktop_cpu"]["occupied_core_ids"], ["P1", "P4", "P5"])
                finally:
                    conn.close()

    def test_real_local_lan_compute_cache_read_only_ingestion(self) -> None:
        if not is_compute_ops_enabled():
            self.skipTest("compute_ops optional module is disabled")
        if not (LAN_COMPUTE_CACHE_DIR / "state.json").exists():
            self.skipTest("Local lan-compute cache not present")
        state_mtime_before = (LAN_COMPUTE_CACHE_DIR / "state.json").stat().st_mtime_ns
        with tempfile.TemporaryDirectory() as td:
            db_path = init_db(Path(td) / "atlas_real_lc.db")
            conn = get_connection(db_path, read_only=False)
            try:
                st = get_broker_state(conn)
                dcpu = st["resource_pools"]["desktop_cpu"]
                self.assertGreaterEqual(dcpu["total_p_cores"], 1)
                self.assertGreaterEqual(dcpu["used_p_cores"], 0)
                self.assertLessEqual(dcpu["used_p_cores"], dcpu["total_p_cores"])
                self.assertEqual(dcpu["used_p_cores"], len(dcpu["occupied_core_ids"]))
                self.assertEqual((LAN_COMPUTE_CACHE_DIR / "state.json").stat().st_mtime_ns, state_mtime_before)
            finally:
                conn.close()

    def test_concurrent_begin_immediate_exclusive_gpu(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_race.db")
                lc_dir = _write_fake_lan_compute(tmp_path)
                barrier = threading.Barrier(2)
                results: list[dict[str, Any]] = []
                lock = threading.Lock()

                def _worker(idx: int) -> None:
                    c = get_connection(db_path, read_only=False)
                    try:
                        barrier.wait()
                        res = claim_compute_job(
                            c,
                            job_id=f"gpu_racer_{idx}",
                            title=f"GPU Racer {idx}",
                            target="desktop_gpu",
                            lan_compute_dir=lc_dir,
                        )
                        with lock:
                            results.append(res)
                    finally:
                        c.close()

                threads = [threading.Thread(target=_worker, args=(i,)) for i in range(2)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=15)

                self.assertEqual(len(results), 2)
                self.assertEqual(sum(1 for r in results if r.get("ok") is True), 1)
                self.assertEqual(sum(1 for r in results if r.get("conflict") is True), 1)

    def test_remote_cpu_and_hpc_cluster_quotas_and_slots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_pools.db")
                lc_dir = _write_fake_lan_compute(tmp_path, remote_exec=0, remote_temp=96.0)
                conn = get_connection(db_path, read_only=False)
                try:
                    d1 = claim_compute_job(conn, job_id="d1", title="Remote run 1", target="remote_cpu", cores=10, lan_compute_dir=lc_dir)
                    self.assertTrue(d1["ok"])
                    self.assertTrue(any("95" in w for w in d1["warnings"]))

                    d2 = claim_compute_job(conn, job_id="d2", title="Remote run 2", target="remote_cpu", cores=4, lan_compute_dir=lc_dir)
                    self.assertTrue(d2["ok"])
                    self.assertTrue(any("12" in w for w in d2["warnings"]))

                    d3 = claim_compute_job(conn, job_id="d3", title="Remote overflow", target="remote_cpu", cores=4, lan_compute_dir=lc_dir)
                    self.assertFalse(d3["ok"])
                    self.assertTrue(d3["conflict"])

                    h1 = claim_compute_job(
                        conn,
                        job_id="hpc_cpu4_a",
                        title="HPC cpu4 A",
                        target="hpc_cluster",
                        hpc_partition="parallel_pub_4core_3h",
                        cores=4,
                        hpc_quota_mb=6000,
                        lan_compute_dir=lc_dir,
                    )
                    self.assertTrue(h1["ok"])
                    self.assertEqual(h1["isolated_workdir"], f"{_MOCK_HPC_BASE_DIR}/hpc_cpu4_a/")

                    h2 = claim_compute_job(
                        conn,
                        job_id="hpc_cpu4_b",
                        title="HPC cpu4 B",
                        target="hpc_cluster",
                        hpc_partition="parallel_pub_4core_3h",
                        cores=4,
                        hpc_quota_mb=500,
                        lan_compute_dir=lc_dir,
                    )
                    self.assertFalse(h2["ok"])
                    self.assertTrue(h2["conflict"])

                    h3 = claim_compute_job(
                        conn,
                        job_id="hpc_debug_quota_over",
                        title="HPC debug quota overflow",
                        target="hpc_cluster",
                        hpc_partition="debug",
                        cores=76,
                        hpc_quota_mb=5000,
                        lan_compute_dir=lc_dir,
                    )
                    self.assertFalse(h3["ok"])
                    self.assertTrue(h3["conflict"])
                    self.assertTrue(any(c["resource_key"] == "hpc_quota_mb" for c in h3["conflicts"]))
                finally:
                    conn.close()

    def test_stale_lease_auto_reaping_ttl_and_dead_pid(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_reap.db")
                lc_dir = _write_fake_lan_compute(tmp_path)
                conn = get_connection(db_path, read_only=False)
                try:
                    c1 = claim_compute_job(conn, job_id="ttl_job", title="Expiring P0", target="desktop_cpu", p_cores=["P0"], lan_compute_dir=lc_dir)
                    self.assertTrue(c1["ok"])
                    past_iso = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    conn.execute("UPDATE compute_leases SET expires_at = ? WHERE job_id = 'ttl_job';", (past_iso,))
                    conn.execute("UPDATE compute_jobs SET expires_at = ? WHERE job_id = 'ttl_job';", (past_iso,))
                    conn.commit()

                    st = get_broker_state(conn, lan_compute_dir=lc_dir)
                    self.assertIn("P0", st["resource_pools"]["desktop_cpu"]["free_core_ids"])

                    proc = subprocess.Popen([sys.executable, "-c", "pass"])
                    proc.wait(timeout=10)
                    dead_pid = proc.pid

                    c2 = claim_compute_job(
                        conn,
                        job_id="dead_pid_gpu",
                        title="Dead PID GPU",
                        target="desktop_gpu",
                        pid=dead_pid,
                        lan_compute_dir=lc_dir,
                    )
                    self.assertTrue(c2["ok"])
                    st2 = get_broker_state(conn, lan_compute_dir=lc_dir)
                    self.assertEqual(st2["resource_pools"]["desktop_gpu"]["status"], "free")
                finally:
                    conn.close()

    def test_recommender_all_6_workloads(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_rec.db")
                lc_dir = _write_fake_lan_compute(tmp_path)
                conn = get_connection(db_path, read_only=False)
                try:
                    r_batch = recommend_compute_target(conn, workload_type="batch_short_sweep", parallel_tasks=76, lan_compute_dir=lc_dir)
                    self.assertEqual(r_batch["primary"]["target"], "hpc_cluster")
                    self.assertEqual(r_batch["primary"]["hpc_partition"], "debug")
                    self.assertEqual(r_batch["primary"]["suggested_cores"], 76)

                    r_mt = recommend_compute_target(conn, workload_type="multithreaded_short", parallel_tasks=80, lan_compute_dir=lc_dir)
                    self.assertEqual(r_mt["primary"]["target"], "hpc_cluster")
                    self.assertEqual(r_mt["primary"]["hpc_partition"], "debug")
                    self.assertTrue(16 <= r_mt["primary"]["suggested_cores"] <= 40)

                    r_m13 = recommend_compute_target(conn, workload_type="medium_1_3h", estimated_hours=2.5, lan_compute_dir=lc_dir)
                    self.assertEqual(r_m13["primary"]["hpc_partition"], "parallel_pub_4core_3h")

                    r_m36 = recommend_compute_target(conn, workload_type="medium_3_6h", estimated_hours=5.0, lan_compute_dir=lc_dir)
                    self.assertEqual(r_m36["primary"]["hpc_partition"], "teaching")

                    r_long = recommend_compute_target(conn, workload_type="long_single_thread", estimated_hours=48.0, lan_compute_dir=lc_dir)
                    self.assertEqual(r_long["primary"]["target"], "desktop_cpu")
                    self.assertTrue(set(r_long["primary"]["suggested_p_cores"]).issubset({"P0", "P2", "P3", "P6", "P7"}))

                    r_gpu = recommend_compute_target(conn, workload_type="gpu_mlip", needs_gpu=True, lan_compute_dir=lc_dir)
                    self.assertEqual(r_gpu["primary"]["target"], "desktop_gpu")
                    self.assertTrue(r_gpu["primary"]["available_now"])
                finally:
                    conn.close()

    def test_zero_token_blocking_watchdog_wakeups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_watch.db")
                lc_dir = _write_fake_lan_compute(tmp_path)
                pf = tmp_path / "job_progress.json"

                conn = get_connection(db_path, read_only=False)
                try:
                    res = claim_compute_job(
                        conn,
                        job_id="watch_test_job",
                        title="Watchdog Test GPU Job",
                        target="desktop_gpu",
                        budget_hours=4.0,
                        max_eta_multiplier=2.0,
                        progress_file=str(pf),
                        lan_compute_dir=lc_dir,
                    )
                    self.assertTrue(res["ok"])
                finally:
                    conn.close()

                pf.write_text(json.dumps({"status": "running", "pctEst": 12.5, "etaHours": 25.0, "task": "slow_seed_0"}), encoding="utf-8")
                t0 = time.monotonic()
                w1 = watch_compute_job(db_path, "watch_test_job", budget_hours=4.0, max_eta_multiplier=2.0, progress_file=str(pf), poll_s=0.2, timeout_s=5.0, lan_compute_dir=lc_dir)
                self.assertLess(time.monotonic() - t0, 2.0)
                self.assertTrue(w1["ok"])
                self.assertEqual(w1["wakeup"], "eta_overrun")
                self.assertEqual(w1["eta_hours"], 25.0)
                self.assertEqual(w1["threshold_hours"], 8.0)

                pf.write_text(json.dumps({"status": "completed", "pctEst": 100.0, "etaHours": 0.0}), encoding="utf-8")
                t1 = time.monotonic()
                w2 = watch_compute_job(db_path, "watch_test_job", budget_hours=4.0, max_eta_multiplier=2.0, progress_file=str(pf), poll_s=0.2, timeout_s=5.0, lan_compute_dir=lc_dir)
                self.assertLess(time.monotonic() - t1, 2.0)
                self.assertTrue(w2["ok"])
                self.assertEqual(w2["wakeup"], "completed")

                pf.write_text(json.dumps({"status": "failed", "error": "CUDA OOM"}), encoding="utf-8")
                w3 = watch_compute_job(db_path, "watch_test_job", progress_file=str(pf), poll_s=0.2, timeout_s=5.0, lan_compute_dir=lc_dir)
                self.assertEqual(w3["wakeup"], "error")
                self.assertIn("CUDA OOM", w3.get("error", ""))

                # UTF-8 BOM (Windows PowerShell 5.1 Set-Content/Out-File -Encoding UTF8) progress JSON
                pf_bom = tmp_path / "job_progress_bom.json"
                pf_bom.write_text(
                    json.dumps({"status": "running", "pctEst": 18.0, "etaHours": 25.0, "task": "ps51_bom_case"}),
                    encoding="utf-8-sig",
                )
                self.assertTrue(pf_bom.read_bytes().startswith(b"\xef\xbb\xbf"))
                t_bom1 = time.monotonic()
                wb1 = watch_compute_job(
                    db_path,
                    "watch_test_job",
                    budget_hours=4.0,
                    max_eta_multiplier=2.0,
                    progress_file=str(pf_bom),
                    poll_s=0.2,
                    timeout_s=5.0,
                    lan_compute_dir=lc_dir,
                )
                self.assertLess(time.monotonic() - t_bom1, 2.0)
                self.assertEqual(wb1["wakeup"], "eta_overrun")
                self.assertEqual(wb1["eta_hours"], 25.0)
                self.assertEqual(wb1["pct"], 18.0)

                pf_bom.write_text(
                    json.dumps({"status": "completed", "pctEst": 100.0, "etaHours": 0.0}),
                    encoding="utf-8-sig",
                )
                t_bom2 = time.monotonic()
                wb2 = watch_compute_job(
                    db_path,
                    "watch_test_job",
                    budget_hours=4.0,
                    max_eta_multiplier=2.0,
                    progress_file=str(pf_bom),
                    poll_s=0.2,
                    timeout_s=5.0,
                    lan_compute_dir=lc_dir,
                )
                self.assertLess(time.monotonic() - t_bom2, 2.0)
                self.assertEqual(wb2["wakeup"], "completed")

    def test_rest_api_and_retired_exchanges_endpoints(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_api.db")
                app = create_app(db_path=db_path, enable_watcher=False)
                with TestClient(app) as client:
                    self.assertEqual(client.get("/api/apps/exchanges").status_code, 404)
                    self.assertEqual(client.post("/api/apps/exchanges/dispatch", json={"prompt": "x"}).status_code, 404)
                    self.assertEqual(client.post("/api/apps/exchanges/ex-1/abort").status_code, 404)

                    ov = client.get("/api/apps/overview")
                    self.assertEqual(ov.status_code, 200)
                    ov_data = ov.json()
                    self.assertNotIn("exchanges", ov_data)
                    self.assertNotIn("bridge", ov_data)
                    self.assertIn("resource_pools", ov_data["compute"])
                    self.assertIn("jobs", ov_data["compute"])
                    self.assertIn("active_leases", ov_data["compute"])

                    co = client.get("/api/compute/overview")
                    self.assertEqual(co.status_code, 200)
                    self.assertEqual(set(co.json()["resource_pools"].keys()), {"desktop_cpu", "desktop_gpu", "remote_cpu", "hpc_cluster"})

                    rec = client.post("/api/compute/recommend", json={"workload_type": "gpu_mlip", "needs_gpu": True})
                    self.assertEqual(rec.status_code, 200)
                    self.assertEqual(rec.json()["primary"]["target"], "desktop_gpu")

                    c1 = client.post(
                        "/api/compute/jobs",
                        json={"job_id": "api_gpu_1", "title": "API GPU 1", "target": "desktop_gpu", "budget_hours": 2.0},
                    )
                    self.assertEqual(c1.status_code, 200)
                    self.assertTrue(c1.json()["ok"])

                    c2 = client.post(
                        "/api/compute/jobs",
                        json={"job_id": "api_gpu_2", "title": "API GPU 2", "target": "desktop_gpu"},
                    )
                    self.assertEqual(c2.status_code, 409)
                    c2_body = c2.json()
                    self.assertFalse(c2_body["ok"])
                    self.assertTrue(c2_body["conflict"])
                    self.assertEqual(c2_body["conflicts"][0]["owner_job_id"], "api_gpu_1")

                    up = client.patch("/api/compute/jobs/api_gpu_1", json={"pct": 55.5, "eta_hours": 0.9, "heartbeat": True})
                    self.assertEqual(up.status_code, 200)
                    self.assertEqual(up.json()["job"]["pct"], 55.5)

                    rel = client.post("/api/compute/jobs/api_gpu_1/release", json={"status": "completed"})
                    self.assertEqual(rel.status_code, 200)
                    self.assertEqual(rel.json()["released_leases"], 1)

                for t in threading.enumerate():
                    if t.name == "atlas-search-preload" and t.is_alive():
                        t.join(timeout=10.0)

    def test_cli_compute_subcommand(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            with _isolated_compute_home(tmp_path):
                db_path = init_db(tmp_path / "atlas_cli.db")
                pf = tmp_path / "cli_prog.json"

                def _run_cli(argv: list[str]) -> tuple[int, dict[str, Any]]:
                    buf = io.StringIO()
                    with redirect_stdout(buf):
                        rc = cli_main(argv)
                    return rc, json.loads(buf.getvalue())

                rc, out = _run_cli(["--db", str(db_path), "compute", "status"])
                self.assertEqual(rc, 0)
                self.assertIn("resource_pools", out)

                rc, out = _run_cli(["--db", str(db_path), "compute", "recommend", "--type", "batch_short_sweep", "--tasks", "76"])
                self.assertEqual(rc, 0)
                self.assertEqual(out["primary"]["hpc_partition"], "debug")

                rc, out = _run_cli(
                    [
                        "--db",
                        str(db_path),
                        "compute",
                        "claim",
                        "--job-id",
                        "cli_gpu_a",
                        "--title",
                        "CLI GPU A",
                        "--target",
                        "desktop_gpu",
                        "--budget-hours",
                        "4",
                        "--progress-file",
                        str(pf),
                    ]
                )
                self.assertEqual(rc, 0)
                self.assertTrue(out["ok"])

                rc, out = _run_cli(
                    [
                        "--db",
                        str(db_path),
                        "compute",
                        "claim",
                        "--job-id",
                        "cli_gpu_b",
                        "--title",
                        "CLI GPU B",
                        "--target",
                        "desktop_gpu",
                    ]
                )
                self.assertEqual(rc, 2)
                self.assertFalse(out["ok"])
                self.assertTrue(out["conflict"])

                pf.write_text(json.dumps({"etaHours": 25.0, "pctEst": 5.0}), encoding="utf-8")
                rc, out = _run_cli(
                    [
                        "--db",
                        str(db_path),
                        "compute",
                        "watch",
                        "cli_gpu_a",
                        "--budget-hours",
                        "4",
                        "--max-eta-multiplier",
                        "2",
                        "--progress-file",
                        str(pf),
                        "--poll",
                        "0.2",
                        "--timeout",
                        "5",
                    ]
                )
                self.assertEqual(rc, 0)
                self.assertEqual(out["wakeup"], "eta_overrun")


if __name__ == "__main__":
    unittest.main()
