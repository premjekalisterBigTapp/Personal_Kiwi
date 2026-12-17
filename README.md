# 🥝 Kiwi

A voice and screen assistant for Windows. Tell it what you want done, by typing or talking, and it looks at your screen and does it with your mouse and keyboard.

Kiwi is built on [Freefall](https://github.com/walidboulanouar/freefall) (MIT), and adds the Windows app: the window, voice input, and full mouse and keyboard control.

## Run it

You need Windows 10 or 11, [Python 3.11+](https://www.python.org/downloads/) and an OpenAI API key with credits.

1. Double-click **`Kiwi.bat`**. The first run installs what Kiwi needs.
2. Open **`.env`** and paste your key after `OPENAI_API_KEY=`. Save the file.
3. Type a request and press Enter. Or hold **Ctrl + Space** anywhere in Windows (or hold the mic button), speak, and let go.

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
src/kiwi/       the Windows app: window (ui/), voice, screen capture, input, stuck mode
src/freefall/   the planner and safety gate, from Freefall
tests/          run with: .venv\Scripts\python -m pip install -e .[dev,voice]  then  .venv\Scripts\python -m pytest
```

## License

MIT. See [LICENSE](LICENSE); Freefall's copyright notice is retained.
