<p align="center"><img src="docs/hero.png" alt="Leto. Not just dictation. It does the work." width="100%"></p>

<p align="center"><b>Point at anything on your screen, hold one key, and say what you want in your own language. Leto does it.</b></p>

<p align="center">
  <a href="https://leto-voice.vercel.app">Website</a> ·
  <a href="#get-started">Get started</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#safety-and-privacy">Safety and privacy</a>
</p>

Built for the **Sarvam Year-End Hackathon**, on Sarvam's speech, language and voice models. Kivi types what you say. Leto does what you mean.

<img src="docs/flight.gif" alt="Five agents look for the cheapest flight at the same time, and the best price goes into a mail" width="100%">

<p align="center"><i>“Goa ki sabse sasti flight dhoondo, aur Rahul ko mail likh do.” One sentence, five searches, one mail.</i></p>

## Dictation types. Leto acts.

| You say | Dictation | Leto |
| --- | --- | --- |
| “Yeh band karo” | types “yeh band karo” | closes the window you pointed at |
| “Iska total kitna hai?” | types the question | reads the bill and tells you |
| “Is resume se woh form bhar do” | types the sentence | fills in the form, and asks before it submits |

- **It knows what “this” and “that” are.** Every word is matched to where you were pointing when you said it.
- **There are no commands to learn.** Say it in Hindi, Hinglish, English or nine more Indian languages.
- **It uses your own apps.** It opens, closes, clicks, drags, types and sends in the programs already on your PC.
- **It can send out five agents at once** to look things up, while your mouse and screen stay yours.
- **It asks first** before paying, deleting for good or losing unsaved work.

<table>
  <tr>
    <td width="50%"><img src="docs/form.gif" alt="A resume filled into a job form"><br><b>This into that.</b> “Is resume se woh form bhar do.”</td>
    <td width="50%"><img src="docs/excel.gif" alt="Totals and a chart made in a spreadsheet"><br><b>A real job.</b> “Har branch ka total nikalo, sabse kam ko laal karo, chart bana do.”</td>
  </tr>
</table>

<sub>These clips are animated demos from our launch video, not screen recordings. The names, sites and prices in them are made up.</sub>

## Get started

You need Windows, Python 3.12 and a Sarvam API key.

```powershell
git clone https://github.com/pram1t/Leto-the-Multilingual-Computer-Use.git leto-app
cd leto-app
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
```

Put your key in `.env`, then start it:

```powershell
.venv\Scripts\python -m leto
```

| Do this | To |
| --- | --- |
| Hold **Right Ctrl** and talk | tell Leto what to do, while you point with the mouse |
| Press **Ctrl+Alt+K** | type instead of talking; point while you type each word |
| Press **Ctrl+Alt+H** | hide or show the heatmap (with `--eyes`); your eyes guide it either way. Or just say "heatmap band karo" |
| Press **Enter**, or say yes in your own words | approve a step it asks about |
| Press **Esc**, or say no | refuse, or cancel whatever is running |
| Tap the talk key | silence its voice |
| Talk while it works | pause it, then correct or add to the task |

<details>
<summary><b>More things it can do</b></summary>

- **Other languages:** `python -m leto --language tamil` (or english, bengali, gujarati, kannada, malayalam, marathi, odia, punjabi, telugu). The default, hindi, understands Hinglish and English too. `auto` detects the language, but mishears short commands more often.
- **Dictate** by just saying the text while the caret is in a field, or while you look at the field.
- **Ask for files:** duplicates (compared by contents), old, large or leftover ones. It can copy them to a new folder on the desktop; this never moves or deletes any.
- **Follow up:** it remembers the last three requests for three minutes, so "make that 12 instead" works.
- **It talks back** in your language. `LETO_VOICE=0` turns the voice off.
- **Record it:** `python -m leto --recordable` lets screen recorders see the heatmap and the status bar.

</details>

## How it works

```mermaid
flowchart LR
    A["Your voice<br>a time for every word"] --> C["What you mean<br>words + where you pointed + the screen"]
    B["Your mouse<br>or your eyes"] --> C
    C --> D["Leto acts<br>in your own apps"]
    C --> E["Up to five agents<br>look things up"]
    E --> D
    D --> F{"A step you<br>did not order?"}
    F -- yes --> G["It asks you"]
    G --> H["Checked, then<br>told aloud"]
    F -- no --> H
```

1. **It listens.** Sarvam `saaras:v4` streams the speech back with a time for every word.
2. **It matches words to places.** Where you point and look is remembered as you talk. The sentence is cut into phrases wherever your attention moved.
3. **It works out what you mean.** A Sarvam-hosted model gets your words, what you attended to in each phrase, the open windows, the text of the one you attended to, and the whole screen.
4. **It acts.** Its tools run while it is still writing the rest. For anything longer than a step it first writes down what must be true at the end, and keeps that list up to date.
5. **It asks.** Before a step such as sending or deleting, Sarvam Prism and the model both judge whether your words ordered it. Unless both agree, it asks you.
6. **It answers.** Sarvam Bulbul (`bulbul:v4-flash`) says the answer or the question aloud.

<details>
<summary><b>The parts behind longer jobs</b></summary>

- **Agents:** what can be looked up in separate pieces goes to up to five agents at once, fewer when memory is short. The code calls them scouts. Each has a mind and a tab of its own in a hidden browser without your accounts, and never touches your mouse or screen.
- **A second look:** before you hear that a longer job is done, a separate check compares your words with what was really done and seen, and can send it back to work, twice at most.
- **It shows what it says:** it scrolls to each thing it talks about, marks it on the page and says it.
- **Yes or no in any language:** Prism reads your spoken answer in a fraction of a second.
- **The right script:** should the model write Hindi or Tamil in Latin letters, Prism notices and Sarvam's transliteration puts it into its own script before it is spoken.

</details>

## It can follow your eyes

<img src="docs/eyes.gif" alt="Looking at a window and saying close this" width="100%">

With an ordinary webcam, Leto can use where you look as well as where you point. This is **still an experiment**: your gaze is a rough hint about the area or window you mean, and your mouse is exact. If you move the mouse while you talk, the mouse wins.

```powershell
.venv\Scripts\python -m leto.heat     # follow the dots once, about a minute
.venv\Scripts\python -m leto --eyes   # voice and eyes together
```

<details>
<summary><b>How the eye tracking works</b></summary>

On three of the calibration dots you move your head while your eyes stay on the dot; that teaches it your face in 3D. The last dots check it after you have moved. `python -m leto.heat --recalibrate` repeats this.

It works out where your head is, where your eyeballs sit in it, and where the line through each iris meets the screen. A Bayesian filter then keeps a probability for every spot, knowing that eyes either rest or jump. The blob sits on its best guess, violet at the edge and red inside; the surer it is, the wider and brighter it burns. When it loses your eyes, the blob fades out. Clicks correct it as you work.

The model is not told the blob but the real, much wider map: the whole screen with three zones drawn on it (red is the best guess, orange and yellow are wider), a sharp crop of yellow, and how much of the gaze fell on each window. It reads everything, prefers what fits your words in or near the zones, and may choose something outside them. Closing a window your gaze is not clearly on needs Enter.

Camera pictures are measured in memory and dropped. `gaze_calibration.npz` holds the result and `gaze_recording.npz` the face points seen during calibration; both stay on this computer and hold no pictures.

</details>

## Safety and privacy

**What leaves your computer:** audio, only while the talk key is held. Every request also sends Sarvam a screenshot of one display, the open window titles and the text of one window.

**What stays on it:** everything is recorded for good in `logs/`: what was heard, looked at, sent as text, clicked, typed and answered, with times, tokens and rupees. That includes private text, so delete the folder when you like. Your voice and the screenshots are kept there too, unless `LETO_KEEP_MEDIA=0`. `leto.log` is the same story in plain text.

**When it stops or asks:**

- It presses Enter and buttons itself, and asks before a final step you did not order. It always asks before paying, deleting for good or losing unsaved work.
- It asks before pressing anything named like Send, Delete or Pay that you did not order, before any key that could submit, and before closing a window you were not clearly pointing or looking at (a window that fills the screen always asks). Those name checks are a list of words, so watch what it does.
- Clicking or typing while it works stops it.
- It refuses to type into fields that Windows marks as passwords.
- The agents open public websites and may type what your request needs there, such as a pin code. They have no accounts, cannot download, do not press buttons named like Buy or Send, and do not send forms with more than two fields.

## Numbers and tests

```powershell
.venv\Scripts\python -m leto.stats --requests   # outcomes, times, tokens and cost of the latest run; --all adds up every run
.venv\Scripts\python -m pytest -q               # opens a few small windows of its own, never moves the mouse
```

`python tests/live/run.py` checks the whole chain: a synthetic voice through Sarvam, a gaze as wrong as the webcam's, the real model, and real clicks and keys in real browser windows. It uses Sarvam credits, covers the screen, waits until nobody has touched the computer for 15 seconds, and stops at the first real touch.

---

<p align="center">An independent hackathon entry, not a Sarvam product. Third-party code is credited in <a href="NOTICE.md">NOTICE.md</a>.</p>
