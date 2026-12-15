"""Pytest configuration shared across the test suite.

- Sets `BCRYPT_ROUNDS=4` before any test imports `elenchus.auth`, so
  password-hashing tests run in milliseconds rather than seconds.
- Creates a single shared temp data dir and sets `ELENCHUS_DATA` to
  it before any test file imports `elenchus.server`. The registry's
  `data_dir` is captured at server-import time; sharing one dir
  across all test files ensures per-base files written by one test
  are visible to (and cleanable by) every other test.
- Provides shared SMTP / API-key defaults so route tests don't
  require real credentials.

All of these must happen at module top level (before any
`elenchus.*` import), so they sit here rather than in fixtures.
"""

import os
import tempfile

os.environ.setdefault("BCRYPT_ROUNDS", "4")

_SHARED_TEST_DATA_DIR = tempfile.mkdtemp(prefix="elenchus_pytest_")
os.environ.setdefault("ELENCHUS_DATA", _SHARED_TEST_DATA_DIR)
os.environ.setdefault("ELENCHUS_API_KEY", "test-key-for-ci")

import contextlib  # noqa: E402

import pytest  # noqa: E402

# Tables whose rows are keyed by a study's *name* and change how that study
# behaves: a consent form gates its sessions, a designated model has its
# sessions' calls checked. Test files clear the tables they know of and
# reuse the same few study names ("TRAINING", "PILOT"), so a form or a
# designation left behind by one file would silently gate or flag another
# file's sessions. They are emptied after every test, whichever file it is in.
_STUDY_KEYED_TABLES = (
    # Not keyed by study, but left behind it makes the next file's server
    # owe a backup.
    "backup_requests",
    "checklist_passes",
    "study_log_entries",
    "session_releases",
    "material_review_choices",
    "material_reviews",
    "withdrawals",
    "judge_consent_records",
    "participant_pages",
    "consent_records",
    "consent_forms",
    "probe_results",
    "probe_runs",
    "probe_sets",
    "model_checks",
    "study_model_designations",
    # The panel's work is keyed by study too: an assignment left behind
    # by one file gave the next file's export an extra staff pseudonym.
    "text_checklist_responses",
    "coverage_checklists",
    "text_condition_guesses",
    "text_pair_rankings",
    "text_ratings",
    "text_assignments",
    "text_pair_assignments",
)


@pytest.fixture(autouse=True)
def _no_study_keyed_leftovers():
    yield
    try:
        from elenchus.db import get_registry

        reg = get_registry()
    except Exception:
        return  # a test that never touched the platform database
    with reg.platform_lock:
        con = reg.platform_con()
        for table in _STUDY_KEYED_TABLES:
            # The table may not exist yet, in a test that never migrated.
            with contextlib.suppress(Exception):
                con.execute(f"DELETE FROM {table}")
