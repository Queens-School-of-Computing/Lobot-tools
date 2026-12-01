# Kubernetes Image Management Scripts
![Lobot Cluster Management](https://raw.githubusercontent.com/Queens-School-of-Computing/Lobot/main/assets/images/cleanpullbanner.jpg)
## Overview

Three bash scripts for managing large container images across a Kubernetes cluster
running containerd. Designed for clusters where images are large (10GB+) and
network bandwidth must be carefully managed during image operations.

- **[`image-pull.sh`](https://github.com/Queens-School-of-Computing/Lobot/blob/main/tools/image-pull.sh)** — Pre-pulls images across nodes in controlled batches to avoid saturating the network during helm upgrades
- **[`image-cleanup.sh`](https://github.com/Queens-School-of-Computing/Lobot/blob/main/tools/image-cleanup.sh)** — Removes old image tags from all nodes while protecting images in active use by running pods
- **[`auto-pull-images.sh`](https://github.com/Queens-School-of-Computing/Lobot/blob/main/tools/auto-pull-images.sh)** — Polls DockerHub for digest changes on configured tags and automatically triggers pulls when a new image is available
- **[`prune-untagged-images.sh`](https://github.com/Queens-School-of-Computing/Lobot/blob/main/tools/prune-untagged-images.sh)** — Scans a worker node for untagged (`<none>/<none>`) images, identifies which are safe to remove (not referenced by any container), and optionally removes them; runs automatically after every `auto-pull-images.sh` run

All scripts support `--dry-run` mode for safe pre-flight checks, and send HTML
email notifications on completion via Python smtplib.

All scripts are designed to run from the cluster control plane with `kubectl`
access and write log files automatically alongside their output.

---

## Prerequisites

- `kubectl` configured with cluster access
- Cluster nodes running containerd v2.x with `ctr` at `/usr/bin/ctr`
- Nodes must allow privileged pods with `hostPID: true` in `kube-system`
- `alpine:latest` must be pullable on all nodes (used as the lightweight pod base)
- `nsenter` available in alpine (used to access host containerd from within pods)
- Python 3 on the control plane (used for HTML email notifications via smtplib)

---

## image-pull.sh

### Purpose

Pre-pulls a new image across cluster nodes in controlled batches before a helm
upgrade. Without this, helm upgrades cause all nodes to pull simultaneously,
saturating the network and causing pod scheduling delays.

### Usage

```bash
./image-pull.sh -i <image[:tag]> [-i <image[:tag]> ...] [-b <batch_size>] [-t <timeout>] [-e <exclude>] [-n <node>] [--latest] [--dry-run] [--yes] [--noemail]
```

### Parameters

| Flag | Description | Default |
|------|-------------|---------|
| `-i` | Image name and optional tag to pull (required, repeatable) | — |
| `-b` | Number of nodes pulling simultaneously | `3` |
| `-t` | Timeout in seconds per node | `1200` |
| `-e` | Comma-separated list of nodes to exclude | — |
| `-n` | Target a single specific node only | — |
| `--latest` | Resolve the most recently pushed tag from Docker Hub for each `-i` image | — |
| `--dry-run` | Check image presence per node; report what would be pulled without pulling | — |
| `--yes` | Skip the confirmation prompt before pulling | — |
| `--noemail` | Skip email notification | — |
| `--email` | With `--dry-run`: mail the report (a dry run doesn't mail by default) | — |

> `-n` and `-e` are mutually exclusive.

### Examples

```bash
# Pull the most recently pushed image (auto-resolves tag from Docker Hub)
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest \
  --latest \
  -b 3

# Pull a specific tagged image across all worker nodes in batches of 3
# (control-plane is auto-excluded)
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -b 3

# Pull two images (new + previous) in the same run
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.1cudnn-2.19.0tf-matlab-ollama-claude-qsc-u24.04-20260210 \
  -b 3

# Pull on a single node only
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -n newcluster-gpunode3

# Exclude a specific worker node (e.g. a node under maintenance)
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -b 3 \
  -e lobot-dev.cs.queensu.ca

# Dry-run: resolve latest tag and check which nodes already have it, without pulling
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest \
  --latest \
  -b 3 \
  --dry-run
```

### How It Works

1. If `--latest` is passed, queries the Docker Hub API for the most recently
   pushed tag of each `-i` image and resolves it before any other work begins
2. Resolves the node list, applying exclusions or targeting a single node
3. Runs a pre-flight readiness check — skips NotReady nodes and auto-excludes
   control-plane nodes (see [Node Pre-Flight Checks](#image-pull-preflight) below)
4. Launches a batch of lightweight `alpine:latest` pods simultaneously, each
   pinned to a specific node via `nodeName`
5. Each pod uses `nsenter` to run `ctr images pull` directly against the host
   containerd socket, bypassing the pod image pull mechanism entirely
6. Streams live `ctr` pull progress to the terminal while polling pod status
   silently in the background
7. After each batch completes, moves to the next batch
8. After all batches, retries any failed nodes up to `MAX_RETRIES` times,
   waiting `RETRY_DELAY` seconds between each attempt
9. Writes a clean log file (ANSI codes and `ctr` progress lines stripped)
   alongside the full terminal output

### Node Pre-Flight Checks {#image-pull-preflight}

Before launching any pods, the script checks every node in the target list:

- **NotReady nodes** — nodes that are offline or not yet joined are skipped
  automatically. A `⚠️ NotReady, skipping` line is printed per skipped node
  and the offline count is shown in the summary.
- **Control-plane nodes** — nodes carrying the
  `node-role.kubernetes.io/control-plane` label are auto-excluded by default.
  This prevents scheduling pull pods on the control plane, where user workload
  taints (`NoSchedule`) would cause the pod to be repeatedly killed and
  restarted, breaking pod-name tracking and crashing the script. A
  `⏭️ control-plane, auto-excluded` line is printed per excluded node.
  To explicitly target a control-plane node, use `-n <node>`.

If no Ready worker nodes remain after pre-flight, the script exits immediately.

### Space Reporting

Each node's pod logs a before/after disk snapshot via `nsenter` into the host
filesystem:

```
=== Disk space before pull ===
Filesystem      Size  Used Avail Use% Mounted on
/dev/sda1       916G  412G  457G  48% /var/lib/containerd
412G    /var/lib/containerd
=== Pulling ... ===
[pull progress]
=== Disk space after pull ===
Filesystem      Size  Used Avail Use% Mounted on
/dev/sda1       916G  431G  438G  50% /var/lib/containerd
431G    /var/lib/containerd
```

The `df -h` line shows filesystem size, total used, and available space. The
`du -sh` line shows total space consumed by `/var/lib/containerd` specifically,
making it easy to see how much the pull added.

### Dry-Run Mode

When `--dry-run` is passed, no pods are launched for actual pulling. Instead:

1. A temporary `alpine:latest` pod is launched per node (with `--rm --wait=true`)
2. The pod reports current disk usage via `nsenter` (`df -h` + `du -sh /var/lib/containerd`)
3. The pod checks image presence via `ctr images ls`; results are reported per node:
   - `✅ already present — pull would be skipped`
   - `📥 not present — would pull: <image-ref>  X.X GB compressed (~Y–Z GB on disk est.)`
4. Image size estimates (compressed from Docker Hub + estimated uncompressed range) are
   shown at the top of the dry-run section and annotated on each missing image
5. A summary is printed (and mailed, with `--email`)
6. Log file is written to `logs/pull-dryrun-YYYYMMDD-HHMMSS.log`

Useful for checking which nodes still need an image and whether there is sufficient
disk space before committing to the full pull.

### Confirmation Prompt

Before launching any pods, the script prompts:

```
 Proceed with pull on N node(s)? [y/N]
```

Pass `--yes` to skip the prompt for scripted or automated runs.

### Retry Behavior

Three variables at the top of the script control retry behaviour:

| Variable | Default | Description |
|---|---|---|
| `MAX_RETRIES` | `3` | How many times to retry a failed node before giving up |
| `RETRY_DELAY` | `120` | Seconds to wait between retry attempts |
| `POD_START_TIMEOUT` | `300` | Seconds to wait for the pull pod to reach Running state |

Failed nodes are retried up to `MAX_RETRIES` times. The script waits
`RETRY_DELAY` seconds before each retry pass so the node has time to recover
from transient load (e.g. containerd GC after a large pull). All three
variables can be adjusted at the top of the script without modifying any flags.

### Batch Sizing Guidelines

| Cluster size | Recommended `-b` | Expected time per batch |
|---|---|---|
| 2–5 nodes | 1–2 | 5–10 min (18.7GB image) |
| 6–20 nodes | 3 | 5–7 min |
| 20+ nodes | 3–5 | 5–10 min |

On a 10G link with 2–3 Gbps usable, pulling a single 18.7GB image takes roughly
5–7 minutes. Batch size 3 means 3 simultaneous pulls sharing that bandwidth,
so allow 10–15 min per batch on large images.

### Email Notifications

Configure the block at the top of the script:

```bash
EMAIL_ENABLED=true
SMTP_SERVER="innovate.cs.queensu.ca"
SMTP_PORT=25
SMTP_USE_TLS=false
SMTP_USERNAME=""
SMTP_PASSWORD=""
FROM_EMAIL="lobot+tools@cs.queensu.ca"
TO_EMAIL="aaron.visser+lobot@queensu.ca,whb1+lobot@queensu.ca"
```

| Variable | Description |
|----------|-------------|
| `EMAIL_ENABLED` | Set to `false` to disable all notifications |
| `SMTP_SERVER` | Hostname of the SMTP relay |
| `SMTP_PORT` | SMTP port (`25` = plain, `587` = submission+TLS) |
| `SMTP_USE_TLS` | Set to `true` to enable STARTTLS |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | Leave empty for unauthenticated relay |
| `FROM_EMAIL` | Sender address |
| `TO_EMAIL` | Recipient(s), comma-separated |

Email is sent via Python 3 `smtplib` on the control plane. The body is in the
QSC report theme, the same look as lobot-status and socdocs' reports: the
Queen's blue header, a banner (green for success, red for failure, gold for a
dry run), then the run's log with its lines coloured by their marks (❌ red,
⚠️ amber, ✅ green, `===` headings blue). It's made by `lobot_status/qsc_mail.py`
beside the script; if that fails, the script's own plain body is sent instead,
so a mail always goes out. (Same for `image-cleanup.sh` and `auto-pull-images.sh`.)

**When it mails** (since 2026-12-01; the same for `image-cleanup.sh`):
- every live run, succeeded or failed;
- a run that **stops early** (an early check failing, such as kubectl not reaching the cluster or the tag not on
  DockerHub, or Ctrl-C or a dropped ssh session halfway). It says why, and lists the pull pods it had already
  started, which may still be pulling. Before, those runs mailed nothing;
- a **dry run only with `--email`**. A dry run repeats what you just watched, and the workflow below does one before
  every pull.

The mail opens with the run's **Result** (the SUMMARY section: succeeded, failed, retried, node timings), then the
full log. It says **who ran it**: lobot-tui passes who started the job (`LOBOT_RUN_BY`, as its audit log has it,
such as `aaron (web)`), and the log's header says it too. Otherwise it's the sudo user.

Subject line format: the tag, or how many images and their tags (not just `gpu-jupyter-latest`):
- `✅ image-pull.sh complete | 13.2.1cudnn-…-20260424-nightly | N node(s) pulled`
- `❌ image-pull.sh FAILED | 2 images: <tag>, <tag> | N node(s) failed`
- `❌ image-pull.sh stopped early | <tag> | ERROR: kubectl cannot reach the cluster!` (or `interrupted`)
- `🔍 [DRY RUN] image-pull.sh | <tag> | N node(s) checked` (with `--email`)

> **Note:** `curl` SMTP does not work on this system. Python `smtplib` is used
> exclusively. Python 3 must be available on the control plane.

### Typical Workflow Before a Helm Upgrade

```bash
# 0. Dry-run to preview what will happen (recommended before every run)
#    Control-plane nodes are auto-excluded; no need to pass -e for them
./image-pull.sh -i <new-image:tag> -b 3 --dry-run
./image-cleanup.sh -i <new-image:tag> --dry-run

# 1. Pre-pull the new image across all worker nodes
./image-pull.sh -i <new-image:tag> -b 3

# 2. Run helm upgrade - nearly instant since image already cached everywhere
helm upgrade ...

# 3. Clean up old image tags after pods have migrated to new image
./image-cleanup.sh -i <new-image:tag>
```

### Typical Workflow for Nightly Builds

When running nightly builds, several dated image tags accumulate alongside the
floating nightly tag. Pull the tags you want on the target nodes and keep only
those during cleanup — everything else is removed.

> **Tip:** Use lobot-tui actions `[1]` and `[2]` to build these commands
> interactively. The multi-select tag picker and node exclude field generate the
> correct flags automatically. Copy the resulting command from the lobot-tui
> log for future reference or scripting.

#### All versions, multiple target nodes — one command each

When multiple Dockerfile versions are active, combine all tags into a single
command and use `-e` to exclude every node that should *not* receive the pull.
The example below pulls both the CUDA 13.0.2 (debwewin) and CUDA 13.2.1
(duotronic) nightlies in one pass, excluding all other cluster nodes:

```bash
# Pull — all tags for both versions; exclude all nodes except debwewin and duotronic
./image-pull.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260424 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260424-nightly \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313-nightly \
  -b 3 -t 1200 \
  -e bootstrap,floppy,fz1,fz2,giza,kickstart,lobot-a16-1,makemake,netfusion,newtek,pluto,titan \
  --yes

# Cleanup — keep same tags; remove all others from debwewin and duotronic
./image-cleanup.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260424 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260424-nightly \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313-nightly \
  -e bootstrap,floppy,fz1,fz2,giza,kickstart,lobot-a16-1,makemake,netfusion,newtek,pluto,titan \
  --yes
```

The `-e` exclude list is the inverse of the target node list — easier to manage
than running once per node when only a few nodes are receiving nightly builds.

> **Note:** `image-cleanup.sh` identifies images to remove using only the base
> image name (`gpu-jupyter-latest`) — not the full tag string. This means a
> single cleanup invocation handles all CUDA/TF version variants in one pass.
> Pass the complete keep-list via `-i` flags; everything else matching
> `gpu-jupyter-latest` on those nodes is removed.

---

## image-cleanup.sh

### Purpose

Removes old tags of an image from all cluster nodes after a helm upgrade,
freeing disk space. Automatically protects images currently in use by running
pods (e.g. long-running user sessions that haven't restarted yet).

### Usage

```bash
./image-cleanup.sh -i <image:tag> [-i <image:tag> ...] [-e <exclude>] [-n <node>] [--dry-run] [--yes] [--noemail]
```

### Parameters

| Flag | Description | Default |
|------|-------------|---------|
| `-i` | Full image name and tag to KEEP (required, repeatable) | — |
| `-e` | Comma-separated list of nodes to exclude | — |
| `-n` | Target a single specific node only | — |
| `--dry-run` | Report what would be removed per node without removing anything | — |
| `--yes` | Skip the confirmation prompt before removing images | — |
| `--noemail` | Skip email notification | — |
| `--email` | With `--dry-run`: mail the report (a dry run doesn't mail by default) | — |

> `-n` and `-e` are mutually exclusive.

### Examples

```bash
# Keep only the new image; remove all other old tags
# (control-plane is auto-excluded)
./image-cleanup.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313

# Keep both new and previous image; remove everything else
./image-cleanup.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.1cudnn-2.19.0tf-matlab-ollama-claude-qsc-u24.04-20260210

# Clean a single node
./image-cleanup.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -n newcluster-gpunode3

# Exclude a specific worker node (e.g. a node under maintenance)
./image-cleanup.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -e lobot-dev.cs.queensu.ca

# Dry-run: see what would be removed without removing anything
./image-cleanup.sh \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313 \
  -i queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.1cudnn-2.19.0tf-matlab-ollama-claude-qsc-u24.04-20260210 \
  --dry-run
```

### How It Works

1. Scans all running pods across all namespaces and builds a per-node map of
   which image tags are currently in use
2. Runs a pre-flight readiness check — skips NotReady nodes and auto-excludes
   control-plane nodes (see [Node Pre-Flight Checks](#image-cleanup-preflight)
   below)
3. Creates a Kubernetes ConfigMap encoding the in-use tag list per node
4. Deploys a DaemonSet using `alpine:latest` (starts in seconds, no large pull)
   with `nodeAffinity` to target or exclude specific nodes (and offline/
   control-plane nodes are always excluded from the DaemonSet affinity)
5. Each pod uses `nsenter` to run `ctr images ls` and `ctr images rm` directly
   against the host containerd
6. For each image tag removed, also removes the corresponding `sha256:` digest
   reference — this is critical for actual blob GC and disk space recovery
7. Waits 10 seconds for containerd's automatic garbage collector to reclaim
   freed blobs before sampling the after-cleanup disk stats
8. Collects logs from all pods and reports results
9. Deletes the DaemonSet and ConfigMap on completion

### A DaemonSet must never be left behind {#image-cleanup-leftover}

A DaemonSet's pod is always restarted when it exits. So a cleanup DaemonSet left behind by an interrupted run
keeps repeating that run's cleanup, with its old keep list, for as long as it exists. This happened: one left
behind in June 2026 ran hourly on kickstart for 180 days (4307 restarts), deleting every nightly that
auto-pull-images pulled there within the hour. Found and removed 2026-12-01. Three things now prevent it:

- **The script always deletes it.** An exit handler removes the DaemonSet and ConfigMap however the run ends:
  an error, Ctrl-C, or a dropped ssh session.
- **A pod that starts late cleans nothing.** Each pod knows when the run made its DaemonSet. One started more than
  2 hours later (a leftover being restarted, or a node rebooting) logs `Stale image-cleanup DaemonSet … NOT
  cleaning` and waits.
- **The pods don't exit.** After cleaning they wait until the script deletes them, instead of `sleep 3600` and
  exiting, which made the DaemonSet start them again every hour.

lobot-status also warns about any `image-cleanup-*` or `image-pull-*` pod still running after 2 hours (see
[LOBOT-STATUS.md](LOBOT-STATUS.md)). To check by hand, and to remove a leftover:

```bash
kubectl get ds,pods,configmap -n kube-system | grep image-cleanup
kubectl delete ds image-cleanup -n kube-system
kubectl delete configmap image-cleanup-inuse -n kube-system
```

### Node Pre-Flight Checks {#image-cleanup-preflight}

Before generating the DaemonSet, the script checks every node in the target list:

- **NotReady nodes** — nodes that are offline or not yet joined are skipped
  automatically. A `⚠️ NotReady, skipping` line is printed per skipped node
  and the offline count is shown in the summary.
- **Control-plane nodes** — nodes carrying the
  `node-role.kubernetes.io/control-plane` label are auto-excluded by default.
  This prevents the DaemonSet from scheduling cleanup pods on the control
  plane, where user workload taints (`NoSchedule`) would cause restart loops
  that generate untrackable pod names. A `⏭️ control-plane, auto-excluded`
  line is printed per excluded node. To explicitly target a control-plane
  node, use `-n <node>`.

Offline and control-plane nodes are also added to the DaemonSet's `NotIn`
affinity so they are never scheduled even if the Kubernetes scheduler would
otherwise attempt it.

If no Ready worker nodes remain after pre-flight, the script exits immediately.

### Space Reporting

Each node's pod logs a before/after disk snapshot via `nsenter` into the host
filesystem:

```
=== Disk space before cleanup ===
Filesystem      Size  Used Avail Use% Mounted on
/dev/sda1       916G  431G  438G  50% /var/lib/containerd
431G    /var/lib/containerd
=== Images before cleanup ===
[image list]
=== Removing unused old tags ===
[removal output]
=== Images after cleanup ===
[image list]
=== Disk space after cleanup ===
Filesystem      Size  Used Avail Use% Mounted on
/dev/sda1       916G  412G  457G  48% /var/lib/containerd
412G    /var/lib/containerd
```

The `df -h` line shows filesystem-level used/available space. The `du -sh` line
shows total space consumed by `/var/lib/containerd`. Comparing before and after
shows exactly how much disk was reclaimed per node.

### Dry-Run Mode

When `--dry-run` is passed, no DaemonSet is deployed and no images are removed.
Instead:

1. The in-use image scan still runs — in-use tags are detected and reported
2. A temporary `alpine:latest` pod is launched per node to list images on that node
3. For each image found matching the image name, the action is reported:
   - `✅ Would keep:   <image-ref>` — matches the `-i` keep image
   - `⚠️  Would skip:   <image-ref>` — in use by a running pod
   - `🗑️  Would remove: <image-ref>` — old tag, would be deleted in a live run
4. A summary is printed (and mailed, with `--email`)
5. Log file is written to `logs/cleanup-dryrun-YYYYMMDD-HHMMSS.log`

Recommended before every cleanup run, particularly on clusters with active user
sessions, to confirm which images are protected by in-use detection.

### Confirmation Prompt

Before deploying the DaemonSet, the script prompts:

```
 Proceed with cleanup on N node(s)? [y/N]
```

Pass `--yes` to skip the prompt for scripted or automated runs.

### Image Protection Logic

The script protects two categories of images from removal on each node:

- **Explicitly kept**: the image tag passed via `-i`
- **In-use images**: any other tag of the same image currently referenced by a
  running pod on that node

Protected images are identified by exact full reference string match
(e.g. `docker.io/queensschoolofcomputingdocker/gpu-jupyter-latest:...`),
not by regex, to avoid mismatches on tags containing dots and hyphens.

If in-use images are found they are reported in the summary with the pod
namespace and name, enabling targeted user communication:

```
 ⚠️  Images skipped because they are in use by running pods:
  docker.io/queensschoolofcomputingdocker/gpu-jupyter-latest:...20260227
    └─ node: newcluster-gpunode3
    └─ pod:  jhub/jupyter-someuser
```

### Why Both Named Tag AND Digest Ref Must Be Removed

containerd stores images with two types of references:

```
docker.io/repo/image:tag          → named tag reference
sha256:d96404f136cf...            → digest reference
```

Both point to the same manifest digest and underlying blobs. Removing only the
named tag leaves the digest reference intact, which pins the blobs in
containerd's content store. The blobs will not be freed until ALL references
pointing to that manifest are removed. This is why a `ctr images rm` of a named
tag followed by a re-pull shows `already exists` for all layers — the data never
actually left disk.

After removing both references, containerd's garbage collector runs automatically
in the background and reclaims the freed layer blobs. The cleanup script waits
10 seconds before sampling disk usage to allow the GC to complete. There is no
`ctr content gc` CLI command to force this — GC is internal to the containerd
daemon and triggered automatically once all references are cleared.

### Email Notifications

The email configuration block is identical to the one in `image-pull.sh` — see
above for the full variable reference. The subject line format for
`image-cleanup.sh`:

- `✅ image-cleanup.sh complete | keeping <tag> | N node(s) cleaned` (or `keeping N tags`)
- `❌ image-cleanup.sh FAILED | keeping <tag> | N failed, N timed out`
- `❌ image-cleanup.sh stopped early | keeping <tag> | <why>` (or `interrupted`; the DaemonSet is removed either way)
- `🔍 [DRY RUN] image-cleanup.sh | keeping <tag> | N node(s) checked` (with `--email`)

When it mails, who ran it and the result first: as for `image-pull.sh` above.

---

## auto-pull-images.sh

### Purpose

Polls DockerHub for digest changes on a configured list of image tags and
automatically triggers `image-pull.sh` when a new digest is detected. Designed
to run as a cron job on the control plane so the cluster pre-fetches nightly
image updates without manual intervention.

An admin email is sent only when a pull failed (since 2026-12-01; a run that
pulled is routine, about one a night, and lobot-status's hourly report shows
each nightly's DockerHub push and pull, and mails if one isn't pulled within 3
hours). Optionally, a brief faculty notification email is sent to node owners
when their node receives an updated image.

### Config File

**Location:** `/opt/Lobot/tools/auto-pull-images.conf`

One entry per tag to watch. Format:

```
# tag=<full image:tag>  [exclude=node1,node2,...]  [notify=email1,email2,...]
tag=queensschoolofcomputingdocker/gpu-jupyter-latest:13.0.2cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260313-nightly  exclude=bootstrap,floppy,...  notify=cm70@queensu.ca,av10@queensu.ca
tag=queensschoolofcomputingdocker/gpu-jupyter-latest:13.2.1cudnn-2.20.0tf-matlab-ollama-claude-qsc-u24.04-20260424-nightly  exclude=bootstrap,debwewin,floppy,...  notify=av10@queensu.ca
```

| Field | Description |
|-------|-------------|
| `tag=` | Full image reference including the floating nightly tag (required) |
| `exclude=` | Comma-separated node names to skip (optional) |
| `notify=` | Comma-separated email address(es) to notify after a successful pull (optional) |

Lines starting with `#` and blank lines are ignored.

A sample config with real tag names and exclude lists is at
`/opt/Lobot/tools/auto-pull-images.conf.sample`.

### Usage

```bash
./auto-pull-images.sh [--dry-run] [--noemail] [--config <path>]
```

| Flag | Description |
|------|-------------|
| `--dry-run` | Check digests and log what would be pulled; no pulls, no cache updates, no email |
| `--noemail` | Suppress all emails (admin summary and faculty notifications) |
| `--config <path>` | Override config file location (default: `/opt/Lobot/tools/auto-pull-images.conf`) |

### How It Works

1. Query `kubectl` for all worker nodes (control-plane auto-excluded by label)
2. For each `tag=` entry in the config:
   a. Query the DockerHub API for the tag's current manifest digest
   b. Compute target nodes = cluster worker nodes minus `exclude=` list
   c. For each target node, compare the remote digest to that node's cached digest
   d. For nodes whose cached digest differs (or have no cache yet), run
      `image-pull.sh -i <tag> -n <node> --yes --noemail`
   e. On success: write the new digest to that node's cache file
   f. On failure: leave cache unchanged so the next poll retries that node
3. Prune untagged images from every target node via SSH (see [Automatic Pruning](#automatic-pruning) below)
4. Record this run's pull stats in the image changelog, if configured (see
   [Deploy Stats](#deploy-stats) below)
5. After processing all tags, send faculty notifications (deduplicated) and
   the admin summary email if anything was pulled or failed

### Automatic Pruning {#automatic-pruning}

After all tags have been processed, `auto-pull-images.sh` SSHes into every worker node that was evaluated (whether images were freshly pulled or already up to date) and runs `prune-untagged-images.sh --yes`. This removes any untagged (`<none>/<none>`) images not referenced by a running or stopped container.

Each node is pruned exactly once per run regardless of how many tags target it. Pruning is skipped in `--dry-run` mode. If SSH fails (e.g. key not set up for a node), a warning is logged and the run continues — the prune step is non-fatal.

**Prerequisites:**
- SSH key auth must be set up from the control plane to each worker node as `croot` (or the user in `LOBOT_PRUNE_SSH_USER`)
- `croot` must have a `NOPASSWD` sudoers entry for `/usr/bin/crictl` on each worker node
- See the cluster-setup guide and [prune-untagged-images.sh](#prune-untagged-images-sh) below for the full setup procedure

**Environment variable overrides:**

| Variable | Default | Description |
|---|---|---|
| `LOBOT_PRUNE_SSH_USER` | `croot` | SSH user for connecting to worker nodes to run the prune script |
| `LOBOT_NODE_DOMAIN` | `cs.queensu.ca` | Domain suffix appended to short node names to form the SSH FQDN |

### Digest Cache

Digests are cached **per node per tag**, so a failed pull on one node does not
prevent other nodes from being marked up to date, and a retry only attempts the
nodes that actually failed.

Cache files live in `/opt/Lobot/tools/pull-digests/` with one file per
`tag + node` combination. The filename format is:

```
<tag-slug>___<node>
```

where `<tag-slug>` is the image reference with `/` `:` and spaces replaced by `_`.

The directory is created automatically on first run.

To force a re-pull of all nodes for a tag on the next cron tick:

```bash
rm /opt/Lobot/tools/pull-digests/*20260313-nightly*
```

To force a re-pull for a single node only:

```bash
rm /opt/Lobot/tools/pull-digests/*20260313-nightly*___duotronic
```

The cache records what auto-pull-images pulled, not what the node still has. If something deletes an image
afterwards, the cache still says "already up to date" and it isn't pulled again. lobot-status notices that: it
compares the nodes' own image lists with `auto-pull-images.conf` and warns when a node is missing an image it
should have. Clear that node's cache files to have it pulled again.

### Deploy Stats {#deploy-stats}

When at least one node pulled an image, the script can attach the run's stats
(nodes ok / nodes attempted / duration) to the matching build entry in the
gpu-jupyter-latest **image changelog** (`IMAGE-CHANGELOG.md` — see the "Build
changelog" section of BUILD-PUSH-QSCIMAGES.md in that repo). The changelog
entry then shows when each nightly actually reached the cluster:

```
**Deployed:** 2026-06-11 · 2/2 nodes · 22m 0s
```

Disabled by default. To enable, point `CHANGELOG_REPO_DIR` (or the
`LOBOT_CHANGELOG_REPO_DIR` environment variable) at a clone of
gpu-jupyter-latest on the control plane:

```bash
CHANGELOG_REPO_DIR="/opt/Lobot/gpu-jupyter-latest"
```

The script then `git pull --rebase`s the clone, reads the target `build_date`
from `component-versions.json`, runs `update_image_metadata.py deploy`, and
commits/pushes `changelog-data.json` + `IMAGE-CHANGELOG.md`. The clone needs
git push credentials (same pattern as the build server's manifest
auto-commit). Every step is non-fatal — on any failure a warning is logged and
the run continues.

| Variable | Default | Description |
|---|---|---|
| `LOBOT_CHANGELOG_REPO_DIR` | *(empty — disabled)* | Path to a gpu-jupyter-latest clone for deploy-stats recording |

### Email Notifications

#### Admin summary email

Sent to `TO_EMAIL` only when a pull failed. A run that only pulled sends
nothing (its log says so): lobot-status's hourly report shows each nightly
(pushed to DockerHub when, pulled when, on how many nodes) and mails when one
pushed over 3 hours ago isn't pulled, or when DockerHub has had no new nightly
for 48 hours (see [LOBOT-STATUS.md](LOBOT-STATUS.md)). Subject line format:

- `❌ Auto-pull FAILED | N pulled, N failed | YYYY-MM-DD`

The email body includes the disk space before/after pull and the SUMMARY block
from each `image-pull.sh` invocation — ctr layer progress lines are stripped.

#### Faculty notification email

When a node's pull succeeds and the tag's config line includes `notify=`,
a brief plain-language email is sent to the specified addresses listing the
updated image(s). Recipients are **deduplicated across all tags** — a faculty
member subscribed to multiple tags receives one email listing all updated images,
not one email per tag. It's in the QSC theme too, with a plain fallback.

Email is configured at the top of the script — same variables as `image-pull.sh`
(see above for the full reference).

### Cron Setup

Add to the control plane's crontab:

```bash
# Check for updated nightly images every hour
0 * * * * /opt/Lobot/tools/auto-pull-images.sh >> /var/log/lobot-autopull.log 2>&1
```

Nightly builds typically complete around 3–4am; the next top-of-hour tick after
the build finishes will detect the new digest and trigger the pull automatically.
The cron log (`/var/log/lobot-autopull.log`) is compact — only the per-node
digest check results and pull summaries are written there, not the full `ctr`
progress output.

### Manual Trigger

```bash
# Dry-run to preview what would be pulled
/opt/Lobot/tools/auto-pull-images.sh --dry-run

# Live run (will pull and update cache)
/opt/Lobot/tools/auto-pull-images.sh
```

---

## prune-untagged-images.sh

### Purpose

Scans a worker node for untagged (`<none>/<none>`) images in the `k8s.io` containerd namespace and optionally removes those not referenced by any container (running or stopped). Uses `crictl` to inspect container references before removal.

Runs automatically after every `auto-pull-images.sh` run. Can also be triggered manually via the lobot-tui `P` node action, or run directly on any worker node.

### Usage

```bash
sudo bash /opt/Lobot/tools/prune-untagged-images.sh [--check] [--yes]
```

| Flag | Description |
|------|-------------|
| `--check` | Scan only — report candidates without removing anything |
| `--yes` | Remove safe images without prompting (used by auto-pull and the TUI) |

Without flags, the script scans and then interactively prompts before removing.

### How It Works

1. Lists all images in the `k8s.io` containerd namespace via `crictl images`
2. Identifies images where both the repository and tag are `<none>`
3. For each untagged image, queries all containers (running and stopped) to check if any reference that image ID
4. Reports each image as `[SAFE]` (no references) or `[IN USE]` (referenced by a container, with pod name and namespace)
5. Shows current disk usage before any removal
6. If `--yes` is passed (or the interactive prompt is confirmed), removes all `[SAFE]` images via `crictl rmi`
7. Re-lists images to verify each removal succeeded, then reports before/after disk figures and space freed

### Output

```
[SAFE]   sha256:abc123...  <none>/<none>
[IN USE] sha256:def456...  <none>/<none>  ← jupyter-user in jhub
...
Disk before: 457.3 GB free of 916.0 GB (49% available)
Removing 3 image(s)...
Disk after:  475.1 GB free of 916.0 GB (51% available)
Freed approx 17.8 GB
```

`[IN USE]` images are never removed. If the user referenced in the `[IN USE]` line needs to be migrated to a newer image, notify them so they can restart their server.

### Prerequisites

- `crictl` at `/usr/bin/crictl`
- SSH key auth from the control plane as `croot` (required for TUI and auto-pull; not needed when running locally as root)
- `croot` must have a `NOPASSWD` sudoers entry for `/usr/bin/crictl` on each worker node
- `/etc/crictl.yaml` on each worker node to suppress endpoint-probe warnings:

```yaml
runtime-endpoint: unix:///run/containerd/containerd.sock
image-endpoint: unix:///run/containerd/containerd.sock
timeout: 10
```

See the cluster-setup guide for the full setup procedure for all three prerequisites.

### Standalone Use

Run directly on any worker node as root or via sudo:

```bash
# Read-only scan
sudo bash /opt/Lobot/tools/prune-untagged-images.sh --check

# Interactive: scan then prompt before removing
sudo bash /opt/Lobot/tools/prune-untagged-images.sh

# Non-interactive: remove all safe images immediately
sudo bash /opt/Lobot/tools/prune-untagged-images.sh --yes
```

---

## Log Files

All three scripts write log files automatically to `$LOBOT_CLUSTER_DIR/logs/` (default: `/opt/Lobot/logs/`). The directory is created automatically if it does not exist.

| Script | Live run log | Dry-run log |
|--------|-------------|-------------|
| `image-pull.sh` | `logs/pull-results-YYYYMMDD-HHMMSS.log` | `logs/pull-dryrun-YYYYMMDD-HHMMSS.log` |
| `image-cleanup.sh` | `logs/cleanup-results-YYYYMMDD-HHMMSS.log` | `logs/cleanup-dryrun-YYYYMMDD-HHMMSS.log` |
| `auto-pull-images.sh` | `logs/auto-pull-YYYYMMDD-HHMMSS.log` | `logs/auto-pull-dryrun-YYYYMMDD-HHMMSS.log` |

Pull logs have `ctr` progress lines and ANSI escape codes stripped (these are
only shown on the terminal). Cleanup logs are a full copy of terminal output.
Log file content is used as the body of the HTML email notification.

---

## Caveats

### Images in the `default` containerd namespace

containerd has multiple namespaces. Kubernetes uses `k8s.io`. If images were
pulled manually outside of Kubernetes (e.g. `docker pull` or `ctr pull` without
`--namespace k8s.io`), they land in the `default` namespace and are invisible
to both `crictl` and these scripts. Check with:

```bash
sudo ctr --namespace default images ls | grep <image-name>
```

Remove manually if found:
```bash
sudo ctr --namespace default images rm <image-ref>
```

### crictl vs ctr

`crictl` connects via the CRI socket and requires `/etc/crictl.yaml` to be
configured. On nodes without this config file it falls back to probing multiple
sockets and may silently fail or show no images. These scripts use `ctr`
directly which is more reliable. Do not use `crictl images` output to verify
cleanup results — use `ctr --namespace k8s.io images ls` instead.

### Interrupted pulls leave ingest debris

If a pull is cancelled mid-stream (e.g. pod killed, network drop), containerd
may leave partial data in:

```
/var/lib/containerd/io.containerd.content.v1.content/ingest/
```

This is usually cleaned up automatically on the next pull attempt. Check size
with `sudo du -sh /var/lib/containerd/io.containerd.content.v1.content/ingest/`
— if it's large and no pull is in progress, it's safe to clear manually.

### Manual cleanup after a cancelled run

If either script is interrupted (Ctrl-C, SSH disconnect, crash) before it
finishes, Kubernetes resources may be left behind. Use the commands below to
clean them up.

#### image-pull.sh — cancelled during a live run

Each node gets a pod named `image-pull-<node>-<timestamp>` in `kube-system`.
List and force-delete any that remain:

```bash
kubectl get pods -n kube-system | grep ^image-pull-
kubectl get pods -n kube-system | grep ^image-pull- | \
  awk '{print $1}' | xargs kubectl delete pod -n kube-system --force --grace-period=0
```

#### image-pull.sh — cancelled during a dry run

Dry-run check pods are named `dry-run-check-<timestamp>` and use `--rm`, so
they normally self-delete. If any remain:

```bash
kubectl get pods -n kube-system | grep ^dry-run-check-
kubectl get pods -n kube-system | grep ^dry-run-check- | \
  awk '{print $1}' | xargs kubectl delete pod -n kube-system --force --grace-period=0
```

#### image-cleanup.sh — cancelled during a live run

If interrupted before STEP 5, the DaemonSet, ConfigMap, and a local yaml file
will be left behind:

```bash
kubectl delete daemonset image-cleanup -n kube-system
kubectl delete configmap image-cleanup-inuse -n kube-system
rm -f image-cleanup-ds.yaml
```

#### image-cleanup.sh — cancelled during a dry run

Dry-run check pods are named `dry-run-check-<node>-<timestamp>` in
`kube-system`. They are deleted at the end of each node's check, but if
interrupted mid-loop:

```bash
kubectl get pods -n kube-system | grep ^dry-run-check-
kubectl get pods -n kube-system | grep ^dry-run-check- | \
  awk '{print $1}' | xargs kubectl delete pod -n kube-system --force --grace-period=0
```

### Pod scheduling timeout

The cleanup DaemonSet waits up to 120 seconds for all pods to reach `Ready`
before proceeding. On a busy cluster this may not be enough. If you see the
`WARNING: Not all pods became ready` message frequently, increase
`DS_READY_TIMEOUT` at the top of the script.

---

## Potential Improvements

### Slack notification
Post a summary to a Slack channel on completion, particularly useful for the
in-use image report so admins can proactively reach out to affected users.

### Parallel log collection
The cleanup script currently collects logs from nodes sequentially in STEP 4.
For large clusters (20+ nodes) this adds meaningful wall-clock time. Logs could
be collected in parallel with background jobs and results assembled at the end.
