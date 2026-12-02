import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from memory_pressure import summarize

US = 1_000_000


def frames(client, start_s, end_s, t0, track="video"):
    """Fresh 30 fps pictures received 20 ms after publication."""
    out, seq = [], int(start_s * 30)
    while seq / 30 < end_s:
        sent = t0 + round(seq / 30 * US)
        out.append({"type": "object", "client": client, "track": track, "seq": seq, "bytes": 16666,
                    "media_bytes": 900, "sent_unix_us": sent, "received_unix_us": sent + 20_000,
                    "latency_ms": 20.0})
        seq += 1
    return out


def write_jsonl(path, records, truncate=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(r) + "\n" for r in records)
    if truncate:
        text += '{"type": "object", "client": 1, "se'  # writer killed mid-line
    path.write_text(text)


class MemoryPressureAnalysisTests(unittest.TestCase):
    def test_out_of_memory_relay_counts_silence_against_viewers(self):
        t0 = 1_700_000_000 * US
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            config = {"clients": 2, "stall_clients": 1, "duration": 20, "stall_after": 3,
                      "stall_for": 10, "stall_stagger": 5, "bitrate": 4_000_000, "fps": 30,
                      "frame_subgroups": True, "tracks": 1}
            write_jsonl(run / "relay/metadata.json", [])
            (run / "relay/metadata.json").write_text(json.dumps(
                {"configuration": config, "relay_policy_flags": []}))
            write_jsonl(run / "relay/process.jsonl", [
                {"timestamp_unix_us": t0 + s * US, "rss_bytes": (20 + 100 * s) * 2**20} for s in range(10)])
            write_jsonl(run / "relay/metrics.jsonl", [{"time_unix": t0 / US + 1, "prometheus": "x 1\n"}])
            write_jsonl(run / "relay/memory.jsonl", [
                {"timestamp_unix_us": t0 + 9 * US, "rss_bytes": 920 * 2**20,
                 "cgroup": {"limit_bytes": 2**30, "peak_bytes": 2**30, "events": {"oom_kill": 1}}}])
            write_jsonl(run / "relay/worker.jsonl", [{"event": "child_exit", "returncode": -9}])
            (run / "relay.failed.json").write_text(json.dumps({"error": "relay exited early: -9"}))
            healthy = {"client": 0, "role": "subscriber", "cohort": "healthy", "duration": 20}
            write_jsonl(run / "subscribers-0/stdout.jsonl",
                        [{**healthy, "type": "ready", "timestamp_unix_us": t0}] + frames(0, 0, 10, t0))
            stalled = {"client": 1, "role": "subscriber", "cohort": "stalled", "duration": 20}
            write_jsonl(run / "subscribers-1/stdout.jsonl",
                        [{**stalled, "type": "ready", "timestamp_unix_us": t0 + 5 * US},
                         {"type": "stall_begin", "client": 1, "timestamp_unix_us": t0 + 8 * US}]
                        + frames(1, 5, 8, t0), truncate=True)
            summary = summarize(run)
        self.assertEqual(summary["relay"], "stock")
        self.assertIn("relay exited early: -9", summary["failure"])
        self.assertEqual(summary["relay_exit"], -9)
        self.assertEqual((summary["memory_limit_mib"], summary["oom_kills"]), (1024, 1))
        self.assertAlmostEqual(summary["peak_rss_mib"], 920)
        # The healthy viewer's planned window runs to 20 s, so 10 s of silence counts.
        self.assertGreater(summary["healthy_max_gap_ms"], 9_900)
        self.assertLess(summary["healthy_min_fresh_fps"], 16)
        self.assertEqual(summary["stalled_recovered"], 0)
        # 128 pictures of 16,666 bytes per stalled subscription.
        self.assertAlmostEqual(summary["stock_pinned_payload_bound_mib"], 128 * 16666 / 2**20)



class DockerLauncherTests(unittest.TestCase):
    def test_limits_parse_and_workload_matches_the_pace_submission(self):
        from docker_memory_run import parse_limit, workload
        self.assertEqual(parse_limit("2G"), 2 * 2**30)
        self.assertEqual(parse_limit("512M"), 512 * 2**20)
        self.assertEqual(parse_limit("max"), "max")
        for bad in ("0G", "-1M"):
            with self.assertRaises(ValueError):
                parse_limit(bad)
        # submit_memory_pair.sh: stall_for = stagger*(stalled-1)+15, duration = 3+stall_for+resume
        w = workload(64, 8, 16, 5, 15)
        self.assertEqual((w["MOQT_CLIENTS"], w["MOQT_STALL_FOR"], w["MOQT_DURATION"]), (72, 330, 348))
        self.assertEqual(w["MOQT_EXTRA_TRACK_CLIENTS"], w["MOQT_STALL_CLIENTS"])


class MultihostAndArchiveTests(unittest.TestCase):
    def test_only_the_relay_container_is_memory_limited(self):
        import argparse
        from multihost_memory_run import docker_command
        for mode in ("ssh", "docker-network"):
            args = argparse.Namespace(mode=mode, remote_repo="/home/ubuntu/repo", shared="/mnt/moqt", user="1000:1000",
                                      network="moqt-net", image="moqt-memory")
            relay = docker_command(args, 0, "relay-host", "c0", {"MOQT_CLIENTS": "72"}, 2 * 2**30)
            viewer = docker_command(args, 2, "gen-a", "c2", {"MOQT_CLIENTS": "72"}, 2 * 2**30)
            self.assertEqual(relay[relay.index("--memory") + 1], str(2 * 2**30))
            self.assertEqual(relay[relay.index("--memory-swap") + 1], str(2 * 2**30), "the relay must not swap")
            self.assertNotIn("--memory", viewer)
            self.assertIn("SLURM_PROCID=2", viewer)
            self.assertEqual(viewer[-3:], ["moqt-memory", "python3", "scripts/ice_worker.py"])
            unlimited = docker_command(args, 0, "relay-host", "c0", {}, "max")
            self.assertNotIn("--memory", unlimited)
        ssh = argparse.Namespace(mode="ssh", remote_repo="/r", shared="/s", user=None, network="n", image="i")
        command = docker_command(ssh, 0, "h", "c", {}, "max")
        self.assertEqual(command[command.index("--network") + 1], "host")

    def test_worker_runs_are_archived_without_private_keys(self):
        import gzip
        from archive_results import archive_worker_run, is_worker_layout
        with tempfile.TemporaryDirectory() as tmp:
            run, dest = Path(tmp, "run"), Path(tmp, "out")
            (run / "certs").mkdir(parents=True)
            (run / "certs/key.pem").write_text("PRIVATE")
            (run / "relay").mkdir()
            (run / "relay/metadata.json").write_text("{}")
            (run / "relay/memory.jsonl").write_text('{"rss_bytes": 1}\n')
            (run / "launcher.json").write_text("{}")
            (run / "rank-0.log").write_text("log")
            dest.mkdir()
            self.assertTrue(is_worker_layout(run))
            archive_worker_run(run, dest)
            files = sorted(str(f.relative_to(dest)) for f in dest.rglob("*") if f.is_file())
            self.assertEqual(files, ["launcher.json", "rank-0.log.gz", "relay/memory.jsonl.gz", "relay/metadata.json"])
            self.assertFalse(any("key" in f or "cert" in f for f in files))
            self.assertEqual(gzip.open(dest / "relay/memory.jsonl.gz", "rt").read(), '{"rss_bytes": 1}\n')


if __name__ == "__main__":
    unittest.main()
