# EC2 handoff: run the out-of-memory comparison on separate machines

The Docker experiment ([results](memory-experiment-writeup.md), [guide](relay-out-of-memory.md)) showed the stock relay being killed at a 2 GiB limit while ours held about 80 MiB. Every role shared one Mac there. This handoff repeats the same comparison with the relay, publisher and two viewer generators on **four EC2 instances**. That separates the relay's CPU from load generation, puts real network hops between viewers and relay, and lets us report cross-host frame freshness because Amazon's time service keeps clocks within a millisecond or less.

**What is tested and what is not.** `scripts/multihost_memory_run.py` was validated locally in `--mode docker-network`: four separate containers, the relay container limited to 128 MiB, stock killed and ours completing. The **`--mode ssh` transport, NFS sharing and every AWS command below have not been run yet.** They follow standard AWS and Ubuntu usage. Expect to adjust a detail or two, and keep every failed attempt's output.

**Cost and safety.** Four Graviton instances for about 3 hours cost roughly $3–6 on demand (two `c7g.2xlarge` viewer generators, a `c7g.2xlarge` relay host and a `c7g.large` publisher; traffic within one availability zone is free). Everything is tagged `project=moqt-memory`. Each instance schedules its own shutdown after 6 hours and is launched to terminate on shutdown, so a forgotten run cannot keep billing. Step 9 deletes everything.

## 0. What you need

- AWS CLI v2 with credentials for the account, and permission to manage EC2 in one region (the examples use `us-east-2`).
- An on-demand vCPU quota of at least 26 for standard instances (`aws service-quotas get-service-quota --service-code ec2 --quota-code L-1216C47A`). If it is lower, use `c7g.xlarge` for the viewer generators.
- This repository on branch `rudra/memory-pressure` (or `codex/local-testbed` once PR #2 is merged).

## 1. Network, key and placement (from your laptop)

```bash
export AWS_REGION=us-east-2
aws ec2 create-key-pair --key-name moqt-memory --key-type ed25519 \
  --query KeyMaterial --output text > ~/.ssh/moqt-memory.pem && chmod 600 ~/.ssh/moqt-memory.pem
VPC=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
SG=$(aws ec2 create-security-group --group-name moqt-memory --description "moqt memory experiment" \
  --vpc-id "$VPC" --query GroupId --output text)
MYIP=$(curl -s https://checkip.amazonaws.com)
aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol tcp --port 22 --cidr "$MYIP/32"
aws ec2 authorize-security-group-ingress --group-id "$SG" --protocol -1 --source-group "$SG"  # QUIC, NFS, SSH between hosts
aws ec2 create-placement-group --group-name moqt-memory --strategy cluster
AMI=$(aws ssm get-parameter --name /aws/service/canonical/ubuntu/server/24.04/stable/current/arm64/hvm/ebs-gp3/ami-id \
  --query Parameter.Value --output text)
```

## 2. Launch four instances

`user-data.sh` prepares every host: Docker, NFS, Amazon Time Sync, and the 6-hour safety shutdown.

```bash
cat > user-data.sh <<'EOF'
#!/bin/bash
set -eux
apt-get update
apt-get install -y docker.io nfs-kernel-server nfs-common chrony git python3 openssl
usermod -aG docker ubuntu
# Amazon Time Sync Service: link-local and accurate to well under a millisecond.
sed -i '1i server 169.254.169.123 prefer iburst minpoll 4 maxpoll 4' /etc/chrony/chrony.conf
systemctl restart chrony
mkdir -p /mnt/moqt && chown ubuntu:ubuntu /mnt/moqt
shutdown -h +360   # safety net: terminate after 6 hours no matter what
EOF
launch() {  # name type
  aws ec2 run-instances --image-id "$AMI" --instance-type "$2" --key-name moqt-memory \
    --security-group-ids "$SG" --placement GroupName=moqt-memory \
    --instance-initiated-shutdown-behavior terminate --user-data file://user-data.sh \
    --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=40,VolumeType=gp3}' \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=moqt-$1},{Key=project,Value=moqt-memory}]" \
    --query 'Instances[0].InstanceId' --output text
}
RELAY=$(launch relay c7g.2xlarge); PUB=$(launch publisher c7g.large)
GENA=$(launch generator-a c7g.2xlarge); GENB=$(launch generator-b c7g.2xlarge)
aws ec2 wait instance-status-ok --instance-ids $RELAY $PUB $GENA $GENB
aws ec2 describe-instances --instance-ids $RELAY $PUB $GENA $GENB \
  --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,PrivateDnsName,PublicIpAddress]' --output table
```

Write down each host's private DNS name; the experiment uses those (in the order relay, publisher, generator A, generator B). Add the key to your agent so the relay host can reach the others: `ssh-add ~/.ssh/moqt-memory.pem`.

## 3. Prepare the relay host: code, image and shared directory

```bash
ssh -A ubuntu@RELAY_PUBLIC_IP
git clone --branch rudra/memory-pressure https://github.com/kaustubhbhal/moqt-relay-fairness.git
cd moqt-relay-fairness && git submodule update --init --recursive
docker build -f docker/Dockerfile -t moqt-memory .        # ~15 min; builds stock, 0006 and the client
echo "/mnt/moqt $(ip -4 route | awk '/proto kernel/ {print $1; exit}')(rw,sync,no_subtree_check,all_squash,anonuid=1000,anongid=1000)" \
  | sudo tee /etc/exports && sudo exportfs -ra
```

## 4. Prepare the other three hosts (still on the relay host)

```bash
RELAY_DNS=$(hostname -f)
for host in PUBLISHER_DNS GENA_DNS GENB_DNS; do
  ssh -o StrictHostKeyChecking=accept-new ubuntu@$host "
    git clone --branch rudra/memory-pressure https://github.com/kaustubhbhal/moqt-relay-fairness.git &&
    sudo mount -t nfs $RELAY_DNS:/mnt/moqt /mnt/moqt"
  docker save moqt-memory | ssh ubuntu@$host docker load
done
ssh-keyscan -H $(hostname -f) >> ~/.ssh/known_hosts   # the launcher also SSHes to this host
```

Check each host: `ls /mnt/moqt` works, `docker image ls moqt-memory` shows the image, and `chronyc tracking` reports `169.254.169.123` with a system-time offset of a few microseconds.

## 5. Smoke and forced out-of-memory check (2 minutes)

Run on the relay host from `~/moqt-relay-fairness`. `H` lists the four private DNS names in role order.

```bash
H="RELAY_DNS PUBLISHER_DNS GENA_DNS GENB_DNS"
common="--mode ssh --hosts $H --shared /mnt/moqt --ssh-user ubuntu --user 1000:1000 --remote-repo /home/ubuntu/moqt-relay-fairness"
for relay in stock ours; do
  python3 scripts/multihost_memory_run.py $common --relay $relay --relay-memory 128M --label check \
    --stalled 6 --healthy 2 --tracks 16 --stagger 5 --resume 5
done
```

Expected: stock's relay container is OOM-killed (`relay_container_oom_killed: true`, worker exit codes `[1, 1, 1, 1]`); ours finishes with `[0, 0, 0, 0]`.

## 6. Calibration, then three comparisons under 2 GiB (about 75 minutes)

```bash
for relay in stock ours; do
  python3 scripts/multihost_memory_run.py $common --relay $relay --relay-memory max --label calib-r1
done
for r in 1 2 3; do
  order="stock ours"; [ "$r" = 2 ] && order="ours stock"   # alternate which relay goes first
  for relay in $order; do
    python3 scripts/multihost_memory_run.py $common --relay $relay --relay-memory 2G --label oom-r$r
  done
done
```

Run them inside `tmux` so a dropped SSH session does not stop them. Check the calibration before the comparisons: stock should peak near 2.8 GiB (Docker measured 2,849 MiB) and ours near 80 MiB. If stock peaks below about 2.5 GiB on EC2, lower the limit so it still sits partway through the join schedule.

## 7. Analyze

```bash
python3 scripts/memory_pressure.py /mnt/moqt/oom-r1-* --clocks-verified --save
```

Use `--clocks-verified` only after confirming the `clock_before`/`clock_after` offsets saved in each run's `launcher.json` are below about 1 ms. Expected from Docker: stock killed in every run once roughly 46 viewers have stalled, healthy viewers losing all video for the rest of the run, ours completing at about 80 MiB with every stalled viewer recovered.

## 8. Bring the results home and archive them

```bash
# on your laptop, in the repository
rsync -a --exclude certs ubuntu@RELAY_PUBLIC_IP:/mnt/moqt/ results/ec2/
python3 - <<'PY'
import json, pathlib
root = pathlib.Path("results/ec2")
runs = sorted(p.name for p in root.iterdir() if (p / "relay").is_dir())
(root / "schedule.json").write_text(json.dumps({"note": "EC2, four c7g instances, one role each", "runs": [{"directory": r} for r in runs]}, indent=2))
PY
python3 scripts/archive_results.py results/ec2 --out results/memory/EC2-DATE --include-failed
.local/venv-report/bin/python scripts/plot_memory_pressure.py results/memory/EC2-DATE/oom-r1-stock-* results/memory/EC2-DATE/oom-r1-ours-* \
  --clocks-verified --labels "stock relay" "our relay (0006)" --out docs/figures/relay-out-of-memory-ec2.png \
  --title "Relay limited to 2 GiB on its own EC2 host: 64 viewers × 16 tracks stop reading 5 s apart"
```

Add an EC2 row group to `scripts/summarize_memory_results.py`'s `EXPERIMENTS` if you want the runs in `all-runs.csv`.

## 9. Tear everything down

```bash
IDS=$(aws ec2 describe-instances --filters Name=tag:project,Values=moqt-memory Name=instance-state-name,Values=pending,running,stopping,stopped \
  --query 'Reservations[].Instances[].InstanceId' --output text)
[ -n "$IDS" ] && aws ec2 terminate-instances --instance-ids $IDS && aws ec2 wait instance-terminated --instance-ids $IDS
aws ec2 delete-security-group --group-id "$SG"
aws ec2 delete-placement-group --group-name moqt-memory
aws ec2 delete-key-pair --key-name moqt-memory && rm ~/.ssh/moqt-memory.pem
aws ec2 describe-instances --filters Name=tag:project,Values=moqt-memory \
  --query 'Reservations[].Instances[].[InstanceId,State.Name]' --output table   # all terminated
```

## Option: let the machine's own RAM be the limit

For a literal "the server ran out of RAM" result, run the relay host on a small instance and pass `--relay-memory max`. Two GiB-class instances such as `c7g.medium` (1 vCPU, 2 GiB) leave roughly 1.6 GiB after the OS, so stock should die at about 36 stalled viewers on this workload. The kernel's OOM killer picks the largest process, normally the relay. This is less controlled than a cgroup limit (OS overhead varies and the relay shares its one vCPU with the worker), so report the instance's free memory before the run.

## Troubleshooting

- **`ssh: Permission denied` from the launcher:** connect to the relay host with `ssh -A` and `ssh-add` the key first; the launcher uses `BatchMode`, so it never prompts.
- **Workers time out waiting for `relay.ready`:** the generators cannot reach the relay's private DNS name on UDP 4443. Check the security group's self-referencing rule.
- **`Permission denied` under `/mnt/moqt`:** the NFS export must use `all_squash,anonuid=1000,anongid=1000`, and the launcher must pass `--user 1000:1000`.
- **`docker: permission denied` over SSH:** the `docker` group change in user data applies to new logins; reconnect, or run `sudo usermod -aG docker ubuntu` and reconnect.
