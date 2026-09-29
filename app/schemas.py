from enum import StrEnum


class RunStatus(StrEnum):
    CREATED = "CREATED"
    PLANNING = "PLANNING"
    PLAN_READY = "PLAN_READY"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    PLANNING_FAILED = "PLANNING_FAILED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    REJECTED = "REJECTED"
    ABORTED = "ABORTED"


S = RunStatus

# The only legal status moves. Anything not listed here is refused by runs.transition().
TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    S.CREATED: frozenset({S.PLANNING, S.ABORTED}),
    S.PLANNING: frozenset({S.PLAN_READY, S.PLANNING_FAILED, S.ABORTED}),
    S.PLAN_READY: frozenset({S.EXECUTING, S.REJECTED, S.ABORTED}),
    S.EXECUTING: frozenset({S.COMPLETED, S.EXECUTION_FAILED, S.ABORTED}),
    S.COMPLETED: frozenset(),
    S.PLANNING_FAILED: frozenset(),
    S.EXECUTION_FAILED: frozenset(),
    S.REJECTED: frozenset(),
    S.ABORTED: frozenset(),
}
