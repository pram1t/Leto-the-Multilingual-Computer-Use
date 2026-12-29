"""python -m leto"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import threading
import time
from pathlib import Path

from .vendor.skydive import windows_input

windows_input.make_dpi_aware()  # before any window exists

from . import desktop, record  # noqa: E402
from .moments import Word  # noqa: E402
from .engine import Engine  # noqa: E402
from .model import ChatModel  # noqa: E402
from .overlay import Overlay  # noqa: E402
from .pointer import TALK_KEYS, InputWatcher, PointerHistory  # noqa: E402
from .prism import Prism  # noqa: E402
from .speech import Microphone, SpeechError, Utterance  # noqa: E402
from .voice import Voice  # noqa: E402

log = logging.getLogger("leto")
ROOT = Path(__file__).resolve().parent.parent
MIN_HOLD_SECONDS = 0.25
LANGUAGES = {
    "hindi": "hi-IN", "english": "en-IN", "bengali": "bn-IN", "gujarati": "gu-IN", "kannada": "kn-IN",
    "malayalam": "ml-IN", "marathi": "mr-IN", "odia": "or-IN", "punjabi": "pa-IN", "tamil": "ta-IN", "telugu": "te-IN",
}
"""Those Leto can both hear and speak. "hindi" is for Hinglish too, and copes best with short commands."""


def load_env(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, separator, value = line.partition("=")
        if separator and not name.lstrip().startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


class App:
    def __init__(self, recordable: bool, eyes: bool = False, language: str | None = None) -> None:
        self.recordable, self.eyes = recordable, eyes
        self.camera = self.heat = self.attention = None
        if eyes:
            from .attention import Attention

            self.attention = Attention()
        env = os.environ.get
        self.key = env("SARVAM_API_KEY", "")
        chosen = language or env("LETO_LANGUAGE") or "hi-IN"
        self.language = LANGUAGES.get(chosen.lower(), chosen)
        self.voice: Voice | None = None
        self.talk_key = (env("LETO_TALK_KEY") or "right ctrl").lower()
        if self.talk_key not in TALK_KEYS:
            raise SystemExit(f"LETO_TALK_KEY must be one of: {', '.join(TALK_KEYS)}")
        self.loop = asyncio.new_event_loop()
        self.history = PointerHistory()
        self.overlay = Overlay(recordable, self._typed)
        self.watcher = InputWatcher(
            self.history, self.talk_key,
            lambda down: self._call(self._talk, down), self.overlay.ask_text, self._show_heat if eyes else None,
        )
        self.microphone = Microphone(env("LETO_WARM_MIC") == "1")
        self.utterance: Utterance | None = None
        self.monitor = windows_input.WindowsActivityMonitor()
        self.pressed_at = 0.0
        self.work: asyncio.Task | None = None
        self.hearing: set[asyncio.Task] = set()
        self.engine: Engine | None = None

    def _call(self, function, *args) -> None:
        self.loop.call_soon_threadsafe(function, *args)

    def _open_eyes(self) -> None:
        """On its own thread: opening the camera takes a moment."""
        from .eyes import CameraError, EyeCamera
        from .heat import begin

        camera = EyeCamera()
        self.camera = camera
        try:
            camera.start()
        except CameraError as error:
            self.overlay.status(f"No eye tracking: {error}", "error")
            record.note("eyes", on=False, why=str(error))
            return

        def ready(heat) -> None:
            self.heat = heat
            log.info("eye tracking is on")
            record.note("eyes", on=True)

        def gave_up() -> None:
            camera.close()
            self.overlay.status("Eye tracking is off; the mouse still works.", "idle")

        self.overlay.with_root(
            lambda root: begin(root, camera, False, self.recordable, ready, gave_up, self.attention)
        )

    def _show_heat(self) -> None:
        """Ctrl+Alt+H: draw the heatmap or not. The eyes go on guiding either way."""
        if self.heat is not None:
            self._set_heat(not self.heat.shown)
            self.overlay.status("Heatmap shown." if self.heat.shown else "Heatmap hidden. Your eyes still guide me.", "idle")

    def _set_heat(self, shown: bool) -> bool:
        if self.heat is None:
            return False
        self.heat.shown = shown
        record.note("heatmap", shown=shown)
        return True

    def _acted(self, action) -> None:
        if self.heat is not None and action is windows_input.UserAction.POINTER_BUTTON:
            x, y = desktop.cursor()
            # People look at what they click: how far off was the gaze just then?
            now = time.monotonic()
            zones = self.attention.during(now, now, 0.3, 0.0) if self.attention else None
            if zones:
                left, top, right, bottom = zones.red
                away = ((left + right) / 2 - x, (top + bottom) / 2 - y)
                record.note("gaze_check", click=(x, y), off_px=round((away[0] ** 2 + away[1] ** 2) ** 0.5),
                            inside=next((c for c in ("red", "orange", "yellow")
                                         if (r := getattr(zones, c))[0] <= x < r[2] and r[1] <= y < r[3]), "outside"))
            self.heat.clicked(x, y)
        if self.engine is not None:
            self.engine.user_acted(action)

    def _typed(self, words: list[Word]) -> None:
        self._call(self._listen, self._handle(words))

    def _listen(self, work) -> None:
        """Hearing someone out does not stop what is running: they may be answering its question."""
        task = self.loop.create_task(work)
        self.hearing.add(task)
        task.add_done_callback(self.hearing.discard)
        task.add_done_callback(self._report)

    def _start(self, work) -> None:
        """A new request replaces the one still running."""
        before = self.work

        async def after_the_last() -> None:
            if before is not None and not before.done():
                before.cancel()
                await asyncio.wait([before])  # it still has keys to let go of
            await work

        self.work = self.loop.create_task(after_the_last())
        self.work.add_done_callback(self._report)

    @staticmethod
    def _report(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception():
            log.error("request failed", exc_info=task.exception())

    async def _handle(self, words: list[Word], since: float | None = None) -> None:
        assert self.engine is not None
        try:
            if not await self.engine.answered(words):
                self._start(self._run(words, since))
        except Exception as error:
            record.note("crash", error=repr(error))
            self.overlay.status("Something broke; see leto.log.", "error")
            raise

    async def _run(self, words: list[Word], since: float | None) -> None:
        assert self.engine is not None
        try:
            self.watcher.key.hide(True)
            try:
                await self.engine.handle(words, since)
            finally:
                self.watcher.key.hide(False)
        except Exception as error:
            record.note("crash", error=repr(error))
            self.overlay.status("Something broke; see leto.log.", "error")
            raise

    def _talk(self, down: bool) -> None:
        if down:
            if not self.key:
                self.overlay.status("Add SARVAM_API_KEY to .env to talk. Ctrl+Alt+K to type.", "error")
                return
            self.pressed_at = time.monotonic()
            if self.voice is not None:
                self.voice.hush()  # or the microphone hears it
            if self.engine is not None:
                self.engine.wait_for_voice()
            log.info("talk key down")
            record.note("talk", down=True)
            url = os.environ.get("LETO_SPEECH_URL", "wss://api.sarvam.ai")
            utterance = Utterance(
                url, self.key, self.language, lambda text: self.overlay.status(text, "listening"),
            )
            heard = False

            def sound(began: float, samples: bytes) -> None:
                nonlocal heard
                if not heard:  # only now is the microphone really recording
                    heard = True
                    self.overlay.status("", "listening")
                self._call(utterance.feed, began, samples)

            try:
                self.microphone.start(sound)
            except SpeechError as error:
                utterance.cancel()
                self.overlay.status(str(error), "error")
                return
            self.utterance = utterance
            if self.engine is not None:
                self.engine.hearing += 1
        elif self.utterance is not None:
            utterance, self.utterance = self.utterance, None
            log.info("talk key up after %.1f s", time.monotonic() - self.pressed_at)
            record.note("talk", down=False, held_seconds=round(time.monotonic() - self.pressed_at, 2))
            if time.monotonic() - self.pressed_at < MIN_HOLD_SECONDS:
                self.microphone.stop()
                utterance.cancel()
                self.engine.hearing -= 1
                self.overlay.status("Hold the key while you talk.", "idle")
                return
            self._listen(self._heard(utterance, self.pressed_at))

    async def _heard(self, utterance: Utterance, since: float) -> None:
        try:
            await self._made_out(utterance, since)
        finally:
            self.engine.hearing -= 1

    async def _made_out(self, utterance: Utterance, since: float) -> None:
        await asyncio.sleep(0.12)  # the end of the last word
        self.microphone.stop()
        try:
            words = await utterance.finish()
        except SpeechError as error:
            self.overlay.status(str(error), "error")
            return
        if self.voice is not None and utterance.language:
            self.voice.heard = utterance.language
        log.info("heard: %s", " ".join(f"{w.text}@{w.start - since:.2f}" for w in words))
        if not words:
            log.info("no words came back")
            self.overlay.status("I didn't hear anything.", "idle")
            return
        await self._handle(words, since)

    def _serve(self) -> None:
        asyncio.set_event_loop(self.loop)
        model = prism = None
        if self.key:
            url = os.environ.get("LETO_MODEL_URL", "https://api.sarvam.ai")
            prism = Prism(url, self.key)
            if os.environ.get("LETO_VOICE") != "0":
                self.voice = Voice(url, self.key, self.language, prism)
            model = ChatModel(
                url, self.key,
                os.environ.get("LETO_MODEL") or "deepseekv4.1-flash-1017-interactive",
                tuple(b.strip() for b in os.environ.get(
                    "LETO_BACKUP_MODELS", "deepseekv4.1-flash-1214,qwen38-27b").split(",") if b.strip()),
            )
            self.loop.create_task(model.learn_prices())
        self.engine = Engine(self.history, self.overlay, self.watcher, model, self.attention, self.voice, prism)
        self.engine.talking, self.engine.heatmap = self.watcher.talk_down, self._set_heat
        desktop.hold_on, desktop.key_shown = self.engine.paused, self.watcher.key.shown
        self.loop.run_forever()

    def run(self) -> None:
        width, height = desktop.user32.GetSystemMetrics(0), desktop.user32.GetSystemMetrics(1)
        kept = record.begin(eyes=self.eyes, language=self.language, talk_key=self.talk_key, screen=(width, height),
                            model=os.environ.get("LETO_MODEL"), recordable=self.recordable)
        log.info("recording to %s", kept)
        threading.Thread(target=self._serve, name="engine", daemon=True).start()
        self.watcher.start()
        try:
            self.monitor.start(self._acted, lambda: self._acted(windows_input.UserAction.KEY))
        except windows_input.InputError as error:  # Ctrl+Alt+Backspace is taken, say
            log.warning("touching the mouse will not stop the model; use Esc (%s)", error.__cause__)
        signal.signal(signal.SIGINT, lambda *_: self.overlay.quit())
        hint = f"Hold {self.talk_key} and talk" if self.key else "No Sarvam key yet"
        if self.eyes:
            threading.Thread(target=self._open_eyes, name="open-eyes", daemon=True).start()
        self.overlay.status(f"{hint}. Ctrl+Alt+K to type.", "ready")
        print(f"Leto is running. {hint}. Ctrl+Alt+K types instead, Esc cancels, Ctrl+C here quits.")
        try:
            self.overlay.run()
        finally:
            self.watcher.close()
            self.monitor.close()
            if self.camera is not None:
                self.camera.close()
            self.microphone.close()
            record.end()


def main() -> None:
    parser = argparse.ArgumentParser(prog="leto")
    parser.add_argument("--recordable", action="store_true", help="let screen recorders see the heatmap and the status bar")
    parser.add_argument("--eyes", action="store_true", help="use the webcam: where you look guides the model")
    parser.add_argument("--language", metavar="NAME", help=f"what you speak: {', '.join(LANGUAGES)}, or auto")
    parser.add_argument("--quit-after", type=float, metavar="SECONDS", help="for checks: start, then quit")
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    record = logging.FileHandler(ROOT / "leto.log", "a", encoding="utf-8")
    record.setFormatter(logging.Formatter("%(asctime)s %(name)s: %(message)s"))
    logging.getLogger("leto").addHandler(record)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    load_env(ROOT / ".env")
    app = App(options.recordable, options.eyes, options.language)
    if options.quit_after:
        threading.Timer(options.quit_after, app.overlay.quit).start()
    app.run()


if __name__ == "__main__":
    main()
