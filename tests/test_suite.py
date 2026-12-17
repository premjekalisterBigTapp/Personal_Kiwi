"""The AI-employee suite: roles, skills, knowledge, grounded answers, documents, feedback, tasks,
routines, MCP connectors and usage. No real model calls: llm is replaced where needed."""

import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

import pytest

from kiwi import catalog, config, docgen, knowledge, llm, routines, suite, usage, verify


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setenv("KIWI_USAGE_DB", str(tmp_path / "usage.db"))
    monkeypatch.setenv("KIWI_DAILY_LIMIT", "500")
    from kiwi import consent

    consent.grant("documents")  # the permission rules themselves are tested in test_consent_*


# ---- roles and skills


def strict_ok(schema, path="$"):
    """OpenAI strict mode: every object lists all its properties as required and allows no others."""
    if schema.get("type") == "object":
        assert schema.get("additionalProperties") is False, path
        assert sorted(schema.get("required", [])) == sorted(schema["properties"]), path
        for k, v in schema["properties"].items():
            strict_ok(v, f"{path}.{k}")
    if schema.get("type") == "array":
        strict_ok(schema["items"], path + "[]")


def test_shipped_skills_and_roles_load_and_are_valid():
    skills, roles = catalog.load_skills(), catalog.load_roles()
    assert set(skills) >= {"credit-proposal", "rfi-response", "meeting-minutes", "status-deck", "gst-quote", "rm-brief"}
    assert set(roles) >= {"general", "rm-companion", "credit-analyst", "bid-manager"}
    for s in skills.values():
        strict_ok(s.schema)
        assert s.triggers and s.instructions
    for r in roles.values():
        assert all(name in skills for name in r.skills), r.name


def test_a_broken_skill_folder_is_skipped(tmp_path):
    (tmp_path / "Bad Name").mkdir()
    (tmp_path / "Bad Name" / "SKILL.md").write_text("---\nname: Bad Name\n---\nx")
    assert catalog.load_skills(tmp_path) == {}


# ---- knowledge


@pytest.fixture
def library(tmp_path):
    import docx
    import openpyxl

    folder = tmp_path / "docs"
    folder.mkdir()
    d = docx.Document()
    d.add_paragraph("Gold loan interest rate is 9.25% per annum for loans up to Rs 5 lakh.")
    d.add_paragraph("Processing fee for gold loans is 0.5% of the loan amount.")
    d.save(folder / "Gold loan product note.docx")
    wb = openpyxl.Workbook()
    wb.active.append(["Metric", "FY2026"])
    wb.active.append(["DSCR", 1.61])
    wb.save(folder / "Acme financials.xlsx")
    (folder / "~$lockfile.docx").write_text("x")
    knowledge.add_folder("rm-companion", str(folder))
    return folder


def test_index_and_search(library):
    counts = knowledge.index("rm-companion")
    assert counts == {"indexed": 2, "unchanged": 0, "failed": 0}
    hits = knowledge.search("rm-companion", "What is the gold loan rate?")
    assert hits and hits[0].title == "Gold loan product note" and "9.25%" in hits[0].text
    assert knowledge.search("credit-analyst", "gold loan rate") == [], "roles do not see each other's documents"
    assert knowledge.index("rm-companion")["unchanged"] == 2, "unchanged files are not read again"


def test_removed_files_are_forgotten(library):
    knowledge.index("rm-companion")
    (library / "Acme financials.xlsx").unlink()
    knowledge.index("rm-companion")
    assert [d["title"] for d in knowledge.documents("rm-companion")] == ["Gold loan product note"]


def test_chunks_overlap_and_cover_everything():
    text = ". ".join(f"Sentence number {i} about lending" for i in range(400))
    parts = knowledge.chunks(text)
    assert all(len(p) <= knowledge.CHUNK_CHARS + 5 for p in parts)
    assert "Sentence number 0" in parts[0] and "Sentence number 399" in parts[-1]


# ---- checks done by code


def test_figures_not_in_the_sources_are_caught():
    src = ["Revenue FY2026 Rs 486.3 crore, DSCR 1.61, ROCE 14.2%"]
    assert verify.unverified("Revenue was Rs 486.3 crore and DSCR 1.61.", src) == []
    assert verify.unverified("Revenue was Rs 512.0 crore and ROCE 16%.", src) == ["Rs 512.0 crore", "16%"]
    assert verify.unverified("Revenue grew from 4,12,600 to 4,86,300.", ["412600 and 486300"]) == []


def test_amounts_in_words_use_indian_numbering():
    assert verify.rupees_in_words(2725800) == "Rupees twenty-seven lakh twenty-five thousand eight hundred only"
    assert verify.rupees_in_words(12500000.5) == "Rupees one crore twenty-five lakh and fifty paise only"


@pytest.mark.parametrize("supplier, place, expected", [("Maharashtra", "maharashtra", "intra"), ("Karnataka", "Maharashtra", "inter")])
def test_gst_is_split_by_place_of_supply(supplier, place, expected):
    t = docgen.quote_totals({"supplier_state": supplier, "place_of_supply": place, "items": [
        {"quantity": 12, "rate": 185000, "gst_percent": 18}, {"quantity": 4, "rate": 22500, "gst_percent": 18}]})
    assert (t["taxable"], t["tax"], t["total"]) == (2310000.0, 415800.0, 2725800.0)
    if expected == "intra":
        assert (t["cgst"], t["sgst"], t["igst"]) == (207900.0, 207900.0, 0.0)
    else:
        assert (t["cgst"], t["sgst"], t["igst"]) == (0.0, 0.0, 415800.0)


def test_every_renderer_makes_a_file_that_opens(tmp_path):
    import docx
    import openpyxl
    import pptx

    doc = {"title": "T", "subtitle": "S", "summary": "x", "key_figures": [{"metric": "DSCR", "value": "1.61", "period": "FY26", "source": "[1]"}],
           "responses": [{"ref": "1.1", "question": "q", "answer": "a", "status": "Compliant"}],
           "action_items": [{"action": "a", "owner": "o", "due": "d"}],
           "sections": [{"heading": "H", "paragraphs": ["p"], "bullets": ["b"], "table": {"columns": ["A", "B"], "rows": [["1", "2"]]}}],
           "recommendation": "r"}
    docx.Document(str(docgen.docx(doc, tmp_path / "a.docx", "footer")))
    deck = {"title": "T", "subtitle": "S", "slides": [{"title": "One", "bullets": ["a", "b"], "notes": "n"}]}
    assert len(pptx.Presentation(str(docgen.pptx(deck, tmp_path / "a.pptx", "footer"))).slides) == 2
    q = {"title": "Q", "client": "C", "client_gstin": "", "place_of_supply": "MH", "supplier_state": "MH",
         "items": [{"description": "x", "hsn_sac": "998316", "quantity": 2, "rate": 100, "gst_percent": 18}], "notes": ""}
    ws = openpyxl.load_workbook(str(docgen.xlsx_quote(q, tmp_path / "q.xlsx", "footer"))).active
    assert ws["F9"].value == "=D9*E9"


# ---- routing


def test_routing_by_rules_first():
    roles, skills = catalog.load_roles(), catalog.load_skills()
    never = lambda text: pytest.fail("the model should not be asked")
    assert suite.route(roles["credit-analyst"], skills, "Draft a credit proposal for Acme", never) == ("document", "credit-proposal")
    assert suite.route(roles["bid-manager"], skills, "prepare the RFI response for Sahyadri", never) == ("document", "rfi-response")
    assert suite.route(roles["general"], skills, "open notepad", never) == ("screen", "")
    assert suite.route(roles["general"], skills, "run routine invoice entry for each row in C:\\x.xlsx", never) == ("routine", "")


def test_a_skill_the_role_does_not_have_is_not_used():
    roles, skills = catalog.load_roles(), catalog.load_skills()
    guess = lambda text: {"route": "document", "skill": "gst-quote"}
    assert suite.route(roles["rm-companion"], skills, "what about pricing", guess) == ("answer", "")


# ---- grounded answers


def fake_llm(monkeypatch, reply):
    seen = {}

    def structured(op, model, instructions, user, schema, **kw):
        seen.update(op=op, instructions=instructions, user=user)
        return reply(user) if callable(reply) else reply

    monkeypatch.setattr(llm, "structured", structured)
    return seen


def test_a_cited_answer_is_shown_with_its_sources(monkeypatch, library):
    knowledge.index("rm-companion")
    fake_llm(monkeypatch, {"answer": "The gold loan rate is 9.25% p.a.", "sources": [1], "found": True})
    r = suite.answer(catalog.load_roles()["rm-companion"], "gold loan rate?")
    assert r.text == "The gold loan rate is 9.25% p.a." and r.sources[0]["title"] == "Gold loan product note"
    assert r.warnings == []


def test_an_uncited_figure_is_never_shown_in_a_grounded_role(monkeypatch, library):
    knowledge.index("rm-companion")
    fake_llm(monkeypatch, {"answer": "The personal loan rate is 11.5%.", "sources": [], "found": False})
    r = suite.answer(catalog.load_roles()["rm-companion"], "personal loan rate?")
    assert "11.5" not in r.text and "couldn't find" in r.text


def test_an_invented_figure_in_a_cited_answer_is_flagged(monkeypatch, library):
    knowledge.index("rm-companion")
    fake_llm(monkeypatch, {"answer": "The rate is 9.25% and the fee is 1.75%.", "sources": [1], "found": True})
    r = suite.answer(catalog.load_roles()["rm-companion"], "gold loan rate and fee?")
    assert r.warnings and "1.75%" in r.warnings[0] and "9.25%" not in r.warnings[0]


def test_feedback_becomes_a_lesson_used_next_time(monkeypatch, library):
    knowledge.index("rm-companion")
    seen = fake_llm(monkeypatch, {"answer": "9.25% p.a. [1]", "sources": [1], "found": True})
    role = catalog.load_roles()["rm-companion"]
    first = suite.answer(role, "gold loan rate?")
    assert "I'll work that way" in suite.rate(first.id, False, "Always mention the processing fee too.")
    suite.answer(role, "gold loan rate?")
    assert "Always mention the processing fee too." in seen["instructions"]


# ---- documents


def test_a_document_is_made_checked_saved_for_review_and_revised(monkeypatch, library):
    knowledge.index("rm-companion")
    draft = {"title": "Brief: Acme", "subtitle": "", "summary": "DSCR 1.61 [2]; limit Rs 99 crore",
             "key_figures": [{"metric": "DSCR", "value": "1.61", "period": "FY2026", "source": "[2]"}],
             "sections": [], "recommendation": "Meet the CFO"}
    seen = fake_llm(monkeypatch, draft)
    roles, skills = catalog.load_roles(), catalog.load_skills()
    r = suite.generate(roles["rm-companion"], skills["rm-brief"], "prepare a client brief for Acme")
    assert Path(r.document["path"]).exists() and r.document["path"].endswith(".docx")
    assert r.warnings and "99 crore" in r.warnings[0] and "1.61" not in r.warnings[0]
    assert suite.review_list()[0]["status"] == "review"
    again = suite.revise(r.id, "Lead with the limit renewal date.", roles, skills)
    assert again.kind == "document" and "version 2" in again.text
    assert "Lead with the limit renewal date." in seen["user"] and "Your previous draft" in seen["user"]
    assert [w["status"] for w in suite.review_list()] == ["review", "rejected"]
    assert suite.lessons("rm-companion", "rm-brief") == ["Lead with the limit renewal date."]


def test_a_file_named_in_the_request_is_read_in_full(monkeypatch, library):
    knowledge.index("rm-companion")
    seen = fake_llm(monkeypatch, {"title": "x", "subtitle": "", "summary": "", "key_figures": [], "sections": [], "recommendation": ""})
    roles, skills = catalog.load_roles(), catalog.load_skills()
    suite.generate(roles["rm-companion"], skills["rm-brief"], "brief from the gold loan product note")
    assert "Full text of Gold loan product note" in seen["user"] and "Processing fee" in seen["user"]


# ---- tasks


NOW = dt.datetime(2026, 12, 17, 16, 0, tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))


@pytest.mark.parametrize("text, first, repeat, what", [
    ("Every Monday at 10 am, make the status deck for Falcon", (21, 10, 0), "weekly", "make the status deck for Falcon"),
    ("every weekday at 9:30 prepare the RM brief for today's meetings", (18, 9, 30), "weekdays", "prepare the RM brief for today's meetings"),
    ("every day at 6pm summarise today's emails", (17, 18, 0), "daily", "summarise today's emails"),
])
def test_schedules_are_understood(text, first, repeat, what):
    due, rep, said = suite.parse_schedule(text, NOW)
    assert (due.day, due.hour, due.minute) == first and rep == repeat and said == what


def test_due_tasks_run_and_repeat(monkeypatch):
    s = suite.Suite()
    monkeypatch.setattr(s, "route", lambda role, text: ("answer", ""))
    monkeypatch.setattr(s, "handle", lambda role, text, kind, skill="", memory="": suite.Reply("answer", "Done.", id=7))
    weekly = suite.add_task("general", "weekly summary", (NOW - dt.timedelta(minutes=1)).timestamp(), "weekly")
    once = suite.add_task("general", "one-off", (NOW - dt.timedelta(minutes=1)).timestamp(), "none")
    later = suite.add_task("general", "later", (NOW + dt.timedelta(hours=1)).timestamp(), "none")
    said = []
    s.run_due_tasks(said.append, now=NOW)
    tasks = {t["id"]: t for t in suite.task_list()}
    assert len(said) == 2
    assert tasks[weekly]["status"] == "scheduled" and tasks[weekly]["due"] > NOW.timestamp() + 6 * 86400
    assert tasks[once]["status"] == "done" and tasks[once]["last_work"] == 7
    assert tasks[later]["status"] == "scheduled"


def test_screen_tasks_are_announced_not_run(monkeypatch):
    s = suite.Suite()
    monkeypatch.setattr(s, "route", lambda role, text: ("screen", ""))
    monkeypatch.setattr(s, "handle", lambda *a, **k: pytest.fail("must not run screen work unattended"))
    suite.add_task("general", "open Tally and enter invoices", (NOW - dt.timedelta(minutes=1)).timestamp())
    said = []
    s.run_due_tasks(said.append, now=NOW)
    assert "needs the screen" in said[0]


# ---- routines


STEPS = [
    {"verb": "open", "target": "Tally"},
    {"verb": "click", "name": "Invoice No", "type": 50004, "kind": "field", "automation_id": "", "exe": "tally.exe", "window": "Tally", "rel": [10, 10]},
    {"verb": "type", "text": "INV-001", "field": "Invoice No", "exe": "tally.exe"},
    {"verb": "click", "name": "Amount", "type": 50004, "kind": "field", "automation_id": "", "exe": "tally.exe", "window": "Tally", "rel": [10, 30]},
    {"verb": "type", "text": "1500", "field": "Amount", "exe": "tally.exe"},
    {"verb": "click", "name": "Save", "type": 50000, "kind": "button", "automation_id": "", "exe": "tally.exe", "window": "Tally", "rel": [10, 50]},
]


def test_a_routine_saves_with_inputs_named_after_fields():
    r = routines.save("invoice entry", "general", "enter an invoice", STEPS)
    assert [i["name"] for i in r["inputs"]] == ["Invoice No", "Amount"]
    assert routines.find("invoice")["name"] == "invoice entry"


def test_spreadsheet_rows_map_to_inputs(tmp_path):
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.append(["invoice no", "Amount"])
    wb.active.append(["INV-7", 2500.0])
    wb.save(tmp_path / "rows.xlsx")
    rows = routines.rows_from(str(tmp_path / "rows.xlsx"))
    assert rows == [{"invoice no": "INV-7", "Amount": "2500"}]
    r = routines.save("invoice entry", "general", "x", STEPS)
    assert routines.values_for(r["inputs"], rows[0]) == {"Invoice No": "INV-7", "Amount": "2500"}


def player(located, healed=None, posted=None):
    posted = [] if posted is None else posted

    async def post(cmd, mapping):
        posted.append(cmd.raw)  # the real engine (TaskRunner._post) takes a parsed command
        return None

    async def heal(step):
        return dict(healed) if healed else None

    return routines.Player(post=post, launch=lambda t: t, locate=lambda s: located.get(s.get("name")),
                           bring_forward=lambda exe, title: True, screen=lambda: (0, 0, 1920, 1080),
                           heal=heal), posted


def test_replay_finds_controls_where_they_are_now_and_uses_the_row():
    r = routines.save("invoice entry", "general", "x", STEPS)
    p, posted = player({"Invoice No": (300, 200), "Amount": (300, 260), "Save": (500, 400)})
    ok, why = asyncio.run(p.run(r, {"Invoice No": "INV-9", "Amount": "990"}))
    assert ok, why
    assert posted == ["click 300 200", 'type "INV-9"', "click 300 260", 'type "990"', "click 500 400"]


def test_a_missing_button_is_healed_once():
    r = routines.save("invoice entry", "general", "x", STEPS)
    p, posted = player({"Invoice No": (1, 1), "Amount": (2, 2)},
                       healed={"name": "Save & Close", "type": 50000, "_done": True})
    ok, why = asyncio.run(p.run(r, {}))
    assert ok, why
    assert posted[-1] == 'type "1500"', "the healed step was done by the AI, not clicked again"
    assert p.healed[0][1]["name"] == "Save & Close"


def test_replay_stops_cleanly_when_it_cannot_heal():
    r = routines.save("invoice entry", "general", "x", STEPS)
    p, posted = player({"Invoice No": (1, 1)})
    ok, why = asyncio.run(p.run(r, {}))
    assert not ok and "Amount" in why


def test_only_fully_captured_tasks_can_become_routines():
    assert routines.replayable([STEPS[1], STEPS[2]])
    assert not routines.replayable([STEPS[1], None])
    assert not routines.replayable([{"verb": "wait", "ms": 10}])


# ---- connectors


def test_mcp_tools_work_and_changes_need_approval(tmp_path):
    from kiwi.mcp_client import Connectors

    cfg = tmp_path / "mcp.json"
    server = Path(__file__).parent / "fixtures" / "mcp_bank.py"
    cfg.write_text(json.dumps({"servers": {"bank": {"command": sys.executable, "args": [str(server)], "roles": ["rm-companion"]}}}))
    asked = []
    c = Connectors(confirm=lambda s: asked.append(s) or False, config=cfg)
    try:
        c.wait_ready(40)
        assert c.available("rm-companion") and not c.available("bid-manager")
        assert {s["name"] for s in c.specs("rm-companion")} == {"bank__lookup_rate", "bank__send_rate_sheet"}
        assert c.run("bank__lookup_rate", {"product": "Gold loan"}) == "9.25% p.a."
        assert "declined" in c.run("bank__send_rate_sheet", {"email": "a@b.c"}) and len(asked) == 1
    finally:
        c.close()


# ---- usage


def test_calls_are_logged_with_tokens_and_priced_when_known(monkeypatch, tmp_path):
    prices = tmp_path / "prices.json"
    prices.write_text(json.dumps({"m": {"input": 1.0, "cached_input": 0.1, "output": 4.0}}))
    monkeypatch.setattr(usage, "PRICES_FILE", prices)
    usage.record("answer", "m", {"input_tokens": 1000, "output_tokens": 500, "input_tokens_details": {"cached_tokens": 400}}, 1200, True, task="t1")
    usage.record("answer", "unknown-model", {"input_tokens": 10, "output_tokens": 5}, 100, False, task="t1")
    s = usage.summary()
    m = {x["model"]: x for x in s["by_model"]}
    assert m["m"]["cost"] == pytest.approx((600 * 1.0 + 400 * 0.1 + 500 * 4.0) / 1e6)
    assert m["unknown-model"]["cost"] is None
    assert s["failed"] == 1 and s["top_tasks"][0]["task"] == "t1"


def test_daily_series_is_zero_filled_and_recent_feed_is_newest_first(monkeypatch, tmp_path):
    monkeypatch.setattr(usage, "PRICES_FILE", tmp_path / "none.json")
    usage.record("answer", "m", {"input_tokens": 10, "output_tokens": 5}, 100, True, task="t1")
    usage.record("answer", "m", {"input_tokens": 20, "output_tokens": 5}, 200, False, task="t1")
    days = usage.daily(3)
    assert len(days) == 3 and days[-1]["calls"] == 2 and days[-1]["failed"] == 1
    assert days[0]["calls"] == 0 and days[0]["day"] < days[-1]["day"]
    feed = usage.recent(5)
    assert [c["ok"] for c in feed] == [False, True]
    assert feed[0]["input"] == 20 and feed[0]["latency_ms"] == 200


# ---- the role comes from the request


ROLES_ = None


def decide(text, last="general", model=None, docs=None):
    roles, skills = catalog.load_roles(), catalog.load_skills()
    never = lambda t, hint: pytest.fail(f"the model should not be asked: {t}")
    return suite.decide(roles, skills, text, last, model or never, lambda role, t: role in (docs or ()))


@pytest.mark.parametrize("text, expected", [
    ("Draft a credit proposal for Acme Steel", ("credit-analyst", "document", "credit-proposal")),
    ("Prepare the RFI response for Sahyadri Bank", ("bid-manager", "document", "rfi-response")),
    ("Make a quotation for 12 months of support", ("bid-manager", "document", "gst-quote")),
    ("Prepare a client brief for my meeting with Mehta Exports", ("rm-companion", "document", "rm-brief")),
    ("open notepad", ("general", "screen", "")),
])
def test_role_and_route_from_the_words_alone(text, expected):
    assert decide(text) == expected


def test_a_shared_skill_stays_with_the_current_role():
    assert decide("Write the minutes of meeting from these notes", last="credit-analyst") == \
        ("credit-analyst", "document", "meeting-minutes")


def test_a_clear_question_moves_to_the_role_that_owns_it():
    asked = lambda t, hint: {"route": "answer", "skill": ""}
    assert decide("What is the borrower's DSCR and current ratio?", model=asked)[0] == "credit-analyst"
    assert decide("What are the gold loan interest rate and processing fees?", model=asked)[0] == "rm-companion"


def test_an_unclear_follow_up_asks_the_model_with_the_last_role_as_a_hint():
    hints = []

    def model(text, hint):
        hints.append(hint)
        return {"role": hint, "route": "answer", "skill": ""}

    assert decide("and what about last year?", last="credit-analyst", model=model) == ("credit-analyst", "answer", "")
    assert hints == ["credit-analyst"]


def test_the_model_cannot_pick_a_skill_the_role_lacks():
    model = lambda text, hint: {"role": "rm-companion", "route": "document", "skill": "gst-quote"}
    assert decide("sort this out please", model=model) == ("rm-companion", "answer", "")


# ---- direct Excel control


@pytest.fixture
def book(tmp_path):
    import openpyxl

    p = tmp_path / "Invoices.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Ledger"
    ws.append(["Invoice", "Amount", "Client"])
    for inv, amt, client in [("INV-003", 2500, "Mehta"), ("INV-001", 1250, "Acme"), ("INV-002", 1500, "Bose")]:
        ws.append([inv, amt, client])
    wb.save(p)
    return p


def test_read_a_range_and_the_sheets(book):
    from kiwi import excel

    assert excel.read(str(book), "A1:B2", "Ledger") == [["Invoice", "Amount"], ["INV-003", 2500]]
    assert [s["name"] for s in excel.sheets(str(book))] == ["Ledger"]


def test_write_formulas_and_keep_a_backup(book):
    from kiwi import excel

    excel.write(str(book), {"B5": "=SUM(B2:B4)", "A5": "Total"}, "Ledger")
    assert excel.formulas(str(book), "Ledger") == [{"cell": "B5", "formula": "=SUM(B2:B4)"}]
    assert book.with_name("Invoices.kiwi-backup.xlsx").exists()


def test_sort_keeps_the_header_and_rows_together(book):
    from kiwi import excel

    excel.sort(str(book), "A1:C4", "A")
    rows = excel.read(str(book), "A1:C4", "Ledger")
    assert rows[0] == ["Invoice", "Amount", "Client"]
    assert [r[0] for r in rows[1:]] == ["INV-001", "INV-002", "INV-003"]
    assert rows[1] == ["INV-001", 1250, "Acme"], "each row moves as one"


def test_a_sort_that_would_break_formulas_is_refused(book):
    from kiwi import excel

    excel.write(str(book), {"A2": "=B2"}, "Ledger")
    with pytest.raises(excel.ExcelError, match="formulas"):
        excel.sort(str(book), "A2:C4", "A", sheet="Ledger")


def test_a_failed_change_leaves_the_file_untouched(book):
    from kiwi import excel

    before = book.read_bytes()
    with pytest.raises(excel.ExcelError):
        excel.write(str(book), {"B2": 1}, "NoSuchSheet")
    assert book.read_bytes() == before


def test_charts_and_filters(book):
    import openpyxl
    from kiwi import excel

    excel.chart(str(book), "bar", "A1:B4", "Invoices", "E2", "Ledger")
    excel.filter_range(str(book), "A1:C4", "Ledger")
    ws = openpyxl.load_workbook(book)["Ledger"]
    assert len(ws._charts) == 1 and ws.auto_filter.ref == "A1:C4"
    with pytest.raises(excel.ExcelError):
        excel.chart(str(book), "radar", "A1:B4", "x")


def test_reads_are_capped(book):
    from kiwi import excel

    with pytest.raises(excel.ExcelError, match="more than"):
        excel.read(str(book), "A1:ZZ9999", "Ledger")


# ---- permission before anything leaves the computer


def test_nothing_is_sent_about_documents_without_permission(monkeypatch, library):
    from kiwi import consent

    knowledge.index("rm-companion")
    consent.revoke("documents")
    sent = []
    monkeypatch.setattr(llm, "structured", lambda *a, **k: sent.append(a) or {"answer": "x", "sources": [1], "found": True})
    with pytest.raises(consent.ConsentRequired) as exc:
        suite.answer(catalog.load_roles()["rm-companion"], "gold loan rate?")
    assert exc.value.kind == "documents" and sent == []


def test_a_document_is_not_drafted_without_permission(monkeypatch, library):
    from kiwi import consent

    knowledge.index("rm-companion")
    consent.revoke("documents")
    monkeypatch.setattr(llm, "structured", lambda *a, **k: pytest.fail("must not be called"))
    with pytest.raises(consent.ConsentRequired):
        suite.generate(catalog.load_roles()["rm-companion"], catalog.load_skills()["rm-brief"], "brief for the gold loan note")


def test_questions_with_no_document_text_need_no_document_permission(monkeypatch, tmp_path):
    from kiwi import consent

    consent.revoke("documents")
    monkeypatch.setattr(llm, "structured", lambda *a, **k: {"answer": "Paris.", "sources": [], "found": False})
    assert suite.answer(catalog.load_roles()["general"], "capital of France?").text == "Paris."


def test_a_screen_task_captures_nothing_without_permission(monkeypatch):
    from kiwi import consent
    from kiwi.client import TaskRunner

    consent.revoke("screen")
    grabbed = []
    runner = TaskRunner("ws://127.0.0.1:9/v1/session", "t", "dry-run", lambda *a: None, None,
                        grab=lambda: grabbed.append(1) or pytest.fail("must not capture"))
    with pytest.raises(consent.ConsentRequired) as exc:
        asyncio.run(runner.run("open notepad"))
    assert exc.value.kind == "screen" and grabbed == []


def test_stuck_mode_sends_no_screenshot_without_permission(monkeypatch):
    from kiwi import consent, stuck

    consent.revoke("screen")
    monkeypatch.setattr(stuck.httpx, "post", lambda *a, **k: pytest.fail("must not be called"))
    with pytest.raises(consent.ConsentRequired):
        stuck.advise("sk-test", "gpt-6.3-astra", "task", [], "stuck", b"jpeg")


def test_permissions_are_stored_and_can_be_taken_back():
    from kiwi import consent

    assert consent.status()["screen"]["allowed"] is False  # default: nothing allowed
    consent.grant("screen")
    assert consent.granted("screen")
    consent.revoke("screen")
    assert not consent.granted("screen")
    with pytest.raises(ValueError):
        consent.grant("everything")


@pytest.mark.parametrize("provider", ["openai:gpt-6.1-terra", "openai-compatible:local"])
def test_gpt_is_the_default(provider):
    from kiwi import consent

    consent.require_provider(provider, asked_for_by_user=False)


def test_claude_is_refused_unless_asked_for_and_allowed(monkeypatch):
    from kiwi import consent

    with pytest.raises(consent.ConsentRequired):
        consent.require_provider("anthropic:claude-opus-5-5", asked_for_by_user=False)
    with pytest.raises(consent.ConsentRequired):
        consent.require_provider("anthropic:claude-opus-5-5", asked_for_by_user=True)  # asked, but not allowed yet
    consent.grant("claude")
    consent.require_provider("anthropic:claude-opus-5-5", asked_for_by_user=True)
    with pytest.raises(consent.ConsentRequired):
        consent.require_provider("anthropic:claude-opus-5-5", asked_for_by_user=False)  # allowed, but not asked


def test_other_providers_are_refused_unless_asked_for():
    from kiwi import consent

    with pytest.raises(PermissionError):
        consent.require_provider("ollama:qwen3.5:9b", asked_for_by_user=False)  # local is still an AI
    with pytest.raises(PermissionError):
        consent.require_provider("gemini:gemini-3.5-flash-lite", asked_for_by_user=False)
    consent.require_provider("gemini:gemini-3.5-flash-lite", asked_for_by_user=True)
