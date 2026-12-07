# Testing policy

Tests protect **contracts**: given inputs, expected outputs, and side effects at process boundaries. They must not pin private helpers, call order, source text, or documentation wording.

## Principles

0. **Write no meaningless tests.** A test must fail when a defect appears—not when a correct version bump, rename, or refactor happens.
1. **Pin behavior, not implementation.** Assert observable results and side effects, not how the code is written.
2. **One fact, one place.** Derive expectations from source or config; do not copy values or doc phrases into tests.
3. **Names describe behavior; history lives in docstrings.** Issue references belong in docstrings only.
4. **Fake only boundaries.** Substitute clocks, subprocesses, HTTP, and filesystem I/O—not same-package helpers.
5. **Repo-wide invariants belong in one conventions test** under `tests/conventions/`.
6. **Tests are liabilities.** Delete tests in the same PR as the behavior they protected; do not keep permanent removal checks.
7. **Keep volume bounded.** One test per contract; new files under 800 lines; keep total test size proportional to source.
8. **Isolate unit tests.** Do not depend on production services, live APIs, or mutable host state.
9. **Do not use elapsed time for pass/fail.** Inject fake clocks; synchronize concurrency with events or barriers, not sleeps in tests.
10. **Do not tolerate flaky tests.** A test that changes outcome on the same commit without a code change is defective—delete or rewrite it deterministically.

## Rules

| ID | Rule |
|----|------|
| T1 | Do not pin implementation strings (`inspect.getsource`, reading `.py` for substrings, `ast.parse` on source, `__code__.co_consts`). |
| T2 | Do not pin documentation wording by reading tracked docs and asserting specific phrases exist. |
| T3 | Do not permanently test deletion or absence (`test_*_removed`, `"x" not in source`, import errors for removed modules). |
| T4 | Do not name files or tests after issue numbers, acceptance-criterion IDs, or phase names. |
| T5 | Do not pin internal call sequences with `patch` and `assert_called*` on same-package helpers; assert outcomes instead. |
| T6 | Do not ratchet structural counts unless the public `__all__` export list is the contract under test. |
| T7 | Do not bake downstream host vocabulary (workflow labels, `jobs/` paths, chat-tooling names) into tests as fixed strings. |
| T8 | Keep every test file under 1,000 lines; new files should stay under 800 lines. |
| T9 | Do not add characterization tests that lock pre-change behavior; rely on the P1 tests baseline gate for existing features. |
| T10 | Do not copy full string constants from external packages; import public constants or assert a stable distinguishing fragment. |
| T11 | When removing behavior, list tests that pin it and remove or rewrite them in the same PR. |
| T12 | This repository has no coverage threshold; do not add tests whose only purpose is to raise coverage. |
| T13 | Do not wait on real time (`sleep`, positive timeouts on `join`/`wait`/`result`, or wall-clock deltas) in tests. |
| T14 | Do not copy dependency versions from `pyproject.toml` into test assertions. |
| T15 | Do not add tests with empty bodies or `assert True` only. |
| T16 | Do not read repo config or workflow files and assert their current values; exercise loaders on fixtures instead. |
| T17 | Do not fix flaky tests by extending waits, adding retries, or looser timeouts; delete or rewrite with fakes. |

## Flaky tests

A flaky test passes and fails on the same commit. Default action is deletion. Do not lengthen waits, add retries, or replace `sleep` with equivalent delays. Rewrites must use injected clocks and faked processes so outcomes are deterministic.

## Removing tests

For each candidate: state the contract in one line—if you cannot, delete; if another behavior test already covers it, delete; if the contract is obsolete, delete; if it still matters, rewrite to one shorter behavior test that obeys T1–T6, else delete.