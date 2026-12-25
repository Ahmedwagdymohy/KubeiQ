"""Helm releases, read-only and from metadata alone (ADR 0034).

Helm keeps every revision of a release in a Secret, whose payload holds the chart's values. KubeiQ
never asks for that payload: the labels Helm puts on the Secret say which release, revision and
status it is, and the annotations on the release's own objects say what belongs to it.
"""

from kubeiq.products.manager.helm.models import ReleaseDetail, ReleaseList
from kubeiq.products.manager.helm.service import release, releases

__all__ = ["ReleaseDetail", "ReleaseList", "release", "releases"]
