"""Failure rehearsal and recovery on disposable copies.

First the change runs uninterrupted on one copy, which defines the expected state. Then it
runs on a second copy while a failure is injected, the recovery is tried, and both states are
compared with the expected and the starting one. Only failures that can really be produced
are offered.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, TypeAdapter

from .adapter import QueryResult
from .contracts import Rule, evaluate_rule
from .errors import AdapterError
from .experiment import (
    ExperimentCancelled,
    ExperimentRefused,
    Monitor,
    StepResult,
    check_statement,
    split_statements,
)

MAX_STATEMENTS = 20
MAX_DIFFERENCES = 30
LOCK_TIMEOUT_MS = 500  # below the shortest statement timeout (1 s)
_RULE: TypeAdapter[Any] = TypeAdapter(Rule)


class RehearsalContract(BaseModel):
    name: str
    severity: str
    table: str
    rule: dict[str, Any]


class RehearsalSpec(BaseModel):
    change: str = Field(min_length=1, max_length=20000)
    failure: Literal["interruption", "lock_timeout"]
    after_statement: int = Field(
        1, ge=1, le=MAX_STATEMENTS, description="interruption: statements completed before"
    )
    lock_table: str | None = Field(None, max_length=257, description="lock_timeout only")
    transactional: bool = Field(True, description="All statements in one transaction")
    recovery: Literal["none", "rerun", "sql"] = "rerun"
    recovery_sql: str | None = Field(None, max_length=20000)


class State(BaseModel):
    schema_lines: list[str]
    data: dict[str, tuple[int, str]]  # table -> (rows, checksum)


class ContractCheck(BaseModel):
    name: str
    severity: str
    outcome: str
    violations: int | None = None


StateLiteral = Literal["unchanged", "fully_applied", "partially_applied"]


class Phase(BaseModel):
    name: Literal["uninterrupted", "failure", "recovery"]
    steps: list[StepResult]
    state: StateLiteral | None = None
    differences: list[str] = []
    contracts: list[ContractCheck] = []


Outcome = Literal[
    "migration_fails", "not_reproduced", "rolled_back", "completed_despite_failure",
    "left_partial", "recovered", "restored", "not_recovered", "recovery_failed",
]  # fmt: skip


class RehearsalResult(BaseModel):
    isolation: str
    engine: str
    version: str
    outcome: Outcome
    phases: list[Phase]
    broken_contracts: list[str] = []
    notes: list[str] = []
    cleaned: bool = False


class RehearsalSandbox(Protocol):
    isolation: str
    engine: str
    version: str
    dialect: str

    def execute(self, statement: str) -> None: ...
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def interrupt(self) -> None:
        """Lose the migration's connection, as a crash or network failure would."""

    def block(self, table: str | None) -> Callable[[], None]:
        """Hold a conflicting lock in another session; returns the release."""

    def set_lock_timeout(self, milliseconds: int) -> None: ...
    def state(self) -> State: ...
    def query(self, sql: str, *, max_rows: int = ...) -> QueryResult: ...
    def destroy(self) -> bool: ...


def validate(spec: RehearsalSpec, dialect: str) -> tuple[list[str], list[str]]:
    """Statements of the change and of the recovery, or ``ExperimentRefused``."""
    statements = split_statements(spec.change, dialect)
    if not 1 <= len(statements) <= MAX_STATEMENTS:
        raise ExperimentRefused(f"between 1 and {MAX_STATEMENTS} statements are accepted")
    recovery: list[str] = []
    if spec.recovery == "sql":
        recovery = split_statements(spec.recovery_sql or "", dialect)
        if not 1 <= len(recovery) <= MAX_STATEMENTS:
            raise ExperimentRefused("give the recovery statements")
    for statement in [*statements, *recovery]:
        check_statement(statement, dialect)
    if spec.failure == "interruption" and spec.after_statement > len(statements):
        raise ExperimentRefused(f"the change has only {len(statements)} statements")
    if spec.failure == "lock_timeout" and dialect == "postgres" and not spec.lock_table:
        raise ExperimentRefused("name the table that another session locks")
    return statements, recovery


def apply(
    sandbox: RehearsalSandbox, statements: list[str], *, transactional: bool,
    interrupt_after: int | None = None,
) -> tuple[list[StepResult], bool]:  # fmt: skip
    """Run the statements. Returns what happened and whether the connection was interrupted."""
    steps: list[StepResult] = []
    if transactional:
        sandbox.begin()
    for number, statement in enumerate(statements, 1):
        try:
            sandbox.execute(statement)
        except AdapterError as exc:
            steps.append(
                StepResult(statement=statement, error=f"{exc.category}: {exc.message}"[:500])
            )
            if transactional:
                sandbox.rollback()
            return steps, False
        steps.append(StepResult(statement=statement))
        if number == interrupt_after:
            sandbox.interrupt()
            return steps, True
    if transactional:
        try:
            sandbox.commit()
        except AdapterError as exc:
            steps.append(
                StepResult(statement="COMMIT", error=f"{exc.category}: {exc.message}"[:500])
            )
    return steps, False


def differences(found: State, wanted: State, label: str) -> list[str]:
    lines = [
        f"not in {label}: {x}" for x in sorted(set(found.schema_lines) - set(wanted.schema_lines))
    ]
    lines += [f"missing: {x}" for x in sorted(set(wanted.schema_lines) - set(found.schema_lines))]
    for table in sorted(set(found.data) | set(wanted.data)):
        a, b = found.data.get(table), wanted.data.get(table)
        if a == b or a is None or b is None:
            continue  # a missing table already shows in the schema lines
        if a[0] != b[0]:
            lines.append(f"table {table}: {a[0]} rows, {b[0]} in {label}")
        else:
            lines.append(f"table {table}: same number of rows, different values than {label}")
    return lines[:MAX_DIFFERENCES]


def classify(found: State, baseline: State, expected: State) -> StateLiteral:
    if found == baseline:
        return "unchanged"
    return "fully_applied" if found == expected else "partially_applied"


def check_contracts(
    sandbox: RehearsalSandbox, contracts: list[RehearsalContract]
) -> list[ContractCheck]:
    checks = []
    for contract in contracts:
        result = evaluate_rule(
            sandbox, contract.table, _RULE.validate_python(contract.rule), sample_limit=0
        )
        checks.append(
            ContractCheck(
                name=contract.name, severity=contract.severity, outcome=result.outcome,
                violations=result.violations,
            )
        )  # fmt: skip
    return checks


def _outcome(
    reproduced: bool, after_failure: StateLiteral, recovery: Phase | None,
    final: State, baseline: State, expected: State,
) -> Outcome:  # fmt: skip
    if not reproduced:
        return "not_reproduced"
    if recovery is None:
        if after_failure == "unchanged":
            return "rolled_back"
        return "completed_despite_failure" if after_failure == "fully_applied" else "left_partial"
    if any(s.error for s in recovery.steps):
        return "recovery_failed"
    if final == expected:
        return "recovered"
    return "restored" if final == baseline else "not_recovered"


def _inject(
    sandbox: RehearsalSandbox, first: RehearsalResult, expected: State, spec: RehearsalSpec,
    statements: list[str], recovery_statements: list[str], contracts: list[RehearsalContract],
    monitor: Monitor,
) -> RehearsalResult:  # fmt: skip
    """The second copy: the change with the failure, then the recovery."""
    monitor("Injecting the failure", 0.55)
    baseline = sandbox.state()
    before = check_contracts(sandbox, contracts)
    release: Callable[[], None] | None = None
    if spec.failure == "lock_timeout":
        release = sandbox.block(spec.lock_table)
        sandbox.set_lock_timeout(LOCK_TIMEOUT_MS)
    try:
        steps, interrupted = apply(
            sandbox, statements, transactional=spec.transactional,
            interrupt_after=spec.after_statement if spec.failure == "interruption" else None,
        )  # fmt: skip
    finally:
        if release is not None:
            release()
    reproduced = interrupted or any(s.error for s in steps)
    found = sandbox.state()
    state = classify(found, baseline, expected)
    failure = Phase(
        name="failure", steps=steps, state=state,
        differences=differences(found, baseline, "the starting state"),
        contracts=check_contracts(sandbox, contracts),
    )  # fmt: skip
    phases = [first.phases[0], failure]
    recovery: Phase | None = None
    final, last = found, failure
    if reproduced and spec.recovery != "none":
        monitor("Recovering", 0.8)
        again = statements if spec.recovery == "rerun" else recovery_statements
        done, _ = apply(
            sandbox, again,
            transactional=spec.transactional if spec.recovery == "rerun" else False,
        )  # fmt: skip
        final = sandbox.state()
        recovery = last = Phase(
            name="recovery", steps=done, state=classify(final, baseline, expected),
            differences=differences(final, expected, "the uninterrupted run"),
            contracts=check_contracts(sandbox, contracts),
        )  # fmt: skip
        phases.append(recovery)
    held = {c.name for c in before if c.outcome == "passed"}
    notes = [
        "Sequence values, grants and server settings are not part of the state compared.",
        "Changes that depend on the current time or on random values differ between runs.",
    ]
    if not reproduced:
        notes.insert(0, "The change finished despite the injected condition.")
    return first.model_copy(
        update={
            "outcome": _outcome(reproduced, state, recovery, final, baseline, expected),
            "phases": phases,
            "broken_contracts": [
                c.name for c in last.contracts if c.name in held and c.outcome == "violated"
            ],
            "notes": notes,
        }
    )


def conduct(
    open_copy: Callable[[], RehearsalSandbox], spec: RehearsalSpec, statements: list[str],
    recovery_statements: list[str], contracts: list[RehearsalContract], monitor: Monitor,
) -> RehearsalResult:  # fmt: skip
    """Every copy opened here is destroyed here, whatever happens."""
    cleaned = True

    def on_copy(work: Callable[[RehearsalSandbox], RehearsalResult]) -> RehearsalResult:
        nonlocal cleaned
        sandbox = open_copy()
        try:
            return work(sandbox)
        finally:
            cleaned = sandbox.destroy() and cleaned

    expected: list[State] = []

    def uninterrupted(sandbox: RehearsalSandbox) -> RehearsalResult:
        monitor("Running the change without a failure", 0.25)
        steps, _ = apply(sandbox, statements, transactional=spec.transactional)
        expected.append(sandbox.state())
        phase = Phase(
            name="uninterrupted", steps=steps, contracts=check_contracts(sandbox, contracts)
        )
        return RehearsalResult(
            isolation=sandbox.isolation, engine=sandbox.engine, version=sandbox.version,
            outcome="migration_fails", phases=[phase],
        )  # fmt: skip

    result = on_copy(uninterrupted)
    if not any(s.error for s in result.phases[0].steps):
        first = result
        result = on_copy(
            lambda sandbox: _inject(
                sandbox,
                first,
                expected[0],
                spec,
                statements,
                recovery_statements,
                contracts,
                monitor,
            )
        )
    else:
        result.notes = ["The change fails even without an injected failure."]
    result.cleaned = cleaned
    if not cleaned:
        result.notes.append("A disposable copy could not be deleted; delete it by hand.")
    return result


__all__ = ["ExperimentCancelled", "RehearsalContract", "RehearsalResult", "RehearsalSpec"]
