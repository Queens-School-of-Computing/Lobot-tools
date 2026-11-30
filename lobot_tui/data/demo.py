"""DemoCollector: made-up cluster data for `lobot-tui --dev` (LOBOT_TUI_DEV=1).

Lets you run and develop the TUI on a workstation with no cluster and no
lobot-collector. Only the data is fake: actions still run their real commands
(which fail harmlessly where there is no kubectl, and find nothing to act on
for these made-up names where there is).
"""

import asyncio
from datetime import datetime

from ..config import PODS_INTERVAL
from .collector import ClusterStateUpdated
from .models import ClusterState, DiskInfo, NodeInfo, PodInfo, ResourceSummary

_PODS = [
    # name, node, resource, tag, cpu, ram, gpu, age, phase
    ("jupyter-alice", "demo-gpu-1", "lobot_demo", "qsc/gpu-jupyter:2026-11-01", 8, 32, 1, "2h", "Running"),
    ("jupyter-bob", "demo-gpu-1", "lobot_demo", "qsc/gpu-jupyter:2026-11-01", 4, 16, 1, "35m", "Running"),
    ("jupyter-carol", "demo-gpu-2", "lab_vision", "qsc/gpu-jupyter:2026-10-15", 16, 64, 2, "1d", "Running"),
    ("jupyter-dave", "demo-gpu-2", "lab_vision", "qsc/gpu-jupyter:2026-11-01", 2, 8, 0, "1m", "Pending"),
    ("jupyter-erin", "demo-cpu-1", "lab_nlp", "qsc/cpu-jupyter:2026-11-01", 2, 8, 0, "6h", "Running"),
    ("hub-7d9f8c6b5-x2x4p", "demo-ctrl", "", "jupyterhub/k8s-hub:4.0.0", 0.2, 0.5, 0, "12d", "Running"),
]

_NODES = [
    # name, resource, status, schedulable, cpu, ram, gpu, control plane
    ("demo-ctrl", "", "Ready", True, 16, 64, 0, True),
    ("demo-gpu-1", "lobot_demo", "Ready", True, 64, 256, 4, False),
    ("demo-gpu-2", "lab_vision", "Ready", False, 64, 256, 4, False),
    ("demo-cpu-1", "lab_nlp", "NotReady", True, 32, 128, 0, False),
]


def demo_state() -> ClusterState:
    now = datetime.now()
    pods = [
        PodInfo(name=n, username=n.removeprefix("jupyter-"), namespace="jhub", node=node,
                resource=res, image=img, image_tag=img.split(":")[-1], cpu_requested=cpu,
                ram_requested_gb=ram, gpu_requested=gpu, age=age, phase=phase)
        for n, node, res, img, cpu, ram, gpu, age, phase in _PODS
    ]
    nodes = []
    for name, res, status, sched, cpu, ram, gpu, cp in _NODES:
        on_node = [p for p in pods if p.node == name]
        nodes.append(NodeInfo(
            name=name, resource=res, status=status, schedulable=sched,
            cpu_allocatable=cpu, cpu_requested=int(sum(p.cpu_requested for p in on_node)),
            ram_allocatable_gb=ram, ram_requested_gb=sum(p.ram_requested_gb for p in on_node),
            gpu_allocatable=gpu, gpu_requested=sum(p.gpu_requested for p in on_node),
            is_control_plane=cp,
        ))
    resources = {}
    for node in nodes:
        if not node.resource:
            continue
        users = [p for p in pods if p.resource == node.resource and p.name.startswith("jupyter-")]
        resources[node.resource] = ResourceSummary(
            name=node.resource,
            cpu_free=node.cpu_allocatable - int(sum(p.cpu_requested for p in users)),
            cpu_total=node.cpu_allocatable,
            ram_free_gb=node.ram_allocatable_gb - sum(p.ram_requested_gb for p in users),
            ram_total_gb=node.ram_allocatable_gb,
            gpu_free=node.gpu_allocatable - sum(p.gpu_requested for p in users),
            gpu_total=node.gpu_allocatable,
            pod_count=len(users),
        )
    disks = {
        "demo-gpu-1": [DiskInfo(name="disk-1", path="/mnt/nvme0n1", total_gb=1800, available_gb=700,
                                scheduled_gb=1200, schedulable=True)],
        "demo-gpu-2": [DiskInfo(name="disk-1", path="/mnt/nvme0n1", total_gb=1800, available_gb=150,
                                scheduled_gb=1700, schedulable=True)],
    }
    return ClusterState(resources=resources, pods=pods, nodes=nodes, last_pods_update=now,
                        last_nodes_update=now, longhorn_disks=disks, last_longhorn_update=now)


class DemoCollector:
    """Drop-in for ServiceCollector that posts demo_state() every PODS_INTERVAL seconds."""

    def __init__(self, poster) -> None:
        self._poster = poster
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.ensure_future(self._poll())

    async def _poll(self) -> None:
        while True:
            await self.force_refresh()
            await asyncio.sleep(PODS_INTERVAL)

    async def force_refresh(self) -> None:
        self._poster.post_message(ClusterStateUpdated(demo_state(), source="demo"))
