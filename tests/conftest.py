import os

import pytest


@pytest.fixture(autouse=True)
def no_git_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git runs its hooks with variables such as GIT_DIR and GIT_INDEX_FILE naming this
    repository, and they win over `git -C` and a working directory. Under the pre-commit hook, the
    git commands of a test, and of the code and scripts it runs, would act on this repository
    instead of the test's own: on 2026-12-10 they committed to the branch being committed, tagged
    it and set `core.bare`. So no test sees them."""
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
