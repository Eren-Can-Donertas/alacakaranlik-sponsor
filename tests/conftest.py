import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sponsormail import compose, demo, institutions as inst_mod  # noqa: E402
from sponsormail.db import Database  # noqa: E402
from sponsormail.paths import Paths  # noqa: E402

ME = "uye@etu.example"


@pytest.fixture
def paths(tmp_path):
    return Paths(tmp_path / "data").ensure()


@pytest.fixture
def db(paths):
    d = Database(paths.db)
    compose.seed_templates(d)
    d.set("account", {"email": ME, "username": ME})
    d.set("profile", {"full_name": demo.DEMO_NAME, "ekip": "elektrik"})
    d.set("limits", {"interval_sec": 0, "per_hour": 1000, "per_day": 1000, "max_attempts": 3})
    yield d
    d.close()


@pytest.fixture
def demo_list(db, paths, tmp_path):
    f = tmp_path / "liste.csv"
    f.write_text(demo.DEMO_CSV, encoding="utf-8")
    headers, _ = inst_mod.read_table(f)
    rep = inst_mod.import_institutions(db, paths, f, inst_mod.guess_mapping(headers), campaign="Demo")
    return rep


def inst_by_email(db, email):
    return db.one("SELECT * FROM institutions WHERE email_norm=?", (email,))


def approved_draft(db, paths, email, **kw):
    i = inst_by_email(db, email)
    did = compose.create_draft(db, i["id"], **kw)
    err = compose.approve_draft(db, paths, did)
    assert err == "", err
    return did
