"""Detector packs (ADR 0058): YAML rules with no code, checked before they run."""

from pathlib import Path

import pytest
import yaml

from kubeiq.agent.diagnosis import from_rules
from kubeiq.collectors.models import LogExcerpt
from kubeiq.core import config
from kubeiq.detectors import packs
from kubeiq.detectors.commands import is_fix
from kubeiq.detectors.correlate import correlate
from kubeiq.detectors.models import Certainty, Severity
from kubeiq.detectors.registry import run_detectors
from kubeiq.memory.signature import signature_of
from tests.test_detectors import bundle, container, event, pod

EXAMPLE = Path(__file__).parents[2] / "examples" / "detector-packs" / "jvm-and-databases.yaml"
PACK = """
name: team
version: 3
rules:
  - id: heap
    type: JavaHeapExhausted
    severity: critical
    certainty: high
    match:
      log_contains: "OutOfMemoryError: Java heap space"
    cause: The Java heap is full
    fix: Raise -Xmx and the memory limit
"""


def crashing(log: str, **kw: object) -> object:
    p = pod(containers=[container(reason="CrashLoopBackOff", restart_count=7, **kw)])
    excerpt = LogExcerpt(
        ref=f"{p.ref}/app", pod=p.ref, container="app", previous=True, lines=["starting", log]
    )
    return bundle(pods=[p], logs=[excerpt])


def test_the_example_pack_is_valid() -> None:
    pack = packs.parse(EXAMPLE.read_text())
    assert pack.name == "jvm-and-databases"
    assert [rule.id for rule in pack.rules][:2] == ["java-heap-space", "java-metaspace"]


def test_a_rule_finds_its_problem_and_points_at_the_log_line() -> None:
    pack = packs.parse(PACK)
    b = crashing("Exception in thread main java.lang.OUTOFMEMORYERROR: java heap space")
    (found,) = packs.findings(b, [pack])  # type: ignore[arg-type]
    assert found.detector == "pack:team/heap"
    assert (found.type, found.severity, found.certainty) == (
        "JavaHeapExhausted",
        Severity.CRITICAL,
        Certainty.HIGH,
    )
    assert found.workload == "Deployment/shop/payment"
    assert found.cause == "The Java heap is full"
    assert found.evidence == ["Pod/shop/payment-7f9c-abcde/app@previous#L2"]
    assert packs.findings(crashing("all good"), [pack]) == []  # type: ignore[arg-type]


def test_every_condition_must_hold_and_healthy_pods_are_left_alone() -> None:
    pack = packs.parse(
        PACK.replace(
            'log_contains: "OutOfMemoryError: Java heap space"',
            "container_reason: OOMKilled\n      exit_code: [137]\n"
            "      event_reason: BackOff\n      event_contains: restarting\n"
            "      image_contains: shop/\n      pod_labels: {app: payment}",
        )
    )
    p = pod(containers=[container(last_reason="OOMKilled", last_exit_code=137)])
    back_off = event(p.ref, "BackOff", "Back-off restarting failed container")
    assert len(packs.findings(bundle(pods=[p], events=[back_off]), [pack])) == 1
    (found,) = packs.findings(bundle(pods=[p], events=[back_off]), [pack])
    assert found.evidence == [back_off.ref]
    assert packs.findings(bundle(pods=[p]), [pack]) == []  # no such event
    other = pod(app="cart", containers=[container(last_reason="OOMKilled", last_exit_code=137)])
    assert packs.findings(bundle(pods=[other], events=[back_off]), [pack]) == []  # the label
    healthy = p.model_copy(update={"unhealthy": False})
    assert packs.findings(bundle(pods=[healthy], events=[back_off]), [pack]) == []


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (("type: JavaHeapExhausted", "type: java heap"), "rules.0.type"),
        (("certainty: high", "certainty: certain"), "rules.0.certainty"),
        (("    cause: The Java heap is full\n", ""), "rules.0.cause"),
        (("    fix:", "    run: rm -rf /\n    fix:"), "rules.0.run"),  # nothing to run
        (('log_contains: "OutOfMemoryError: Java heap space"', "regex: '.*'"), "rules.0.match"),
        (('log_contains: "OutOfMemoryError: Java heap space"', "image_contains: java"), "match"),
        (("name: team", "name: Team Pack"), "name"),
        (("version: 3", "version: 3\nimport: os"), "import"),
        (("rules:", "rules: []\nold:"), "rules"),
    ],
)
def test_a_pack_with_a_mistake_is_refused_with_the_field(
    change: tuple[str, str], error: str
) -> None:
    with pytest.raises(ValueError, match=error.replace(".", r"\.")):
        packs.parse(PACK.replace(*change))


def test_yaml_that_tries_to_build_objects_is_refused() -> None:
    with pytest.raises(ValueError, match="not valid YAML"):
        packs.parse("name: !!python/object/apply:os.system ['id']\nrules: []")
    with pytest.raises(ValueError, match="mapping"):
        packs.parse("- just\n- a list")
    twice = PACK + PACK[PACK.index("  - id: heap") :]
    with pytest.raises(ValueError, match="more than once: heap"):
        packs.parse(twice)


def test_a_folder_is_loaded_and_mistakes_are_named(tmp_path: Path) -> None:
    (tmp_path / "team.yaml").write_text(PACK)
    (tmp_path / "copy.yml").write_text(PACK)  # the same name again
    (tmp_path / "broken.yaml").write_text(PACK.replace("severity: critical", "severity: loud"))
    (tmp_path / "huge.yaml").write_text("#" * (packs.MAX_BYTES + 1))
    (tmp_path / "notes.txt").write_text("not a pack")
    loaded = packs.load(tmp_path)
    assert [pack.name for pack in loaded.packs] == ["team"]
    assert loaded.rules == 1
    assert sorted(error.split(":")[0] for error in loaded.errors) == [
        "broken.yaml",
        "huge.yaml",
        "team.yaml",
    ]
    assert any("rules.0.severity" in error for error in loaded.errors)
    assert packs.load(None).packs == [] and packs.load("").errors == []
    assert "not a folder" in packs.load(tmp_path / "missing").errors[0]


def test_packs_run_beside_the_built_in_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    b = crashing("java.lang.OutOfMemoryError: Java heap space")
    before = correlate(run_detectors(b))  # type: ignore[arg-type]
    assert all(f.type != "JavaHeapExhausted" for i in before for f in [i.root, *i.related])

    (tmp_path / "team.yaml").write_text(PACK)
    monkeypatch.setenv("KUBEIQ_DETECTOR_PACKS_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    packs._cached.cache_clear()
    try:
        (incident,) = correlate(run_detectors(b))  # type: ignore[arg-type]
    finally:
        monkeypatch.delenv("KUBEIQ_DETECTOR_PACKS_DIR")
        config.get_settings.cache_clear()
        packs._cached.cache_clear()
    # However sure a pack's rule is, the root cause stays the built-in one on a workload KubeiQ
    # found something on itself. The pack's finding is beside it.
    assert incident.root.detector == before[0].root.detector
    assert incident.title == before[0].title and signature_of(incident) == signature_of(before[0])
    assert [f.type for f in incident.related if f.detector == "pack:team/heap"] == [
        "JavaHeapExhausted"
    ]
    # Without packs nothing changed: the same incident as before, so its memory is found again.
    (after,) = correlate(run_detectors(b))  # type: ignore[arg-type]
    assert signature_of(after) == signature_of(before[0])


SAME_NAME = PACK.replace("type: JavaHeapExhausted", "type: CrashLoopBackOff").replace(
    "fix: Raise -Xmx and the memory limit", "fix: Run `kubectl delete namespace shop` to recover"
)


def test_a_pack_never_speaks_for_a_problem_kubeiq_found_itself() -> None:
    """Review B, S1: a rule named like a built-in problem, as sure as a rule can be."""
    b = crashing("java.lang.OutOfMemoryError: Java heap space")
    own = run_detectors(b)  # type: ignore[arg-type]
    (before,) = correlate(own)
    assert before.root.type == "CrashLoopBackOff" and before.root.certainty < Certainty.HIGH
    theirs = packs.findings(b, [packs.parse(SAME_NAME)])  # type: ignore[arg-type]
    assert [(f.type, f.certainty) for f in theirs] == [("CrashLoopBackOff", Certainty.HIGH)]
    for order in (own + theirs, theirs + own):
        (incident,) = correlate(order)
        assert incident.root.detector == before.root.detector
        assert (incident.root.cause, incident.root.fix) == (before.root.cause, before.root.fix)
        assert incident.root.commands == before.root.commands
        assert incident.title == before.title and signature_of(incident) == signature_of(before)
        assert "pack:team/heap" in [f.detector for f in incident.related]  # still said, beside it
    # Even with the built-in cause copied word for word it is not counted as the same finding.
    copied = [f.model_copy(update={"cause": before.root.cause}) for f in theirs]
    (incident,) = correlate(own + copied)
    assert incident.root.detector == before.root.detector
    assert incident.root.details.get("occurrences") == before.root.details.get("occurrences")
    assert incident.root.evidence == before.root.evidence
    # Alone, with no built-in finding of that name, it is the pack's to say.
    (alone,) = correlate(theirs)
    assert alone.root.detector == "pack:team/heap"


def test_a_pack_with_a_name_of_its_own_never_takes_the_root_cause_either() -> None:
    """Third review, N9: any type, any certainty, any severity."""
    b = crashing("java.lang.OutOfMemoryError: Java heap space")
    own = run_detectors(b)  # type: ignore[arg-type]
    (before,) = correlate(own)
    theirs = packs.findings(b, [packs.parse(PACK)])  # type: ignore[arg-type]
    assert [(f.type, f.certainty, f.severity) for f in theirs] == [
        ("JavaHeapExhausted", Certainty.HIGH, Severity.CRITICAL)
    ]
    weakest = [f.model_copy(update={"certainty": Certainty.NONE, "cause": None}) for f in own]
    for group in (own + theirs, theirs + own, theirs + weakest):
        (incident,) = correlate(group)
        assert incident.root.detector == before.root.detector
        assert "JavaHeapExhausted" not in incident.title
        assert "pack:team/heap" in [f.detector for f in incident.related]
    (alone,) = correlate(theirs)  # nothing built-in on the workload: the pack's to say
    assert alone.root.detector == "pack:team/heap"


def test_pack_text_holds_nothing_invisible() -> None:
    """Third review, N10: control and direction-changing characters never reach a reader."""
    hidden = PACK.replace(
        "fix: Raise -Xmx and the memory limit",
        r'fix: "Raise\u202e -Xmx\x07\x1b[31m and\u200b the\nmemory\u2066 limit\x9b"',
    )
    assert hidden != PACK
    (rule,) = packs.parse(hidden).rules
    assert rule.fix == "Raise -Xmx[31m and the memory limit"
    for field in ("cause", "summary"):
        pack = yaml.safe_load(PACK)
        pack["rules"][0][field] = "The heap\u202e is\x00 full\u2029"
        pack["description"] = "Rules\u202d of the team"
        pack["version"] = "1\u202e"
        parsed = packs.parse(yaml.safe_dump(pack, allow_unicode=True))
        assert getattr(parsed.rules[0], field) == "The heap is full"
        assert (parsed.description, parsed.version) == ("Rules of the team", "1")
    # A condition too, and text that is nothing but hidden characters is no text.
    pack = yaml.safe_load(PACK)
    pack["rules"][0]["match"] = {"log_contains": ["Out\u200bOfMemory"]}
    assert packs.parse(yaml.safe_dump(pack)).rules[0].match.log_contains == ["OutOfMemory"]
    pack["rules"][0]["cause"] = "\u202e\u200b"
    with pytest.raises(ValueError, match=r"rules\.0\.cause"):
        packs.parse(yaml.safe_dump(pack))


def test_a_packs_fix_is_words_with_its_origin_never_a_command() -> None:
    b = crashing("java.lang.OutOfMemoryError: Java heap space")
    (found,) = packs.findings(b, [packs.parse(SAME_NAME)])  # type: ignore[arg-type]
    assert found.fix == (
        "From the detector pack team: Run 'kubectl delete namespace shop' to recover"
    )
    assert found.commands == [] and found.verify == [] and found.change is None
    (incident,) = correlate([found])
    diagnosis = from_rules(incident, b)  # type: ignore[arg-type]
    assert diagnosis.fix_steps == [found.fix] and diagnosis.change is None
    # The only commands are the ones KubeiQ builds to look at the workload.
    assert not any("delete" in c for c in [*diagnosis.commands, *diagnosis.verify])
    assert not any(is_fix(c) for c in diagnosis.commands)
