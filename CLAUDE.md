# KIWI: Kalister's Interactive Work Intelligence

Reference for any new chat. Read this first; it records what exists, why, what was tested and what is next.

## 1. What Kiwi is

A Windows desktop **AI employee**. One assistant that works in **roles** (business areas: RM Companion, Credit
Analyst, Bid Manager, General). It answers from a role's own documents with sources, drafts real Word/PowerPoint/
Excel documents, learns from feedback, takes scheduled work, operates apps on screen, and **learns a screen task once
then replays it with no AI** (routines). Built on **Freefall** (github.com/walidboulanouar/freefall, MIT; vendored in
`src/freefall/`, credit kept in README and LICENSE).

**Positioning (agreed with the user):** not "another assistant with Gmail" (ChatGPT/Claude already do that). The
differentiator is office work in apps with no API (Tally, SAP GUI, internal tools, portals) done **deterministically**:
AI learns the task once, replays cost ₹0 with no hallucination, and it self-heals with approval when the app changes.
Plus grounded document work for business areas (banking first), with code-checked figures. Target audience for the
launch: LinkedIn / hiring managers (user's goal: a 15-20 LPA AI role); Indian IT services and BFSI.

## 2. The user and how to work with them

- Owner of the folder `d:\PremJeKalister\Projects_Personal\FreeFall` (Freefall clone; Kiwi lives in `Kiwi/`).
- Not deeply technical in places: explain in plain words, short sentences, no jargon without a gloss.
- When they say **"plan first / tell me first / answer first"**: stop after the plan or answer and wait.
- Otherwise build end to end and **test for real** (real app, real models, real mouse where safe). They value proof.
- Kiwi addresses the user as **"Sir"**. Spoken persona: witty, light left-wing/communist slang ("seize the means",
  "five-year plan", "proletariat"), Doctor Doom aesthetics, female (face: `src/kiwi/ui/kiwi-face.jpg`). The persona
  never appears in work output (documents, typed text, emails, queries) and never causes a refusal.
- Real screen tests take over their mouse: warn them ("hands off for ~N seconds") before running one.
- Never print or commit the API key (`Kiwi/.env`). The GitHub repo is **public**.

## 3. Run, test, ship

```
Kiwi.bat                         # first run installs .venv; later runs start Kiwi (one window only)
Kiwi.bat --replace               # restart: closes the running Kiwi, opens the new one
.venv\Scripts\python -m pytest   # 179 tests, ~95 s, offline (fake models, fake input)
```
- Python 3.11 venv in `Kiwi/.venv`. Bumping the marker name in `Kiwi.bat` (`.kiwi-ready-N`) forces a reinstall.
- `.env` (gitignored) holds `OPENAI_API_KEY` and settings; `.env.example` documents them. Settings are read fresh.
- Local data (gitignored) in `Kiwi/data/`: `history.db` (chat, memory facts, reminders), `suite.db` (knowledge,
  lessons, work/review, tasks, routines), `usage.db` (call log), `runs/*.jsonl` (per-task step logs), `outputs/`
  (generated documents), `brain.log`, `voice-cache/`, `window.json`, `role.txt`.
- Git: local repo in `Kiwi/`, branch `main`, remote `https://github.com/premjekalisterBigTapp/Personal_Kiwi.git`.
  **Never pushed**: push needs the user's browser sign-in (`git push -u origin main`). Commit trailer in use:
  `Co-Authored-By: Claude ...` per the session reminder. Before committing, check no `.env`, `data/`, `.db`,
  `mcp.json` is staged and the key is not in any tracked file (done every commit so far).

## 4. Architecture

Two processes. The **app** (`python -m kiwi`, pywebview/WebView2 window) and the **brain** (`freefall.cli serve`
child process on loopback, started by `src/kiwi/brain.py`, owner-token HMAC handshake). The brain plans screen work
(screenshot → command lines like `click X Y`, `type "..."`, `open "..."`) and runs Freefall's safety gate.

Request flow (`app.submit` → `_work`):
1. Local, no model: `memory_command` (remember/forget), `Assistant.answer` (reminders, calendar, file find),
   schedule phrases ("every Monday at 10 ...").
2. `Suite.decide(text, last_role)` → **(role, route, skill)**. Rules first (skill triggers + role keywords +
   whether the role's own documents match), one fast call (`gpt-6-luna`, effort low) only if unclear. Short
   follow-ups keep the last role; General is never sticky. No role picker in the UI (user's request).
3. Route `answer` → grounded answer (`suite.answer`). `document` → skill (`suite.generate`). `routine` → replay
   (`app._routine_work`). `screen` → the brain via `TaskRunner` (`client.py`) with stuck mode (`stuck.py`).

### Modules (`src/kiwi/`)
| File | Does |
|---|---|
| `app.py` | Window, API for the page, routing, screen/routine workers, PiP, voice, scheduler loop, workspace data |
| `ui/index.html`, `ui/pip.html` | Main window (glass, orb with face, chat, Workspace tabs) and mini window |
| `client.py` | One screen task over the v1 protocol: frames, commands, typing 1 char at a time, cursor glide, recording steps, blocked apps, multi-monitor capture |
| `brain.py` | Starts/stops the brain process; env incl. usage hook |
| `suite.py` | Roles routing (`decide`), grounded answers, document generation, review/revise, lessons (feedback), tasks scheduler |
| `catalog.py` | Loads `roles/*/ROLE.md` and `skills/*/SKILL.md` (+ `assets/schema.json`) |
| `knowledge.py` | Per-role document library: reads docx/pptx/xlsx/pdf/txt/md/csv, chunks, SQLite FTS5 search |
| `verify.py` | Code checks: figures in answers must appear in sources; rupees in words (Indian numbering) |
| `docgen.py` | Renders JSON → .docx/.pptx/.xlsx; GST quote maths (CGST/SGST vs IGST) and Excel formulas |
| `routines.py` | Save/replay routines, inputs from spreadsheet rows, self-heal via `heal` callback |
| `controls.py` | Windows UI Automation: list controls for the planner, control at point, focus, find again, bring window forward |
| `mcp_client.py` | MCP client (stdio servers from `mcp.json`); tools to the model; approval for tools that change things |
| `llm.py` | Responses API calls (structured JSON, tool loop) with usage logging |
| `excel.py` | Direct Excel control on workbook files: read ranges, write cells and formulas, sort (refuses if it would break formulas), filter, charts. Writes go to a copy, then replace the original; the previous version is kept as `*.kiwi-backup.xlsx`. Verified against real Excel. Not yet: driving the workbook that is open in Excel (COM). |
| `usage.py` | Daily call cap, per-call log (tokens, cached, cost from `prices.json`, latency), summaries for the Usage/LLMOps page |
| `history.py` | Chat history + "remember that" facts; small context window sent to models |
| `assistant.py` | Reminders, iCal calendar (read-only), file finder: no model |
| `privacy.py` | `KIWI_BLOCKED_APPS`: blacks out blocked windows in screenshots, refuses input to them |
| `stuck.py` | Stuck detection (repeat, failures, unchanged screen, model says STUCK) → stronger model with full-res screenshot → ask the user |
| `speak.py`, `voice.py`, `wake.py`, `hotkey.py` | TTS (gpt-4o-mini-tts, cached stock lines), STT, "Hey Kiwi" (Vosk, off by default), Ctrl+Space |
| `single.py`, `ring.py`, `launcher.py`, `config.py` | One instance, click pulse, `open` (links/apps/folders, safe list), settings |

Changes made inside vendored Freefall (`src/freefall/`): Kiwi persona + Windows `open` lines in `brain/prompt.py`;
`MAX_REPLANS = 0` in `brain/loop.py` (a playing video caused endless replans, and each check cost a screenshot call);
`live_hints` hook for the controls list; `kiwi_controls` in `server/session.py`; `USAGE_HOOK` in
`providers/openai_responses.py`; `decide/openai_decisions_hook.py`.

### Roles and skills (folders, editable)
- Roles: `general`, `rm-companion`, `credit-analyst`, `bid-manager`. Frontmatter: name, title, description,
  skills, keywords (drive intent routing), grounded (true = facts only from documents).
- Skills (Agent Skills format; `metadata: kiwi.renderer, kiwi.triggers`): `credit-proposal` (docx),
  `rfi-response` (docx, response matrix), `rm-brief` (docx), `meeting-minutes` (docx), `status-deck` (pptx),
  `gst-quote` (xlsx; maths in code). Schemas are OpenAI strict JSON (test enforces it).
- New business area = new `roles/<name>/ROLE.md` (+ skills). No code.

## 5. Safety and trust rules (keep them)

- Preview mode never acts; Act mode uses real mouse/keyboard. Esc twice stops everything; user input mid-action stops it.
- Risky actions ask first (Freefall gate + Kiwi confirm dialog; a stray Enter never approves). Spoken risky
  requests are read back before running. Scheduled screen work is announced, never run unattended.
- Grounded roles: no citation → "I couldn't find that" (no figures); unverified figures flagged in yellow.
- Documents always land in Review (approve / revise with feedback → versioned / reject). Nothing is sent anywhere
  automatically. MCP tools whose names suggest a change (send, delete, create, ...) need approval per call.
- Blocked apps (default: password managers, Teams, Outlook, WhatsApp, Signal, Remote Desktop, Windows Security,
  `.env`) are blacked out of screenshots and never clicked/typed into. Kiwi's own windows are excluded from capture.
- Daily cap on OpenAI calls (`KIWI_DAILY_LIMIT`, default 500). Screenshots and requests go to OpenAI; everything
  else (history, knowledge index, routines, logs) stays on the laptop.

### Standing rules from the owner (binding, Dec 2026)

- **The default AI is OpenAI (GPT).** Claude is used only when the owner asks for Claude in that request, and only
  after "claude" is allowed. No other provider (Gemini, local, etc.) is used unless the owner asks for it.
- **Never send screen or document data to any AI without prior permission.** Permission is per kind (`screen`,
  `documents`, `claude`), stored in `data/consent.json`, default off, revocable any time. Enforced in code by
  `src/kiwi/consent.py`: `TaskRunner.run` (screen), `stuck.advise` (screenshot), `suite.answer`/`generate` (document
  text, connector data). When missing, Kiwi asks in the chat with an Allow button and sends nothing.
- Routing a request (the short text of the request, no screen or document content) uses GPT and needs no extra
  permission. Speech-to-text sends only what the owner just said. Both are OpenAI.
- A Claude bridge (Claude -> Kiwi MCP, or Kiwi -> Claude models) must go through `consent.require_provider` and the
  `documents`/`screen` permissions before any data is sent. Not built yet; the owner said Claude "needs to be allowed first".

## 6. What was tested for real (evidence)

- YouTube search and "play The Ultimate Beginner's Guide to Claude AI": works (22-28 s).
- Calculator 48 × 125 = 6,000 (read back from the app); Excel A1/A2 filled; 1 of 48 "Invoice N" buttons on the
  second monitor clicked correctly using UI Automation.
- Blocked "Teams" window is solid black in what is sent.
- Credit memo (fictional Acme Steel) uses only source figures with citations, flags missing TOL/TNW instead of
  inventing; refused to invent an interest coverage ratio. RFI response marked "Clarification needed" for the Pune
  office the documents don't support. GST quote ₹27,25,800 matches real Excel.
- MCP: rate lookup through a test server; "send" tool stopped for approval.
- **Routine demo:** learn a ledger entry with AI (14 calls) → replay 5 Excel rows in 23 s with **0 AI calls** →
  Save renamed to Post: healed with 3 calls after approval → replay again with 0 calls.
- Intent routing with the real model: "How is Acme Steel doing?" → Credit Analyst; follow-up stays; "office in Pune?"
  → Bid Manager; "capital of France" → General.
- Not yet tested with the user's own voice, real calendar link, a real Gmail MCP server, SAP, or Tally.

## 7. Decisions and why

- **pywebview + HTML/CSS** for the UI (Tkinter looked dated; Electron/Tauri too heavy).
- **SQLite** for everything now; MongoDB possible later (user's call) but SQLite fits a single-user desktop app.
- **No graph RAG yet**: research showed plain FTS (+ later local embeddings) wins on fact lookups at this size;
  graph indexing is expensive. Revisit only if logs show multi-hop failures (HippoRAG/LazyGraphRAG-style, local).
- **No Caveman** (JuliusBrussee/caveman): cuts chat verbosity for coding agents; Kiwi's cost is screenshots and
  prompt input. Better levers: prompt caching, smaller screenshots/crops, fewer turns, routing away from the planner.
- **Local models**: the laptop (i7-1355U, 16 GB, no GPU) runs qwen3.5:9b on CPU only: 140 s per screenshot, too
  slow and inaccurate for planning or safety. Worth moving: TTS (Kokoro/Piper), STT (faster-whisper/Parakeet),
  a text-only router, embeddings.
- **LLMOps**: own SQLite log + in-app page (OpenTelemetry-style field names); Langfuse etc. too heavy for a laptop;
  optional Phoenix export later.
- Routines record controls by name/type (not coordinates); numeric AutomationIds are discarded (they are window
  handles that change per launch); Kiwi's own windows are ignored when recording.

## 8. Known issues / pending

- **`prices.json` was overwritten** by another session with test data (`{"m": ...}`), so `gpt-6-luna` is unpriced;
  `gpt-6.1-terra` was never priced. Restore and add real prices (left uncommitted on purpose for the user).
- Another Claude session ("Local Whisper and SLM cost comparison") added an **LLMOps tab** (`app._llmops`,
  `usage.daily/recent`, styles in `index.html`); committed together with the intent-routing change.
- GitHub push pending (user sign-in). Gmail MCP not configured (needs the user's choice of server + Google OAuth).
- Persona slang appears in screen-task replies even in business roles ("Solidarity!"); consider per-role persona.
- "Hey Kiwi" deliberately off (user doesn't want an always-on mic yet).
- Cost levers not yet built: prompt caching (keep static prompt prefix stable), screenshot size 1280 → ~1024 or
  window crop, local STT/TTS.

## 8a. Owner decisions (Dec 2026, recorded verbatim in intent)

1. Excel: YES. Direct control of workbooks by code (read/write ranges, formulas, sort/filter, charts), not by clicking.
2. Word and PowerPoint: YES. Edit existing documents in place, not just create new ones.
3. Email: Gmail only for now (MCP). Kiwi drafts; the user approves before anything is sent.
4. Scheduled reports: YES, keep as an option.
5. Team / shared Kiwi: NOT for now.
6. Audit trail (sources, figures checked, approvals): YES, very important.
7. Voice in meetings: YES, but Google Meet only, not Teams, for now.
8. Mobile companion: interesting, research later.
- Claude bridge (Claude -> Kiwi MCP server, Kiwi -> Claude models): owner wants it, but
  "Claude up and down needs to be allowed first". Not started until the owner confirms what must be allowed.
- Naming: rename Freefall's MCP entry only with the owner's chosen name; Kiwi's server would be `kiwi`, tools prefixed `kiwi_`.

## 9. Backlog / ideas (ranked)

1. Demo package for LinkedIn: fictional banking dataset in `demo/`, 90-second video (routine ₹0 replay + credit memo
   with citations + self-heal), README with architecture diagram, post draft. Credit Freefall clearly.
2. Eval suite ("Kiwi Scorecard"): 20 replayable tasks per role, success rate, cost per task, before/after numbers.
3. Audit trail export per document (sources used, figures verified, who approved when): strong for banks.
4. SAP: SAP GUI Scripting adapter for routines (deterministic, needs scripting enabled by admin); Fiori via browser;
   S/4HANA OData exposed as an MCP server. Use cases: MIRO/FB60 invoice posting, ME21N POs, vendor master,
   FBL1N/ME2N report pulls to Excel.
5. SaaS via MCP (verify each server is official/trusted before promising a client): Google Workspace, Microsoft 365
   (Graph), Salesforce, HubSpot, Zoho, Jira/Confluence, ServiceNow, Slack, Freshdesk; Tally via its XML/ODBC
   interface or routines; government/bank portals via routines with human steps for captcha/OTP.
6. Role builder: describe a business area + drop documents → Kiwi drafts ROLE.md/skills for approval.
7. Team deployment: shared brain on the client's Azure OpenAI (India region) or on-prem model; per-user roles/permissions.
8. Notifications/hand-off: review-ready and task results to Teams/email (via MCP, approval-gated).
9. Cost: prompt caching, smaller frames, local STT/TTS, text router; then re-measure on the scorecard.
10. Packaging: signed installer, auto-update, landing page.

## 10. Research summaries (from five sub-agents, Dec 2026)

- Documents/tasks: model writes JSON, code renders (python-docx/pptx/openpyxl); library + FTS5; task states with
  review; Agent Skills folder format; first skills as built; always human-approved: sending, pricing, GST numbers,
  legal terms, unsupported claims, deletions.
- Graph RAG: plain/hybrid search first; entity table as "graph-lite"; recall on demand; graph only if logs demand.
- LLMOps: SQLite + in-app page; record tokens incl. cached/reasoning, cost, latency, outcome; 15-25 replay evals;
  LinkedIn metrics: cost per completed task, success rate before/after.
- Caveman: not useful for Kiwi (see decisions).
- Local SLM: see decisions; hardware-limited.
