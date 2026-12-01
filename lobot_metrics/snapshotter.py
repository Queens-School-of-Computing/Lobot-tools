"""Periodic cluster-state snapshots written to SQLite every SNAPSHOT_INTERVAL seconds."""

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from .config import SNAPSHOT_INTERVAL
from .db import (
    insert_node_snapshot,
    insert_pvc_snapshot,
    insert_resource_snapshot,
    insert_storage_snapshot,
    open_db,
)
from .recorder import MetricsRecorder, _parse_storage, _run_kubectl

logger = logging.getLogger(__name__)


class PeriodicSnapshotter:
    """
    Every SNAPSHOT_INTERVAL seconds, reads the current ClusterState from the
    recorder and writes one row per lab, node, and disk to the database.
    """

    def __init__(self, recorder: MetricsRecorder, db_path: Path) -> None:
        self._recorder = recorder
        self._db_path = db_path

    async def start(self) -> None:
        asyncio.ensure_future(self._loop())

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(SNAPSHOT_INTERVAL)
            state = self._recorder.current_state()
            if state is None:
                logger.debug("snapshotter: no state yet, skipping")
                continue
            await self._take_snapshot(state)

    async def _fetch_pvcs(self) -> list[tuple]:
        """Every user's home PVC in jhub: (username, pvc name, GB, storage class). The username as the sessions
        have it (the hub.jupyter.org/username label KubeSpawner sets). Empty if kubectl fails: that snapshot then
        has no storage rows, and storage_by_user averages over the snapshots that do."""
        stdout, stderr, rc = await _run_kubectl("get", "pvc", "-n", "jhub", "-o", "json")
        if rc != 0:
            logger.warning("snapshotter: kubectl get pvc failed: %s", (stderr or "").strip()[:200])
            return []
        out = []
        try:
            for item in json.loads(stdout).get("items", []):
                md, spec = item.get("metadata", {}), item.get("spec", {})
                name = md.get("name", "")
                if not name.startswith("claim-"):
                    continue
                user = ((md.get("labels") or {}).get("hub.jupyter.org/username")
                        or (md.get("annotations") or {}).get("hub.jupyter.org/username") or name[len("claim-"):])
                size = ((item.get("status") or {}).get("capacity") or {}).get("storage") \
                    or ((spec.get("resources") or {}).get("requests") or {}).get("storage") or "0"
                out.append((user, name, _parse_storage(size), spec.get("storageClassName")))
        except (ValueError, AttributeError) as exc:
            logger.warning("snapshotter: couldn't read the PVCs: %s", exc)
            return []
        return out

    async def _take_snapshot(self, state) -> None:
        timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        pvcs = await self._fetch_pvcs()

        def _write():
            conn = open_db(self._db_path)
            try:
                with conn:
                    for lab, rs in state.resources.items():
                        insert_resource_snapshot(
                            conn,
                            timestamp,
                            lab,
                            rs.cpu_total,
                            rs.cpu_total - rs.cpu_free,  # cpu_requested
                            rs.ram_total_gb,
                            rs.ram_total_gb - rs.ram_free_gb,  # ram_requested_gb
                            rs.gpu_total,
                            rs.gpu_total - rs.gpu_free,  # gpu_requested
                            rs.pod_count,
                        )

                    for node in state.nodes:
                        if node.is_control_plane:
                            continue
                        insert_node_snapshot(
                            conn,
                            timestamp,
                            node.name,
                            node.resource,
                            node.cpu_allocatable,
                            node.cpu_requested,
                            node.ram_allocatable_gb,
                            node.ram_requested_gb,
                            node.gpu_allocatable,
                            node.gpu_requested,
                        )

                    for user, name, gb, sc in pvcs:
                        insert_pvc_snapshot(conn, timestamp, user, name, gb, sc)

                    for node_name, disks in state.longhorn_disks.items():
                        for disk in disks:
                            insert_storage_snapshot(
                                conn,
                                timestamp,
                                node_name,
                                disk.name,
                                disk.total_gb,
                                disk.available_gb,
                                disk.scheduled_gb,
                            )
            finally:
                conn.close()

        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _write)
        logger.info(
            "snapshot at %s: %d labs, %d nodes, %d PVCs",
            timestamp,
            len(state.resources),
            len([n for n in state.nodes if not n.is_control_plane]),
            len(pvcs),
        )

