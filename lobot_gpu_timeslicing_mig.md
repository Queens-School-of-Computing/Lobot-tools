# Lobot GPU Sharing: Time-Slicing & MIG Configuration

**Cluster:** Lobot (lobot.cs.queensu.ca)
**Last updated:** 2026-12-17

---

## Overview

Lobot uses two GPU sharing strategies depending on the hardware:

| Strategy | Hardware | Nodes | Allocatable per node |
|---|---|---|---|
| Time-slicing (`a16`, 4 replicas) | NVIDIA A16 (16GB × 4 per card) | `floppy` (lab `digilab`, 24 GPUs) | 96 (`nvidia.com/gpu`) |
| Time-slicing (`a16`, 4 replicas) | NVIDIA A16 | `lobot-a16-1` (lab `lobot_a16`, 2 GPUs) | 8 (`nvidia.com/gpu`) |
| Time-slicing (`h100`, 4 replicas) | NVIDIA H100 NVL (96GB) | `netfusion` (lab `gandslab`, 2 GPUs) | 8 (`nvidia.com/gpu`) |
| None (whole GPUs) | NVIDIA A16 | `newtek` (lab `edemsmithbusiness`, 4 GPUs) | 4 (`nvidia.com/gpu`) |
| MIG (`all-1g.24gb`) | RTX PRO 6000 Blackwell 96GB | `duotronic` | 8 (`nvidia.com/gpu`) |
| MIG (`all-2g.48gb`) | RTX PRO 6000 Blackwell 96GB | `metroidblackwelltest` | 12 (`nvidia.com/gpu`) |

Both strategies are managed by the **NVIDIA GPU Operator** (`gpu-operator` namespace). Time-slicing is configured via a device plugin ConfigMap; MIG is configured via the MIG manager ConfigMap and node labels.

---

## ConfigMaps

### Time-Slicing: `time-slicing-config-fine`

**Namespace:** `gpu-operator`

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: time-slicing-config-fine
  namespace: gpu-operator
data:
  a16: |-
    version: v1
    flags:
      migStrategy: none
    sharing:
      timeSlicing:
        resources:
        - name: nvidia.com/gpu
          replicas: 4
  h100: |-
    version: v1
    flags:
      migStrategy: none
    sharing:
      timeSlicing:
        resources:
        - name: nvidia.com/gpu
          replicas: 4
```

Each key in `data` is a named profile. The node label `nvidia.com/device-plugin.config=<key>` selects which profile applies to that node. `replicas: 4` on an A16 node with 24 physical GPUs yields 96 allocatable slices.

To add a new time-slicing profile, add a new key to this ConfigMap and label the target node accordingly.

**`h100` (netfusion, added 2026-12-17).** gandslab used to offer "Share All GPUs with other sessions": the hub requested
`nvidia.com/gpu: 0` and relied on the image's `NVIDIA_VISIBLE_DEVICES=all` to expose every GPU anyway. GPU Operator 26.x
hands GPUs over through CDI, which exposes only the devices the device plugin allocated, so after the 2026-12-17
upgrade that option gave no GPU at all. Time-slicing replaces it: every gandslab GPU request is now a share, and the
`-1` option is gone from `assets/labs.yaml` in the Lobot repo. The `-1` handling in the hub's `config.yaml.bk` is still
there (devlab on dev offers it), but it no longer gives a GPU on either cluster.

### How time-sliced shares are handed out

Checked against device plugin **v0.18.0** (the version in the cluster policy, 2026-12-10).

- **Idle GPUs first.** For time-sliced GPUs the plugin always uses its "distributed" allocation
  (`internal/rm/nvml_manager.go` → `distributedAlloc`): each share goes to the physical GPU with the fewest
  shares already handed out. On `floppy` the first 24 GPU pods each get a GPU to themselves; sharing starts with
  the 25th. There is no setting for this in v0.18.0; it is automatic for any time-sliced node.
- **"In use" means a pod holds the share**, whether or not it is running anything on the GPU.
- **Pods are never moved.** As pods end, GPUs can become uneven; only new pods fill the gaps.
- **Multi-share requests spread out** across different GPUs while more than one GPU has free shares. When nearly
  every GPU is full, a pod's shares can land on the same GPU. Asking for 2 shares does not guarantee 2 GPUs' worth of
  compute.
- **`failRequestsGreaterThanOne` is not set**, deliberately. Setting it makes the plugin reject any request for more
  than 1 share (`UnexpectedAdmissionError`). digilab and lobot_a16 only offer 1, so it would change nothing today, but
  it would break any lab that offers 2x+ on a time-sliced node. Labs that need several whole A16s belong on a node
  without time-slicing, like `newtek`.

What a user choosing **"1x A16 (16G)"** gets is a time-share of one 16 GB GPU, not a GPU of their own:

- Up to 4 pods take turns on the GPU's compute.
- **GPU memory is not split.** All pods on the GPU share its 16 GB; one user loading a 14 GB model can cause
  out-of-memory errors for the others. Time-slicing has no memory limits, and the A16 does not support MIG.
- Users can't tell they're sharing: the resource keeps the name `nvidia.com/gpu` (no `renameByDefault`), and
  `nvidia-smi` inside the pod shows the whole GPU, including other pods' memory.
- All pods on a GPU share a fault domain: if the GPU errors, they all fail.

To see how many shares are in use on a node:

```bash
kubectl describe node floppy | grep -A8 "Allocated resources"
```

**Label oddity (2026-12-10):** `lobot-a16-1`'s `nvidia.com/gpu.product` label is `NVIDIA-A16-SHARED` (the suffix
gpu-feature-discovery adds to time-sliced GPUs), but `floppy`'s is plain `NVIDIA-A16` even though it has 96 shares.
floppy's labels probably weren't refreshed after time-slicing was turned on. Nothing in the hub selects on this label,
so scheduling isn't affected. To look into it, check floppy's `nvidia.com/gpu.replicas` label and its
`gpu-feature-discovery` pod.

### MIG: `mig-config`

**Namespace:** `gpu-operator`

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: mig-config
  namespace: gpu-operator
data:
  config.yaml: |-
    version: v1
    mig-configs:
      all-1g.24gb:
        - devices: all
          mig-enabled: true
          mig-devices:
            "1g.24gb": 4
      all-1g.24gb+gfx:
        - devices: all
          mig-enabled: true
          mig-devices:
            "1g.24gb+gfx": 4
      all-1g.24gb+me:
        - devices: all
          mig-enabled: true
          mig-devices:
            "1g.24gb+me": 1
      all-2g.48gb:
        - devices: all
          mig-enabled: true
          mig-devices:
            "2g.48gb": 2
      all-2g.48gb+gfx:
        - devices: all
          mig-enabled: true
          mig-devices:
            "2g.48gb+gfx": 2
      all-disabled:
        - devices: all
          mig-enabled: false
          mig-devices: {}
```

This is the **custom** MIG config for Blackwell nodes. It lives alongside `default-mig-parted-config` (the operator's built-in config covering A100/H100/B200/etc.), but Blackwell nodes use `mig-config` via the cluster policy.

The MIG manager selects a profile via the node label `nvidia.com/mig.config=<profile-name>`.

---

## Available MIG Profiles (RTX PRO 6000 Blackwell 96GB)

| Profile | Slices per GPU | Memory per slice | Notes |
|---|---|---|---|
| `1g.24gb` | 4 | 23.62 GiB | Matches `all-1g.24gb` — used on `duotronic` |
| `1g.24gb+gfx` | 4 | 23.62 GiB | With graphics engine |
| `1g.24gb+me` | 1 | 23.62 GiB | With media engine (only 1 per GPU) |
| `2g.48gb` | 2 | 47.38 GiB | Used on `metroidblackwelltest` |
| `2g.48gb+gfx` | 2 | 47.38 GiB | With graphics engine |
| `4g.96gb` (`all-disabled`) | 1 | 95.00 GiB | Full GPU, MIG mode disabled |

All six profiles above now exist in the `mig-config` ConfigMap, so any of them can be selected via `nvidia.com/mig.config` on a Blackwell node.

---

## Spawn-Page Automated Repartitioning (`lobot_blackwell`)

The spawn page for the `lobot_blackwell` lab includes a "GPU memory partitioning" dropdown offering all six profiles above. Selecting a profile different from the node's current `nvidia.com/mig.config` label triggers automatic repartitioning as part of `pre_spawn_hook` in `config.yaml.bk` (block `pre_spawn_hook`), before the user's pod is created.

- Repartitioning is **blocked** if any pod on the node currently has an active `nvidia.com/gpu` request (any container, non-terminal phase). The user sees a clear spawn error and no label change is made.
- If the node is idle, the hub patches `nvidia.com/mig.config` and polls `nvidia.com/mig.config.state` for `success`. On `failed`, it bounces the label once (see gotcha #4 below) before giving up and surfacing an error.
- This requires the hub ServiceAccount to have cluster-scoped RBAC to `get`/`list` nodes, `list` pods across namespaces, and `patch` nodes (restricted via `resourceNames` to the Blackwell node(s)). See `Lobot-tools/apply-config.md` for the RBAC manifest and apply step.
- All the manual gotchas below (LightDM/Xorg, stale clients, reboot-required first-time MIG enable) still apply — the automation does not work around them. If repartitioning ends up stuck in `failed` after the retry, fall back to the manual steps in this doc.

---

## Setting Up a New Node from Scratch

### Time-Slicing Node (e.g. A16)

```bash
# 1. Add the profile to the ConfigMap if it doesn't exist
kubectl edit configmap time-slicing-config-fine -n gpu-operator

# 2. Label the node
kubectl label node <nodename> nvidia.com/device-plugin.config=a16

# 3. Restart device plugin to pick up changes
kubectl rollout restart -n gpu-operator daemonset/nvidia-device-plugin-daemonset

# 4. Verify
kubectl get node <nodename> -o json | jq '.status.allocatable | with_entries(select(.key | startswith("nvidia")))'
```

### MIG Node (Blackwell)

```bash
# 1. Ensure the desired profile exists in mig-config ConfigMap
kubectl get configmap mig-config -n gpu-operator -o yaml

# 2. Check available hardware profiles on the node
kubectl exec -n gpu-operator -it \
  $(kubectl get pod -n gpu-operator -l app=nvidia-mig-manager \
    -o jsonpath='{.items[?(@.spec.nodeName=="<nodename>")].metadata.name}') \
  -- nvidia-smi mig -lgip

# 3. Apply the MIG profile label
kubectl label node <nodename> nvidia.com/mig.config=all-2g.48gb

# 4. Watch for success
kubectl get node <nodename> -w \
  -o jsonpath='{.metadata.labels.nvidia\.com/mig\.config\.state}{"\n"}'

# 5. Verify allocatable resources
kubectl get node <nodename> -o json | \
  jq '.status.allocatable | with_entries(select(.key | startswith("nvidia")))'
```

Expected allocatable for `all-2g.48gb` on a 6-GPU node: `nvidia.com/gpu: 12`

---

## Checking Current State

```bash
# See which config profile each node is using
kubectl get nodes -o custom-columns=\
'NAME:.metadata.name,\
MIG-CONFIG:.metadata.labels.nvidia\.com/mig\.config,\
MIG-STATE:.metadata.labels.nvidia\.com/mig\.config\.state,\
PLUGIN-CONFIG:.metadata.labels.nvidia\.com/device-plugin\.config'

# See allocatable GPUs across all nodes
kubectl get nodes -o custom-columns=\
'NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu'

# Verify MIG instances on a node directly
ssh <nodename> "sudo nvidia-smi mig -lgi"
```

---

## Gotchas

### 1. Legacy `kube-system` device plugin daemonset

A legacy `nvidia-device-plugin-daemonset` in `kube-system` (620+ days old) predated the GPU Operator. It ran on all nodes and held GPU device handles open, blocking MIG reconfiguration with `ERROR_IN_USE`. It has been deleted. **Do not recreate it** — the GPU Operator's device plugin in `gpu-operator` namespace handles everything.

To verify it's gone:
```bash
kubectl get daemonset -n kube-system | grep nvidia
```

### 2. LightDM/Xorg on compute nodes

If a Blackwell node was installed from a desktop Ubuntu image, LightDM starts on boot and grabs all GPUs via DRM (`/dev/dri/*`), blocking MIG configuration. This manifests as `ERROR_IN_USE` with no visible process in `nvidia-smi`, `fuser`, or `lsof`.

**Diagnosis:**
```bash
sudo fuser /dev/dri/*
# If PID appears, check it:
cat /proc/<PID>/cmdline | tr '\0' ' '
```

**Fix:**
```bash
sudo systemctl stop lightdm
sudo systemctl disable lightdm
```

**Prevention:** Always provision GPU compute nodes from **Ubuntu Server** images, not desktop images. Add `sudo systemctl disable lightdm` to the node provisioning checklist.

### 3. MIG mode requires no active GPU clients to reconfigure

The MIG manager must drain all GPU clients before applying a new config. It handles this automatically for Kubernetes pods, but will fail if anything outside Kubernetes holds a device handle open. Clients that can block MIG reconfiguration:

- `nvidia-persistenced` (systemd service)
- `containerd` shim processes (if pods were recently deleted but shims haven't exited)
- Xorg / LightDM (see above)
- Stale kernel references from `nvidia_uvm` / `nvidia_drm`

If the MIG config state is stuck at `failed`, check the mig-manager logs:
```bash
kubectl logs -n gpu-operator <mig-manager-pod> | tail -50
```

### 4. MIG config state label is not self-healing

If the mig-manager sets `nvidia.com/mig.config.state=failed`, it will not retry automatically. You must bounce the label to trigger a fresh attempt:
```bash
kubectl label node <nodename> nvidia.com/mig.config=all-disabled --overwrite
kubectl label node <nodename> nvidia.com/mig.config=all-2g.48gb --overwrite
```

### 5. `unable to get device name: failed to find device with id '2bb5'`

This warning appears in mig-manager logs for RTX PRO 6000 Blackwell nodes. The PCI device ID `0x2BB5` is not in the mig-manager's internal name database (new GPU). It is **harmless** and does not affect functionality.

### 6. MIG mode enablement may require a reboot

Enabling MIG mode for the first time on a GPU (`mig-enabled: true`) can require a node reboot to fully take effect at the kernel level. If MIG instances cannot be created immediately after enabling MIG mode, reboot the node and try again.

### 7. Time-slicing and MIG are mutually exclusive per node

A node cannot use both strategies simultaneously. Time-slicing nodes should not have `nvidia.com/mig.config` labels set; MIG nodes should not have `nvidia.com/device-plugin.config` labels pointing at a time-slicing profile.

---

## Cluster Policy Reference

The GPU Operator cluster policy is named `cluster-policy`. To see the current device plugin config name:
```bash
kubectl get clusterpolicies.nvidia.com/cluster-policy -n gpu-operator \
  -o jsonpath='{.spec.devicePlugin.config.name}'
```

To update which ConfigMap the device plugin uses cluster-wide:
```bash
kubectl patch clusterpolicies.nvidia.com/cluster-policy \
  -n gpu-operator --type merge \
  -p '{"spec": {"devicePlugin": {"config": {"name": "time-slicing-config-fine"}}}}'
```

**A `kubectl patch` on the ClusterPolicy is undone by the next `helm upgrade` of the GPU Operator.** Since
2026-12-16 the ClusterPolicy settings we change live in `gpu-operator/values-dev.yaml` and `values-prod.yaml` in this
repo. Change them there and apply with `helm upgrade <release> nvidia/gpu-operator -n gpu-operator --version <current>
-f /opt/Lobot/tools/gpu-operator/values-<env>.yaml`. If you do patch live in a hurry, add the same setting to the
values file straight away. See the Kubernetes 1.36 upgrade runbook (tech staff), Phase 2.

---

## Quick Reference: Node Labels

| Label | Purpose | Example value |
|---|---|---|
| `nvidia.com/device-plugin.config` | Selects time-slicing profile | `a16` |
| `nvidia.com/mig.config` | Selects MIG profile | `all-2g.48gb` |
| `nvidia.com/mig.config.state` | MIG apply status (set by operator) | `success` / `failed` |
| `nvidia.com/mig.strategy` | MIG exposure strategy | `single` |
| `nvidia.com/gpu.product` | GPU model string | `NVIDIA-RTX-PRO-6000-Blackwell-Server-Edition-MIG-2g.48gb` |
