"""Run one program with no network, only the files it was given, and hard limits (ADR 0032).

Files people upload are hostile input. A manifest scanner reads Terraform and Helm charts, and
Terraform can name modules by address or by path: Trivy downloads the first and follows the second
out of the folder it was told to scan. So the kernel, not the scanner, has to say no.

Started as its own process, ``python -I confine.py <options> -- <program> <arguments>``: it limits
itself and then becomes the program, so nothing is done between fork and exec in KubeiQ's own
threaded process. Standard library only. When a limit cannot be set, the program does not start.

- Linux: seccomp refuses every new socket, Landlock limits the files, both without privileges and
  inside a container's default profile.
- macOS (development): the system's sandbox does both.
"""

import argparse
import ctypes
import os
import platform
import resource
import struct
import sys

CANNOT_CONFINE = 78  # EX_CONFIG: this machine cannot isolate the program
MB = 1024 * 1024
# Shared libraries, for a scanner binary that is not static. Nothing private lives there.
_LIBRARIES = ("/lib", "/lib64", "/usr/lib", "/usr/lib64")
# Programs built for old systems read their random numbers here and do not start without it.
_RANDOM = "/dev/urandom"

_PR_SET_SECCOMP, _PR_SET_NO_NEW_PRIVS, _FILTER_MODE = 22, 38, 2
_LANDLOCK = {"create": 444, "add": 445, "restrict": 446}  # the same on every architecture
_READ = 1 << 2 | 1 << 3  # files, directories
_EXECUTE = 1 << 0
_V1 = (1 << 13) - 1  # every right of the first version: read, write, make, remove
# machine -> (audit architecture, socket, io_uring_setup)
_CALLS = {"x86_64": (0xC000003E, 41, 425), "aarch64": (0xC00000B7, 198, 425)}


class CannotConfineError(RuntimeError):
    pass


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def _call(libc: ctypes.CDLL, *arguments: object) -> int:
    result = int(libc.syscall(*arguments))
    if result < 0:
        raise CannotConfineError(os.strerror(ctypes.get_errno()))
    return result


def limits(memory_mb: int, seconds: int, file_mb: int) -> None:
    wanted = {
        resource.RLIMIT_CPU: seconds,
        resource.RLIMIT_FSIZE: file_mb * MB,
        resource.RLIMIT_NOFILE: 256,
        resource.RLIMIT_CORE: 0,
    }
    if sys.platform == "linux":  # macOS does not enforce it, and refuses to set it
        wanted[resource.RLIMIT_AS] = memory_mb * MB
    for kind, value in wanted.items():
        _, hard = resource.getrlimit(kind)
        value = value if hard == resource.RLIM_INFINITY else min(value, hard)
        resource.setrlimit(kind, (value, value))


def files_only(read: list[str], write: list[str], program: str) -> None:
    """Landlock: only these paths can be opened. Unsupported kernels raise."""
    libc = _libc()
    version = _call(libc, _LANDLOCK["create"], None, ctypes.c_size_t(0), 1)
    rights = _V1 | (1 << 13 if version >= 2 else 0) | (1 << 14 if version >= 3 else 0)
    attr = ctypes.create_string_buffer(struct.pack("=Q", rights), 8)
    ruleset = _call(libc, _LANDLOCK["create"], attr, ctypes.c_size_t(8), 0)
    rules = [(p, _READ) for p in read] + [(p, rights) for p in write]
    rules += [(program, _EXECUTE | 1 << 2)]
    rules += [(p, _READ | _EXECUTE) for p in _LIBRARIES if os.path.isdir(p)]
    if os.path.exists(_RANDOM):
        rules.append((_RANDOM, _READ))
    for path, allowed in rules:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)  # type: ignore[attr-defined,unused-ignore]
        try:
            if not os.path.isdir(path):
                allowed &= _EXECUTE | 1 << 1 | 1 << 2 | 1 << 14
            rule = ctypes.create_string_buffer(struct.pack("=Qi", allowed & rights, fd), 12)
            _call(libc, _LANDLOCK["add"], ruleset, 1, rule, 0)
        finally:
            os.close(fd)
    _call(libc, _LANDLOCK["restrict"], ruleset, 0)


def no_network() -> None:
    """seccomp: creating a socket fails, of any kind, so also Docker's and the cloud's metadata."""
    calls = _CALLS.get(platform.machine())
    if calls is None:
        raise CannotConfineError(f"no rules for {platform.machine()}")
    architecture, *refused = calls
    kill, allow, denied = 0x80000000, 0x7FFF0000, 0x00050000 | 1  # EPERM
    load, equal, at_least, answer = 0x20, 0x15, 0x35, 0x06
    program = [
        (load, 0, 0, 4),  # the architecture the call was made for
        (equal, 1, 0, architecture),
        (answer, 0, 0, kill),
        (load, 0, 0, 0),  # the call
        (at_least, 0, 1, 0x40000000),  # x86's second table of the same calls
        (answer, 0, 0, kill),
    ]
    for number in refused:
        program += [(equal, 0, 1, number), (answer, 0, 0, denied)]
    program.append((answer, 0, 0, allow))
    code = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *step) for step in program))
    header = ctypes.create_string_buffer(
        struct.pack("@HP", len(program), ctypes.addressof(code)), struct.calcsize("@HP")
    )
    if _libc().prctl(_PR_SET_SECCOMP, _FILTER_MODE, header, 0, 0) != 0:
        raise CannotConfineError(os.strerror(ctypes.get_errno()))


def macos_profile(read: list[str], write: list[str], program: str) -> str:
    def paths(names: list[str]) -> str:
        return " ".join(f'(subpath "{os.path.realpath(n)}")' for n in names)

    system = ["/usr/lib", "/usr/share", "/System", "/Library/Apple", "/private/var/db", "/dev"]
    return (
        "(version 1)(allow default)(deny network*)(deny file-write*)(deny file-read-data)"
        f'(allow file-read-data (literal "/") {paths([*system, *read, *write, program])})'
        f"(allow file-write* {paths([*write, '/dev'])})"
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--read", action="append", default=[])
    parser.add_argument("--write", action="append", default=[])
    parser.add_argument("--memory-mb", type=int, required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--file-mb", type=int, required=True)
    # Without Landlock (kernels before 5.13): refuse, or go on when nothing in the input can name
    # a file. The network is closed either way.
    parser.add_argument("--files", choices=("required", "if-possible"), default="required")
    parser.add_argument("command", nargs="+")
    options = parser.parse_args(argv)
    command = options.command
    try:
        limits(options.memory_mb, options.seconds, options.file_mb)
        if sys.platform == "darwin":
            profile = macos_profile(options.read, options.write, command[0])
            command = ["/usr/bin/sandbox-exec", "-p", profile, *command]
        elif sys.platform == "linux":
            if _libc().prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
                raise CannotConfineError(os.strerror(ctypes.get_errno()))
            try:
                files_only(options.read, options.write, command[0])
            except CannotConfineError:
                if options.files == "required":
                    raise
            no_network()
        else:
            raise CannotConfineError(f"not supported on {sys.platform}")
    except (CannotConfineError, OSError, ValueError) as exc:
        print(f"This machine cannot isolate the scanner: {exc}", file=sys.stderr)
        return CANNOT_CONFINE
    os.execv(command[0], command)  # noqa: S606 - no shell on purpose


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
