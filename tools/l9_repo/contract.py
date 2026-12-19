"""Repository Execution V2: contract, versioned facade, and Repo.mk ABI.

The portable consumer contract is three declarative fields::

    {"schema": "l9.repo-execution/v2",
     "facade": "make-v1",
     "required_phases": ["setup", "validate", "check", "test"]}

It carries no commands. One optional key may follow them:
``pr_test_budget_seconds``, an integer from 1 to
``PR_TEST_BUDGET_CEILING_SECONDS`` (120). It declares that the required make
test phase is a cheap whole suite: the pull-request expense judge then accepts
that phase as ``BUDGETED_FULL`` and the required workflow runs it under the
budget as a timeout (``docs/repository-execution-runtime.md``, "Budgeted full
suite").

The facade named by the contract is a versioned,
immutable Core-owned Make template that routes each phase to a leaf the
repository implements in its own ``Repo.mk``::

    generated Makefile (facade)        repository-owned Repo.mk
        setup    -> repo-setup             repo-setup
        validate -> repo-validate          repo-validate
        check    -> repo-check             repo-check
        test     -> repo-test              repo-test

This module owns exactly that: contract validation (standard library only),
the facade registry, rendering and drift detection for the generated
``Makefile``, and structural validation of the repository's ``Repo.mk``. It
never rewrites ``Repo.mk``, never inspects repository implementation beyond
the structural properties it can prove, and imports no consumer code.
"""

from __future__ import annotations

import json
import pathlib
import re
from collections.abc import Mapping
from typing import Any, NoReturn

PHASES: tuple[str, ...] = ("setup", "validate", "check", "test")
V2_SCHEMA_NAME = "l9.repo-execution/v2"
CONTRACT_PATH = pathlib.Path(".l9/repo-workflow.json")
MAKEFILE_PATH = pathlib.Path("Makefile")
REPO_MK_PATH = pathlib.Path("Repo.mk")
_CONTRACT_KEYS = frozenset({"schema", "facade", "required_phases"})

# The one optional contract key. Core owns the ceiling; the pull-request
# expense judge runs standalone and mirrors it (an equality test binds them).
TEST_BUDGET_KEY = "pr_test_budget_seconds"
PR_TEST_BUDGET_CEILING_SECONDS = 120
_OPTIONAL_CONTRACT_KEYS = frozenset({TEST_BUDGET_KEY})

# Facade identity maps explicitly to its artifact. A released facade is
# immutable: an incompatible change is a new entry (make-v2), never an edit of
# make-v1. The contract's ``facade`` value must name a key of this mapping.
FACADES_DIR = pathlib.Path(__file__).resolve().parent / "facades"
FACADE_TEMPLATES: Mapping[str, pathlib.Path] = {
    "make-v1": FACADES_DIR / "make-v1.mk",
    "make-v2": FACADES_DIR / "make-v2.mk",
}

# make-v2 adds ``test-fast``: the repository's pull-request candidate set, the
# phase the organization's required check runs on pull requests, merge groups
# and pushes. ``test`` stays the whole suite. On a pull request Core scopes
# ``test-fast`` to the tests the change can affect (PR-TEST-SCOPE), so the
# candidate set may be broad; completeness is proven where Core runs ``test``:
# the merge queue and the nightly full suite (CI-TEST-SCOPE,
# docs/pr-test-scope.md). The released facade text (facades/make-v2.mk) is
# immutable and is not reworded for this. ``PHASES`` remains the make-v1 list
# for callers that predate it.
FAST_TEST_PHASE = "test-fast"
PHASES_V2: tuple[str, ...] = ("setup", "validate", "check", FAST_TEST_PHASE, "test")
FACADE_PHASES: Mapping[str, tuple[str, ...]] = {
    "make-v1": PHASES,
    "make-v2": PHASES_V2,
}

# The targets the facade itself owns. A repository implements ``repo-<phase>``
# leaves; redefining a facade verb in Repo.mk would replace the ABI instead of
# implementing it, so validation rejects it. This is Core's own ABI vocabulary,
# not a registry of any other tool's commands.
FACADE_TARGETS = frozenset({"help", *PHASES})
REQUIRED_LEAVES: tuple[str, ...] = tuple(f"repo-{phase}" for phase in PHASES)


def facade_phases(facade: str) -> tuple[str, ...]:
    """The ordered phases a released facade declares."""

    phases = FACADE_PHASES.get(facade)
    if phases is None:
        _fail(f"unsupported facade: {facade!r}")
    return phases


def facade_targets(facade: str) -> frozenset[str]:
    """The verbs a facade owns; ``Repo.mk`` may not redefine any of them."""

    return frozenset({"help", *facade_phases(facade)})


def required_leaves(facade: str) -> tuple[str, ...]:
    """The ``repo-<phase>`` leaves a repository must implement for a facade."""

    return tuple(f"repo-{phase}" for phase in facade_phases(facade))


# A rule line: target names before the first ':' that is not part of an
# assignment (':=' / '::='), not a recipe line (leading tab), not a comment.
_MAKE_RULE = re.compile(r"^(?!\t)([^\s:=#][^:=#]*?)\s*(?:::(?!=)|:(?![:=]))")
_PHONY_RULE = re.compile(r"^\.PHONY\s*:\s*(.*)$")
# `.RECIPEPREFIX = >` (any assignment operator) changes the recipe prefix from
# that point on; an empty value restores the tab.
_RECIPEPREFIX_ASSIGNMENT = re.compile(
    r"^\.RECIPEPREFIX\s*(?:::=|:=|\+=|\?=|!=|=)\s*(.*)$"
)
# A global variable assignment, optionally behind override/export/private.
# A target-specific assignment (`repo-test: VAR = x`) is a rule line, never this.
_VARIABLE_ASSIGNMENT = re.compile(
    r"^(?:(?:override|export|private)\s+)*"
    r"([A-Za-z_][A-Za-z0-9_.-]*)\s*(:::=|::=|:=|\+=|\?=|!=|=)\s*(.*)$"
)
_UNDEFINE = re.compile(r"^(?:override\s+)?undefine\s+([A-Za-z_][A-Za-z0-9_.-]*)\s*$")
# A whole-token plain variable reference: $(NAME), ${NAME}, or single-char $N.
_VARIABLE_REFERENCE = re.compile(
    r"^\$(?:\(([A-Za-z_][A-Za-z0-9_.-]*)\)|\{([A-Za-z_][A-Za-z0-9_.-]*)\}|([A-Za-z0-9_]))$"
)
_MAX_REFERENCE_DEPTH = 16


class ContractError(ValueError):
    """Raised when a contract, facade, Makefile, or Repo.mk is not admissible."""


def _fail(message: str) -> NoReturn:
    raise ContractError(message)


def load_contract(path: pathlib.Path) -> dict[str, Any]:
    """Read ``.l9/repo-workflow.json``; the root must be a JSON object."""

    if path.is_symlink() or not path.is_file():
        _fail(f"missing repository execution contract: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        _fail(f"unreadable repository execution contract {path}: {error}")
    if not isinstance(data, dict):
        _fail("repository execution contract root must be a JSON object")
    return data


def valid_test_budget(value: object) -> bool:
    """Whether ``value`` is an admissible ``pr_test_budget_seconds``.

    An integer (never a bool, a float or a string) from 1 to the ceiling.
    """

    return type(value) is int and 1 <= value <= PR_TEST_BUDGET_CEILING_SECONDS


def declared_test_budget(data: Mapping[str, Any]) -> int | None:
    """The contract's ``pr_test_budget_seconds``; ``None`` when it declares none.

    A declared value that is not admissible raises ``ContractError`` naming it.
    """

    if TEST_BUDGET_KEY not in data:
        return None
    value = data[TEST_BUDGET_KEY]
    if not valid_test_budget(value):
        _fail(
            f"repo-execution/v2 contract {TEST_BUDGET_KEY} must be an integer "
            f"from 1 to {PR_TEST_BUDGET_CEILING_SECONDS}; got {json.dumps(value)}"
        )
    assert isinstance(value, int)
    return value


def validate_v2_contract_data(data: object) -> dict[str, Any]:
    """Fail closed unless ``data`` is exactly the V2 contract: the three
    required fields plus, optionally, a valid ``pr_test_budget_seconds``."""

    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        _fail("repo-execution/v2 contract must be a JSON object")
    keys = set(data)
    unknown = sorted(keys - _CONTRACT_KEYS - _OPTIONAL_CONTRACT_KEYS)
    if unknown:
        _fail(f"repo-execution/v2 contract has unsupported keys: {', '.join(unknown)}")
    missing = sorted(_CONTRACT_KEYS - keys)
    if missing:
        _fail(f"repo-execution/v2 contract missing keys: {', '.join(missing)}")
    if data["schema"] != V2_SCHEMA_NAME:
        _fail(f"repo-execution/v2 contract schema must be {V2_SCHEMA_NAME!r}")
    facade = data["facade"]
    if not isinstance(facade, str) or facade not in FACADE_TEMPLATES:
        _fail(
            "repo-execution/v2 contract requests an unsupported facade; supported: "
            + ", ".join(sorted(FACADE_TEMPLATES))
        )
    phases = data["required_phases"]
    expected = list(FACADE_PHASES[facade])
    if not isinstance(phases, list) or phases != expected:
        _fail(
            f"repo-execution/v2 contract required_phases for {facade} must be "
            "exactly " + json.dumps(expected)
        )
    declared_test_budget(data)
    return data


def render_facade(facade: str) -> bytes:
    """Return the immutable bytes of a released facade."""

    template = FACADE_TEMPLATES.get(facade)
    if template is None:
        _fail(f"unsupported facade: {facade!r}")
    if template.is_symlink() or not template.is_file():
        _fail(f"missing facade template for {facade!r}: {template}")
    return template.read_bytes()


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """Join backslash continuations, keeping the first physical line number."""

    lines: list[tuple[int, str]] = []
    buffer = ""
    start = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        if not buffer:
            start = number
        if raw.endswith("\\"):
            buffer += raw[:-1] + " "
            continue
        lines.append((start, buffer + raw))
        buffer = ""
    if buffer:
        lines.append((start, buffer))
    return lines


def make_target_declarations(text: str) -> list[tuple[int, str]]:
    """Return ``(line, target)`` for every explicit rule in a Make fragment.

    Special targets such as ``.PHONY`` are not repository targets and are
    skipped. Only structural properties are recognized; this is not a GNU Make
    parser.
    """

    declarations: list[tuple[int, str]] = []
    for number, line in _logical_lines(text):
        match = _MAKE_RULE.match(line)
        if not match:
            continue
        declarations.extend(
            (number, name)
            for name in match.group(1).split()
            if not name.startswith(".")
        )
    return declarations


def make_phony_targets(text: str) -> set[str]:
    """Return every target named by a ``.PHONY:`` declaration."""

    phony: set[str] = set()
    for _, line in _logical_lines(text):
        match = _PHONY_RULE.match(line.split("#", 1)[0].rstrip())
        if match:
            phony.update(match.group(1).split())
    return phony


def _unconditional_text(text: str) -> str:
    """Blank every line inside a conditional or ``define`` block.

    GNU Make treats a ``.PHONY`` target that has no rule as already satisfied,
    so a required leaf declared only inside ``ifdef NEVER ... endif`` would
    make its phase pass without running anything. Only unconditional,
    top-level text may satisfy the ABI. Directive lines never begin with a
    tab, which would make them recipe lines.
    """

    kept: list[str] = []
    conditional = 0
    defining = 0
    for raw in text.splitlines():
        words = raw.split("#", 1)[0].split() if not raw.startswith("\t") else []
        directive = words[0] if words else ""
        while directive in {"override", "export", "private"} and len(words) > 1:
            words = words[1:]
            directive = words[0]
        if defining:
            if directive == "endef":
                defining -= 1
            elif directive == "define":
                defining += 1
            kept.append("")
            continue
        if directive == "define":
            defining += 1
            kept.append("")
            continue
        if directive in {"ifdef", "ifndef", "ifeq", "ifneq"}:
            conditional += 1
            kept.append("")
            continue
        if directive == "endif" and conditional:
            conditional -= 1
            kept.append("")
            continue
        kept.append("" if conditional else raw)
    return "\n".join(kept)


class _Variable:
    """What the validator can prove about a Make variable at one point in the
    file: recursive variables keep their raw text (expanded at use), simple
    variables keep the tokens proven present when they were assigned."""

    __slots__ = ("raw", "tokens")

    def __init__(
        self, *, raw: str | None = None, tokens: list[str] | None = None
    ) -> None:
        self.raw = raw
        self.tokens = tokens


def _split_make_words(text: str) -> list[str]:
    """Split on whitespace outside ``$(...)`` / ``${...}`` references."""

    words: list[str] = []
    current: list[str] = []
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char == "$" and index + 1 < len(text):
            following = text[index + 1]
            current.append(char + following)
            if following in "({":
                depth += 1
            index += 2
            continue
        if char in ")}" and depth:
            depth -= 1
        if char.isspace() and not depth:
            if current:
                words.append("".join(current))
                current = []
        else:
            current.append(char)
        index += 1
    if current:
        words.append("".join(current))
    return words


def _has_literal_text(word: str) -> bool:
    """True when ``word`` keeps at least one character after any expansion."""

    depth = 0
    index = 0
    while index < len(word):
        char = word[index]
        if char == "$" and index + 1 < len(word):
            following = word[index + 1]
            if following == "$" and not depth:
                return True  # `$$` expands to a literal `$`
            if following in "({":
                depth += 1
            index += 2
            continue
        if char in ")}" and depth:
            depth -= 1
        elif not depth:
            return True
        index += 1
    return False


def _proven_tokens(
    text: str,
    variables: Mapping[str, _Variable],
    resolving: frozenset[str] = frozenset(),
) -> list[str]:
    """Return the words of ``text`` proven non-empty after Make expansion.

    A word with literal text outside every reference is non-empty. A word that
    is exactly one plain variable reference counts when that variable, as
    assigned so far in this file, itself yields a proven word. Anything else
    (functions, substitution references, automatic variables, undefined or
    environment-supplied variables) cannot be proven non-empty and is dropped:
    the caller fails closed.
    """

    proven: list[str] = []
    for word in _split_make_words(text):
        if _has_literal_text(word):
            proven.append(word)
            continue
        reference = _VARIABLE_REFERENCE.match(word)
        if not reference:
            continue
        name = next(group for group in reference.groups() if group)
        variable = variables.get(name)
        if (
            variable is None
            or name in resolving
            or len(resolving) >= _MAX_REFERENCE_DEPTH
        ):
            continue
        if variable.tokens is not None:
            proven.extend(variable.tokens)
        elif variable.raw is not None:
            proven.extend(_proven_tokens(variable.raw, variables, resolving | {name}))
    return proven


def _record_assignment(
    variables: dict[str, _Variable], name: str, operator: str, value: str
) -> None:
    """Apply one global assignment to ``variables`` in GNU Make's terms."""

    current = variables.get(name)
    if operator == "=":
        variables[name] = _Variable(raw=value)
    elif operator in {":=", "::=", ":::="}:
        variables[name] = _Variable(tokens=_proven_tokens(value, variables))
    elif operator == "+=":
        if current is None:
            variables[name] = _Variable(raw=value)
        elif current.tokens is not None:
            current.tokens = current.tokens + _proven_tokens(value, variables)
        else:
            current.raw = f"{current.raw or ''} {value}"
    elif operator == "?=":
        # The environment may already supply the variable, possibly empty, so
        # a conditional default proves nothing about its value.
        if current is None:
            variables[name] = _Variable(tokens=[])
    else:  # `!=`: the value comes from a shell command
        variables[name] = _Variable(tokens=[])


def implemented_leaves(
    text: str, leaves_required: tuple[str, ...] = REQUIRED_LEAVES
) -> set[str]:
    """Return the required leaves that carry an unconditional implementation.

    ``text`` must already be the unconditional projection (see
    ``_unconditional_text``). A rule implements the leaves it names when it
    lists at least one effective prerequisite, carries an inline ``;``
    recipe, or is followed by at least one recipe line (a tab-indented line;
    blank and comment lines may sit between them, as GNU Make allows). A
    target-specific variable assignment (``repo-test: VAR = x``) is neither a
    prerequisite nor a recipe.

    GNU Make expands a rule's prerequisites when it reads the rule line, so a
    variable-only prerequisite is effective only when the variables assigned
    *above* that line make it non-empty. ``repo-test: $(UNDEFINED)`` expands to
    nothing and ``make`` reports "Nothing to be done". Variables defined after
    the rule, only inside a conditional or ``define``, by ``?=`` or ``!=``, or
    outside ``Repo.mk`` cannot be proven non-empty here and do not count; nor
    do function calls or substitution references on their own.

    GNU Make runs a ``.PHONY`` rule with no prerequisites and no recipe
    successfully without doing anything, so such a leaf would let its phase
    pass with zero work. A recipe that exists only inside a conditional was
    blanked by the unconditional projection and therefore does not count: put
    the variation in a variable, not around the recipe. This is still a
    structural property, not a judgement about what the recipe does.
    """

    implemented: set[str] = set()
    variables: dict[str, _Variable] = {}
    physical = text.splitlines()
    # GNU Make lets a file change the recipe-introducing character with
    # `.RECIPEPREFIX`, any number of times while parsing; track it in order so
    # a `>@pytest` recipe under `.RECIPEPREFIX = >` counts and is never
    # mistaken for a rule line.
    prefix = "\t"
    index = 0
    while index < len(physical):
        logical = physical[index]
        while logical.endswith("\\") and index + 1 < len(physical):
            index += 1
            logical = logical[:-1] + " " + physical[index]
        index += 1
        if logical.startswith(prefix):
            continue
        prefix_match = _RECIPEPREFIX_ASSIGNMENT.match(logical)
        if prefix_match:
            value = prefix_match.group(1).split("#", 1)[0].strip()
            prefix = value[0] if value else "\t"
            continue
        assignment = _VARIABLE_ASSIGNMENT.match(logical)
        if assignment:
            name, operator, value = assignment.groups()
            _record_assignment(variables, name, operator, value.split("#", 1)[0])
            continue
        undefine = _UNDEFINE.match(logical.split("#", 1)[0])
        if undefine:
            variables.pop(undefine.group(1), None)
            continue
        match = _MAKE_RULE.match(logical)
        if not match:
            continue
        leaves = {
            name
            for name in match.group(1).split()
            if not name.startswith(".") and name in leaves_required
        }
        if not leaves:
            continue
        remainder = logical[match.end() :]
        inline_recipe = ""
        if ";" in remainder:
            remainder, inline_recipe = remainder.split(";", 1)
        prerequisites = remainder.split("#", 1)[0]
        # `|` only separates normal from order-only prerequisites; a bare
        # separator names nothing, and `make` reports "Nothing to be done".
        has_prerequisite = "=" not in prerequisites and bool(
            _proven_tokens(prerequisites.replace("|", " "), variables)
        )
        has_recipe = bool(inline_recipe.strip())
        scan = index
        while scan < len(physical) and not has_recipe:
            line = physical[scan]
            if line.startswith(prefix):
                has_recipe = bool(line[len(prefix) :].strip())
            elif line.strip() and not line.lstrip().startswith("#"):
                break
            scan += 1
        if has_prerequisite or has_recipe:
            implemented.update(leaves)
    return implemented


def validate_repo_mk_text(text: str, facade: str = "make-v1") -> None:
    """Structural ABI validation of a repository-owned ``Repo.mk``.

    Required leaves must be declared unconditionally and ``.PHONY`` (so a
    same-named file can never suppress a phase), must carry an unconditional
    recipe or prerequisite (so a leaf cannot satisfy its phase by doing
    nothing), and the facade's own verbs may not be redefined anywhere,
    conditionally or not. Everything else in the file is the repository's
    business; in particular nothing here judges what a recipe does.
    """

    declarations = make_target_declarations(text)
    unconditional = _unconditional_text(text)
    declared = {target for _, target in make_target_declarations(unconditional)}
    phony = make_phony_targets(unconditional)
    leaves = required_leaves(facade)
    targets = facade_targets(facade)
    implemented = implemented_leaves(unconditional, leaves)
    for leaf in leaves:
        if leaf not in declared:
            _fail(f"Repo.mk is missing required implementation target: {leaf}")
        if leaf not in phony:
            _fail(f"Repo.mk required target {leaf} must be declared .PHONY")
        if leaf not in implemented:
            _fail(
                f"Repo.mk required target {leaf} declares no unconditional recipe "
                "or prerequisite; a leaf that does nothing cannot implement a phase "
                "(a variable-only prerequisite counts only when Repo.mk assigns it "
                "a literal target above the rule)"
            )
    for number, target in declarations:
        if target in targets:
            _fail(
                f"Repo.mk:{number} redefines facade target {target!r}; "
                f"implement repo-{target} instead"
            )


class RepositoryExecution:
    """Non-mutating validator and one-directional reconciler for a consumer."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root.resolve()

    def contract(self) -> dict[str, Any]:
        return validate_v2_contract_data(load_contract(self.root / CONTRACT_PATH))

    def facade(self) -> str:
        facade = self.contract()["facade"]
        assert isinstance(facade, str)
        return facade

    def repo_mk_text(self) -> str:
        path = self.root / REPO_MK_PATH
        if path.is_symlink() or not path.is_file():
            _fail(f"missing repository implementation: {REPO_MK_PATH}")
        return path.read_text(encoding="utf-8", errors="replace")

    def verify_makefile(self) -> None:
        """The generated facade must match its template byte-for-byte."""

        expected = render_facade(self.facade())
        path = self.root / MAKEFILE_PATH
        if path.is_symlink() or not path.is_file():
            _fail(f"missing generated {MAKEFILE_PATH}; run reconcile")
        if path.read_bytes() != expected:
            _fail(f"{MAKEFILE_PATH} drift from facade template; run reconcile")

    def validate(self) -> None:
        """Contract, generated facade, and Repo.mk ABI, without mutation."""

        self.contract()
        self.verify_makefile()
        validate_repo_mk_text(self.repo_mk_text(), self.facade())

    def reconcile(self) -> bool:
        """Write the facade into ``Makefile``; never touch ``Repo.mk``.

        Returns ``True`` when the file changed. Idempotent: a second call on
        the same tree writes nothing.
        """

        expected = render_facade(self.facade())
        path = self.root / MAKEFILE_PATH
        if path.is_symlink():
            _fail(f"{MAKEFILE_PATH} must not be a symlink")
        if path.is_file() and path.read_bytes() == expected:
            return False
        path.write_bytes(expected)
        return True
