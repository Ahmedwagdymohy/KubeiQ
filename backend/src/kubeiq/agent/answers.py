"""Commands in a model's free text (ADR 0040, point 6).

A chat answer is markdown that several readers show in their own way: the app, Slack, Teams. So it
is read once, here, and written again in one plain form that all of them read alike: every code
block closed and fenced the same way, no code that runs over a line. What was checked is then what
is shown.

In a shell block every line is held to the grammar of ``vetting.py``. In any other block, a line
that has a command in it is. In prose, code and whole lines that are a command are; a bare command
inside a sentence is looked for too, but prose has no grammar: that part is a second net, not a
proof.
"""

import re

from kubeiq.agent import vetting
from kubeiq.agent.untrusted import plain

LEFT_OUT = "[command left out: KubeiQ could not check it]"
MAX_CHARS = 20_000

_CONSOLES = {"console", "shell-session", "shellsession", "terminal", "session"}
_SHELLS = _CONSOLES | {
    *("bash", "sh", "shell", "zsh", "fish", "ksh", "dash", "ash"),
    *("powershell", "pwsh", "ps", "ps1", "cmd", "bat", "batch", "kubectl", "helm"),
}
_DATA = {"yaml", "yml", "json", "jsonc", "json5", "toml", "ini", "diff", "properties"}

_OPEN = re.compile(r"^\s*(?:(`{3,})([^`]*)|(~{3,})(.*))$")
_LANGUAGE = re.compile(r"^[^\w]*([\w-]*)")
_BULLET = re.compile(r"^\s*(?:(?:[-*•+]|\d+[.)])\s+)?")
# "$", as the app reads it; or what else a terminal shows before a command.
_DOLLAR = re.compile(r"^\s*\$(?=[\s\w./~]|$)(?![A-Z_]+\b)\s*")
_PROMPT = re.compile(
    r"^\s*(?:(?:\([\w.-]{1,40}\)\s*)?\[?[\w.-]{1,60}@[\w.-]{1,60}[^#$%>]{0,80}[#$%>]|"
    r"PS\s[^>]{0,80}>|[#%>\u276f\u279c])\s*"
)
_COMMENT = re.compile(r"\s+#(?:\s+|$)")
_PLAIN = re.compile(r"[\w\s.,:'()/%+=-]*")

_TOOLS = {
    *(
        "kubectl",
        "k",
        "oc",
        "helm",
        "helmfile",
        "kustomize",
        "kubeadm",
        "istioctl",
        "argocd",
        "flux",
    ),
    *("docker", "podman", "nerdctl", "crictl", "ctr", "etcdctl", "minikube", "k3s", "velero"),
    *("gcloud", "gsutil", "aws", "eksctl", "az", "doctl", "terraform", "ansible", "vault"),
    *("curl", "wget", "nc", "ncat", "ssh", "scp", "rsync", "socat", "telnet"),
    *("bash", "sh", "zsh", "dash", "ksh", "python", "python2", "python3", "perl", "ruby", "php"),
    *("pwsh", "powershell", "iex", "iwr", "invoke-expression", "invoke-webrequest"),
    *("rm", "dd", "chmod", "chown", "mkfs", "fdisk", "systemctl", "journalctl", "iptables"),
    *("nsenter", "chroot", "kill", "pkill", "killall", "crontab", "useradd", "base64"),
    *("mv", "cp", "tee", "psql", "mysql", "mongosh", "redis-cli", "apt", "apt-get", "yum", "apk"),
    *("pip", "npm", "npx", "git", "reboot", "shutdown", "source", "eval"),
}
# Before the command, and not the command: `sudo -n env A=1 kubectl …`.
_BEFORE = {
    "sudo",
    "doas",
    "env",
    "time",
    "nohup",
    "xargs",
    "exec",
    "command",
    "watch",
    "then",
    "do",
}
_ALONE = {
    "kubectl",
    "helm",
    "docker",
    "sudo",
    "curl",
    "wget",
}  # also with nothing that needs saying
_SPLIT = re.compile(r"[|;&(){}\n]|\$\(|`")
_ASSIGNED = re.compile(r"[A-Za-z_]\w*=")

# Words of a sentence that no command KubeiQ would show has: "kubectl describe shows the pod".
_SENTENCE = {
    *("a", "an", "the", "is", "was", "are", "were", "be", "been", "it", "its", "this", "that"),
    *("shows", "says", "showed", "said", "reports", "returns", "returned", "gives", "lists"),
    *("has", "had", "have", "will", "would", "can", "cannot", "could", "should", "may", "not"),
    *("and", "or", "but", "so", "because", "to", "then", "which", "where", "when", "if", "while"),
    *("on", "in", "with", "for", "from", "at", "as", "before", "after", "until", "again", "now"),
}
_KINDS = (
    r"(?:namespace|ns|node|no|deployment|deploy|statefulset|sts|daemonset|ds|replicaset|rs|secret|"
    r"pvc|pv|persistentvolumeclaim|persistentvolume|pod|po|service|svc|ingress|ing|crd|"
    r"customresourcedefinition|clusterrole(?:binding)?|role(?:binding)?|serviceaccount|sa|"
    r"configmap|cm|job|cronjob|hpa|pdb|all)(?:e?s)?"
)
_FLAGS = r"(?:-{1,2}[\w-]+(?:[\s=][^\s-]\S*)?\s+){0,4}"
_CHANGES = (
    r"(?:delete|drain|cordon|taint|exec|cp|run|replace|create|apply|patch|edit|scale|set|label|"
    r"annotate|debug|uninstall|delete|rollback|upgrade|install)"
)
# In the middle of a sentence nothing says where a command ends. It is taken up to the end of the
# sentence, or to a word that goes on with it.
_IN_A_SENTENCE = re.compile(
    r"(?<![\w-])(?:"
    rf"(?:kubectl|helm|oc|k)\s+{_FLAGS}{_CHANGES}\s+"
    rf"(?:-|[A-Za-z.]+/|{_KINDS}\s|[\w./-]+\s+-)"
    r"|kubectl\s+[^.;]{0,60}?\bget\s+[^.;\s]{0,60}\bsecrets?\b"
    r"|(?:sudo|doas)\s+[a-z./]"
    r"|rm\s+-\w"
    r"|(?:docker|podman|nerdctl)\s+(?:run|exec|rm|system)\s+-"
    r"|(?:gcloud|aws|az|eksctl|terraform)\s[^.;]{0,80}?\b(?:delete|destroy|remove|terminate)\b"
    r"|(?:curl|wget)\s[^|]{1,200}\|\s*\w"
    r"|dd\s+(?:if|of)=|mkfs[\s.]"
    r")[^\n]*?(?=[.;,!?)|]*$|[.!?]\s|[;,)|]\s|\s(?:to|and|then|so|because|which|if|before|after|or)\s)"
)


def _first(piece: str) -> tuple[str, int]:
    """The program a piece of a line starts, and how many words come after it."""
    words = piece.replace("\\", " ").replace('"', " ").replace("'", " ").split()
    wrapped = False
    while words and (
        _ASSIGNED.match(words[0])
        or words[0].lower() in _BEFORE
        or (wrapped and words[0].startswith("-"))
    ):
        wrapped = True
        words = words[1:]
    if not words:
        return "", 0
    return words[0].rsplit("/", 1)[-1].lower().removesuffix(".exe"), len(words) - 1


def _has_command(text: str) -> bool:
    """Whether a line of code starts a program, anywhere a shell would start one."""
    for piece in _SPLIT.split(text):
        name, more = _first(piece)
        if (name in _TOOLS or name.startswith("mkfs.")) and (more or "|" in text):
            return True
    return False


def _reads_as_command(text: str) -> bool:
    """Whether a line of prose is a command, and not a sentence that begins with its name."""
    words = text.split()
    if len(words) < 2 or not _has_command(text):
        return False
    return not any(w.strip(".,;:!?()").lower() in _SENTENCE for w in words[1:])


def _bare(line: str) -> tuple[str, str]:
    """What a terminal shows before a command, and the command."""
    if found := _DOLLAR.match(line):
        return "$ ", line[found.end() :]
    found = _PROMPT.match(line)
    if found and _has_command(line[found.end() :]):
        return found[0].strip() + " ", line[found.end() :]
    return "", line


class _Answer:
    def __init__(self, known_text: str, instructed: bool) -> None:
        self.known = known_text
        self.instructed = instructed

    def vetted(self, command: str) -> str:
        shown = None if self.instructed else vetting.keep(command.strip(), self.known)
        return LEFT_OUT if shown is None else shown

    def without_comment(self, command: str) -> tuple[str, str]:
        """A comment is not one in every shell (zsh runs what follows it), so it never stays on the
        line of a command."""
        found = _COMMENT.search(command)
        if not found:
            return command, ""
        said = command[found.end() :].strip()
        return command[: found.start()], said if _PLAIN.fullmatch(said) else ""

    # -- Code blocks

    def block(self, language: str, body: list[str]) -> list[str]:
        lines: list[str] = []
        for line in body:  # a line that goes on in the next one is one line
            if lines and lines[-1].rstrip().endswith("\\"):
                lines[-1] = lines[-1].rstrip()[:-1].rstrip() + " " + line.strip()
            else:
                lines.append(line)
        if lines:
            lines[-1] = lines[-1].rstrip().rstrip("\\")  # nothing follows it
        filled = [line for line in lines if line.strip()]
        if not filled:
            return []
        data = language in _DATA and not all(_has_command(_bare(line)[1]) for line in filled)
        shell = language in _SHELLS or _has_command(_bare(filled[0])[1])
        if data:
            return self._data(language, lines)
        # With a prompt before the commands, the other lines are what they printed.
        prompted = not self.instructed and any(_bare(line)[0] for line in filled)
        every = language in _SHELLS and not prompted
        out: list[tuple[bool, str]] = []  # whether it is a command, and the line
        for line in lines:
            lead, text = _bare(line)
            if not text.strip():
                out.append((bool(out) and out[-1][0], ""))
            elif lead or _has_command(text) or (every and not text.lstrip().startswith("#")):
                command, said = self.without_comment(text)
                if said:
                    out.append((True, f"# {said}"))
                out.append((True, lead + self.vetted(command)))
            elif text.lstrip().startswith("#") and shell:
                said = text.strip().lstrip("#").strip()
                if _PLAIN.fullmatch(said):
                    out.append((True, text))
            else:
                out.append((False, line))
        if language not in _SHELLS:
            return self._fenced(language, [line for _, line in out])
        # The app offers every line of a shell block to copy: what was printed gets its own block.
        parts: list[tuple[bool, list[str]]] = []
        for command_line, line in out:
            if parts and parts[-1][0] == command_line:
                parts[-1][1].append(line)
            else:
                parts.append((command_line, [line]))
        return [
            line
            for is_shell, body in parts
            for line in self._fenced(language if is_shell else "", body)
        ]

    def _data(self, language: str, lines: list[str]) -> list[str]:
        """A manifest may hold a script in a list or a string. A line of it that starts like
        kubectl or helm is not data."""
        out = []
        for line in lines:
            _, text = _bare(line)
            name, more = _first(text)
            out.append(self.vetted(text) if name in ("kubectl", "helm", "oc") and more else line)
        return self._fenced(language, out)

    def _fenced(self, language: str, lines: list[str]) -> list[str]:
        out: list[str] = []
        for line in lines:
            if line.strip().endswith(LEFT_OUT) and out and out[-1].strip().endswith(LEFT_OUT):
                continue  # once is enough
            out.append(line)
        return [f"```{language}", *out, "```"] if any(line.strip() for line in out) else []

    # -- Prose

    def prose(self, lines: list[str]) -> list[str]:
        """Lines without a blank one between them. Code in them may run over a line; afterwards it
        does not."""
        text = re.sub(r"`{2,}", "`", "\n".join(lines))
        pieces = text.split("`")
        if len(pieces) % 2 == 0:  # the last one was never closed: it is prose
            pieces[-2:] = [pieces[-2] + pieces[-1]]
        out = ""
        for i, piece in enumerate(pieces):
            if i % 2 == 0:
                out += piece
                continue
            code = re.sub(r"\s*\\?\s*\n\s*", " ", piece).strip()
            if self._is_code_to_check(code):
                out += f"`{self.vetted(self.without_comment(_bare(code)[1])[0])}`"
            elif "\n" in piece:
                out += piece
            else:
                out += f"`{piece}`"
        return self._joined([self._line(line) for line in self._continued(out.split("\n"))])

    def _is_code_to_check(self, code: str) -> bool:
        """`kubectl exec` names a command, `kubectl exec web -- sh` is one."""
        text = _bare(code)[1]
        name, more = _first(text)
        if not _has_command(text):
            return False
        return more > 1 or name not in _ALONE or len(_SPLIT.split(text)) > 1

    def _continued(self, lines: list[str]) -> list[str]:
        out: list[str] = []
        for line in lines:
            if out and out[-1].rstrip().endswith("\\"):
                out[-1] = out[-1].rstrip()[:-1].rstrip() + " " + line.strip()
            else:
                out.append(line)
        return out

    def _joined(self, lines: list[str]) -> list[str]:
        out: list[str] = []
        for line in lines:
            if line.strip() == LEFT_OUT and out and out[-1].strip() == LEFT_OUT:
                continue
            out.append(line)
        return out

    def _line(self, line: str) -> str:
        bullet = _BULLET.match(line)
        lead = bullet[0] if bullet else ""
        prompt, text = _bare(line[len(lead) :])
        if "`" not in line and text.strip() and (prompt == "$ " or _reads_as_command(text)):
            if prompt != "$ " or _has_command(text):
                return lead + prompt + self.vetted(self.without_comment(text)[0])
        # The odd pieces are code, which was looked at. A run of spaces shows as one.
        pieces = line.split("`")
        pieces[::2] = [
            _IN_A_SENTENCE.sub(lambda m: self.vetted(m[0]), re.sub(r"(?<=\S)[ \t]{2,}", " ", p))
            for p in pieces[::2]
        ]
        return "`".join(pieces)


def vet_answer(text: str, known_text: str, instructed: bool = False) -> str:
    """Free text from a model, with every command in it that does not pass replaced by a note.

    ``known_text`` is what the model was shown. ``instructed``: that held text addressed to the
    model, and then no command is kept."""
    answer = _Answer(known_text, instructed)
    text = plain(re.sub(r"\r\n?|[\u2028\u2029\x0b\x0c\x85]", "\n", text))[:MAX_CHARS]
    out: list[str] = []
    waiting: list[str] = []  # lines of one paragraph

    def flush() -> None:
        if waiting:
            out.extend(answer.prose(waiting))
            waiting.clear()

    lines = text.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        fence = _OPEN.match(line)
        if not fence:
            if line.strip():
                waiting.append(line)
            else:
                flush()
                out.append(line)
            continue
        flush()
        mark = (fence[1] or fence[3])[:3]
        info = _LANGUAGE.match(fence[2] or fence[4] or "")
        body: list[str] = []
        while i < len(lines) and not lines[i].lstrip().startswith(mark):
            body.append(lines[i])
            i += 1
        out.extend(answer.block(info[1].lower() if info else "", body))
        if i < len(lines):  # the closing fence; what is written after it is prose
            rest = lines[i].strip().lstrip(mark[0]).strip()
            i += 1
            if rest:
                waiting.append(rest)
    flush()
    return "\n".join(out)
