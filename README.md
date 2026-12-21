# 🥝 Kiwi

A voice and screen assistant for Windows. Tell it what you want done, by typing or talking, and it looks at your screen and does it with your mouse and keyboard.

Kiwi is built on [Freefall](https://github.com/walidboulanouar/freefall) (MIT), and adds the Windows app: the window, voice input, and full mouse and keyboard control.

## Run it

You need Windows 10 or 11, [Python 3.11+](https://www.python.org/downloads/) and an OpenAI API key with credits.

1. Double-click **`Kiwi.bat`**. The first run installs what Kiwi needs.
2. Open **`.env`** and paste your key after `OPENAI_API_KEY=`. Save the file.
3. Type a request and press Enter. Or hold **Ctrl + Space** anywhere in Windows (or hold the mic button), speak, and let go.

## What Kiwi is

An AI employee for Windows, set up per business area. Each **role** (RM Companion, Credit Analyst,
Bid Manager, ...) has its own documents, skills and rules, and learns from your feedback.

- **Answers from your documents, with sources.** In grounded roles she only states what the documents say;
  figures that don't appear in the cited sources are flagged, and a question the documents can't answer gets
  "I couldn't find that", not a guess.
- **Makes real documents.** Credit proposals, RFI/RFP responses, RM client briefs, meeting minutes, status decks,
  GST quotations. The model writes the content; code builds the Word, PowerPoint or Excel file and does all the
  arithmetic (GST, totals, amount in words). Every draft waits in Review for your approval.
- **Learns from feedback.** 👎 on an answer, or "changes?" on a draft, becomes a rule for that role; drafts are
  revised and versioned.
- **Takes assigned work.** "Every Monday at 10, make the status deck". Documents are done on time and wait in Review;
  anything needing the screen is announced, never done unattended.
- **Learns a screen task once, then repeats it with no AI.** Do it once in Act mode and save it as a routine.
  Replays click the real controls by name, can run once per row of a spreadsheet, and cost nothing. If an app
  changes, she finds the new control with AI once, asks you, and updates the routine.
- **Connectors (MCP).** Any MCP server (Gmail, Drive, databases, internal APIs) becomes tools she can use; anything
  that changes something asks you first.
- **Usage page.** Calls, tokens, cost (from `prices.json`), latency and the most expensive work, all on this computer.

Roles and skills are folders: `roles/<name>/ROLE.md` and `skills/<name>/SKILL.md` (the open Agent Skills format)
with a JSON schema. Add a business area by adding a folder.

## Using it

- **Preview** (the default): Kiwi tells you what she would do. She does not click or type.
- **Act**: she uses your mouse and keyboard, and shrinks to a small floating window while she works.
- **To stop her**, press **Esc twice**. **To change course**, hold Ctrl + Space while she works and say what you want instead.
- **To talk**, hold Ctrl + Space, hold the mic button, or turn on the ear button and say **"Hey Kiwi"**.
- She talks back. The speaker button mutes her. Her voice is AI-generated.
- She remembers the conversation, and anything you tell her to: *"Remember that I use Chrome"*, *"Forget Chrome"*. The clock button opens your history.
- Before something risky, she asks first. A spoken request to send, delete or buy something is read back to you before she starts.
- If she gets stuck, a stronger model looks at the screen. If that doesn't help, she asks you.

Things she does without touching the screen:

- *"Remind me in 20 minutes to call Ravi"*
- *"Find my budget file"* (Desktop, Documents, Downloads)
- *"What's my day like?"*, and a heads-up five minutes before a meeting (needs `KIWI_CALENDAR_URL`)

## Settings

All in `.env`. Only the key is required.

| Setting | Default | What it is |
|---|---|---|
| `OPENAI_API_KEY` | | your key |
| `KIWI_BLOCKED_APPS` | password managers, Teams, Outlook, WhatsApp, Signal, Remote Desktop, Windows Security, `.env` | apps she must never look at or touch |
| `KIWI_DAILY_LIMIT` | `500` | most calls to OpenAI in a day. `0` = no limit |
| `KIWI_WAKE_WORD` | `off` | listen for "Hey Kiwi" as soon as she opens |
| `KIWI_CALENDAR_URL` | | private iCal link to your calendar |
| `KIWI_TEXT_MODEL` | `gpt-6.1-terra` | answers and documents |
| `KIWI_MODEL` | `openai:gpt-6.1-terra` | the model that looks at the screen and plans |
| `KIWI_SAFETY_MODEL` | `openai:gpt-6-luna` | the model that judges whether an action is risky |
| `KIWI_STUCK_MODEL` | `gpt-6.3-astra` | the stronger model for when she is stuck |
| `KIWI_VOICE_MODEL` | `gpt-4o-mini-transcribe` | speech to text. `whisper-1` also works |
| `KIWI_TTS_VOICE` | `coral` | her voice. Others include `nova`, `shimmer`, `sage` |
| `KIWI_TTS_MODEL` | `gpt-4o-mini-tts` | text to speech |

## Privacy and limits

- **While a task runs, screenshots of the monitor you are working on are sent to OpenAI**, with your request, the recent conversation, things you asked her to remember, and the names of the buttons in the front window.
- Windows belonging to apps in `KIWI_BLOCKED_APPS` are painted black before a screenshot is sent, and she will not click or type in them. Matching is by program name and window title, so it is a strong safeguard and not a guarantee.
- "Hey Kiwi" is detected on your computer (a 40 MB model, downloaded the first time). Audio goes to OpenAI only after that, or while you hold the talk key.
- History, memory and reminders are in `data\history.db` on your computer. Task logs, including text she types, are in `data\runs\`.
- She can't control apps running as administrator, and Esc twice may not register while one is focused.
- She can make mistakes. Watch her in Act mode, and keep her away from banking and anything you can't undo.

## Layout

```
src/kiwi/       the app: window (ui/), voice, screen, input, stuck mode, suite, knowledge, documents, routines, MCP
roles/, skills/ business areas and document skills (editable)
src/freefall/   the planner and safety gate, from Freefall
tests/          run with: .venv\Scripts\python -m pip install -e .[dev,voice]  then  .venv\Scripts\python -m pytest
```

## License

MIT. See [LICENSE](LICENSE); Freefall's copyright notice is retained.

## Cheaper everyday requests

- **No AI:** "scroll down", "new tab", "open calculator", "click Refresh", `type "Regards"`. Anything that could send, delete or pay still goes through the planner and asks first.
- **Per-app notes:** say "note for Excel: dates are dd-mm-yyyy". Kiwi uses it only while Excel is in front. "my app notes" lists them.
- **Stricter mode:** `KIWI_ASK=every` in `.env` asks before every click and keystroke.

## Excel

Say what you want: "how much does each party owe in ledger.xlsx", "add a total row and a chart to the sales spreadsheet", "make a new spreadsheet of monthly costs". Kiwi shows the changes and waits for your yes (in Preview she only lists them). "undo the last excel change" puts the file back. The workbook's contents go to OpenAI, so she asks for permission first.
