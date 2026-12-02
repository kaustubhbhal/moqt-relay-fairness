import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ice_worker import binary_configuration, cgroup_memory, experiment_options
from analyze_ice_isolation import merge_generators, summarize_distributed


def client_records(client, latency=-100):
    common = {"client": client, "role": "subscriber", "cohort": "healthy", "connection_id": 100 + client,
              "subscription_id": 0}
    return [{**common, "type": "ready", "timestamp_unix_us": 1_000_000},
            {**common, "type": "complete", "timestamp_unix_us": 11_000_000},
            {"type": "object", "client": client, "seq": 0, "bytes": 1000,
             "received_unix_us": 5_000_000, "latency_ms": latency}]


class IceIsolationTests(unittest.TestCase):
    def test_defaults_preserve_stock_policy_and_single_track(self):
        options, flags = experiment_options({}, 4)
        self.assertEqual(flags, [])
        self.assertEqual(options["tracks"], 1)
        self.assertFalse(options["allow_policy_termination"])

    def test_policy_and_multitrack_flags_are_validated(self):
        env = {"MOQT_APPLICATION_MBPS": "12", "MOQT_SCHEDULER": "drr",
               "MOQT_SESSION_BUFFER_BYTES": "2097152", "MOQT_MAX_GROUP_BYTES": "524288",
               "MOQT_TRACKS": "4", "MOQT_EXTRA_TRACK_CLIENTS": "1",
               "MOQT_TRACK_PRIORITIES": "0,128,128,128", "MOQT_ALLOW_POLICY_TERMINATION": "1"}
        options, flags = experiment_options(env, 4)
        self.assertEqual(flags[flags.index("--scheduler") + 1], "drr")
        self.assertEqual(options["track_priorities"], [0, 128, 128, 128])
        for bad in [{"MOQT_APPLICATION_MBPS": "nan"}, {"MOQT_SCHEDULER": "drr"},
                    {"MOQT_GLOBAL_RESERVATION": "unknown"}, {"MOQT_GLOBAL_RESERVATION": "object"},
                    {"MOQT_SESSION_BUFFER_BYTES": "10"}, {"MOQT_TRACKS": "0"},
                    {"MOQT_TRACKS": "2", "MOQT_TRACK_BITRATES": "4000000"},
                    {"MOQT_ALLOW_POLICY_TERMINATION": "yes"}]:
            with self.assertRaises(ValueError):
                experiment_options(bad, 4)

    def test_binary_manifest_rejects_either_mismatched_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            relay, load, manifest = root / "relay", root / "load", root / "build.json"
            relay.write_bytes(b"relay")
            load.write_bytes(b"load")
            relay.chmod(0o700)
            load.chmod(0o700)
            data = {"binary_sha256": hashlib.sha256(b"relay").hexdigest(),
                    "client_binary_sha256": hashlib.sha256(b"load").hexdigest()}
            manifest.write_text(json.dumps(data))
            env = {"MOQT_RELAY_BINARY": str(relay), "MOQT_LOAD_BINARY": str(load), "MOQT_BUILD_MANIFEST": str(manifest)}
            self.assertEqual(binary_configuration(root, env)["binary_sha256"]["relay"], data["binary_sha256"])
            load.write_bytes(b"changed load")
            with self.assertRaisesRegex(ValueError, "load binary"):
                binary_configuration(root, env)
            load.write_bytes(b"load")
            relay.write_bytes(b"changed relay")
            with self.assertRaisesRegex(ValueError, "relay binary"):
                binary_configuration(root, env)

    def test_cgroup_v2_reports_tightest_ancestor_limit_oom_and_pressure(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, root = Path(tmp, "proc"), Path(tmp, "sys")
            (proc / "123").mkdir(parents=True)
            (proc / "123/cgroup").write_text("0::/job_1/step_0/task_0\n")
            task = root / "job_1/step_0/task_0"
            task.mkdir(parents=True)
            (root / "job_1/memory.max").write_text("2147483648\n")
            (root / "job_1/memory.events").write_text("low 0\nhigh 0\nmax 9\noom 1\noom_kill 1\n")
            (root / "job_1/step_0/memory.max").write_text("max\n")
            (task / "memory.current").write_text("1000\n")
            (task / "memory.peak").write_text("2000\n")
            (task / "memory.events").write_text("oom 0\noom_kill 0\n")
            (task / "memory.pressure").write_text(
                "some avg10=1.50 avg60=0.00 avg300=0.00 total=123\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=7\n")
            (task / "memory.stat").write_text("anon 900\nfile 100\nunused 5\n")
            state = cgroup_memory(123, proc, root)
            self.assertEqual(state["version"], 2)
            self.assertEqual(state["limit_bytes"], 2 * 2**30)
            self.assertEqual(state["limit_path"], str(root / "job_1"))
            self.assertEqual((state["current_bytes"], state["peak_bytes"]), (1000, 2000))
            self.assertEqual(state["limit_events"]["oom_kill"], 1)
            self.assertEqual(state["pressure"]["some"]["total"], 123)
            self.assertEqual(state["stat"], {"anon": 900, "file": 100})

    def test_cgroup_v1_ignores_unlimited_sentinel_and_reads_oom_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, root = Path(tmp, "proc"), Path(tmp, "sys")
            (proc / "7").mkdir(parents=True)
            (proc / "7/cgroup").write_text("11:memory:/slurm/job_2\n0::/\n")
            job = root / "memory/slurm/job_2"
            job.mkdir(parents=True)
            (root / "memory/slurm/memory.limit_in_bytes").write_text("9223372036854771712\n")
            (job / "memory.limit_in_bytes").write_text("1073741824\n")
            (job / "memory.usage_in_bytes").write_text("10\n")
            (job / "memory.max_usage_in_bytes").write_text("20\n")
            (job / "memory.oom_control").write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 2\n")
            state = cgroup_memory(7, proc, root)
            self.assertEqual((state["version"], state["limit_bytes"]), (1, 2**30))
            self.assertEqual((state["current_bytes"], state["peak_bytes"]), (10, 20))
            self.assertEqual(state["events"]["oom_kill"], 2)
            self.assertIsNone(cgroup_memory(8, proc, root))

    def test_cgroup_sampling_records_rather_than_raises_on_odd_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, root = Path(tmp, "proc"), Path(tmp, "sys")
            (proc / "5").mkdir(parents=True)
            (proc / "5/cgroup").write_text("0::/job\n")
            (root / "job").mkdir(parents=True)
            (root / "job/memory.pressure").write_text("some avg10\n")
            self.assertIn("error", cgroup_memory(5, proc, root))

    def test_generator_merge_uses_global_client_ids(self):
        records = merge_generators([client_records(0), client_records(1)], 2)
        self.assertEqual(len(records), 6)
        for groups in [[client_records(0), client_records(0)], [client_records(0), client_records(2)]]:
            with self.assertRaises(ValueError):
                merge_generators(groups, 2)

    def test_unverified_clocks_allow_throughput_but_no_latency_claim(self):
        records = merge_generators([client_records(0), client_records(1)], 2)
        summary = summarize_distributed(records, 2, 10, 2, 1)
        self.assertEqual(summary["jain_session_throughput"], 1)
        self.assertGreater(summary["aggregate_throughput_mbps"], 0)
        self.assertIsNone(summary["clients"][0]["p99_latency_ms"])
        self.assertIsNone(summary["clients"][0]["timely_mbps"])
        self.assertEqual(records[2]["latency_ms"], -100, "raw records must not be altered")
        with self.assertRaisesRegex(ValueError, "invalid latency"):
            summarize_distributed(records, 2, 10, 2, 1, True)


if __name__ == "__main__":
    unittest.main()
