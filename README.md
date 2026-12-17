# 🥝 Kiwi

A voice and screen assistant for Windows. Tell it what you want done, by typing or talking, and it looks at your screen and does it with your mouse and keyboard.

Kiwi is built on [Freefall](https://github.com/walidboulanouar/freefall) (MIT), and adds the Windows app: the window, voice input, and full mouse and keyboard control.

## Run it

You need Windows 10 or 11, [Python 3.11+](https://www.python.org/downloads/) and an OpenAI API key with credits.

1. Double-click **`Kiwi.bat`**. The first run installs what Kiwi needs.
2. Open **`.env`** and paste your key after `OPENAI_API_KEY=`. Save the file.
3. Type a request and press Enter. Or hold **Ctrl + Space** anywhere in Windows (or hold the mic button), speak, and let go.

## Using it

- **Preview** (the default): Kiwi tells you what it would do. It does not click or type.
- **Act**: Kiwi uses your mouse and keyboard. Its window hides while it works.
- **To stop it**, press **Esc twice**. Moving the mouse or typing while it is in the middle of an action also stops it.
- Before something risky, such as sending or deleting, Kiwi asks you first.
- **Mini window:** while she works, Kiwi shrinks to a small floating window with mic, mute and stop. You can also shrink her yourself with the button next to the speaker.
- **Kiwi talks back**, with a comrade's personality. The speaker button mutes her, and she stops talking as soon as you start. The personality is only in how she speaks to you, not in anything she types or writes for you. Her voice is AI-generated.
- **If Kiwi gets stuck** (it repeats itself, its actions fail, or nothing changes), it shows a full-detail screenshot to a stronger model and tries again. If that doesn't help, it shows you what it sees and asks what to do.

Start with something harmless: *"Open Notepad and type hello from Kiwi"*.

## Settings

All in `.env`. Only the key is required.

| Setting | Default | What it is |
|---|---|---|
| `OPENAI_API_KEY` | | your key |
| `KIWI_MODEL` | `openai:gpt-6.1-terra` | the model that looks at the screen and plans |
| `KIWI_SAFETY_MODEL` | `openai:gpt-6-luna` | the model that judges whether an action is risky |
| `KIWI_VOICE_MODEL` | `gpt-4o-mini-transcribe` | speech to text. Set to `whisper-1` to use Whisper |
| `KIWI_TTS_VOICE` | `coral` | her voice. Others include `nova`, `shimmer`, `sage` |
| `KIWI_TTS_MODEL` | `gpt-4o-mini-tts` | text to speech |
| `KIWI_STUCK_MODEL` | `gpt-6.3-astra` | the stronger model that takes a look when Kiwi is stuck |

## Privacy and limits

- **While a task runs, screenshots of your main display are sent to OpenAI**, along with your request. Voice recordings go to OpenAI for transcription, and Kiwi's replies go to OpenAI to be spoken. Close anything you don't want it to see.
- Kiwi does not black out password fields or other private content in those screenshots.
- It sees and controls the **main display only**.
- It can't control apps running as administrator, and Esc twice may not register while one is focused.
- Each task's steps, including text Kiwi types, are logged on your computer in `data\runs\`. Delete that folder whenever you like.
- It can make mistakes. Watch it in Act mode, and keep it away from banking and anything you can't undo.

## Layout

```
src/kiwi/       the Windows app: window (ui/), voice, screen capture, input, stuck mode
src/freefall/   the planner and safety gate, from Freefall
tests/          run with: .venv\Scripts\python -m pip install -e .[dev,voice]  then  .venv\Scripts\python -m pytest
```

## License

MIT. See [LICENSE](LICENSE); Freefall's copyright notice is retained.
