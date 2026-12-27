"""A synthetic cluster of a given size, to time what the map does with a large one."""

from datetime import UTC, datetime

from kubeiq.collectors.models import (
    ContainerSnapshot,
    EnvSource,
    EnvVar,
    EvidenceBundle,
    PodSnapshot,
    Scope,
    ServiceSnapshot,
    WorkloadSnapshot,
)
from kubeiq.relations.models import PodSelector, Resource

PER_APP = 10  # objects each app adds to the map


def cluster(objects: int, namespaces: int = 50) -> tuple[EvidenceBundle, list[Resource], list[str]]:
    """Apps of 10 objects: a Deployment, its ReplicaSet, 4 pods, a Service, an Ingress, a ConfigMap
    and a Secret; one pod in a hundred crashes. Every namespace has a default network policy."""
    pods, workloads, services, extras, configmaps = [], [], [], [], []
    for n in range(namespaces):
        extras.append(
            Resource(
                kind="NetworkPolicy",
                name="default-deny",
                namespace=f"team-{n:03}",
                pod_selector=PodSelector(),
            )
        )
    for i in range((objects - namespaces) // PER_APP):
        ns, app = f"team-{i % namespaces:03}", f"app-{i:04}"
        labels = {"app": app, "app.kubernetes.io/instance": f"release-{i // 3:04}"}
        for p in range(4):
            broken = (i * 4 + p) % 100 == 0
            name = f"{app}-7f9c-{p}"
            pods.append(
                PodSnapshot(
                    ref=f"Pod/{ns}/{name}",
                    name=name,
                    namespace=ns,
                    phase="Running",
                    node=f"node-{(i + p) % 40:02}",
                    owner=f"ReplicaSet/{app}-7f9c",
                    labels=labels | {"pod-template-hash": "7f9c"},
                    volumes=[f"config: configMap/{app}-config"],
                    unhealthy=broken,
                    containers=[
                        ContainerSnapshot(
                            name="app",
                            image=f"registry.example.com/{app}:1.0",
                            state="waiting" if broken else "running",
                            reason="CrashLoopBackOff" if broken else None,
                            restart_count=9 if broken else 0,
                            ready=not broken,
                            env=[EnvVar(name="DB", source=EnvSource.SECRET, ref=f"{app}-db/url")],
                        )
                    ],
                )
            )
        workloads.append(
            WorkloadSnapshot(
                ref=f"Deployment/{ns}/{app}",
                kind="Deployment",
                name=app,
                namespace=ns,
                desired=4,
                ready=4,
                available=4,
                updated=4,
                labels=labels,
                selector={"app": app},
            )
        )
        services.append(
            ServiceSnapshot(
                ref=f"Service/{ns}/{app}",
                name=app,
                namespace=ns,
                type="ClusterIP",
                selector={"app": app},
                ready_endpoints=4,
            )
        )
        extras += [
            Resource(
                kind="ReplicaSet",
                name=f"{app}-7f9c",
                namespace=ns,
                owner=f"Deployment/{app}",
                labels=labels,
            ),
            Resource(kind="Ingress", name=app, namespace=ns, refs={"Service": [app]}),
        ]
        configmaps.append(f"{ns}/{app}-config")
    bundle = EvidenceBundle(
        scope=Scope(cluster_id="kubeconfig:big"),
        collected_at=datetime.now(UTC),
        pods=pods,
        workloads=workloads,
        services=services,
    )
    return bundle, extras, configmaps
