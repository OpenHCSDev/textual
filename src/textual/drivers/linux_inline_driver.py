from __future__ import annotations

import asyncio
import signal
from threading import Thread

import rich.repr

from textual import events
from textual.drivers.linux_driver import _PosixDriver
from textual.geometry import Region, Size
from textual.message import Message


@rich.repr.auto(angular=True)
class LinuxInlineDriver(_PosixDriver):
    @property
    def is_inline(self) -> bool:
        return True

    def to_terminal_region(self, region: Region) -> Region:
        """Use the terminal's existing reported origin, never a guessed cursor row."""
        if not region or self.cursor_origin is None:
            return Region()
        x, y = self.cursor_origin
        return Region(region.x + x, region.y + y, region.width, region.height)

    def write(self, data: str) -> None:
        self._file.write(data)

    def flush(self) -> None:
        """Flush any buffered data."""
        self._file.flush()

    def process_message(self, message: Message) -> None:
        if isinstance(message, events.CursorPosition):
            self.cursor_origin = (message.x, message.y)
            return
        super().process_message(message)

    def start_application_mode(self) -> None:
        self.cursor_origin = None
        loop = asyncio.get_running_loop()

        def send_size_event(clear: bool = False) -> None:
            width, height = self._get_terminal_size()
            textual_size = Size(width, height)
            event = events.Resize(textual_size, textual_size)

            async def update_size() -> None:
                if clear:
                    self.write("\x1b[2J")
                await self._app._post_message(event)

            asyncio.run_coroutine_threadsafe(
                update_size(),
                loop=loop,
            )

        def on_terminal_resize(signum, stack) -> None:
            send_size_event(clear=True)

        signal.signal(signal.SIGWINCH, on_terminal_resize)

        self.write("\x1b[?25l")  # Hide cursor
        self._enable_application_keypad()
        self.write("\033[?1004h")  # Enable FocusIn/FocusOut.
        self.write("\x1b[>1u")  # https://sw.kovidgoyal.net/kitty/keyboard-protocol/
        self.flush()

        self._enable_mouse_support()
        self.write("\n" * self._app.INLINE_PADDING)
        self.flush()
        self._configure_termios()

        self._key_thread = Thread(target=self._run_input_thread, name="textual-input")
        send_size_event()
        self._key_thread.start()
        self._request_terminal_sync_mode_support()
        self._enable_bracketed_paste()

    def stop_application_mode(self) -> None:
        """Stop application mode, restore state."""
        self._disable_bracketed_paste()
        self.disable_input()
        self._disable_application_keypad()
        self.write("\x1b[<u")  # Disable kitty protocol
        self.write("\x1b[J")

        if self.attrs_before is not None:
            self._restore_termios()
            self.write("\x1b[?25h")  # Show cursor
            self.write("\033[?1004l")  # Disable FocusIn/FocusOut.

        self.flush()
