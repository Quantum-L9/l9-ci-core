"""Writing a resolved identity where the binding says it belongs.

Two destinations, two mechanisms:

* **library** — the declared ``refresh`` command moves the lock. The engine
  never guesses how a repository builds its lock; the command is in the
  binding, so it is reviewable and identical in every repository.
* **contract** — a JSON document with named fields. Only the declared fields
  are written, a missing path is a hard error (never invented), and only the
  bytes of the values that change are replaced: the document's own layout,
  escapes and key order survive, so the diff is exactly the change and the
  consumer's formatter (Biome, Prettier) sees the file it already accepted.

Nothing here decides *whether* to write. That is ``converge``'s job, and the
policy it enforces lives in the binding.
"""

from __future__ import annotations

import fnmatch
import json
import pathlib
import re
import shlex
import subprocess
from typing import Any

from .model import Binding


class ApplyError(Exception):
    """The declared destination cannot be written exactly as declared."""


def read_document(path: pathlib.Path) -> dict[str, Any]:
    if path.suffix != ".json":
        raise ApplyError(
            f"{path} is not JSON; a contract binding writes named JSON fields, "
            "and a YAML destination would lose the comments that carry its "
            "invariants"
        )
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ApplyError(f"{path} is not readable JSON: {error}") from error
    if not isinstance(document, dict):
        raise ApplyError(f"{path} is not a JSON object")
    return document


def get_dotted(document: dict[str, Any], path: str) -> Any:
    current: Any = document
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            raise ApplyError(f"{path} does not exist in the document")
        current = current[part]
    return current


def set_dotted(document: dict[str, Any], path: str, value: Any) -> bool:
    """Set an existing path; return whether the value changed."""
    parts = path.split(".")
    current: Any = document
    for part in parts[:-1]:
        if not isinstance(current, dict) or part not in current:
            raise ApplyError(f"{path} does not exist in the document")
        current = current[part]
    leaf = parts[-1]
    if not isinstance(current, dict) or leaf not in current:
        raise ApplyError(f"{path} does not exist in the document")
    if current[leaf] == value:
        return False
    current[leaf] = value
    return True


_WHITESPACE = re.compile(r"[ \t\n\r]*")


def value_spans(text: str) -> dict[tuple[str, ...], tuple[int, int]]:
    """The ``[start, end)`` text span of every value reachable through objects.

    Keys are the object-key path to the value. A duplicated key keeps its last
    span, which is the value ``json.loads`` keeps. Arrays are walked (so their
    contents are skipped correctly) but their elements are not addressable by a
    dotted path and get no entry.
    """
    scanner = _SpanScanner(text)
    scanner.value(0, ())
    return scanner.spans


class _SpanScanner:
    """A JSON scanner that records where each object member's value sits."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.decoder = json.JSONDecoder()
        self.spans: dict[tuple[str, ...], tuple[int, int]] = {}

    def skip(self, index: int) -> int:
        match = _WHITESPACE.match(self.text, index)
        return match.end() if match else index

    def decode(self, index: int, what: str) -> tuple[Any, int]:
        try:
            return self.decoder.raw_decode(self.text, index)
        except json.JSONDecodeError as error:
            raise ApplyError(f"unreadable JSON {what}: {error}") from error

    def value(self, index: int, path: tuple[str, ...] | None) -> int:
        start = self.skip(index)
        if start >= len(self.text):
            raise ApplyError("unexpected end of the JSON document")
        opener = self.text[start]
        if opener == "{":
            end = self.members(start + 1, path)
        elif opener == "[":
            end = self.elements(start + 1)
        else:
            _, end = self.decode(start, "value")
        if path is not None:
            self.spans[path] = (start, end)
        return end

    def separator(self, index: int, closer: str, what: str) -> tuple[int, bool]:
        """After an item: ``(next index, True)`` on ``,``, ``(past closer, False)``."""
        if self.text.startswith(",", index):
            return index + 1, True
        if self.text.startswith(closer, index):
            return index + 1, False
        raise ApplyError(f"a JSON {what} is not closed")

    def member(self, index: int, path: tuple[str, ...] | None) -> int:
        key, index = self.decode(self.skip(index), "key")
        if not isinstance(key, str):
            raise ApplyError("a JSON object key is not a string")
        index = self.skip(index)
        if not self.text.startswith(":", index):
            raise ApplyError("a JSON object member has no ':'")
        child = None if path is None else (*path, key)
        return self.skip(self.value(index + 1, child))

    def members(self, index: int, path: tuple[str, ...] | None) -> int:
        index = self.skip(index)
        if self.text.startswith("}", index):
            return index + 1
        more = True
        while more:
            index, more = self.separator(self.member(index, path), "}", "object")
        return index

    def elements(self, index: int) -> int:
        index = self.skip(index)
        if self.text.startswith("]", index):
            return index + 1
        more = True
        while more:
            index, more = self.separator(
                self.skip(self.value(index, None)), "]", "array"
            )
        return index


def splice(text: str, changes: dict[str, Any], expected: dict[str, Any]) -> str:
    """Replace only the bytes of the changed values; prove the result parses back.

    The result must decode to exactly ``expected`` (the document with the
    changes applied); anything else is a refusal, never a silently different
    file.
    """
    spans = value_spans(text)
    located: list[tuple[int, int, str]] = []
    for dotted, new_value in changes.items():
        span = spans.get(tuple(dotted.split(".")))
        if span is None:
            raise ApplyError(f"{dotted} has no located value in the document text")
        located.append((*span, json.dumps(new_value, ensure_ascii=False)))
    edited = text
    for start, end, rendered in sorted(located, reverse=True):
        edited = edited[:start] + rendered + edited[end:]
    try:
        if json.loads(edited) != expected:
            raise ApplyError("the minimal edit did not produce the expected document")
    except json.JSONDecodeError as error:
        raise ApplyError(f"the minimal edit is not valid JSON: {error}") from error
    return edited


def digest_for(
    binding: Binding,
    files: dict[str, str],
    attestations: dict[str, str] | None = None,
) -> str:
    """The digest the binding pins: a published file's, or an attested field's.

    ``attestations`` are the ``sha256:<hex>`` fields of the release identity
    document (``remote.ReleaseIdentity.attestations``). The ``artifact`` glob
    selects across both; a name present in both is ambiguous and refused.
    """
    attested = attestations or {}
    shared = sorted(set(files) & set(attested))
    if shared:
        raise ApplyError(
            f"binding {binding.id}: {shared} is both a published file and an "
            "attested field of the release, so its digest is ambiguous"
        )
    if attested:
        if not binding.artifact:
            raise ApplyError(
                f"binding {binding.id}: the release attests {sorted(attested)}, "
                "so the binding must name which digest it pins (artifact:)"
            )
        files = {**files, **attested}
    if not files:
        raise ApplyError(
            f"binding {binding.id}: the release publishes no digest to pin"
        )
    if binding.artifact:
        matches = sorted(
            name for name in files if fnmatch.fnmatchcase(name, binding.artifact)
        )
        if len(matches) != 1:
            raise ApplyError(
                f"binding {binding.id}: artifact {binding.artifact!r} matches "
                f"{len(matches)} published file(s) {matches}"
            )
        return files[matches[0]]
    if len(files) == 1:
        return next(iter(files.values()))
    raise ApplyError(
        f"binding {binding.id}: the release publishes {len(files)} files, so "
        "the binding must name which one its digest field pins (artifact:)"
    )


def render(template: str, values: dict[str, str]) -> str:
    rendered = template
    for name, value in values.items():
        rendered = rendered.replace("{" + name + "}", value)
    unresolved = sorted(set(re.findall(r"\{([a-z_]+)\}", rendered)))
    if unresolved:
        raise ApplyError(
            f"template names {unresolved} but no value was resolved for them"
        )
    return rendered


def rewrite(
    workspace: pathlib.Path,
    binding: Binding,
    values: dict[str, str],
    evidence: dict[str, str | int] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Apply the declared fields and evidence; return ``(before, after)``.

    ``evidence`` is the binding's derived release evidence by destination
    path (``evidence.derive``). A binding that declares evidence must receive
    every value of it: a partial set would leave the document describing two
    releases, so it is refused before anything is written.
    """
    if binding.file is None:
        raise ApplyError(f"binding {binding.id} names no file")
    path = workspace / binding.file
    document = read_document(path)
    before: dict[str, str] = {}
    after: dict[str, str] = {}
    changes: dict[str, Any] = {}
    for name, field in binding.fields.items():
        previous: list[str] = []
        for destination in field.paths:
            try:
                previous.append(str(get_dotted(document, destination)))
            except ApplyError:
                previous.append("<absent>")
        before[name] = ", ".join(dict.fromkeys(previous))
        if field.template is not None:
            value = render(field.template, values)
        else:
            if name not in values:
                raise ApplyError(
                    f"binding {binding.id} declares field {name!r} but no value "
                    "was resolved for it"
                )
            value = values[name]
        for destination in field.paths:
            if set_dotted(document, destination, value):
                changes[destination] = value
        after[name] = value
    declared = [item.path for item in binding.evidence]
    missing = sorted(set(declared) - set(evidence or {}))
    if missing:
        raise ApplyError(
            f"binding {binding.id} declares evidence {missing} but no value was "
            "derived for it"
        )
    for destination in declared:
        derived = (evidence or {})[destination]
        try:
            previous_value: object = get_dotted(document, destination)
        except ApplyError:
            previous_value = "<absent>"
        if set_dotted(document, destination, derived):
            changes[destination] = derived
        before[destination] = str(previous_value)
        after[destination] = str(derived)
    if changes:
        text = path.read_text(encoding="utf-8")
        path.write_text(splice(text, changes, document), encoding="utf-8")
    return before, after


_COMMIT = re.compile(r"[0-9a-f]{40}")


def _name_pattern(package: str) -> str:
    """A PEP 503 name as a regex: case-insensitive, any run of - _ . equal."""
    return "[-_.]+".join(re.escape(part) for part in re.split(r"[-_.]+", package))


def pin_manifest(
    workspace: pathlib.Path,
    binding: Binding,
    *,
    tag: str,
    commit: str,
    version: str,
) -> list[str]:
    """Move the consumer's own pins on the package to the release; list them.

    ``uv lock --upgrade-package`` re-resolves within the manifest's
    constraints and cannot move a pin the manifest itself fixes, so a library
    refresh leaves such a lock where it was and the read-back blocks (run
    49703913803: IdeaOS and Mack-5.0 pin Gate_SDK by a direct reference to a
    commit, l9-graphiti-memory by a ``[tool.uv.sources]`` tag, and
    Cursor-Governance pinned l9-graphite-memory ``==3.4.8``). The
    ``pyproject.toml`` beside the lock is rewritten first, each pin in its own
    form:

    * a direct reference ``<package> @ git+<url>@<ref>``: a commit ref becomes
      the release commit, any other ref the release tag;
    * a ``[tool.uv.sources]`` git entry: ``rev`` becomes the release commit,
      ``tag`` the release tag. A tag equal to the channel is the moving
      channel tag the refresh already follows, and a ``branch`` is followed
      by the refresh, so neither is touched;
    * an exact ``<package>==<version>`` (extras allowed) becomes the version.

    Ranges are left alone: the refresh resolves within them, and the lock's
    read-back still decides whether the release was reached. Only the commit
    and tag of the release identity are written, never a guessed value.
    """
    if binding.lock is None or binding.package is None:
        raise ApplyError(f"binding {binding.id} is not a library binding")
    manifest = (workspace / binding.lock).parent / "pyproject.toml"
    if not manifest.is_file():
        return []
    if not _COMMIT.fullmatch(commit):
        raise ApplyError(
            f"binding {binding.id}: release commit {commit!r} is not 40-hex"
        )
    mover = _ManifestMove(
        channel=binding.channel, tag=tag, commit=commit, version=version
    )
    text = mover.apply(
        _name_pattern(binding.package), manifest.read_text(encoding="utf-8")
    )
    if mover.moved:
        manifest.write_text(text, encoding="utf-8")
    return mover.moved


# The ref is what follows the URL's LAST "@" (a URL may carry user information,
# git+ssh://git@host/...), and it holds no "/" or "@".
_DIRECT = (
    r"(?P<head>[\"']\s*{name}(?:\[[^\]]*\])?\s*@\s*git\+[^\"'\s;#]+@)"
    r"(?P<ref>[^\"'\s;#@/]+)(?=[\"'\s;#]|$)"
)
_SOURCE = r"^[ \t]*[\"']?{name}[\"']?[ \t]*=[ \t]*\{{[^}}\n]*\}}"
_SOURCE_KEY = r'(?P<lead>\b(?P<key>rev|tag)\s*=\s*)"(?P<value>[^"]*)"'
_EXACT = r"(?P<head>[\"']\s*{name}(?:\[[^\]]*\])?\s*==\s*)(?P<version>[0-9][^\"'\s,;]*)"


class _ManifestMove:
    """The three pin forms ``pin_manifest`` moves, one rule per method."""

    def __init__(self, *, channel: str, tag: str, commit: str, version: str) -> None:
        self.channel = channel
        self.tag = tag
        self.commit = commit
        self.version = version
        self.moved: list[str] = []

    def apply(self, name: str, text: str) -> str:
        text = re.sub(_DIRECT.format(name=name), self.direct, text, flags=re.IGNORECASE)
        text = re.sub(
            _SOURCE.format(name=name),
            self.source,
            text,
            flags=re.IGNORECASE | re.MULTILINE,
        )
        return re.sub(_EXACT.format(name=name), self.exact, text, flags=re.IGNORECASE)

    def direct(self, match: re.Match[str]) -> str:
        ref = match.group("ref")
        if ref == self.channel:
            return match.group(0)
        new = self.commit if _COMMIT.fullmatch(ref) else self.tag
        if new != ref:
            self.moved.append(f"direct reference {ref} -> {new}")
        return match.group("head") + new

    def source(self, match: re.Match[str]) -> str:
        line = match.group(0)
        if "git" not in line:
            return line
        return re.sub(_SOURCE_KEY, self.source_key, line)

    def source_key(self, found: re.Match[str]) -> str:
        field, old = found.group("key"), found.group("value")
        if field == "tag" and old == self.channel:
            return found.group(0)
        new = self.commit if field == "rev" else self.tag
        if new != old:
            self.moved.append(f"uv source {field} {old} -> {new}")
        return f'{found.group("lead")}"{new}"'

    def exact(self, match: re.Match[str]) -> str:
        old = match.group("version")
        if "*" in old:
            # ``==1.2.*`` is a prefix match, a range: the refresh resolves
            # within it and the lock read-back decides, never a rewrite.
            return match.group(0)
        if old != self.version:
            self.moved.append(f"=={old} -> =={self.version}")
        return match.group("head") + self.version


def refresh(workspace: pathlib.Path, binding: Binding, version: str) -> str:
    """Run the declared refresh command; return it for the transcript."""
    if binding.refresh is None or binding.lock is None or binding.package is None:
        raise ApplyError(f"binding {binding.id} is not a library binding")
    command = render(
        binding.refresh,
        {
            "package": binding.package,
            "version": version,
            "lock": binding.lock,
        },
    )
    argv = shlex.split(command)
    result = subprocess.run(
        argv, cwd=workspace, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise ApplyError(
            f"binding {binding.id}: {command!r} failed with "
            f"{result.returncode}: {(result.stderr or result.stdout).strip()[:800]}"
        )
    return command
