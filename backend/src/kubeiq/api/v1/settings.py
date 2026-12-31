"""Settings API: AI model and kubeconfig files. Secrets are write-only."""

import asyncio
import os
import platform
from collections.abc import Iterable
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from kubernetes.client import VersionApi
from pydantic import BaseModel, Field
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from kubeiq import __version__
from kubeiq.agent import usage
from kubeiq.api.v1.connect import base_url
from kubeiq.api.v1.holdings import give_back
from kubeiq.auth import google, membership, plan, two_factor
from kubeiq.auth import repository as audit
from kubeiq.auth import repository as auth_repository
from kubeiq.auth.deps import AdminUser, require_admin
from kubeiq.auth.models import TwoFactorPolicy
from kubeiq.clusters import meta
from kubeiq.clusters.aks import AksScope, AksScopeStatus, AksSource
from kubeiq.clusters.base import ClusterStatus
from kubeiq.clusters.cloud import CloudCheck, CloudCluster, CloudClusterCheck, CloudSource
from kubeiq.clusters.eks import EksScope, EksScopeStatus, EksSource
from kubeiq.clusters.errors import CloudError, describe_error
from kubeiq.clusters.gke import (
    GkeClusterCheck,
    GkeError,
    GkeProject,
    GkeProjectCheck,
    GkeSource,
)
from kubeiq.clusters.registry import (
    PROBE_TIMEOUT_SECONDS,
    get_aks_source,
    get_eks_source,
    get_gke_source,
    get_local_source,
    get_registry,
    get_token_source,
    get_uploaded_source,
    probe_read,
    test_client,
)
from kubeiq.clusters.token import TokenClusterIn
from kubeiq.core import hosted, products
from kubeiq.core.config import Settings, get_settings
from kubeiq.db.models import (
    DEFAULT_ORG,
    AuditEvent,
    AuthSession,
    Base,
    ClusterSetting,
)
from kubeiq.db.session import get_session
from kubeiq.memory import service as memory
from kubeiq.notifications import service as notify
from kubeiq.notifications.models import Alert, ChannelIn, ClusterAlerts, NotificationsOut, Rules
from kubeiq.settings import ai, kubeconfigs, repository, service
from kubeiq.settings.crypto import decrypt, encrypt
from kubeiq.settings.models import (
    AboutOut,
    AISettingsIn,
    AISettingsOut,
    AksSettingsIn,
    AksSettingsOut,
    ChangesSettings,
    ConnectionIn,
    ConnectionTestIn,
    DangerIn,
    EksSettingsIn,
    EksSettingsOut,
    GkeSettingsIn,
    GkeSettingsOut,
    GoogleSettingsIn,
    GoogleSettingsOut,
    HeldOut,
    KubeconfigIn,
    KubeconfigOut,
    LocalKubeconfig,
    RegistrySettings,
    SharingSettings,
    TestResult,
    WorkspaceSettings,
)
from kubeiq.settings.providers import PROVIDERS, SERVER_IDENTITY, Provider
from kubeiq.sharing import service as sharing
from kubeiq.tunnel import service as agents
from kubeiq.tunnel.hub import get_hub

STARTED_AT = datetime.now(UTC)

router = APIRouter(prefix="/settings", tags=["settings"], dependencies=[Depends(require_admin)])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
GkeDep = Annotated[GkeSource, Depends(get_gke_source)]
EksDep = Annotated[EksSource, Depends(get_eks_source)]
AksDep = Annotated[AksSource, Depends(get_aks_source)]
# Kubeconfig files and the machine's cloud identity: closed on KubeiQ Cloud (ADR 0085).
SelfHostedOnly = Depends(hosted.self_hosted_only)


@router.get("/providers", response_model=list[Provider])
async def providers() -> list[Provider]:
    if hosted.is_hosted():
        return [p for p in PROVIDERS if p.id not in SERVER_IDENTITY]
    return PROVIDERS


def _refused(exc: Exception) -> HTTPException:
    code = (
        status.HTTP_404_NOT_FOUND
        if isinstance(exc, LookupError)
        else status.HTTP_422_UNPROCESSABLE_CONTENT
    )
    return HTTPException(code, str(exc.args[0]))


@router.get("/ai", response_model=AISettingsOut)
async def get_ai(session: SessionDep, base: SettingsDep) -> AISettingsOut:
    return await ai.view(session, base)


@router.put("/ai", response_model=AISettingsOut)
async def put_ai(
    body: AISettingsIn, session: SessionDep, base: SettingsDep, admin: AdminUser
) -> AISettingsOut:
    """Which connection does what, and the limits. Connections have their own routes below."""
    try:
        await ai.save_choices(session, base, body)
    except ai.AIError as exc:
        raise _refused(exc) from exc
    view = await ai.view(session, base)
    await audit.record(session, admin.username, "settings.ai", detail=_choices_text(view))
    return view


def _choices_text(view: AISettingsOut) -> str:
    if not view.enabled:
        return "off"
    names = {c.id: c.name for c in view.connections}
    parts = [f"default: {names.get(view.default_id or '', 'none')}"]
    for label, chosen in (
        ("investigations", view.investigation_id),
        ("simple work", view.simple_id),
    ):
        if chosen:
            parts.append(f"{label}: {names[chosen]}")
    if view.fallback:
        parts.append("falls back to the default")
    if view.daily_tokens:
        parts.append(f"{view.daily_tokens} tokens a day")
    if view.daily_cost:
        parts.append(f"${view.daily_cost:g} a day")
    return ", ".join(parts)


@router.post("/ai/connections", response_model=AISettingsOut, status_code=status.HTTP_201_CREATED)
async def add_connection(
    body: ConnectionIn, session: SessionDep, base: SettingsDep, admin: AdminUser
) -> AISettingsOut:
    try:
        row = await ai.save_connection(session, base, body)
    except ai.AIError as exc:
        raise _refused(exc) from exc
    await _record_connection(session, admin.username, "add", row.name, row.model)
    return await ai.view(session, base)


@router.post("/ai/connections/test", response_model=TestResult)
async def test_connection_values(
    body: ConnectionTestIn, session: SessionDep, base: SettingsDep
) -> TestResult:
    """Test the values in the form before they are saved."""
    values = ConnectionIn(**body.model_dump(exclude={"id"}))
    try:
        return await ai.test_values(session, base, values, body.id)
    except (ai.AIError, LookupError) as exc:
        return TestResult(ok=False, message=str(exc.args[0]))


@router.put("/ai/connections/{connection_id}", response_model=AISettingsOut)
async def edit_connection(
    connection_id: str,
    body: ConnectionIn,
    session: SessionDep,
    base: SettingsDep,
    admin: AdminUser,
) -> AISettingsOut:
    """Change a connection. A key left out keeps the saved one, unless the provider or the
    endpoint changed."""
    try:
        row = await ai.save_connection(session, base, body, connection_id)
    except (ai.AIError, LookupError) as exc:
        raise _refused(exc) from exc
    await _record_connection(session, admin.username, "edit", row.name, row.model)
    return await ai.view(session, base)


@router.delete("/ai/connections/{connection_id}", response_model=AISettingsOut)
async def remove_connection(
    connection_id: str, session: SessionDep, base: SettingsDep, admin: AdminUser
) -> AISettingsOut:
    try:
        name = await ai.remove_connection(session, base, connection_id)
    except (ai.AIError, LookupError) as exc:
        raise _refused(exc) from exc
    await _record_connection(session, admin.username, "remove", name)
    return await ai.view(session, base)


@router.post("/ai/connections/{connection_id}/test", response_model=TestResult)
async def test_connection(connection_id: str, session: SessionDep, base: SettingsDep) -> TestResult:
    """Test a saved connection, or the one from the environment, as it is used."""
    try:
        return await ai.test_saved(session, base, connection_id)
    except LookupError as exc:
        raise _refused(exc) from exc


async def _record_connection(
    session: AsyncSession, admin: str, what: str, name: str, model: str | None = None
) -> None:
    await audit.record(session, admin, f"settings.ai.connection.{what}", target=name, detail=model)


@router.get("/ai/usage", response_model=usage.UsageReport)
async def ai_usage(
    session: SessionDep, days: Annotated[int, Query(ge=1, le=90)] = 30
) -> usage.UsageReport:
    """What the models used and cost: per day, connection, kind of task and investigation."""
    return await usage.report(session, days)


async def _forget_clusters(session: AsyncSession, cluster_ids: Iterable[str]) -> None:
    """These clusters were removed: what KubeiQ remembers or shares of them goes too."""
    ids = set(cluster_ids)
    await memory.forget_clusters(session, ids)
    await sharing.forget_clusters(session, ids)
    await products.forget_clusters(session, ids)


def _kubeconfig_out(row: repository.StoredKubeconfig) -> KubeconfigOut:
    _, contexts, warnings = kubeconfigs.inspect(decrypt(row.content))
    return KubeconfigOut(
        id=row.id, name=row.name, contexts=contexts, warnings=warnings, created_at=row.created_at
    )


@router.get("/kubeconfigs", response_model=list[KubeconfigOut])
async def list_kubeconfigs(session: SessionDep) -> list[KubeconfigOut]:
    return [_kubeconfig_out(row) for row in await repository.list_kubeconfigs(session)]


@router.post(
    "/kubeconfigs",
    response_model=KubeconfigOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[SelfHostedOnly],
)
async def add_kubeconfig(
    body: KubeconfigIn, session: SessionDep, admin: AdminUser
) -> KubeconfigOut:
    try:
        kubeconfigs.inspect(body.content, strict=True)
    except kubeconfigs.InvalidKubeconfigError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    try:
        row = await repository.add_kubeconfig(session, body.name, encrypt(body.content))
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"'{body.name}' already exists") from exc
    await service.sync_uploaded_clusters(session)
    await audit.record(session, admin.username, "settings.kubeconfig.add", target=body.name)
    contexts = kubeconfigs.inspect(body.content)[1]
    ids = [get_uploaded_source().make_id(f"{body.name}/{c}") for c in contexts]
    await membership.add_to_project(session, body.project_id, ids)
    return _kubeconfig_out(row)


@router.delete("/kubeconfigs/{kubeconfig_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kubeconfig(
    kubeconfig_id: str, session: SessionDep, admin: AdminUser, force: bool = False
) -> None:
    before = {c.id for c in get_uploaded_source().list_clusters()}
    for row in await repository.list_kubeconfigs(session):
        if row.id == kubeconfig_id:
            contexts = kubeconfigs.inspect(decrypt(row.content))[1]
            mine = {get_uploaded_source().make_id(f"{row.name}/{c}") for c in contexts}
            await give_back(session, mine, admin.username, force)
    if not await repository.delete_kubeconfig(session, kubeconfig_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Kubeconfig not found")
    await service.sync_uploaded_clusters(session)
    left = {c.id for c in get_uploaded_source().list_clusters()}
    await _forget_clusters(session, before - left)
    await audit.record(session, admin.username, "settings.kubeconfig.delete", target=kubeconfig_id)


class Visibility(BaseModel):
    cluster_id: str = Field(max_length=512)
    hidden: bool


@router.put("/clusters/hidden", status_code=status.HTTP_204_NO_CONTENT)
async def hide_cluster(body: Visibility, session: SessionDep, admin: AdminUser) -> None:
    """Hide a cluster KubeiQ should not use (server kubeconfig contexts cannot be removed)."""
    await membership.set_hidden(session, body.cluster_id, body.hidden)
    await audit.record(
        session,
        admin.username,
        "settings.cluster.hide" if body.hidden else "settings.cluster.show",
        cluster_id=body.cluster_id,
    )


class ClusterMetaIn(meta.ClusterMeta):
    cluster_id: str = Field(min_length=1, max_length=512)


@router.put("/clusters/meta", response_model=meta.ClusterMeta)
async def put_cluster_meta(
    body: ClusterMetaIn, session: SessionDep, admin: AdminUser
) -> meta.ClusterMeta:
    """A cluster's display name, labels, default namespace and usage thresholds."""
    settings = meta.ClusterMeta(**body.model_dump(exclude={"cluster_id"}))
    await meta.save(session, body.cluster_id, settings)
    await audit.record(
        session,
        admin.username,
        "settings.cluster.edit",
        cluster_id=body.cluster_id,
        detail=", ".join(label.name for label in settings.labels) or None,
    )
    return settings


async def _token_entry(session: AsyncSession, name: str) -> dict[str, Any] | None:
    return next((e for e in await service.load_token_clusters(session) if e["name"] == name), None)


async def _test_token(body: TokenClusterIn, token: str) -> ClusterStatus:
    try:
        # In a thread: on KubeiQ Cloud the address is looked up first.
        client = await asyncio.to_thread(
            get_token_source().client_for, body.name, body.server, token, body.ca
        )
    except hosted.NotPublicAddressError as exc:
        return ClusterStatus(reachable=False, error=describe_error(exc))
    return await test_client(client, PROBE_TIMEOUT_SECONDS + 2)


@router.post("/token-clusters/test", response_model=ClusterStatus)
async def test_token_cluster(body: TokenClusterIn, session: SessionDep) -> ClusterStatus:
    """Test an API server + token before saving: reachable, trusted and readable."""
    saved = await _token_entry(session, body.name)
    token = body.token or (decrypt(saved["token"]) if saved else None)
    if not token:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Paste the token to test it")
    return await _test_token(body, token)


def _usable(result: ClusterStatus) -> None:
    if not result.reachable:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, result.error or "Unreachable")
    if result.can_read is False:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "The token works but cannot read the cluster. Bind it to the kubeiq-readonly role",
        )


@router.post("/token-clusters", response_model=ClusterStatus, status_code=status.HTTP_201_CREATED)
async def add_token_cluster(
    body: TokenClusterIn, session: SessionDep, admin: AdminUser
) -> ClusterStatus:
    """Connect with an API server address and a ServiceAccount token, tested before saving."""
    if await _token_entry(session, body.name):
        raise HTTPException(status.HTTP_409_CONFLICT, f"'{body.name}' already exists")
    if not body.token:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Paste the token")
    result = await _test_token(body, body.token)
    _usable(result)
    entries = await service.load_token_clusters(session)
    entries.append(
        {
            "name": body.name,
            "server": body.server,
            "token": encrypt(body.token),
            "ca": body.ca,
            "namespace": body.namespace,
            "created_at": datetime.now(UTC).isoformat(),
        }
    )
    await service.save_token_clusters(session, entries)
    cluster_id = get_token_source().make_id(body.name)
    await membership.add_to_project(session, body.project_id, [cluster_id])
    await audit.record(session, admin.username, "settings.cluster.add", cluster_id=cluster_id)
    return result


@router.put("/token-clusters/{name}", response_model=ClusterStatus)
async def update_token_cluster(
    name: str, body: TokenClusterIn, session: SessionDep, admin: AdminUser
) -> ClusterStatus:
    """Replace the address, token or CA. A missing token keeps the saved one."""
    saved = await _token_entry(session, name)
    if saved is None or body.name != name:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cluster not found")
    token = body.token or decrypt(saved["token"])
    result = await _test_token(body, token)
    _usable(result)
    saved.update(server=body.server, token=encrypt(token), ca=body.ca, namespace=body.namespace)
    entries = [
        saved if e["name"] == name else e for e in await service.load_token_clusters(session)
    ]
    await service.save_token_clusters(session, entries)
    await audit.record(session, admin.username, "settings.cluster.edit", cluster_id=f"token:{name}")
    return result


@router.delete("/token-clusters/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_token_cluster(
    name: str, session: SessionDep, admin: AdminUser, force: bool = False
) -> None:
    entries = await service.load_token_clusters(session)
    kept = [e for e in entries if e["name"] != name]
    if len(kept) == len(entries):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Cluster not found")
    await give_back(session, {get_token_source().make_id(name)}, admin.username, force)
    await service.save_token_clusters(session, kept)
    cluster_id = get_token_source().make_id(name)
    await membership.remove(session, cluster_id)
    await meta.forget(session, cluster_id)
    await _forget_clusters(session, [cluster_id])
    await audit.record(session, admin.username, "settings.cluster.remove", cluster_id=cluster_id)


def _held_out(found: list[products.Holding]) -> list[HeldOut]:
    return [
        HeldOut(product=h.product, cluster_id=h.cluster_id, what=h.what, restore=h.restore)
        for h in found
    ]


@router.get("/changes", response_model=ChangesSettings)
async def get_changes(session: SessionDep) -> ChangesSettings:
    return ChangesSettings(
        enabled=await service.changes_enabled(session),
        held=_held_out(await products.held(session)),
    )


@router.put("/changes", response_model=ChangesSettings)
async def put_changes(
    body: ChangesSettings, session: SessionDep, admin: AdminUser
) -> ChangesSettings:
    """Turning changes off first gives back what KubeiQ holds (ADRs 0063, 0065): once it is off,
    KubeiQ writes nothing to any cluster, so nothing could be woken or put back."""
    by_hand: list[str] = []
    if not body.enabled and await service.changes_enabled(session):
        by_hand = await give_back(session, None, admin.username, body.force)
    await repository.put_value(session, repository.CHANGES_KEY, {"enabled": body.enabled})
    detail = "on" if body.enabled else "off"
    if by_hand:
        detail += ". Left as it was, to restore by hand: " + "; ".join(by_hand)
    await audit.record(session, admin.username, "settings.changes", detail=detail[:2000])
    return ChangesSettings(enabled=body.enabled, held=_held_out(await products.held(session)))


@router.get("/registry-lookup", response_model=RegistrySettings)
async def get_registry_lookup(session: SessionDep, base: SettingsDep) -> RegistrySettings:
    return RegistrySettings(enabled=await service.registry_lookup(session, base))


@router.put("/registry-lookup", response_model=RegistrySettings)
async def put_registry_lookup(
    body: RegistrySettings, session: SessionDep, admin: AdminUser
) -> RegistrySettings:
    """Whether scans may ask public registries for existing tags (ADR 0030)."""
    await repository.put_value(session, repository.REGISTRY_KEY, body.model_dump())
    await audit.record(
        session,
        admin.username,
        "settings.registry_lookup",
        detail="on" if body.enabled else "off",
    )
    return body


@router.get("/sharing", response_model=SharingSettings)
async def get_sharing(session: SessionDep) -> SharingSettings:
    return SharingSettings(enabled=await service.sharing_enabled(session))


@router.put("/sharing", response_model=SharingSettings)
async def put_sharing(
    body: SharingSettings, session: SessionDep, admin: AdminUser
) -> SharingSettings:
    """Whether people may make public links to reports (ADR 0029). Turning it off ends every link
    at once and for good: turning it on again does not bring them back."""
    was = await service.sharing_enabled(session)
    await repository.put_value(session, repository.SHARING_KEY, body.model_dump())
    # Also when it goes on: one made in the moment it went off must not come alive now.
    ended = 0 if was and body.enabled else await sharing.forget_all(session)
    detail = "on"
    if not body.enabled:
        detail = f"off, {ended} link{'' if ended == 1 else 's'} ended" if ended else "off"
    await audit.record(session, admin.username, "settings.sharing", detail=detail)
    return body


async def _gke_view(gke: GkeSource) -> GkeSettingsOut:
    identity = await asyncio.to_thread(gke.identity)
    return GkeSettingsOut(identity=identity, projects=gke.status())


@router.get("/gke", response_model=GkeSettingsOut, dependencies=[SelfHostedOnly])
async def get_gke(gke: GkeDep) -> GkeSettingsOut:
    return await _gke_view(gke)


@router.put("/gke", response_model=GkeSettingsOut, dependencies=[SelfHostedOnly])
async def put_gke(
    body: GkeSettingsIn, session: SessionDep, gke: GkeDep, admin: AdminUser
) -> GkeSettingsOut:
    """Save the Google Cloud projects to read GKE clusters from, and list their clusters now."""
    unique = list({p.project_id: p for p in body.projects}.values())
    await repository.put_value(
        session, repository.GKE_KEY, {"projects": [p.model_dump() for p in unique]}
    )
    known = {c.id for c in gke.list_clusters()}
    gke.set_projects(unique)
    await asyncio.to_thread(gke.discover)
    # Only clusters of a project taken out: one that is missing because Google did not answer
    # is still there.
    kept = tuple(gke.make_id(f"{p.project_id}/") for p in unique)
    await _forget_clusters(session, [cid for cid in known if not cid.startswith(kept)])
    found = [c.id for c in gke.list_clusters() if c.id not in known]
    await membership.add_to_project(session, None, found)
    await audit.record(
        session,
        admin.username,
        "settings.gke",
        detail=", ".join(p.project_id for p in unique) or None,
    )
    return await _gke_view(gke)


@router.post("/gke/check", response_model=GkeProjectCheck, dependencies=[SelfHostedOnly])
async def check_gke(body: GkeProject, gke: GkeDep) -> GkeProjectCheck:
    """Before a project is added: can KubeiQ list its clusters, reach them and read them?"""
    try:
        found = await asyncio.to_thread(gke.preview, body)
    except GkeError as exc:
        return GkeProjectCheck(project_id=body.project_id, error=str(exc))

    async def check(cluster: Any, client: Any) -> GkeClusterCheck:
        result = GkeClusterCheck(name=cluster.name, location=cluster.location)
        try:
            info = await asyncio.to_thread(
                VersionApi(client).get_code, _request_timeout=PROBE_TIMEOUT_SECONDS
            )
        except Exception as exc:
            result.error = describe_error(exc, f"https://{cluster.server}")
            return result
        status_ = await probe_read(client, ClusterStatus(reachable=True, version=info.git_version))
        return result.model_copy(
            update=status_.model_dump(include={"reachable", "version", "can_read"})
        )

    clusters = await asyncio.gather(*(check(c, client) for c, client in found))
    return GkeProjectCheck(project_id=body.project_id, clusters=list(clusters))


async def _save_cloud[S: BaseModel, C: CloudCluster](
    session: AsyncSession, source: CloudSource[S, C], key: str, scopes: list[S], username: str
) -> None:
    """Save which parts of a cloud to read clusters from, and list their clusters now."""
    unique = list({source.key(s): s for s in scopes}.values())
    await repository.put_value(session, key, {"scopes": [s.model_dump() for s in unique]})
    known = {c.id for c in source.list_clusters()}
    source.set_scopes(unique)
    # Of a scope taken out. One that is missing because the cloud did not answer is still there.
    dropped = known - {c.id for c in source.list_clusters()}
    await asyncio.to_thread(source.discover)
    now = {c.id for c in source.list_clusters()}
    await _forget_clusters(session, dropped - now)
    await membership.add_to_project(session, None, sorted(now - known))
    await audit.record(
        session,
        username,
        f"settings.{source.method.value}",
        detail=", ".join(source.key(s) for s in unique) or None,
    )


async def _check_cloud[S: BaseModel, C: CloudCluster](
    source: CloudSource[S, C], scope: S, connect_url: str
) -> CloudCheck:
    """Before it is saved: can KubeiQ list the clusters, reach them and read them? What is
    missing comes with its commands."""
    try:
        found = await asyncio.to_thread(source.find, scope)
    except CloudError as exc:
        return CloudCheck(error=str(exc), commands=exc.commands)

    async def grant(cluster: C) -> list[str]:
        try:
            return await asyncio.to_thread(source.grant, cluster, connect_url)
        except CloudError:
            return []  # the reason is already on the cluster

    async def check(cluster: C) -> CloudClusterCheck:
        status_ = await test_client(
            source.client(cluster), explain=partial(source.explain_for, cluster)
        )
        return CloudClusterCheck(
            name=cluster.name,
            location=cluster.location,
            **status_.model_dump(),
            commands=await grant(cluster) if status_.can_read is False else [],
        )

    checked = await asyncio.gather(*(check(c) for c in found.clusters))
    blocked = [
        CloudClusterCheck(
            name=b.cluster.name,
            location=b.cluster.location,
            can_read=False,
            error=b.reason,
            commands=await grant(b.cluster) if b.grant else [],
        )
        for b in found.blocked
    ]
    return CloudCheck(clusters=sorted([*checked, *blocked], key=lambda c: (c.location, c.name)))


async def _eks_view(eks: EksSource) -> EksSettingsOut:
    return EksSettingsOut(
        identity=await asyncio.to_thread(eks.identity),
        scopes=[EksScopeStatus(**s.model_dump(), **eks.status(s).model_dump()) for s in eks.scopes],
    )


@router.get("/eks", response_model=EksSettingsOut, dependencies=[SelfHostedOnly])
async def get_eks(eks: EksDep) -> EksSettingsOut:
    return await _eks_view(eks)


@router.put("/eks", response_model=EksSettingsOut, dependencies=[SelfHostedOnly])
async def put_eks(
    body: EksSettingsIn, session: SessionDep, eks: EksDep, admin: AdminUser
) -> EksSettingsOut:
    """The AWS regions to read EKS clusters from, with the machine's role or one it assumes."""
    await _save_cloud(session, eks, repository.EKS_KEY, body.scopes, admin.username)
    return await _eks_view(eks)


@router.post("/eks/check", response_model=CloudCheck, dependencies=[SelfHostedOnly])
async def check_eks(body: EksScope, request: Request, eks: EksDep) -> CloudCheck:
    return await _check_cloud(eks, body, f"{base_url(request)}/api/v1/connect.sh")


async def _aks_view(aks: AksSource) -> AksSettingsOut:
    return AksSettingsOut(
        identity=await asyncio.to_thread(aks.identity),
        scopes=[AksScopeStatus(**s.model_dump(), **aks.status(s).model_dump()) for s in aks.scopes],
    )


@router.get("/aks", response_model=AksSettingsOut, dependencies=[SelfHostedOnly])
async def get_aks(aks: AksDep) -> AksSettingsOut:
    return await _aks_view(aks)


@router.put("/aks", response_model=AksSettingsOut, dependencies=[SelfHostedOnly])
async def put_aks(
    body: AksSettingsIn, session: SessionDep, aks: AksDep, admin: AdminUser
) -> AksSettingsOut:
    """The Azure subscriptions to read AKS clusters from, with the machine's managed identity."""
    await _save_cloud(session, aks, repository.AKS_KEY, body.scopes, admin.username)
    return await _aks_view(aks)


@router.post("/aks/check", response_model=CloudCheck, dependencies=[SelfHostedOnly])
async def check_aks(body: AksScope, request: Request, aks: AksDep) -> CloudCheck:
    return await _check_cloud(aks, body, f"{base_url(request)}/api/v1/connect.sh")


def _google_view(saved: dict[str, Any], request: Request) -> GoogleSettingsOut:
    secret = saved["client_secret"]
    return GoogleSettingsOut(
        enabled=saved["enabled"],
        client_id=saved["client_id"],
        client_secret_set=bool(secret),
        client_secret_hint=decrypt(secret)[-4:] if secret else None,
        redirect_uri=str(request.url_for("google_callback")),
    )


@router.get("/google", response_model=GoogleSettingsOut)
async def get_google(request: Request, session: SessionDep) -> GoogleSettingsOut:
    return _google_view(await google.load_settings(session), request)


@router.put("/google", response_model=GoogleSettingsOut)
async def put_google(
    body: GoogleSettingsIn, request: Request, session: SessionDep, admin: AdminUser
) -> GoogleSettingsOut:
    """Sign in with Google: the OAuth client. Only people allowed under Users can sign in."""
    current = await google.load_settings(session)
    saved = {
        "enabled": body.enabled,
        "client_id": body.client_id.strip(),
        "client_secret": current["client_secret"]
        if body.client_secret is None
        else (encrypt(body.client_secret.strip()) if body.client_secret.strip() else None),
    }
    if saved["enabled"] and not (saved["client_id"] and saved["client_secret"]):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Add the client ID and secret to turn it on"
        )
    await repository.put_value(session, repository.GOOGLE_KEY, saved)
    await audit.record(
        session, admin.username, "settings.google", detail="on" if saved["enabled"] else "off"
    )
    return _google_view(saved, request)


@router.get("/two-factor", response_model=TwoFactorPolicy)
async def get_two_factor(session: SessionDep) -> TwoFactorPolicy:
    return TwoFactorPolicy(required=await two_factor.required(session))


@router.put("/two-factor", response_model=TwoFactorPolicy)
async def put_two_factor(
    body: TwoFactorPolicy, session: SessionDep, admin: AdminUser
) -> TwoFactorPolicy:
    """Require two-factor of everyone with a password, from their next sign-in on."""
    await repository.put_value(session, repository.TWO_FACTOR_KEY, body.model_dump())
    if not body.required:  # nobody is held at the setup screen any more
        await session.execute(
            update(AuthSession).where(AuthSession.setup_only.is_(True)).values(setup_only=False)
        )
        await session.commit()
    await audit.record(
        session,
        admin.username,
        "settings.two_factor",
        detail="required" if body.required else "optional",
    )
    return body


@router.get("/notifications", response_model=NotificationsOut)
async def get_notifications(session: SessionDep) -> NotificationsOut:
    return notify.view(await notify.load(session))


@router.post("/notifications/channels", response_model=NotificationsOut)
async def save_channel(body: ChannelIn, session: SessionDep, admin: AdminUser) -> NotificationsOut:
    """Add a channel, or replace one (by id). Secrets left out keep their saved values."""
    doc = await notify.load(session)
    existing = next((c for c in doc["channels"] if c["id"] == body.id), None) if body.id else None
    if body.id and existing is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found")
    try:
        channel = notify.merge_channel(existing, body)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    doc["channels"] = [channel if c["id"] == channel["id"] else c for c in doc["channels"]]
    if existing is None:
        doc["channels"].append(channel)
    await repository.put_value(session, notify.KEY, doc)
    await audit.record(
        session, admin.username, "settings.notifications.channel", target=channel["name"]
    )
    return notify.view(doc)


@router.delete("/notifications/channels/{channel_id}", response_model=NotificationsOut)
async def delete_channel(
    channel_id: str, session: SessionDep, admin: AdminUser
) -> NotificationsOut:
    doc = await notify.load(session)
    doc["channels"] = [c for c in doc["channels"] if c["id"] != channel_id]
    await repository.put_value(session, notify.KEY, doc)
    await audit.record(
        session, admin.username, "settings.notifications.channel.delete", target=channel_id
    )
    return notify.view(doc)


@router.put("/notifications/rules", response_model=NotificationsOut)
async def save_rules(body: Rules, session: SessionDep, admin: AdminUser) -> NotificationsOut:
    doc = await notify.load(session)
    doc["rules"] = body.model_dump()
    await repository.put_value(session, notify.KEY, doc)
    await audit.record(session, admin.username, "settings.notifications.rules")
    return notify.view(doc)


class ChannelTest(BaseModel):
    channel_id: str


@router.post("/notifications/test", response_model=TestResult)
async def test_channel(body: ChannelTest, session: SessionDep, admin: AdminUser) -> TestResult:
    doc = await notify.load(session)
    channel = next((c for c in doc["channels"] if c["id"] == body.channel_id), None)
    if channel is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found")
    alert = Alert(
        key="test",
        rule="cluster.unreachable",
        cluster_id=None,
        cluster=None,
        title="KubeiQ test message",
        text=f"Sent by {admin.username} from Settings. Alerts will look like this.",
    )
    error = await notify.deliver(channel, alert)
    return TestResult(ok=error is None, message=error or "Sent")


class ClusterAlertsIn(ClusterAlerts):
    cluster_id: str = Field(min_length=1, max_length=512)


@router.get("/clusters/alerts", response_model=ClusterAlerts)
async def get_cluster_alerts(cluster_id: str, session: SessionDep) -> ClusterAlerts:
    return notify.routing(await session.get(ClusterSetting, (DEFAULT_ORG, cluster_id)))


@router.put("/clusters/alerts", response_model=ClusterAlerts)
async def put_cluster_alerts(
    body: ClusterAlertsIn, session: SessionDep, admin: AdminUser
) -> ClusterAlerts:
    """Which channels a cluster sends to, and for which rules (None: all)."""
    rows = await meta.seen(session, [body.cluster_id])
    routing = ClusterAlerts(channels=body.channels, events=body.events)
    rows[body.cluster_id].alerts = routing.model_dump()
    await session.commit()
    await audit.record(
        session, admin.username, "settings.cluster.alerts", cluster_id=body.cluster_id
    )
    return routing


@router.get("/general", response_model=WorkspaceSettings)
async def get_general(session: SessionDep) -> WorkspaceSettings:
    return WorkspaceSettings(**(await repository.get_value(session, repository.GENERAL_KEY) or {}))


@router.put("/general", response_model=WorkspaceSettings)
async def put_general(
    body: WorkspaceSettings, session: SessionDep, admin: AdminUser
) -> WorkspaceSettings:
    await repository.put_value(session, repository.GENERAL_KEY, body.model_dump())
    await audit.record(session, admin.username, "settings.general")
    return body


def _confirm(body: DangerIn, phrase: str) -> None:
    if body.confirm.strip().lower() != phrase:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f'Type "{phrase}" to confirm')


@router.post("/danger/clear-activity", status_code=status.HTTP_204_NO_CONTENT)
async def clear_activity(body: DangerIn, session: SessionDep, admin: AdminUser) -> None:
    """Delete the activity log. The clearing itself is recorded as the first new entry."""
    _confirm(body, "clear activity")
    await session.execute(delete(AuditEvent).where(AuditEvent.org_id == DEFAULT_ORG))
    await session.commit()
    await audit.record(session, admin.username, "settings.activity.clear")


async def _remove_clusters(session: AsyncSession) -> int:
    """Remove every cluster added in Settings (files, tokens, clouds, agents) and take all
    clusters out of the projects. The server's own kubeconfig cannot be removed here."""
    removed = 0
    for row in await repository.list_kubeconfigs(session):
        await session.delete(row)
        removed += 1
    await session.commit()
    await service.sync_uploaded_clusters(session)
    tokens = await service.load_token_clusters(session)
    removed += len(tokens)
    await service.save_token_clusters(session, [])
    await repository.put_value(session, repository.GKE_KEY, {"projects": []})
    get_gke_source().set_projects([])
    for key in (repository.EKS_KEY, repository.AKS_KEY):
        await repository.put_value(session, key, {"scopes": []})
    get_eks_source().set_scopes([])
    get_aks_source().set_scopes([])
    for agent in await agents.list_rows(session):
        await get_hub().disconnect(agent.name, "removed")
        await agents.delete(session, agent)
        removed += 1
    for project in await auth_repository.list_projects(session):
        project.scopes = []
    await session.execute(delete(ClusterSetting).where(ClusterSetting.org_id == DEFAULT_ORG))
    await session.commit()
    listed = {c.id for c in get_registry().list_clusters()}
    await memory.forget_unlisted(session, listed)
    await sharing.forget_unlisted(session, listed)
    return removed


@router.post("/danger/remove-clusters", status_code=status.HTTP_204_NO_CONTENT)
async def remove_clusters(body: DangerIn, session: SessionDep, admin: AdminUser) -> None:
    _confirm(body, "remove clusters")
    removed = await _remove_clusters(session)
    await audit.record(session, admin.username, "settings.clusters.remove-all", detail=str(removed))


# What a workspace reset does not empty: the activity log, what the AI models used today (the daily
# cap still counts), and the users, whose rows are removed one by one to keep the built-in admin.
_KEPT = {
    "audit_events",
    "model_usage",
    "model_usage_details",
    "model_holds",
    "users",
    "auth_sessions",
    "two_factor",
    "backup_codes",
    "sign_in_challenges",
}


@router.post("/danger/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_workspace(
    body: DangerIn, session: SessionDep, admin: AdminUser, base: SettingsDep
) -> None:
    """Back to a fresh install: clusters, projects, users (except the built-in admin), settings,
    investigations, incidents, security results and conversations go. The activity log stays, with
    this reset in it."""
    _confirm(body, "reset workspace")
    await _remove_clusters(session)
    # Everything not named in _KEPT goes, so a new table can never be forgotten here.
    for table in reversed(Base.metadata.sorted_tables):
        if table.name not in _KEPT:
            await session.execute(delete(table))
    for user in await auth_repository.list_users(session):
        # On KubeiQ Cloud the customer has no master key: the admin who resets stays, or nobody
        # could sign in afterwards.
        kept = user.username == base.admin_username or (base.hosted and user.id == admin.user_id)
        if not kept:
            await auth_repository.delete_user_sessions(session, user.id)
            await two_factor.remove(session, user.id)
            await session.delete(user)
    await session.commit()
    await plan.load(session)  # a license key saved in Settings went with the settings
    await audit.record(session, admin.username, "settings.reset")


@router.get("/about", response_model=AboutOut)
async def about(base: SettingsDep, session: SessionDep) -> AboutOut:
    local = get_local_source()
    return AboutOut(
        build=os.environ.get("KUBEIQ_BUILD") or None,
        started_at=STARTED_AT,
        python=platform.python_version(),
        clusters=len(get_registry().list_clusters()),
        users=await auth_repository.count_users(session),
        version=__version__,
        database="PostgreSQL" if base.database_url.startswith("postgres") else "SQLite",
        secrets="Encrypted with a key of this workspace alone"
        if base.hosted
        else "Encrypted with KUBEIQ_SECRET_KEY"
        if base.secret_key
        else "Encrypted with a key generated on this server",
        local_kubeconfig=LocalKubeconfig(path="", contexts=0)
        if base.hosted  # the server is ours; its files are nobody's business
        else LocalKubeconfig(
            path=str(local.path), contexts=len(local.list_clusters()), error=local.error
        ),
    )
