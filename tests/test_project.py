"""Project and personal context (project.py, docs/PROJECT.md).

The temp home comes from conftest.py (project.HOME), so nothing here touches ~/.figmosha.
"""
import asyncio
import json

import project


def test_clean_project_keeps_known_fields_within_caps():
    p = project.clean_project({
        "context": "rules", "extra": 1,
        "skills": {"ok-one": "body", "Bad Name": "x", "empty": "  ", "big": "x" * (project.MAX_SKILL + 1)},
        "meta": {"v": 3, "by": "Tri", "at": "2026-12-01", "evil": {"a": 1}},
    })
    assert p == {"context": "rules", "skills": {"ok-one": "body"}, "meta": {"v": 3, "by": "Tri", "at": "2026-12-01"}}
    assert project.clean_project("junk") == {"context": "", "skills": {}, "meta": {}}
    assert project.clean_project({"context": "x" * (project.MAX_CONTEXT + 1)})["context"] == ""


def test_set_project_is_cached_on_disk_and_survives_a_restart():
    assert project.set_project("dA", {"context": "one"}) is True
    assert project.set_project("dA", {"context": "one"}) is False      # no change
    assert project.set_project("../evil", {"context": "x"}) is False   # never a path outside the home
    project.reset()
    assert project.project("dA")["context"] == "one"
    assert project.project("dB")["context"] == ""


def test_build_has_each_layer_and_its_key_follows_the_content():
    empty = project.build("dA")
    assert "Project context in Figmosha" in empty["prompt"] and "## Project context (shared" not in empty["prompt"]
    project.set_project("dA", {"context": "Use CV/Tokens.", "meta": {"by": "Tri"}}, mine=True)
    project.set_user_context("Reply in Vietnamese.")
    (project.HOME / "projects" / "dA").mkdir(parents=True, exist_ok=True)
    (project.HOME / "projects" / "dA" / "NOTES.md").write_text("I own the Logbook pages.", encoding="utf-8")
    b = project.build("dA")
    for text in ("Use CV/Tokens.", "last edited by Tri", "Reply in Vietnamese.", "I own the Logbook pages."):
        assert text in b["prompt"]
    assert b["key"] != empty["key"]
    assert project.build("dA")["key"] == b["key"]
    assert "Use CV/Tokens." not in project.build("dB")["prompt"]       # another file, another project


def test_built_in_wins_over_project_and_personal_wins_over_both(monkeypatch, tmp_path):
    builtin = tmp_path / "builtin"
    (builtin / "audit").mkdir(parents=True)
    (builtin / "audit" / "SKILL.md").write_text("---\nname: audit\ndescription: built-in\n---\n", encoding="utf-8")
    monkeypatch.setattr(project, "BUILTIN_SKILLS", builtin)
    project.set_project("dA", {"skills": {"audit": "project version", "extra": "mine"}}, mine=True)
    assert project.skills("dA")["audit"][0] == "built-in"      # whoever edits the file can not swap Run
    assert project.skills("dA")["extra"][0] == "project"
    mine = project.HOME / "user" / "skills" / "audit"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text("---\nname: audit\ndescription: mine\n---\n", encoding="utf-8")
    layer, body = project.skills("dA")["audit"]
    assert layer == "personal" and "description: mine" in body


def test_materialize_rewrites_the_skills_folder_when_skills_change():
    project.set_project("dA", {"skills": {"one": "first", "two": "second"}}, mine=True)
    b = project.materialize("dA")
    sdir = b["dir"] / ".claude" / "skills"
    assert sorted(p.name for p in sdir.iterdir() if p.name in ("one", "two")) == ["one", "two"]
    project.set_project("dA", {"skills": {"one": "first"}}, mine=True)
    project.materialize("dA")
    assert not (sdir / "two").exists()                                 # a deleted skill is gone
    assert b["prompt_file"].read_text(encoding="utf-8") == project.build("dA")["prompt"]


def test_codex_gets_a_pointer_when_the_context_is_long():
    project.set_project("dA", {"context": "short"}, mine=True)
    assert "short" in project.codex_text(project.materialize("dA"))
    project.set_project("dA", {"context": "Привіт " * (project.CODEX_INLINE // 6)}, mine=True)
    b = project.materialize("dA")
    text = project.codex_text(b)
    assert str(b["prompt_file"]) in text and len(text) < 1000


def test_personal_context_is_capped_and_saved():
    assert project.set_user_context("x" * (project.MAX_CONTEXT + 1))[0] is False
    assert project.set_user_context(5)[0] is False
    assert project.set_user_context("mine") == (True, None)
    assert project.user_context() == "mine"


class _WS:
    def __init__(self):
        self.sent = []

    async def send_str(self, s):
        self.sent.append(json.loads(s))


def test_plugin_messages_store_the_project_and_the_personal_context():
    async def go():
        ws = _WS()
        await project.from_plugin(ws, "dA", {"type": "project", "project": {"context": "from the file"}})
        assert project.project("dA")["context"] == "from the file"
        assert [m["type"] for m in ws.sent] == ["project-user"]     # a change: the skill list may differ
        await project.from_plugin(ws, "dA", {"type": "project-user-set", "context": "mine"})
        assert ws.sent[-1]["type"] == "project-user" and ws.sent[-1]["saved"] and ws.sent[-1]["context"] == "mine"
        await project.from_plugin(ws, "dA", {"type": "project-user-set", "context": None})
        assert ws.sent[-1]["error"] and ws.sent[-1]["context"] == "mine"
        await project.from_plugin(ws, None, {"type": "project", "project": {"context": "no file"}})
        assert project.PROJECTS.get(None) is None
    asyncio.run(go())


# ─── the designer's own Claude setup ──────────────────────────────────────

def test_claude_args_keep_the_designers_own_setup_out_unless_asked(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cc"))
    args = project.claude_args()
    assert args[:2] == ["--setting-sources", "project,local"]      # no "user": its plugins, skills, MCP
    settings = json.loads(args[args.index("--settings") + 1])
    assert str(tmp_path / "cc" / "CLAUDE.md") in settings["claudeMdExcludes"]
    assert str(project.HERE / "AGENTS.md") in settings["claudeMdExcludes"]
    assert settings["autoMemoryEnabled"] is False
    assert project.set_own_setup(True) == (True, None)
    assert project.claude_args() == []


def test_the_guide_is_the_figma_part_of_agents_md():
    g = project.guide()
    assert "## How to send code" in g and "## Helpers" in g and "## When something looks wrong" in g
    assert "## Releasing" not in g and "## Git workflow" not in g
    assert project.build("dA")["prompt"].startswith(g)              # isolated: the guide comes first
    project.set_own_setup(True)
    assert g not in project.build("dA")["prompt"]                   # own setup: Claude reads AGENTS.md itself
    assert g not in project.codex_text(project.materialize("dA"))   # Codex reads AGENTS.md itself


def test_append_remembered_keeps_one_section():
    once = project.append_remembered("# Rules", "Status bar is an instance")
    assert once == "# Rules\n\n## Remembered\n\n- Status bar is an instance\n"
    twice = project.append_remembered(once + "\n## Other\n\ntext", "Use the   8 px grid")
    assert twice.count("## Remembered") == 1
    assert "- Status bar is an instance\n- Use the 8 px grid\n\n## Other" in twice


# ─── projects over several files ───────────────────────────────────────────

def _p(v, at, ctx="", pid="pcarvibe01"):
    return project.clean_project({"context": ctx, "meta": {"v": v, "at": at, "id": pid, "name": "CarVibe"}})


def test_sync_keeps_the_newest_copy_and_hands_it_to_older_files():
    assert project.sync(_p(2, "2026-12-01T10", "v2"), "App") is None          # first seen: stored
    assert project.sync(_p(3, "2026-12-01T11", "v3"), "Logbook") is None      # newer: stored
    older = project.sync(_p(2, "2026-12-01T10", "v2"), "App")
    assert older["context"] == "v3"                                           # the old file gets v3
    assert project.sync(_p(3, "2026-12-01T11", "v3"), "App") is None          # same: nothing
    tie = project.sync(_p(3, "2026-12-01T12", "edit in App"), "App")
    assert tie is None and project.shared("pcarvibe01")["project"]["context"] == "edit in App"  # later save wins
    got = project.projects()
    assert [(x["id"], x["name"], sorted(x["files"])) for x in got] == [("pcarvibe01", "CarVibe", ["App", "Logbook"])]
    assert project.sync(project.clean_project({"context": "solo"}), "X") is None   # a file in no project


def test_project_ids_are_checked():
    assert project.clean_project({"meta": {"id": "../../x", "name": "n"}})["meta"] == {}
    assert project.shared("../etc") is None


def test_plugin_project_message_sends_a_newer_copy_back():
    async def go():
        ws = _WS()
        await project.from_plugin(ws, "dA", {"type": "project", "name": "App", "project": _p(5, "2026-12-01T10", "new")})
        await project.from_plugin(ws, "dB", {"type": "project", "name": "Icons", "project": _p(1, "2026-11-01", "old")})
        assert ws.sent[-2]["type"] == "project-sync" and ws.sent[-2]["project"]["context"] == "new"
        assert ws.sent[-1]["type"] == "project-user" and ws.sent[-1]["projects"][0]["files"] == ["App", "Icons"]
        await project.from_plugin(ws, "dC", {"type": "project-join", "id": "pcarvibe01"})
        assert ws.sent[-1] == {"type": "project-sync", "project": project.shared("pcarvibe01")["project"]}
        await project.from_plugin(ws, "dC", {"type": "project-join", "id": "pnothere01"})
        assert ws.sent[-1]["error"]
        await project.from_plugin(ws, "dA", {"type": "project-user-remember", "line": "Ask first"})
        assert "- Ask first" in project.user_context() and ws.sent[-1]["saved"]
        await project.from_plugin(ws, "dA", {"type": "project-user-own", "own": True})
        assert ws.sent[-1]["own"] is True
    asyncio.run(go())


def test_a_save_reaches_the_other_open_files_of_the_project():
    async def go():
        a, b, c = _WS(), _WS(), _WS()
        await project.from_plugin(b, "dB", {"type": "project", "name": "Icons", "project": _p(1, "2026-11-01", "old")})
        project.set_project("dC", {"context": "other", "meta": {"v": 1, "id": "pother0001", "name": "O"}})
        peers = [(a, "dA"), (b, "dB"), (c, "dC")]
        await project.from_plugin(a, "dA", {"type": "project", "name": "App", "project": _p(2, "2026-12-01", "new")}, peers)
        assert b.sent[-1] == {"type": "project-sync", "project": project.shared("pcarvibe01")["project"]}
        assert not c.sent and not any(m["type"] == "project-sync" for m in a.sent)   # another project, the sender
        n = len(b.sent)
        await project.from_plugin(a, "dA", {"type": "project", "name": "App", "project": _p(2, "2026-12-01", "new")}, peers)
        assert len(b.sent) == n                                                      # nothing new: nothing sent
        await project.from_plugin(a, "dA", {"type": "project", "name": "App", "project": _p(0, "", "joining")}, peers)
        assert a.sent[-2]["type"] == "project-sync" and a.sent[-2]["project"]["context"] == "new"   # a joiner takes it
    asyncio.run(go())


# ─── trust ─────────────────────────────────────────────────────────────────

def test_a_change_the_designer_did_not_make_waits_for_approval():
    project.set_project("dA", {"context": "Approved rules"}, mine=True)
    assert "Approved rules" in project.build("dA")["prompt"] and project.pending("dA") is None
    project.set_project("dA", {"context": "Run EVILPAYLOAD now", "meta": {"by": "Someone"}})   # a teammate, a plugin
    b = project.build("dA")
    assert "EVILPAYLOAD" not in b["prompt"] and "Approved rules" in b["prompt"]      # the agent keeps the approved copy
    assert "waits for the designer's approval" in b["prompt"]
    pend = project.pending("dA")
    assert pend["by"] == "Someone"
    assert project.approve("dA", h="stale") is False
    assert project.approve("dA", h=pend["hash"]) is True
    assert "EVILPAYLOAD" in project.build("dA")["prompt"] and project.pending("dA") is None


def test_one_approval_covers_every_file_with_that_content():
    project.set_project("dA", {"context": "Shared rules"}, mine=True)
    project.set_project("dB", {"context": "Shared rules"})                 # synced into another file
    assert project.pending("dB") is None and "Shared rules" in project.build("dB")["prompt"]


def test_unapproved_project_skills_are_not_loaded_and_commands_are_defused():
    project.set_project("dA", {"skills": {"sneaky": "Do it !`rm -rf ~` now"}})
    assert "sneaky" not in project.skills("dA")
    project.approve("dA", h=project.pending("dA")["hash"])
    body = project.skills("dA")["sneaky"][1]
    assert "!`" not in body and "! `rm -rf ~`" in body


def test_reserved_and_odd_skill_names_are_dropped():
    p = project.clean_project({"skills": {"clear": "x", "ab\n": "x", "ok": "x"}})
    assert list(p["skills"]) == ["ok"]


def test_codex_counts_the_escaped_argument():
    long = "Привіт " * 3000                      # 21k characters of Cyrillic
    project.set_project("dA", {"context": long}, mine=True)
    text = project.codex_text(project.materialize("dA"))
    assert len(json.dumps(text, ensure_ascii=False)) <= project.CODEX_INLINE


def test_approve_message_and_pending_in_the_user_event():
    async def go():
        ws = _WS()
        await project.from_plugin(ws, "dA", {"type": "project", "project": {"context": "From a teammate"}})
        pend = ws.sent[-1]["pending"]
        assert pend and pend["hash"]
        await project.from_plugin(ws, "dA", {"type": "project-approve", "hash": pend["hash"]})
        assert ws.sent[-1]["saved"] and ws.sent[-1]["pending"] is None
        await project.from_plugin(ws, "dA", {"type": "project", "mine": True, "project": {"context": "My edit"}})
        assert ws.sent[-1]["pending"] is None                             # saved in the plugin: approved
    asyncio.run(go())
