# Leto

Look at or point at something, say what you want in any words, and it happens.

Built for the Sarvam Year-End Hackathon. Kivi types what you say. This does what you mean.

## Run it (Windows, Python 3.12)

```powershell
git clone https://github.com/pram1t/Leto-the-Multilingual-Computer-Use.git leto-app
cd leto-app
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m leto
```

Copy `.env.example` to `.env` and put your Sarvam key in it first.

- **Hold Right Ctrl** and talk while you point with the mouse.
- **Ctrl+Alt+K** opens a box to type instead. Point while you type each word.
- **It talks back** in your language. Tap the talk key to silence it; `LETO_VOICE=0` turns the voice off.
- **Other languages**: `python -m leto --language tamil` (or english, bengali, gujarati, kannada, malayalam, marathi, odia,
  punjabi, telugu). The default, hindi, understands Hinglish and English too. `auto` detects the language, but mishears short
  commands more often.
- **Dictate** by just saying the text while the caret is in a field, or while you look at the field.
- **Ask for files**: duplicates (compared by contents), old, large or leftover ones. It can copy them to a new folder on
  the desktop; it never moves or deletes any.
- It presses Enter and buttons itself. It asks only before a final step you did not order (sending, submitting, deleting),
  and always before paying, deleting for good or losing unsaved work. When it asks, press **Enter** or hold the talk key and say yes in your own words.
  **Esc**, or saying no, refuses. Esc also cancels whatever is running.
- Talking while it works pauses it. What you say then corrects or adds to the task; if it was nothing, it goes on.
- It remembers the last three requests for three minutes, so "make that 12 instead" works.
- `python -m leto --recordable` lets screen recorders see the outlines.

## Eye-tracking heatmap

```powershell
.venv\Scripts\python -m leto.heat
```

Follow the dots once (about a minute). On three of them you move your head while your eyes stay on the dot; that
teaches it your face in 3D. The last dots check it after you have moved. `--recalibrate` repeats this.
`python -m leto --eyes` shows the heatmap together with voice.

It works out where your head is, where your eyeballs sit in it, and where the line through each iris meets the
screen. A Bayesian filter then keeps a probability for every spot, knowing that eyes either rest or jump.
Colour is how sure it is that you are looking within 120 pixels of a spot: green a little, yellow about a third,
red more than half. When it is very unsure, its best guess still shows as faint green. Clicks correct it as you
work.

With `--eyes`, your gaze guides the model as you speak. It gets the whole screen with three zones drawn on it (red is
the best guess, orange and yellow are wider), a sharp crop of yellow, and how much of the gaze fell on each window.
It reads everything, prefers what fits your words in or near the zones, and may choose something outside them.
If you move the mouse while you talk, the mouse wins. Closing a window your gaze is not clearly on needs Enter.

Camera pictures are measured in memory and dropped. `gaze_calibration.npz` holds the result and
`gaze_recording.npz` the face points seen during calibration; both stay on this computer and hold no pictures.

## How it works

1. Sarvam `saaras:v4` streams the speech back with a time for every word.
2. Where you point and look is remembered as you talk. The sentence is cut into phrases wherever your attention moved.
3. A Sarvam-hosted model gets your words, what you attended to in each phrase, the open windows, the text of the one
   you attended to, and the whole screen. It decides what you mean. There are no command words to learn.
4. It acts through tools, which run while it is still writing the rest.
5. Before a step such as sending or deleting, Sarvam Prism and the model both judge whether your words ordered it. Unless
   both agree, it asks you. Prism also reads your spoken yes or no, in any language, in a fraction of a second.
6. Sarvam Bulbul (`bulbul:v4-flash`) says the answer or the question aloud.

## Numbers

```powershell
.venv\Scripts\python -m leto.stats --requests
```

shows the latest run: outcomes, time per stage, tokens, cost, each kind of action, and how far off the gaze was at your
real clicks. `--all` adds up every run.

## Safety and privacy

- Audio is sent only while the talk key is held.
- Every request sends a screenshot of one display, the open window titles and the text of one window to Sarvam.
- Everything is recorded for good in `logs/`, on this computer only: what was heard, looked at, sent as text, clicked,
  typed and answered, with times, tokens and rupees. That includes private text, so delete the folder when you like.
  Your voice and the screenshots the model was sent are kept there too, unless `LETO_KEEP_MEDIA=0`. `leto.log` is the same story in plain text.
- It asks before pressing anything named like Send, Delete or Pay, before any key that could submit, and before
  closing a window you were not clearly pointing or looking at (a window that fills the screen always asks). Those name checks are a list of words, so watch what it does.
- Clicking or typing while the model works stops it.
- It refuses to type into fields that Windows marks as passwords.

## Tests

```powershell
.venv\Scripts\python -m pytest -q
```

They open a few small windows of their own and never move the mouse.

`python tests/live/run.py` checks the whole chain: a synthetic voice through Sarvam, a gaze as wrong as the webcam's,
the real model, and real clicks and keys in real browser windows. It uses Sarvam credits, covers the screen, waits until
nobody has touched the computer for 15 seconds, and stops at the first real touch.

Third-party code is credited in [NOTICE.md](NOTICE.md).
