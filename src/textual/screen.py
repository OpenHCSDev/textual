"""

This module contains the `Screen` class and related objects.

The `Screen` class is a special widget which represents the content in the terminal. See [Screens](/guide/screens/) for details.

"""

from __future__ import annotations

import asyncio
from weakref import WeakSet
from contextlib import contextmanager
from functools import partial
from operator import attrgetter
from time import perf_counter_ns
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    ClassVar,
    Generator,
    Generic,
    Iterable,
    Iterator,
    Literal,
    NamedTuple,
    Optional,
    TypeVar,
    Union,
)

import rich.repr
from rich.console import RenderableType
from rich.style import Style

from textual import errors, events, messages, on
from textual.layouts.vertical import VerticalLayout
from textual._arrange import arrange
from textual._compositor import ScrolledGeometry, Compositor, MapGeometry, StepDeadline, run_steps
from textual._context import active_message_pump
from textual._path import (
    CSSPathType,
    _css_path_type_as_list,
    _make_path_object_relative,
)
from textual._time import after_input
from textual._types import CallbackType
from textual.actions import SkipAction
from textual.await_complete import AwaitComplete
from textual.binding import ActiveBinding, Binding, BindingsMap
from textual.command_source import CommandSource
from textual.css.match import match
from textual.css.parse import parse_selectors
from textual.css.query import NoMatches, QueryType
from textual.css.styles import PointerShape
from textual.dom import DOMNode
from textual.document._editing import EditingMode
from textual.errors import NoWidget
from textual.geometry import Offset, Region, Size
from textual.keys import key_to_character
from textual.layout import DockArrangeResult
from textual.message_pump import MessagePump, MessagePumpClosed
from textual.reactive import Reactive, var
from textual.renderables.background_screen import BackgroundScreen
from textual.renderables.blank import Blank
from textual.selection import SELECT_ALL, SelectEnd, Selection, SelectStart, SelectState
from textual.signal import Signal
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Tooltip
from textual.widgets._hints import HintHost
from textual.widgets._toast import ToastRack

if TYPE_CHECKING:

    # Unused & ignored imports are needed for the docs to link to these objects:
    from textual.message_pump import MessagePump

def get_auto_scroll_regions(
    widget_region: Region, auto_scroll_lines: int
) -> tuple[Region, Region]:
    """Get non-overlapping regions which should auto scroll when selecting.

    Args:
        widget_region: The region occupied by the widget.
        auto_scroll_lines: Number of lines in auto scroll regions.

    Returns:
        A pair of regions. The first for the region to scroll up, the second for the region to scroll down.
    """
    x, y, width, height = widget_region

    # Divide the region in to two, non overlapping regions
    top_half, bottom_half = widget_region.split_horizontal(height // 2)

    # Get a region at the top with the desired dimensions
    up_region = Region(x, y, width, auto_scroll_lines)
    # Ensure it is no larger than the top half
    up_region = top_half.intersection(up_region)

    # Repeat for the bottom half
    down_region = Region(x, y + height - auto_scroll_lines, width, auto_scroll_lines)
    down_region = bottom_half.intersection(down_region)

    return up_region, down_region


ScreenResultType = TypeVar("ScreenResultType")
"""The result type of a screen."""

ScreenResultCallbackType = Union[
    Callable[[Optional[ScreenResultType]], None],
    Callable[[Optional[ScreenResultType]], Awaitable[None]],
]
"""Type of a screen result callback function."""


class HoverWidgets(NamedTuple):
    """Result of [get_hover_widget_at][textual.screen.Screen.get_hover_widget_at]"""

    mouse_over: tuple[Widget, Region]
    """Widget and region directly under the mouse."""
    hover_over: tuple[Widget, Region] | None
    """Widget with a hover style under the mouse, or `None` for no hover style widget."""

    @property
    def widgets(self) -> tuple[Widget, Widget | None]:
        """Just the widgets."""
        return (
            self.mouse_over[0],
            None if self.hover_over is None else self.hover_over[0],
        )


@rich.repr.auto
class ResultCallback(Generic[ScreenResultType]):
    """Holds the details of a callback."""

    def __init__(
        self,
        requester: MessagePump,
        callback: ScreenResultCallbackType[ScreenResultType] | None,
        future: asyncio.Future[ScreenResultType] | None = None,
    ) -> None:
        """Initialise the result callback object.

        Args:
            requester: The object making a request for the callback.
            callback: The callback function.
            future: A Future to hold the result.
        """
        self.requester = requester
        """The object in the DOM that requested the callback."""
        self.callback: ScreenResultCallbackType | None = callback
        """The callback function."""
        self.future = future
        """A future for the result"""

    def __call__(self, result: ScreenResultType) -> None:
        """Call the callback, passing the given result.

        Args:
            result: The result to pass to the callback.

        Note:
            If the requested or the callback are `None` this will be a no-op.
        """
        if self.future is not None:
            self.future.set_result(result)
        if self.requester is not None and self.callback is not None:
            self.requester.call_next(self.callback, result)
        self.callback = None


@rich.repr.auto
class Screen(HintHost, Generic[ScreenResultType], Widget):
    """The base class for screens."""

    DEFAULT_LAYOUT = VerticalLayout

    @property
    def key_mode(self) -> type[EditingMode]:
        """Screens start with ordinary keys; an application scope can select a profile."""
        return EditingMode

    @property
    def active_key_mode_label(self) -> str:
        """Project the focused owner's mode, or this screen's keyboard scope."""
        focused = self.focused
        return focused.key_mode_label if focused is not None else self.key_mode_label

    AUTO_FOCUS: ClassVar[str | None] = None
    """A selector to determine what to focus automatically when the screen is activated.

    The widget focused is the first that matches the given [CSS selector](/guide/queries/#query-selectors).
    Set to `None` to inherit the value from the screen's app.
    Set to `""` to disable auto focus.
    """

    CSS: ClassVar[str] = ""
    """Inline CSS, useful for quick scripts. Rules here take priority over CSS_PATH.

    Note:
        This CSS applies to the whole app.
    """
    CSS_PATH: ClassVar[CSSPathType | None] = None
    """File paths to load CSS from.

    Note:
        This CSS applies to the whole app.
    """

    COMPONENT_CLASSES = {"screen--selection"}

    DEFAULT_CSS = """
    Screen {
        overflow-y: auto;
        background: $background;        
        
        &:inline {
            height: auto;
            min-height: 1;
            border-top: tall $background;
            border-bottom: tall $background;
        }
        & > .screen--selection {
            background: $screen-selection-background;
            color: $screen-selection-foreground;           
        }
        &:ansi {
            background: ansi_default;
            color: ansi_default;
            &.-screen-suspended {
                text-style: dim;
                ScrollBar {
                    text-style: not dim;
                }
            }
            &:inline {
                border-top: tall $ansi-background;
                border-bottom: tall $ansi-background;
            }
        }
    }
    
    """

    TITLE: ClassVar[str | None] = None
    """A class variable to set the *default* title for the screen.

    This overrides the app title.
    To update the title while the screen is running,
    you can set the [title][textual.screen.Screen.title] attribute.
    """

    SUB_TITLE: ClassVar[str | None] = None
    """A class variable to set the *default* sub-title for the screen.

    This overrides the app sub-title.
    To update the sub-title while the screen is running,
    you can set the [sub_title][textual.screen.Screen.sub_title] attribute.
    """

    HORIZONTAL_BREAKPOINTS: ClassVar[list[tuple[int, str]] | None] = None
    """Horizontal breakpoints, will override [App.HORIZONTAL_BREAKPOINTS][textual.app.App.HORIZONTAL_BREAKPOINTS] if not `None`."""
    VERTICAL_BREAKPOINTS: ClassVar[list[tuple[int, str]] | None] = None
    """Vertical breakpoints, will override [App.VERTICAL_BREAKPOINTS][textual.app.App.VERTICAL_BREAKPOINTS] if not `None`."""

    focused: Reactive[Widget | None] = Reactive(None, repaint=False)
    """The focused [widget][textual.widget.Widget] or `None` for no focus.
    To set focus, do not update this value directly. Use [set_focus][textual.screen.Screen.set_focus] instead."""
    stack_updates: Reactive[int] = Reactive(0, repaint=False)
    """An integer that updates when the screen is resumed."""
    sub_title: Reactive[str | None] = Reactive(None, compute=False)
    """Screen sub-title to override [the app sub-title][textual.app.App.sub_title]."""
    title: Reactive[str | None] = Reactive(None, compute=False)
    """Screen title to override [the app title][textual.app.App.title]."""

    COMMANDS: ClassVar[set[type[CommandSource] | Callable[[], type[CommandSource]]]] = set()
    """Command providers used by the [command palette](/guide/command_palette), associated with the screen.

    Should be a set of [`command.Provider`][textual.command.Provider] classes (any `CommandSource`).
    """
    ALLOW_IN_MAXIMIZED_VIEW: ClassVar[str | None] = None
    """A selector for the widgets (direct children of Screen) that are allowed in the maximized view (in addition to maximized widget). Or
    `None` to default to [App.ALLOW_IN_MAXIMIZED_VIEW][textual.app.App.ALLOW_IN_MAXIMIZED_VIEW]"""

    ESCAPE_TO_MINIMIZE: ClassVar[bool | None] = None
    """Use escape key to minimize (potentially overriding bindings) or `None` to defer to [`App.ESCAPE_TO_MINIMIZE`][textual.app.App.ESCAPE_TO_MINIMIZE]."""

    maximized: Reactive[Widget | None] = Reactive(None, layout=True)
    """The currently maximized widget, or `None` for no maximized widget."""

    selections: var[dict[Widget, Selection]] = var(dict)
    """Map of widgets and selected ranges."""

    # Selection paints through the changed widgets' own refreshes. Repainting
    # the entire screen whenever the pointer moves makes transcript drags
    # scale with every mounted history pane and forces a full compositor pass.
    _select_state: Reactive[SelectState | None] = Reactive(None, repaint=False)
    """Pointer range, retained after release for selection projection and copy."""

    _mouse_down_offset: var[Offset | None] = var(None)
    """Primary press screen offset, or `None` after its release."""

    _pointer_shape: var[PointerShape] = var("default")
    """The current mouse pointer shape."""

    BINDINGS = [
        Binding("tab", "app.focus_next", "Focus Next", show=False),
        Binding("shift+tab", "app.focus_previous", "Focus Previous", show=False),
        Binding("ctrl+c,super+c", "screen.copy_text", "Copy selected text", show=False),
    ]

    def __init__(
        self,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        """
        Initialize the screen.

        Args:
            name: The name of the screen.
            id: The ID of the screen in the DOM.
            classes: The CSS classes for the screen.
        """
        self._modal = False
        super().__init__(name=name, id=id, classes=classes)
        self._compositor = Compositor(max_subtree_geometry_entries=self.SUBTREE_GEOMETRY_CACHE_ENTRIES)
        self._dirty_widgets: set[Widget] = set()
        self._selection_update_pending = False
        self.__update_timer: Timer | None = None
        self._callbacks: list[tuple[CallbackType, MessagePump]] = []
        self._result_callbacks: list[ResultCallback[ScreenResultType | None]] = []

        self._tooltip_widget: Widget | None = None
        self._tooltip_timer: Timer | None = None

        css_paths = [
            _make_path_object_relative(css_path, self)
            for css_path in (
                _css_path_type_as_list(self.CSS_PATH)
                if self.CSS_PATH is not None
                else []
            )
        ]
        self.css_path = css_paths

        self.title = self.TITLE
        self.sub_title = self.SUB_TITLE

        self.screen_layout_refresh_signal: Signal[Screen] = Signal(
            self, "layout-refresh"
        )
        """The signal that is published when the screen's layout is refreshed."""

        self.bindings_updated_signal: Signal[Screen] = Signal(self, "bindings_updated")
        """A signal published when the bindings have been updated"""

        self.text_selection_started_signal: Signal[Screen] = Signal(
            self, "selection_started"
        )
        """A signal published when text selection has started."""

        self._pending_styles: WeakSet[DOMNode] = WeakSet()

        self._layout_widgets: dict[DOMNode, set[Widget]] = {}
        """Widgets whose layout may have changed."""

        self._scrolled_widgets: set[Widget] = set()
        """Containers whose scroll changed since the last layout."""

        self._stepped_layout: Generator[None, None, None] | None = None
        """A layout running in loop turns, until its last step."""

        self._stepped_layout_task: asyncio.Task[None] | None = None
        """Runs the stepped layout's remaining steps, one per loop turn."""

        self._auto_select_scroll_timer: Timer | None = None
        """A timer to auto scroll a container."""

    @property
    def is_modal(self) -> bool:
        """Is the screen modal?"""
        return self._modal

    @property
    def is_current(self) -> bool:
        """Is the screen current (i.e. drawn on the terminal)?

        The top screen is, and so is each screen it draws behind itself. A
        screen under an opaque one is on the stack but not current.
        """
        from textual.app import ScreenStackError

        try:
            return self in self.app._drawn_screens
        except ScreenStackError:
            return False

    @property
    def _screen_below(self) -> Screen | None:
        """The screen under this one on its stack.

        The app's screen stacks own this, so every render of this screen
        draws the same backdrop, whoever asks for the lines.
        """
        for stack in self.app._screen_stacks.values():
            if self in stack:
                index = stack.index(self)
                return stack[index - 1] if index else None
        return None

    @property
    def _screens_seen_through(self) -> list[Screen]:
        """The screens this one draws behind itself, nearest first.

        Each screen below shows while every background above it is
        translucent. A screen under an opaque one is on the stack but not on
        the terminal, so a frame of this screen draws none of it. Which
        screens are drawn (`App._drawn_screens`, `is_current`) follows from
        this alone.
        """
        screens: list[Screen] = []
        screen = self
        while screen.paint_layer.background_color.a < 1 and (screen := screen._screen_below) is not None:
            screens.append(screen)
        return screens

    @property
    def _update_timer(self) -> Timer:
        """Timer used to perform updates."""
        if self.__update_timer is None:
            self.__update_timer = self.set_interval(
                self.app.frame_interval, self._on_timer_update, name="screen_update", pause=True
            )
        return self.__update_timer

    @property
    def layers(self) -> tuple[str, ...]:
        """Layers from parent.

        Returns:
            Tuple of layer names.
        """
        extras = ["_loading"]
        if not self.app._disable_notifications:
            extras.append("_toastrack")
        if not self.app._disable_tooltips:
            extras.append("_tooltips")
        return (*super().layers, *extras)

    @property
    def size(self) -> Size:
        """The size of the screen."""
        return self.app.size - self.geometry.box_gutter.totals

    def _watch_focused(self):
        self.refresh_bindings()

    def _watch_stack_updates(self):
        self.refresh_bindings()

    async def _watch_selections(
        self,
        old_selections: dict[Widget, Selection],
        selections: dict[Widget, Selection],
    ):
        painted = self._compositor.visible_widgets
        for widget in old_selections.keys() | selections.keys():
            previous = old_selections.get(widget)
            current = selections.get(widget)
            if previous != current:
                if widget in painted or type(widget).selection_updated is not Widget.selection_updated:
                    widget.selection_updated(current)
                else:
                    # Dragging across old messages must preserve their full
                    # selection/copy state, but scheduling an off-screen
                    # repaint invalidates the compositor's whole layout map.
                    # Clear only this widget's render caches. Its next exposed
                    # scroll frame will render the current selection then.
                    widget._layout_cache.clear()
                    widget._rich_style_cache.clear()
                    widget._set_dirty()

    def refresh_bindings(self) -> None:
        """Call to request a refresh of bindings."""
        self.bindings_updated_signal.publish(self)

    def _watch_maximized(
        self, previously_maximized: Widget | None, maximized: Widget | None
    ) -> None:
        # The screen gets a `-maximized-view` class if there is a maximized widget
        # The widget gets a `-maximized` class if it is maximized
        self.set_class(maximized is not None, "-maximized-view")
        if previously_maximized is not None:
            previously_maximized.remove_class("-maximized")
        if maximized is not None:
            maximized.add_class("-maximized")

    def binding_scopes(self) -> Iterable[tuple[DOMNode, BindingsMap]]:
        """Additional semantic key owners, behind the focused native chain."""
        return ()

    @property
    def allows_application_commands(self) -> bool:
        """Whether the focused widget permits modal application shortcuts."""
        return self.focused is None or self.focused.allows_application_commands

    @property
    def _binding_chain(self) -> list[tuple[DOMNode, BindingsMap]]:
        """Binding chain from this screen."""

        focused = self.focused
        if focused is not None and focused.loading:
            focused = None

        namespace_bindings: list[tuple[DOMNode, BindingsMap]]
        if focused is None:
            namespace_bindings = [
                (self, self.binding_map(self.binding_mode)),
                (self.app, self.app.binding_map(self.app.binding_mode)),
            ]
        else:
            namespace_bindings = [
                (node, node.binding_map(node.binding_mode))
                for node in focused.ancestors_with_self
            ]

        owners = {node for node, _ in namespace_bindings}
        namespace_bindings.extend(
            (node, bindings) for node, bindings in self.binding_scopes()
            if node not in owners
        )

        # Consume into a projection; node/mode declarations are not a scratch map.
        filter_namespaces: list[DOMNode] = []
        for index, (namespace, bindings_map) in enumerate(namespace_bindings):
            namespace_bindings[index] = (namespace, BindingsMap.from_keys({
                key: bindings for key, bindings in bindings_map.key_to_bindings.items()
                if not any(node.check_consume_key(key, key_to_character(key))
                           for node in filter_namespaces)
            }))
            filter_namespaces.append(namespace)

        keymap = self.app._keymap
        for namespace, bindings_map in namespace_bindings:
            if keymap:
                result = bindings_map.apply_keymap(keymap)
                if result.clashed_bindings:
                    self.app.handle_bindings_clash(result.clashed_bindings, namespace)

        return namespace_bindings

    @property
    def _modal_binding_chain(self) -> list[tuple[DOMNode, BindingsMap]]:
        """The binding chain, ignoring everything before the last modal."""
        binding_chain = self._binding_chain
        for index, (node, _bindings) in enumerate(binding_chain, 1):
            if node.is_modal:
                return binding_chain[:index]
        return binding_chain

    async def dispatch_remapped_key(self, event: events.Key, target: Widget) -> bool:
        """Explicit arrow aliases use the existing modal chain before text search.

        This is the original decoded event, never a manufactured arrow or a
        second delivery. Native editor bindings forward it to their mode owner;
        ordinary controls execute their own declared action.
        """
        printable_outside_text = event.is_printable and not target.takes_typed_text
        for node, bindings in self._modal_binding_chain:
            for binding in bindings.key_to_bindings.get(event.key, ()):
                if binding.declared_key.preempts(printable_outside_text):
                    if await binding.run_before_text(self.app, node, event, target):
                        return True
        return False

    @property
    def active_bindings(self) -> dict[str, ActiveBinding]:
        """Get currently active bindings for this screen.

        If no widget is focused, then app-level bindings are returned.
        If a widget is focused, then any bindings present in the screen and app are merged and returned.

        This property may be used to inspect current bindings.

        Returns:
            A map of keys to a tuple containing (NAMESPACE, BINDING, ENABLED).
        """
        bindings_map: dict[str, ActiveBinding] = {}
        app = self.app
        for namespace, bindings in self._modal_binding_chain:
            for key, binding in bindings:
                # This will call the nodes `check_action` method.
                action_state = binding.state(app, namespace)
                if action_state is False:
                    # An action_state of False indicates the action is disabled and not shown
                    # Note that None has a different meaning, which is why there is an `is False`
                    # rather than a truthy check.
                    continue

                enabled = bool(action_state)
                if existing_key_and_binding := bindings_map.get(key):
                    # This key has already been bound
                    # Replace priority bindings
                    if (
                        binding.priority
                        and not existing_key_and_binding.binding.priority
                    ):
                        bindings_map[key] = ActiveBinding(
                            namespace, binding, enabled, binding.tooltip
                        )
                else:
                    # New binding
                    bindings_map[key] = ActiveBinding(
                        namespace, binding, enabled, binding.tooltip
                    )

        return bindings_map

    def arrange(self, size: Size, _optimal: bool = False) -> DockArrangeResult:
        """Arrange children.

        Args:
            size: Size of container.
            optimal: Ignored on screen.

        Returns:
            Widget locations.
        """
        # This is customized over the base class to allow for a widget to be maximized
        cache_key = (size, self._nodes._updates, self.maximized)
        cached_result = self._arrangement_cache.get(cache_key)
        if cached_result is not None:
            return cached_result

        allow_in_maximized_view = (
            self.app.ALLOW_IN_MAXIMIZED_VIEW
            if self.ALLOW_IN_MAXIMIZED_VIEW is None
            else self.ALLOW_IN_MAXIMIZED_VIEW
        )

        def get_maximize_widgets(maximized: Widget) -> list[Widget]:
            """Get widgets to display in maximized view.

            Returns:
                A list of widgets.

            """
            # De-duplicate with a set
            widgets = {
                maximized,
                *self.query_children(allow_in_maximized_view),
                *self.query_children(".-textual-system"),
            }
            # Restore order of widgets.
            maximize_widgets = [widget for widget in self.children if widget in widgets]
            # Add the maximized widget, if its not already included
            if maximized not in maximize_widgets:
                maximize_widgets.insert(0, maximized)
            return maximize_widgets

        arrangement = self._arrangement_cache[cache_key] = arrange(
            self,
            (
                get_maximize_widgets(self.maximized)
                if self.maximized is not None
                else self._nodes
            ),
            size,
            self.size,
            False,
        )

        return arrangement

    @property
    def is_active(self) -> bool:
        """Is the screen active (i.e. visible and top of the stack)?"""
        try:
            return self.app.screen is self
        except Exception:
            return False

    @property
    def allow_select(self) -> bool:
        """Check if this widget permits text selection."""
        return self.ALLOW_SELECT

    @property
    def _selecting(self) -> bool:
        """Whether the original primary press still owns a pointer range."""
        return self._mouse_down_offset is not None and self._select_state is not None

    def get_loading_widget(self) -> Widget:
        """Get a widget to display a loading indicator.

        The default implementation will defer to App.get_loading_widget.

        Returns:
            A widget in place of this widget to indicate a loading.
        """
        loading_widget = self.app.get_loading_widget()
        return loading_widget

    def _watch__pointer_shape(self, pointer_shape: PointerShape) -> None:
        self.app._set_pointer_shape(pointer_shape)

    def update_pointer_shape(self) -> None:
        """Get the screen's current pointer shape."""
        if self._selecting:
            self._pointer_shape = "text"
            return
        widget = self if self.app.mouse_over is None else self.app.mouse_over
        pointer_shape = "default"
        for node in widget.walk_ancestors(with_self=True):
            if isinstance(node, Widget):
                if node.loading:
                    pointer_shape = "wait"
                    break
                if (pointer_shape := node.styles.pointer) != "default":
                    break

        self._pointer_shape = pointer_shape

    def render(self) -> RenderableType:
        """Render method inherited from widget, used to render the screen's background.

        Returns:
            Background renderable.
        """
        background = self.paint_layer.background_color
        if seen_through := self._screens_seen_through:
            # If background is translucent, render the screen below
            return BackgroundScreen(seen_through[0], background)

        if background.is_transparent:
            # If the background is transparent, defer to App.render
            return self.app.render()
        # Render a screen of a solid color.
        return Blank(background)

    def get_offset(self, widget: Widget) -> Offset:
        """Get the absolute offset of a given Widget.

        Args:
            widget: A widget

        Returns:
            The widget's offset relative to the top left of the terminal.
        """
        return self._compositor.get_offset(widget)

    def get_widget_at(self, x: int, y: int) -> tuple[Widget, Region]:
        """Get the widget at a given coordinate.

        Args:
            x: X Coordinate.
            y: Y Coordinate.

        Returns:
            Widget and screen region.

        Raises:
            NoWidget: If there is no widget under the screen coordinate.
        """
        return self._compositor.get_widget_at(x, y)

    def get_hover_widgets_at(self, x: int, y: int) -> HoverWidgets:
        """Get the widget, and its region directly under the mouse, and the first
        widget, region pair with a hover style.

        Args:
            x: X Coordinate.
            y: Y Coordinate.

        Returns:
            A pair of (WIDGET, REGION) tuples for the top most and first hover style respectively.

        Raises:
            NoWidget: If there is no widget under the screen coordinate.

        """
        widgets_under_coordinate = iter(self._compositor.get_widgets_at(x, y))
        try:
            top_widget, top_region = next(widgets_under_coordinate)
        except StopIteration:
            raise errors.NoWidget(f"No hover widget under screen coordinate ({x}, {y})")
        if not top_widget._hover_dependency.own_hover:
            for widget, region in widgets_under_coordinate:
                if widget._hover_dependency.own_hover:
                    return HoverWidgets((top_widget, top_region), (widget, region))
            return HoverWidgets((top_widget, top_region), None)
        return HoverWidgets((top_widget, top_region), (top_widget, top_region))

    def get_widgets_at(self, x: int, y: int) -> Iterable[tuple[Widget, Region]]:
        """Get all widgets under a given coordinate.

        Args:
            x: X coordinate.
            y: Y coordinate.

        Returns:
            Sequence of (WIDGET, REGION) tuples.
        """
        return self._compositor.get_widgets_at(x, y)

    def get_focusable_widget_at(self, x: int, y: int) -> Widget | None:
        """Get the focusable widget under a given coordinate.

        If the widget directly under the given coordinate is not focusable, then this method will check
        if any of the ancestors are focusable. If no ancestors are focusable, then `None` will be returned.

        Args:
            x: X coordinate.
            y: Y coordinate.

        Returns:
            A `Widget`, or `None` if there is no focusable widget underneath the coordinate.
        """
        try:
            widget, _region = self.get_widget_at(x, y)
        except NoWidget:
            return None

        if widget.has_class("-textual-system") or widget.loading:
            # Clicking Textual system widgets should not focus anything
            return None

        for node in widget.walk_ancestors(with_self=True):
            if isinstance(node, Widget) and node.focusable:
                return node
        return None

    def get_style_at(self, x: int, y: int) -> Style:
        """Get the style under a given coordinate.

        Args:
            x: X Coordinate.
            y: Y Coordinate.

        Returns:
            Rich Style object.
        """
        return self._compositor.get_style_at(x, y)

    def get_widget_and_offset_at(
        self, x: int, y: int
    ) -> tuple[Widget | None, Offset | None]:
        """Get the widget under a given coordinate, and an offset within the original content.

        Args:
            x: X Coordinate.
            y: Y Coordinate.

        Returns:
            Tuple of Widget and Offset, both of which may be None.
        """
        return self._compositor.get_widget_and_offset_at(x, y)

    def find_widget(self, widget: Widget) -> MapGeometry:
        """Get the screen region of a Widget.

        Args:
            widget: A Widget within the composition.

        Returns:
            Region relative to screen.

        Raises:
            NoWidget: If the widget could not be found in this screen.
        """
        return self._compositor.find_widget(widget)

    def clear_selection(self) -> None:
        """Clear any selected text."""
        self.selections = {}
        self._select_state = None

    def _select_all_in_widget(self, widget: Widget) -> None:
        """Select a widget and all its children.

        Args:
            widget: Widget to select.
        """
        select_all = SELECT_ALL
        self.selections = {
            widget: select_all,
            **{child: select_all for child in widget.query("*")},
        }

    @property
    def focus_chain(self) -> list[Widget]:
        """A list of widgets that may receive focus, in focus order."""
        branches, focusable = self._focus_candidates()
        return self._order_focus_candidates(branches, focusable)

    def _focus_candidates(self) -> tuple[dict[Widget, tuple[Widget, ...]], set[Widget]]:
        """Acquire focus membership before demanding ordering geometry."""
        root_node = self.screen

        if (focused := self.focused) is not None:
            for node in focused.walk_ancestors(with_self=True):
                if node._trap_focus:
                    root_node = node
                    break

        # Acquire membership and inherited visibility once. Only branches with
        # an eligible focus target need an ordering position; unfocusable leaf
        # geometry cannot change the resulting chain.
        branches = {root_node: tuple(root_node.displayed_children)}
        focusable: set[Widget] = set()
        node_stack: list[tuple[Iterator[Widget], bool]] = [
            (iter(branches[root_node]), self.visible)
        ]
        pop = node_stack.pop
        push = node_stack.append

        while node_stack:
            children_iterator, parent_visibility = node_stack[-1]
            node = next(children_iterator, None)
            if node is None:
                pop()
            else:
                if node._check_disabled():
                    continue
                node_styles_visibility = node.styles.get_rule("visibility")
                node_is_visible = (
                    node_styles_visibility != "hidden"
                    if node_styles_visibility
                    else parent_visibility  # Inherit visibility if the style is unset.
                )
                if node.is_container and node.allow_focus_children():
                    branches[node] = tuple(node.displayed_children)
                    push((iter(branches[node]), node_is_visible))
                # Same check as `if node.focusable`, but we cached inherited visibility
                # and we also skipped disabled nodes altogether.
                if node_is_visible and node.allow_focus():
                    focusable.add(node)

        # Child branches were acquired after their parents. Prune in reverse
        # so ancestors of offscreen or visibility-overriding targets survive.
        for parent in reversed(branches):
            branches[parent] = tuple(
                child for child in branches[parent]
                if child in focusable or branches.get(child)
            )

        return branches, focusable

    def _order_focus_candidates(
        self, branches: dict[Widget, tuple[Widget, ...]], focusable: set[Widget]
    ) -> list[Widget]:
        """Order the acquired eligible branches in their native coordinates."""
        root_node = next(iter(branches))

        self._compositor.acquire_geometry(
            child for children in branches.values() for child in children
        )
        focus_sorter = attrgetter("_focus_sort_key")
        widgets: list[Widget] = []
        ordered = [iter(sorted(branches[root_node], key=focus_sorter))]
        while ordered:
            node = next(ordered[-1], None)
            if node is None:
                ordered.pop()
                continue
            if node in focusable:
                widgets.append(node)
            if children := branches.get(node):
                ordered.append(iter(sorted(children, key=focus_sorter)))

        return widgets

    def _move_focus(
        self, direction: int = 0, selector: str | type[QueryType] = "*"
    ) -> Widget | None:
        """Move the focus in the given direction.

        If no widget is currently focused, this will focus the first focusable widget.
        If no focusable widget matches the given CSS selector, focus is set to `None`.

        Args:
            direction: 1 to move forward, -1 to move backward, or
                0 to keep the current focus.
            selector: CSS selector to filter
                what nodes can be focused.

        Returns:
            Newly focused widget, or None for no focus. If the return
                is not `None`, then it is guaranteed that the widget returned matches
                the CSS selectors given in the argument.
        """

        if not isinstance(selector, str):
            selector = selector.__name__
        selector_set = parse_selectors(selector)
        focus_chain = self.focus_chain

        # If a widget is maximized we want to limit the focus chain to the visible widgets
        if self.maximized is not None:
            focusable = set(self.maximized.walk_children(with_self=True))
            focus_chain = [widget for widget in focus_chain if widget in focusable]

        filtered_focus_chain = (
            node for node in focus_chain if match(selector_set, node)
        )

        if not focus_chain:
            # Nothing focusable, so nothing to do
            return self.focused
        if self.focused is None:
            # Nothing currently focused, so focus the first one.
            to_focus = next(filtered_focus_chain, None)
            self.set_focus(to_focus)
            return self.focused

        # Ensure focus will be in a node that matches the selectors.
        if not direction and not match(selector_set, self.focused):
            direction = 1

        try:
            # Find the index of the currently focused widget
            current_index = focus_chain.index(self.focused)
        except ValueError:
            # Focused widget was removed in the interim, start again
            self.set_focus(next(filtered_focus_chain, None))
        else:
            # Only move the focus if we are currently showing the focus
            if direction:
                to_focus = None
                chain_length = len(focus_chain)
                for step in range(1, len(focus_chain) + 1):
                    node = focus_chain[
                        (current_index + direction * step) % chain_length
                    ]
                    if match(selector_set, node):
                        to_focus = node
                        break
                self.set_focus(to_focus)

        return self.focused

    def focus_next(self, selector: str | type[QueryType] = "*") -> Widget | None:
        """Focus the next widget, optionally filtered by a CSS selector.

        If no widget is currently focused, this will focus the first focusable widget.
        If no focusable widget matches the given CSS selector, focus is set to `None`.

        Args:
            selector: CSS selector to filter
                what nodes can be focused.

        Returns:
            Newly focused widget, or None for no focus. If the return
                is not `None`, then it is guaranteed that the widget returned matches
                the CSS selectors given in the argument.
        """
        return self._move_focus(1, selector)

    def focus_previous(self, selector: str | type[QueryType] = "*") -> Widget | None:
        """Focus the previous widget, optionally filtered by a CSS selector.

        If no widget is currently focused, this will focus the first focusable widget.
        If no focusable widget matches the given CSS selector, focus is set to `None`.

        Args:
            selector: CSS selector to filter
                what nodes can be focused.

        Returns:
            Newly focused widget, or None for no focus. If the return
                is not `None`, then it is guaranteed that the widget returned matches
                the CSS selectors given in the argument.
        """
        return self._move_focus(-1, selector)

    def maximize(self, widget: Widget, container: bool = True) -> bool:
        """Maximize a widget, so it fills the screen.

        Args:
            widget: Widget to maximize.
            container: If one of the widgets ancestors is a maximizeable widget, maximize that instead.

        Returns:
            `True` if the widget was maximized, otherwise `False`.
        """
        if widget.allow_maximize:
            if container:
                # If we want to maximize the container, look up the dom to find a suitable widget
                for maximize_widget in widget.walk_ancestors():
                    if not isinstance(maximize_widget, Widget):
                        break
                    if maximize_widget.allow_maximize:
                        self.maximized = maximize_widget
                        return True

            self.maximized = widget
            return True
        return False

    def minimize(self) -> None:
        """Restore any maximized widget to normal state."""
        self.maximized = None
        if self.focused is not None:
            self.call_after_refresh(
                self.scroll_to_widget, self.focused, animate=False, center=True
            )

    def get_selected_text(self) -> str | None:
        """Get text under selection.

        Returns:
            Selected text, or `None` if no text was selected.
        """
        self._flush_pending_selection()
        if not self.selections:
            return None

        widget_text: list[str] = []
        for widget, selection in self.selections.items():
            # Filter out widgets that may have been removed since the text was selected
            if (
                widget.is_attached
                and (selected_text_in_widget := widget.get_selection(selection))
                is not None
            ):
                widget_text.extend(selected_text_in_widget)

        selected_text = "".join(widget_text).rstrip("\n")
        return selected_text

    def action_copy_text(self) -> None:
        """Copy selected text to clipboard."""
        selection = self.get_selected_text()
        if selection is None:
            # No text selected
            raise SkipAction()
        self.app.copy_to_clipboard(selection)

    def action_maximize(self) -> None:
        """Action to maximize the currently focused widget."""
        if self.focused is not None:
            self.maximize(self.focused)

    def action_minimize(self) -> None:
        """Action to minimize the currently maximized widget."""
        self.minimize()

    def action_blur(self) -> None:
        """Action to remove focus (if set)."""
        self.set_focus(None)

    async def action_focus(self, selector: str) -> None:
        """An [action](/guide/actions) to focus the given widget.

        Args:
            selector: Selector of widget to focus (first match).
        """
        try:
            node = self.query(selector).first()
        except NoMatches:
            pass
        else:
            if isinstance(node, Widget):
                self.set_focus(node)

    def _reset_focus(
        self, widget: Widget, avoiding: list[Widget] | None = None
    ) -> None:
        """Reset the focus when a widget is removed

        Args:
            widget: A widget that is removed.
            avoiding: Optional list of nodes to avoid.
        """

        avoiding = avoiding or []

        # Make this a NOP if we're being asked to deal with a widget that
        # isn't actually the currently-focused widget.
        if self.focused is not widget:
            return

        # A disabled/hidden widget is absent from native membership. That reset
        # uses sibling declaration order, so full focus geometry is irrelevant.
        # An overridden public chain remains its own selection authority.
        widget_index: int | None = None
        if type(self).focus_chain is _NATIVE_FOCUS_CHAIN:
            branches, focusable = self._focus_candidates()
            focusable_widgets = (
                self._order_focus_candidates(branches, focusable)
                if widget in focusable else list(focusable)
            )
        else:
            focusable_widgets = self.focus_chain
        if not focusable_widgets:
            # If there's nothing to focus... give up now.
            self.set_focus(None)
            return

        try:
            # Find the location of the widget we're taking focus from, in
            # the focus chain.
            widget_index = focusable_widgets.index(widget)
        except ValueError:
            pass
        if widget_index is None:
            # widget is not in focusable widgets
            # It may have been made invisible
            # Move to a sibling if possible
            for sibling in widget.visible_siblings:
                if sibling not in avoiding and sibling.focusable:
                    self.set_focus(sibling)
                    break
            else:
                self.set_focus(None)
            return

        # Now go looking for something before it, that isn't about to be
        # removed, and which can receive focus, and go focus that.
        chosen: Widget | None = None
        for candidate in reversed(
            focusable_widgets[widget_index + 1 :] + focusable_widgets[:widget_index]
        ):
            if candidate not in avoiding:
                chosen = candidate
                break

        # Go with what was found.
        self.set_focus(chosen)

    def _update_focus_styles(
        self, focused: Widget | None = None, blurred: Widget | None = None
    ) -> None:
        """Update CSS for focus changes.

        Args:
            focused: The widget that was focused.
            blurred: The widget that was blurred.
        """
        entered = set(focused.walk_ancestors(with_self=True)) if focused is not None else set()
        exited = set(blurred.walk_ancestors(with_self=True)) if blurred is not None else set()
        self.app.stylesheet.update_focus_within(entered ^ exited)

    def set_focus(
        self,
        widget: Widget | None,
        scroll_visible: bool = True,
        from_app_focus: bool = False,
    ) -> None:
        """Focus (or un-focus) a widget. A focused widget will receive key events first.

        Args:
            widget: Widget to focus, or None to un-focus.
            scroll_visible: Scroll widget into view.
            from_app_focus: True if this focus is due to the app itself having regained
                focus. False if the focus is being set because a widget within the app
                regained focus.
        """
        if widget is self.focused:
            # Widget is already focused
            return

        focused: Widget | None = None
        blurred: Widget | None = None

        if widget is None:
            # No focus, so blur currently focused widget if it exists
            if self.focused is not None:
                self.focused.post_message(events.Blur())
                blurred = self.focused
                self.focused = None
            self.log.debug("focus was removed")
        elif widget.focusable:
            if self.focused != widget:
                if self.focused is not None:
                    # Blur currently focused widget
                    self.focused.post_message(events.Blur())
                    blurred = self.focused
                # Change focus
                self.focused = widget
                # Send focus event
                widget.post_message(events.Focus(from_app_focus=from_app_focus))
                focused = widget

                if scroll_visible:

                    def scroll_to_center(widget: Widget) -> None:
                        """Scroll to center (after a refresh)."""
                        if self.focused is widget and not self.can_view_entire(widget):
                            self.scroll_to_center(widget, origin_visible=True)

                    self.call_later(scroll_to_center, widget)

                self.log.debug(widget, "was focused")

        self._update_focus_styles(focused, blurred)
        self.call_after_refresh(self.refresh_bindings)

    def _extend_compose(self, widgets: list[Widget]) -> None:
        """Insert Textual's own internal widgets.

        Args:
            widgets: The list of widgets to be composed.

        This method adds the tooltip, if required, and also adds the
        container for `Toast`s.
        """
        if not self.app._disable_tooltips:
            widgets.insert(0, Tooltip(id="textual-tooltip"))
        if not self.app._disable_notifications:
            widgets.insert(0, ToastRack(id="textual-toastrack"))

    @property
    def _refresh_requested(self) -> bool:
        """Whether pending screen work requires the timer regardless of damage."""
        return bool(
            self._stepped_layout is not None
            or self._layout_required
            or self._scroll_required
            or self._repaint_required
            or self._recompose_required
        )

    @property
    def _refresh_pending(self) -> bool:
        """Whether the existing scene owners still have an unpainted update."""
        return bool(
            self._refresh_requested or self._dirty_widgets or self._compositor._dirty_regions
        )

    @on(events.Idle)
    async def _on_idle(self, event: events.Idle) -> None:
        # Check for any widgets marked as 'dirty' (needs a repaint)
        event.prevent_default()
        if not self.app._batch_count and self.is_current:
            if (self._refresh_requested or self._dirty_widgets
                    or self._compositor._dirty_regions):
                self._update_timer.resume()

        if not self.app._batch_count and not (self.is_current and self._refresh_pending):
            # Nothing left to publish: no frame is coming for these callbacks.
            self._release_callbacks()

    _frame_holds = 0
    """Callers holding this screen's frames (see `hold_frames`)."""

    LAYOUT_STEP_NS: ClassVar[int] = 4_000_000
    """How long a step of a layout runs before the loop gets a turn.

    A step pauses before the next widget once this has passed (the widget
    being arranged finishes first), and the last step also publishes the
    frame, so a step stays well inside a 16 ms frame.
    """

    @contextmanager
    def hold_frames(self) -> Iterator[None]:
        """Withhold writing frames while this screen changes over several loop turns.

        Layout keeps running, so steps that measure still can; the loop stays
        free for input between steps. The finished scene is written once.
        """
        self._frame_holds += 1
        try:
            yield
        finally:
            self._frame_holds -= 1
            if not self._frame_holds:
                self.refresh()

    def _compositor_refresh(
        self, deadline: StepDeadline | None = None,
    ) -> Generator[None, None, None]:
        """Publish the compositor's damage through the foreground screen."""
        app = self.app
        if app._batch_count or self._frame_holds:
            return
        if self is app.screen:
            if app.is_inline:
                inline_height = app._get_inline_height()
                clear = (
                    app._previous_inline_height is not None
                    and inline_height < app._previous_inline_height
                )
                update = yield from self._compositor.render_inline(
                    app.size.with_height(inline_height), clear=clear,
                    deadline=deadline, dirty_widgets=self._dirty_widgets,
                )
            else:
                update = yield from self._compositor.render_update(
                    deadline=deadline, dirty_widgets=self._dirty_widgets)
            if self is not app.screen or app._batch_count or self._frame_holds:
                return
            # Composition is atomic after the budget pause. These are the
            # backdrops just painted, not snapshots from before that pause.
            drawn_behind = self._screens_seen_through
            if update is not None:
                if app.is_inline:
                    app._previous_inline_height = inline_height
                # BackgroundScreen can render inside the foreground's renderer;
                # the same output update publishes the foreground's damage.
                ready = set(self._compositor._dirty_regions)
                for screen in drawn_behind:
                    update.bind_publication(screen._compositor, screen._compositor._layout_map, ready)
                app._display(self, update)
                if update.admitted:
                    self._on_frame_published()
            app._update_mouse_over(self)
            for screen in drawn_behind:
                screen._release_paint()
            if drawn_behind:
                self._release_paint()
            self._dirty_widgets.clear()
        else:
            self._compositor.update_widgets(self._dirty_widgets)
            if not self._compositor._dirty_regions or not self.is_current:
                return
            damage = set(self._compositor._dirty_regions)
            # The top screen draws this one behind itself, so it writes this
            # damage. Hand it the regions without consuming them.
            self._set_dirty(*damage)
            app.screen.refresh(*damage)
            self._dirty_widgets.clear()
            app._update_mouse_over(self)

    def _on_timer_update(self) -> None:
        """Called by the _update_timer."""
        self._update_timer.pause()
        if self._stepped_layout is not None:
            # The stepped layout publishes with its last step. What was
            # requested meanwhile is laid out after it (it checks idle).
            return
        if self._layout_step_unanswered:
            # A layout step has run (usually a layout's last, with this
            # timer due right behind it) and the loop has not read input
            # since. What was requested during that layout starts after the
            # loop's next read, so the two are not one wait.
            asyncio.get_running_loop().call_later(0, self._timer_update_after_input)
            return
        if self.is_current and not self.app._batch_count:
            self._flush_pending_selection()
            if self._repaint_required:
                # Include the acquired repaint in this layout/publication,
                # rather than painting the same scene again afterward.
                self._dirty_widgets.clear()
                self._dirty_widgets.add(self)
                self._repaint_required = False
            # The layout takes the acquired intents when it starts. Resize
            # watchers and immediate layout-signal subscribers may request
            # another frame synchronously; those requests belong to the next.
            layout_required, scroll_required = self._layout_required, self._scroll_required
            if layout_required or scroll_required:
                # Layout may compensate positions or publish immediate signals
                # before returning. The timer owns their final publication;
                # direct layout callers retain their ordinary immediate paint.
                # A layout longer than a step continues in later loop turns,
                # so input is handled between its steps; its last step
                # publishes the frame, and until then this screen writes none.
                with self.app.batch_update():
                    if self._start_stepped_layout(scroll=scroll_required) is not None:
                        return

            if (layout_required or scroll_required
                    or self._dirty_widgets or self._compositor._dirty_regions):
                # Preparation has source/follow effects even if layout left no
                # damage. Acquire once, after all synchronous layout effects,
                # rather than rendering held damage twice in the same timer.
                run_steps(self._compositor_refresh())

            if self._recompose_required:
                self._recompose_required = False
                self.call_next(self.recompose)

    def _timer_update_after_input(self) -> None:
        """The update the timer asked for before the loop had read input after a layout step."""
        if self._running:
            self._on_timer_update()

    _layout_step_unanswered = False
    """Whether a layout step has run and the loop has not read input since.

    The loop runs what was scheduled during its last turn before the input
    and timers it finds in this one, so a unit of layout work scheduled
    straight after another runs ahead of the input that arrived during the
    first. A step is sized to leave the rest of a 16 ms frame to input; two
    in a row are not.
    """

    def _input_read_after_layout_step(self) -> None:
        self._layout_step_unanswered = False

    def _on_frame_published(self) -> None:
        """Every callback waiting now was queued before this frame, so it is answered."""
        super()._on_frame_published()
        self._release_callbacks()

    def _release_callbacks(self) -> None:
        """Hand each waiting callback back to the pump that queued it, in order."""
        callbacks, self._callbacks = self._callbacks, []
        for callback, sender in callbacks:
            sender.call_later(callback)

    def _invoke_later(self, callback: CallbackType, sender: MessagePump) -> None:
        """Enqueue a callback to be invoked after the screen is repainted.

        Args:
            callback: A callback.
            sender: The sender (active message pump) of the callback.
        """

        self._callbacks.append((callback, sender))
        self.check_idle()

    def _push_result_callback(
        self,
        requester: MessagePump,
        callback: ScreenResultCallbackType[ScreenResultType] | None,
        future: asyncio.Future[ScreenResultType | None] | None = None,
    ) -> None:
        """Add a result callback to the screen.

        Args:
            requester: The object requesting the callback.
            callback: The callback.
            future: A Future to hold the result.
        """
        self._result_callbacks.append(
            ResultCallback[Optional[ScreenResultType]](requester, callback, future)
        )

    async def _message_loop_exit(self) -> None:
        await super()._message_loop_exit()
        self._compositor.clear()
        # No frame can follow retirement. Return pending callbacks to their
        # pumps just as on idle: the app and covered widgets can outlive us.
        self._release_callbacks()
        self._layout_widgets.clear()
        self._dirty_widgets.clear()
        self._arrangement_cache.clear()
        self._nodes._clear()

    def _pop_result_callback(self) -> None:
        """Remove the latest result callback from the stack."""
        self._result_callbacks.pop()

    def _use_viewport_layout(self) -> bool:
        """Opt in to viewport geometry with lazy acquisition of reader paths."""
        return False

    def _layout_geometry_targets(self) -> Iterable[Widget]:
        """Widgets a viewport layout must place even when they are off screen.

        A screen declares what its scroll compensation reads, so that geometry
        comes from the same arrangement instead of a later on-demand reflow.
        """
        return ()

    def _retained_geometry(self) -> tuple[Widget, ...]:
        """Keep keyboard ownership independent of which rows the viewport paints.

        Omitting a focused widget from a sparse layout sends Hide and blurs it.
        Retain its path like other geometry readers; display:none and removal
        still exclude it from layout and deliver a real Hide.
        """
        targets = tuple(self._layout_geometry_targets())
        focused = self.focused
        return targets if focused is None else (*targets, focused)

    async def _update_now(self) -> None:
        """Run the update the timer would, and the rest of a layout it splits into steps.

        The update pauses the timer. Work requested while it ran is only seen by the
        screen's idle check, which resumes the timer for it, so the screen is prompted.
        """
        self._on_timer_update()
        if (remaining := self._stepped_layout_task) is not None:
            await remaining
        self.check_idle()

    def _refresh_layout(self, size: Size | None = None, scroll: bool = False) -> None:
        """Refresh the layout (can change size and positions of widgets)."""
        self._stop_stepped_layout()
        run_steps(self._layout_steps(size, scroll))

    def _stop_stepped_layout(self) -> None:
        """Stop a paused stepped layout: the layout starting now includes its
        requests, which it has not consumed. Closing it ends its arrangement."""
        if self._stepped_layout is not None:
            steps, self._stepped_layout = self._stepped_layout, None
            steps.close()

    async def layout_in_steps(
        self, size: Size | None = None, scroll: bool = False, *, step_ns: int | None = None,
    ) -> None:
        """Refresh the layout over loop turns, a step at a time, and wait for its end.

        The screen's own layouts run this way (see `_start_stepped_layout`);
        this starts one now, for a change made under `hold_frames`. A step
        pauses before the next widget once it has run for `step_ns` (by
        default `LAYOUT_STEP_NS`).
        """
        remaining = self._start_stepped_layout(size, scroll, step_ns)
        if remaining is not None:
            await remaining

    def _start_stepped_layout(
        self, size: Size | None = None, scroll: bool = False, step_ns: int | None = None,
    ) -> asyncio.Task[None] | None:
        """Run a layout's first step now and its other steps in later loop turns.

        Input is handled between steps and the result is `_refresh_layout`'s.
        Until the step that commits the arrangement every reader sees the
        previous scene; the steps after it render the visible widgets, and
        nothing is published until the last step. Layout requested meanwhile
        follows this one; a direct `_refresh_layout` or another stepped layout
        replaces it.

        Returns:
            The task running the remaining steps, or None when the first step finished.
        """
        self._stop_stepped_layout()
        # This layout takes the pending requests; those made between its
        # steps are left for the next one (see `_layout_step`).
        self._layout_required = self._scroll_required = False
        step_ns = self.LAYOUT_STEP_NS if step_ns is None else step_ns
        deadline = StepDeadline()
        steps = self._stepped_layout = self._layout_steps(size, scroll, deadline)
        if self._layout_step(steps, deadline, step_ns):
            return None
        task = self._stepped_layout_task = asyncio.create_task(
            self._finish_stepped_layout(steps, deadline, step_ns))
        return task

    def _layout_step(
        self, steps: Generator[None, None, None], deadline: StepDeadline, step_ns: int,
    ) -> bool:
        """Run one step of a stepped layout; True when it was the last."""
        if not self._layout_step_unanswered:
            self._layout_step_unanswered = True
            # A timer callback runs after the input the loop reads in the same turn.
            asyncio.get_running_loop().call_later(0, self._input_read_after_layout_step)
        deadline.ns = perf_counter_ns() + step_ns
        try:
            next(steps)
        except StopIteration:
            if self._stepped_layout is steps:
                self._stepped_layout = None
            # Requests made between the steps are laid out next.
            self._layout_required |= bool(self._layout_widgets)
            self._scroll_required |= bool(self._scrolled_widgets)
            return True
        except BaseException:
            if self._stepped_layout is steps:
                self._stepped_layout = None
            raise
        return False

    async def _finish_stepped_layout(
        self, steps: Generator[None, None, None], deadline: StepDeadline, step_ns: int,
    ) -> None:
        """The remaining steps of a stepped layout, with the loop's input and timers between them."""
        try:
            while True:
                await after_input()
                if self._stepped_layout is not steps or self._layout_step(steps, deadline, step_ns):
                    return
        finally:
            if self._stepped_layout is steps:
                self._stepped_layout = None
                steps.close()
            if self._stepped_layout_task is asyncio.current_task():
                self._stepped_layout_task = None
            self.check_idle()

    def _layout_steps(
        self, size: Size | None = None, scroll: bool = False,
        deadline: StepDeadline | None = None,
    ) -> Generator[None, None, None]:
        """`_refresh_layout` as steps; it pauses only when `deadline` is given and passes."""
        size = self.outer_size if size is None else size
        if self.app.is_inline:
            size = size.with_height(self.app._get_inline_height())
        if not size:
            return
        # Adopt the terminal's rectangular-scroll capability once the startup probe
        # resolves it on the app (covers screens pushed after the probe); an env opt-in
        # stays sticky.
        self._compositor._supports_rectangular_scroll |= self.app._supports_rectangular_scroll
        self._compositor.update_widgets(self._dirty_widgets)
        self._update_timer.pause()
        try:
            yield from self._arrange_steps(size, scroll, deadline)
        except Exception as error:
            self.app._handle_exception(error)
            return

        if self.is_current:
            yield from self._compositor_refresh(deadline)

        if self.app._dom_ready:
            self.screen_layout_refresh_signal.publish(self.screen)
        else:
            self.app.post_message(events.Ready())
            self.app._dom_ready = True

    def _arrange_steps(
        self, size: Size, scroll: bool, deadline: StepDeadline | None,
    ) -> Generator[None, None, None]:
        """Prepare geometry before the owning layout publishes its single frame.

        A screen may extend this stage to place its reader against new geometry.
        Both stages share the layout deadline; no app-wide paint hold survives a yield.
        """
        if scroll and not any(self._layout_widgets.values()):
            # Only scrolls changed: re-arrange just the scrolled
            # containers when they can be scoped, else the viewport.
            taken_scrolled = set(self._scrolled_widgets)
            scoped = yield from self._compositor.reflow_subtrees_steps(
                self, size, taken_scrolled,
                retain_geometry=self._retained_geometry(), deadline=deadline,
                demand=ScrolledGeometry)
            if scoped is None:
                yield from self._compositor.reflow_visible_steps(
                    self, size, retain_geometry=self._retained_geometry(),
                    deadline=deadline)
                layers = self._compositor.layers
            else:
                layers = scoped.placed.items()
            self._scrolled_widgets.difference_update(taken_scrolled)
            self._compositor.update_sizes(layers, layout=False)

        else:
            viewport_layout = self._use_viewport_layout()
            # What this layout consumes; requests made between its steps
            # stay for the next one.
            taken_layout = {ancestor: set(requesters)
                            for ancestor, requesters in self._layout_widgets.items()}
            taken_scrolled = set(self._scrolled_widgets)
            boundaries = self._layout_boundaries() if viewport_layout else None
            scoped = None if boundaries is None else (
                yield from self._compositor.reflow_subtrees_steps(
                    self, size, boundaries | taken_scrolled,
                    layout_widgets={widget for ancestor, requesters in taken_layout.items()
                                    for widget in requesters
                                    if widget not in taken_layout or widget is ancestor},
                    retain_geometry=self._retained_geometry(), deadline=deadline,
                ))
            if scoped is not None:
                hidden, shown, placed = scoped
                layers = placed.items()
            else:
                hidden, shown = yield from self._compositor.reflow_steps(
                    self, size, visible_only=viewport_layout,
                    retain_geometry=self._retained_geometry() if viewport_layout else (),
                    deadline=deadline,
                )
                layers = self._compositor.layers
            if self._layout_widgets == taken_layout:
                self._layout_widgets.clear()
            self._scrolled_widgets.difference_update(taken_scrolled)
            Hide = events.Hide
            Show = events.Show

            for widget in hidden:
                widget.post_message(Hide())

            self._compositor.update_sizes(layers, shown=shown)

            for widget in shown:
                widget.post_message(Show())


    @on(messages.Update)
    async def _on_update(self, message: messages.Update) -> None:
        message.stop()
        message.prevent_default()
        widget = message.widget
        assert isinstance(widget, Widget)
        if widget._pruning or widget._closed:
            return

        if self in self._compositor:
            self._dirty_widgets.add(widget)
            self.check_idle()

    @on(messages.Layout)
    async def _on_layout(self, message: messages.Layout) -> None:
        message.stop()
        message.prevent_default()
        self._record_layout(message)

    def _record_layout(self, message: messages.Layout) -> None:
        """Record a layout request with the frame it belongs to.

        A mounted widget calls this when it asks for layout, so the next frame
        lays it out before painting: a request that crossed ancestor message
        queues could arrive after a repaint, and that frame would paint a scene
        no layout produced.
        """
        layout_required = False
        widget: DOMNode = message.widget
        if widget._pruning or widget._closed:
            return
        for ancestor in message.ancestors():
            if not isinstance(ancestor, Widget):
                break
            requesters = self._layout_widgets.setdefault(ancestor, set())
            if widget not in requesters:
                requesters.add(widget)
                layout_required = True
            if not ancestor.geometry.auto_dimensions:
                break
            widget = ancestor

        if layout_required and not self._layout_required:
            self._layout_required = True
            self.check_idle()

    def _layout_boundaries(self) -> set[Widget] | None:
        """The boundaries of the pending layout requests, below the screen.

        `_on_layout` records each request's ancestors up to the first one not
        sized by its content; such an ancestor keeps its box however its
        content changes. None when a request reaches the screen itself.
        """
        # Every key was reached by a request this frame (the walk records
        # the requester only on its first ancestor); the boundaries are the
        # keys not sized by their content.
        boundaries = {
            ancestor for ancestor in self._layout_widgets
            if not ancestor.geometry.auto_dimensions
        }
        if not boundaries or self in self._layout_widgets:
            return None
        return boundaries

    @on(messages.UpdateScroll)
    async def _on_update_scroll(self, message: messages.UpdateScroll) -> None:
        message.stop()
        message.prevent_default()
        self._scroll_required = True
        self.check_idle()

    def _forget_pruned_widgets(self, widgets: set[Widget]) -> None:
        """Retire original scene and interaction resources before teardown."""
        widgets = self._forget_widget_geometry(widgets)
        self._retire_selection(widgets)
        self.app._retire_pointer_widgets(widgets)

    def _retire_selection(self, widgets: set[Widget]) -> None:
        """Keep surviving ranges without retaining a removed pointer endpoint."""
        self.selections = {
            widget: selection
            for widget, selection in self.selections.items()
            if widget not in widgets
        }
        if (
            self._select_state is not None
            and self._select_state.references_retired(widgets)
        ):
            self._select_state = None

    def _forget_widget_geometry(self, widgets: set[Widget]) -> set[Widget]:
        """Retire scene and queued damage owners without dropping repaint regions."""
        widgets = self._compositor.discard_widgets(widgets)
        self._dirty_widgets.difference_update(widgets)
        for ancestor, children in tuple(self._layout_widgets.items()):
            if ancestor in widgets:
                self._layout_widgets.pop(ancestor)
            else:
                children.difference_update(widgets)
        return widgets

    def _get_inline_height(self, size: Size) -> int:
        """Get the inline height (number of lines to display when running inline mode).

        Args:
            size: Size of the terminal

        Returns:
            Height for inline mode.
        """
        height_scalar = self.geometry.height
        if height_scalar is None or height_scalar.is_auto:
            inline_height = self.get_content_height(size, size, size.width)
        else:
            inline_height = int(height_scalar.resolve(size, size))
        inline_height += self.geometry.box_gutter.height
        min_height = self.geometry.min_height
        max_height = self.geometry.max_height
        if min_height is not None:
            inline_height = max(inline_height, int(min_height.resolve(size, size)))
        if max_height is not None:
            inline_height = min(inline_height, int(max_height.resolve(size, size)))
        inline_height = min(self.app.size.height, inline_height)
        return inline_height

    def _screen_resized(self, size: Size) -> None:
        """Called by App when the screen is resized."""
        horizontal_breakpoints = self.horizontal_breakpoints

        vertical_breakpoints = (
            self.app.VERTICAL_BREAKPOINTS
            if self.VERTICAL_BREAKPOINTS is None
            else self.VERTICAL_BREAKPOINTS
        ) or []

        if horizontal_breakpoints or vertical_breakpoints:
            width, height = self.app.size
            breakpoints = {
                breakpoint: False
                for _, breakpoint in (horizontal_breakpoints + vertical_breakpoints)
            }

            for dimension, declarations in (
                (width, horizontal_breakpoints), (height, vertical_breakpoints)
            ):
                if (active := self._get_breakpoint(dimension, declarations)) is not None:
                    breakpoints[active[1]] = True

            self.update_classes(breakpoints, animate=False)

        if self.stack_updates and self.is_attached:
            self._refresh_layout(size)

    @on(events.ScreenResume)
    def _on_screen_resume(self, event: events.ScreenResume) -> None:
        """Screen has resumed."""
        if self.app.SUSPENDED_SCREEN_CLASS:
            self.remove_class(self.app.SUSPENDED_SCREEN_CLASS)

        self.stack_updates += 1

        self.app._refresh_notifications()
        size = self.app.size

        self._update_auto_focus()

        if self.is_attached:

            if event.refresh_styles:
                self.app.stylesheet.update(self, animate=False, nodes=self._pending_styles)
            if self._size != size:
                self._screen_resized(size)
            self.refresh()
            for screen in self._screens_seen_through:
                # Uncovered along with this screen: it was not drawn, so it
                # missed any resize and has not laid out what changed.
                if screen._size != size:
                    screen._screen_resized(size)
                screen.refresh()

    async def _compose(self) -> None:
        await super()._compose()
        self._update_auto_focus()

    def _update_auto_focus(self) -> None:
        """Update auto focus."""
        if self.app.app_focus:
            auto_focus = (
                self.app.AUTO_FOCUS if self.AUTO_FOCUS is None else self.AUTO_FOCUS
            )
            if auto_focus and self.focused is None:
                for widget in self.query(auto_focus):
                    if widget.focusable:
                        self.set_focus(widget)
                        break

    @on(events.ScreenSuspend)
    def _on_screen_suspend(self) -> None:
        """Screen has suspended."""
        self.dismiss_hints(restore=False)
        # Releases now route to another Screen. Retain the copyable range,
        # but retire the press and its auto-scroll through the original owner.
        self._mouse_down_offset = None
        if self.app.SUSPENDED_SCREEN_CLASS:
            self.add_class(self.app.SUSPENDED_SCREEN_CLASS)
        self.app._set_mouse_over(None, None)
        self._clear_tooltip()
        self.stack_updates += 1
        if not self.RETAIN_INACTIVE_PRESENTATION:
            self.call_later(self._retire_inactive_presentation)
        elif not self.RETAIN_INACTIVE_PAINT:
            self.call_later(self._retire_inactive_paint)

    RETAIN_INACTIVE_PAINT: ClassVar[bool] = True
    """Keep paint caches in inactive modes. Opt out to retain geometry but repaint
    from the model on resume. Visible backdrops are never retired.
    """

    RETAIN_INACTIVE_PRESENTATION: ClassVar[bool] = True
    """Retain derived paint/measurement caches while outside the visible stack.

    Applications with many model-backed modes may opt out. Content, rules,
    selection and native widget lifetimes are preserved; resume recomputes the
    presentation. A screen still used as a visible backdrop is never retired.
    """

    def _retire_inactive_paint(self) -> None:
        if self.is_current or self._closing:
            return
        for widget in self.walk_children(with_self=True):
            widget._release_paint()
        self._repaint_required = True

    def _retire_inactive_presentation(self) -> None:
        if self.is_current or self._closing:
            return
        for widget in self.walk_children(with_self=True):
            widget._release_presentation()
        self._compositor.clear()
        self._dirty_widgets.clear()
        self._layout_widgets.clear()
        self._layout_required = True
        self._repaint_required = True

    SUBTREE_GEOMETRY_CACHE_ENTRIES: ClassVar[int] = Compositor.DEFAULT_SUBTREE_GEOMETRY_CACHE_ENTRIES
    """Maximum retained opt-in subtree projections; zero disables retention.

    This is an application-tunable working-set budget, not a layout limit.
    Lower values trade reuse for memory without changing geometry or content.
    """

    @on(messages.ResizeScreen)
    def _on_resize_screen(self, message: messages.ResizeScreen) -> None:
        self._screen_resized(self.app.size)

    @property
    def horizontal_breakpoints(self) -> list[tuple[int, str]]:
        """Horizontal sizing declarations, using the screen override if supplied."""
        return (
            self.app.HORIZONTAL_BREAKPOINTS
            if self.HORIZONTAL_BREAKPOINTS is None
            else self.HORIZONTAL_BREAKPOINTS
        ) or []

    @property
    def horizontal_breakpoint(self) -> int | None:
        """The active viewport-width minimum, independent of its CSS class."""
        active = self._get_breakpoint(self.app.size.width, self.horizontal_breakpoints)
        return None if active is None else active[0]

    def _get_breakpoint(
        self, dimension: int, breakpoints: list[tuple[int, str]]
    ) -> tuple[int, str] | None:
        """Resolve a sizing declaration; CSS and native geometry share this rule."""
        for breakpoint in sorted(breakpoints, reverse=True):
            if dimension >= breakpoint[0]:
                return breakpoint
        return None

    def _update_tooltip(self, widget: Widget) -> None:
        """Update the content of the tooltip."""
        try:
            tooltip = self.get_child_by_type(Tooltip)
        except NoMatches:
            pass
        else:
            if tooltip.display and self._tooltip_widget is widget:
                self._handle_tooltip_timer(widget)

    def _clear_tooltip(self) -> None:
        """Hide the tooltip and cancel one that is waiting to show."""
        if self._tooltip_timer is not None:
            self._tooltip_timer.stop()
        self._tooltip_widget = None
        try:
            self.get_child_by_type(Tooltip).display = False
        except NoMatches:
            pass

    def _clear_tooltip_unless_over(self, under_mouse: Widget | None) -> None:
        """Clear the tooltip when its widget is no longer the one under the mouse."""
        if self._tooltip_widget is not None and under_mouse is not self._tooltip_widget:
            self._clear_tooltip()

    def _handle_tooltip_timer(self, widget: Widget) -> None:
        """Called by a timer from _handle_mouse_move to update the tooltip.

        Args:
            widget: The widget under the mouse when the callback was scheduled.
        """
        # A stopped timer may already have queued its callback.
        if widget is not self._tooltip_widget:
            return

        try:
            tooltip = self.get_child_by_type(Tooltip)
        except NoMatches:
            pass
        else:
            tooltip_content: RenderableType | None = None
            for node in widget.walk_ancestors(with_self=True):
                if not isinstance(node, Widget):
                    break
                if node.tooltip is not None:
                    tooltip_content = node.tooltip
                    break

            if tooltip_content is None:
                tooltip.display = False
            else:
                tooltip.display = True
                tooltip.absolute_offset = self.app.mouse_position
                tooltip.update(tooltip_content)

    def _handle_mouse_move(self, event: events.MouseMove) -> AwaitComplete:
        event.widget = None
        completion = AwaitComplete.nothing()
        hover_widget: Widget | None = None
        try:
            if self.app.mouse_captured:
                widget = self.app.mouse_captured
                region = self.find_widget(widget).region
            else:
                (widget, region), hover = self.get_hover_widgets_at(event.x, event.y)
                if hover is not None:
                    hover_widget = hover[0]
        except errors.NoWidget:
            self.app._set_mouse_over(None, None)
            self._clear_tooltip()
        else:
            event.widget = widget
            self.app._set_mouse_over(widget, hover_widget)
            self.update_pointer_shape()
            widget.hover_style = event.style
            if widget is self:
                routed_event = event._apply_offset(0, 0)
                routed_event._set_forwarded()
                self.post_message(routed_event)
            else:
                mouse_event = self._translate_mouse_move_event(event, widget, region)
                mouse_event._set_forwarded()
                completion = widget._forward_event(mouse_event)

            if not self.app._disable_tooltips:
                try:
                    tooltip = self.get_child_by_type(Tooltip)
                except NoMatches:
                    pass
                else:
                    if self._tooltip_widget != widget or not tooltip.display:
                        self._tooltip_widget = widget
                        if self._tooltip_timer is not None:
                            self._tooltip_timer.stop()

                        self._tooltip_timer = self.set_timer(
                            self.app.TOOLTIP_DELAY,
                            partial(self._handle_tooltip_timer, widget),
                            name="tooltip-timer",
                        )
                    else:
                        tooltip.display = False
        self.screen.update_pointer_shape()
        return completion

    @staticmethod
    def _translate_mouse_move_event(
        event: events.MouseMove, widget: Widget, region: Region
    ) -> events.MouseMove:
        """
        Returns a mouse move event whose relative coordinates are translated to
        the origin of the specified region.
        """
        return events.MouseMove(
            widget,
            event._x - region.x,
            event._y - region.y,
            event._delta_x,
            event._delta_y,
            event.button,
            event.shift,
            event.meta,
            event.ctrl,
            screen_x=event._screen_x,
            screen_y=event._screen_y,
            style=event.style,
        )

    def _start_auto_scroll(
        self,
        widget: Widget,
        direction: Literal[+1, -1],
        speed: float = 1.0,
    ) -> None:
        """Start (or update) auto scrolling.

        Args:
            widget: Container widget to scroll.
            direction: Direction: `+1` for up, `-1` for down.
            speed: The scroll speed as a factor of the maximum.
        """
        assert speed > 0, "Speed should be positive and non-zero"

        def _auto_scroll_y(widget: Widget, direction: float) -> None:
            """Scroll a container a single line in the given direction.

            Args:
                widget: Container widgets to scroll.
                direction: Lines to scroll.
            """
            if self._selecting:
                # Update scroll position
                previous_offset = widget.scroll_offset
                widget.scroll_y += direction
                widget.scroll_target_y = widget.scroll_y
                # Mouse moves have already updated selection. Fractional
                # auto-scroll ticks often leave the painted row unchanged;
                # traversing the entire selected transcript a second time
                # cannot change its highlights until the cell offset moves.
                if widget.scroll_offset != previous_offset:
                    self._update_select()

        # Replace current timer
        self._stop_auto_scroll()

        # Lines to scroll per frame (may be fractional)
        lines_to_scroll = (
            direction * self.app.SELECT_AUTO_SCROLL_SPEED * self.app.frame_interval * speed
        )
        # Callable to perform scroll
        scroll_callback = partial(_auto_scroll_y, widget, lines_to_scroll)
        # The mouse move has already calculated its selection. An immediate
        # scroll_callback also recomputes the same (potentially large) range
        # before the first frame can paint. Begin on the next timer tick: it
        # is one frame away, and continuing to hold at the edge still scrolls.
        self._auto_select_scroll_timer = self.set_interval(
            self.app.frame_interval, scroll_callback
        )

    def _stop_auto_scroll(self) -> None:
        """Stop any auto scrolling."""
        if self._auto_select_scroll_timer is not None:
            self._auto_select_scroll_timer.stop()
            self._auto_select_scroll_timer = None

    def _check_auto_scroll(
        self,
        select_widget: Widget,
        mouse_coordinate: tuple[float, float],
        delta_y: float,
    ) -> None:
        """Check auto-scrolling when selecting.

        This will start, update, or stop a timer used to move the scroll position.

        Args:
            select_widget: The widget under the mouise pointer.
            mouse_coordinate: The screen-space mouse pointer.
            delta_y: Change in mouse y since previous mouse move.
        """

        if not self.app.ENABLE_SELECT_AUTO_SCROLL:
            # Disabled by app
            return

        if self._auto_select_scroll_timer is None and abs(delta_y) < 1:
            # Mouse has moved horizontally, not vertically, so we assume the user doesn't want to scroll
            return

        mouse_x, mouse_y = mouse_coordinate
        mouse_offset = Offset(int(mouse_x), int(mouse_y))

        # We want to find any scrollable regions further up the DOM,
        # and apply auto scrolling if we are in a region at the top or bottom
        for ancestor in select_widget.walk_ancestors(with_self=True):
            if not isinstance(ancestor, Widget):
                break
            if not ancestor.allow_vertical_scroll:
                # Can't scroll, so check the next ancestor
                continue
            ancestor_region = ancestor.content_region
            scroll_lines = self.app.SELECT_AUTO_SCROLL_LINES
            up_region, down_region = get_auto_scroll_regions(
                ancestor_region,
                auto_scroll_lines=scroll_lines,
            )
            if mouse_offset in up_region:
                # Mouse is in the up region
                if ancestor.scroll_y > 0:
                    # And there is room to scroll
                    # Speed increases the closer we are to the edge
                    speed = (scroll_lines - (mouse_y - up_region.y)) / scroll_lines
                    if speed:
                        self._start_auto_scroll(ancestor, -1, speed)
                        return
            elif mouse_offset in down_region:
                # Mouse is in the down region
                if ancestor.scroll_y < ancestor.max_scroll_y:
                    # And there is room to scroll
                    speed = (mouse_y - down_region.y) / scroll_lines
                    if speed:
                        self._start_auto_scroll(ancestor, +1, speed)
                        return
        # Nothing to auto scroll, so stop the timer
        self._stop_auto_scroll()

    def _update_select(self) -> None:
        """Update select for a screen-space offset (typically the mouse position)."""
        self._watch__select_state(self._select_state)

    def _forward_event(self, event: events.Event) -> AwaitComplete:
        if isinstance(event, events.MouseEvent) and not isinstance(event, events.MouseMove):
            self.dismiss_hints()
        if event.is_forwarded:
            return AwaitComplete.nothing()
        event._set_forwarded()
        completion = AwaitComplete.nothing()

        if isinstance(event, (events.Enter, events.Leave)):
            self.post_message(event)

        elif isinstance(event, events.MouseMove):
            event.style = self.get_style_at(event.screen_x, event.screen_y)
            completion = self._handle_mouse_move(event)

            if self._selecting and self._select_state is not None:

                select_widget, select_offset = self.get_widget_and_offset_at(
                    event.x, event.y
                )
                if select_widget is not None:
                    if select_offset is not None:
                        content_widget = select_widget
                        content_offset = select_offset
                        container = (
                            content_widget
                            if isinstance(content_widget, Screen)
                            else content_widget.parent
                        )
                    else:
                        content_widget = None
                        container = select_widget
                        content_offset = None

                    self._select_state = self._select_state.update_end(
                        event.screen_offset,
                        SelectEnd(container, content_widget, content_offset),
                    )

                if select_widget is not None:
                    self._check_auto_scroll(
                        select_widget,
                        (event.pointer_screen_x, event.pointer_screen_y),
                        event.delta_y,
                    )
                else:
                    self._stop_auto_scroll()

        elif isinstance(event, events.MouseEvent):
            event.widget = None
            if isinstance(event, events.MouseUp) and event.button == 1:
                self._flush_pending_selection()
                if (
                    self._mouse_down_offset is not None
                    and self._mouse_down_offset == event.screen_offset
                ):
                    # A click elsewhere should clear the selection
                    select_widget, select_offset = self.get_widget_and_offset_at(
                        event.x, event.y
                    )
                    if select_widget is not None and select_widget.allow_select:
                        self.clear_selection()

                self._mouse_down_offset = None
                self.post_message(events.TextSelected())

            elif (
                isinstance(event, events.MouseDown)
                and event.button == 1
                and not self.app.mouse_captured
            ):
                self._mouse_down_offset = event.screen_offset
                select_widget, select_offset = self.get_widget_and_offset_at(
                    event.x, event.y
                )

                if (
                    select_widget is not None
                    and select_widget.allow_select
                    and self.screen.allow_select
                    and self.app.ALLOW_SELECT
                ):
                    if select_offset is not None:
                        content_widget = select_widget
                        content_offset = select_offset
                        container = (
                            content_widget
                            if isinstance(content_widget, Screen)
                            else content_widget.parent
                        )
                    else:
                        content_widget = None
                        container = select_widget
                        content_offset = None

                    self._select_state = SelectState(
                        event.screen_offset,
                        start=SelectStart(
                            container,
                            event.screen_offset - container.region.offset,
                            container.region.offset,
                            container.scroll_offset,
                            content_widget=content_widget,
                            content_offset=content_offset,
                        ),
                    )
                else:
                    self._select_state = None

            try:
                if self.app.mouse_captured:
                    widget = self.app.mouse_captured
                    region = self.find_widget(widget).region
                else:
                    widget, region = self.get_widget_at(event.x, event.y)
            except errors.NoWidget:
                self.set_focus(None)
            else:
                if isinstance(event, events.MouseDown):
                    focusable_widget = self.get_focusable_widget_at(event.x, event.y)
                    if (
                        focusable_widget is not None
                        and focusable_widget.focus_on_click()
                    ):
                        self.set_focus(focusable_widget, scroll_visible=False)
                event.style = self.get_style_at(event.screen_x, event.screen_y)
                if widget.loading:
                    return completion
                event.widget = widget
                if widget is self:
                    event._set_forwarded()
                    routed_event = event._apply_offset(0, 0)
                    routed_event._set_forwarded()
                    if event.sets_capture:
                        completion = self._post_message_and_wait(routed_event)
                    else:
                        self.post_message(routed_event)
                else:
                    completion = widget._forward_event(
                        event._apply_offset(-region.x, -region.y)
                    )

        else:
            self.post_message(event)
        self.update_pointer_shape()
        return completion

    @on(events.Key)
    def _escape_releases_selection(self, event: events.Key) -> None:
        """An escape that bubbles this far releases selected text. A key handler, not a
        binding: a screen binding would claim escape before the focused control sees it
        (the keymap menu's escape stopped closing it)."""
        if event.key == "escape":
            self.clear_selection()

    def _watch__mouse_down_offset(self, offset: Offset | None) -> None:
        if offset is None:
            self._stop_auto_scroll()

    def _interaction_widgets(self) -> Iterator[Widget]:
        """Borrow current interaction custody without projecting selected ranges."""
        yield from self.selections
        if self._select_state is not None:
            yield from self._select_state._walk_involved_widgets()
        for widget in (self.focused, self.app.mouse_captured):
            if widget is not None:
                yield widget

    def _watch__select_state(self, select_state: SelectState | None) -> None:
        """Respond to user-initiated selection change.

        Args:
            select_state: Current selection state.
        """
        if select_state is None:
            self._stop_auto_scroll()
        if (
            select_state is not None
            and select_state.end is not None
            and self is self.app.screen
        ):
            # The application may already have another raw drag position
            # queued. Deliver all mouse events, but don't repeatedly traverse
            # thousands of selected widgets for positions superseded before
            # painting. The original callback, copy, mouse-up and paint
            # boundaries flush this projection. Routed handler completion is
            # not a selection publication boundary.
            try:
                pending = self.app._peek_message()
            except MessagePumpClosed:
                pending = None
            if (
                type(pending) is events.MouseMove
                and pending.button == 1
                and not pending.is_forwarded
            ):
                self._selection_update_pending = True
                return

        self._selection_update_pending = False
        self._apply_selection_state(select_state)

    def _flush_pending_selection(self) -> None:
        """Resolve deferred drag selection before an observable boundary."""
        if self._selection_update_pending:
            self._selection_update_pending = False
            self._apply_selection_state(self._select_state)

    def _apply_selection_state(self, select_state: SelectState | None) -> None:
        """Calculate widget selections from the current pointer state."""
        if select_state is None:
            return

        if select_state.end is None:
            # Pointer hasn't yet moved
            return

        if not select_state.is_attached_to_dom:
            # Widgets may have been removed in the interim
            self._select_state = None
            return

        self.selections = select_state.selections()

    def dismiss(self, result: ScreenResultType | None = None) -> AwaitComplete:
        """Dismiss the screen, optionally with a result.

        Any callback provided in [push_screen][textual.app.App.push_screen] will be invoked with the supplied result.

        !!! warning

            Textual will raise a [`ScreenError`][textual.app.ScreenError] if you await the return value from a
            message handler on the Screen being dismissed. If you want to dismiss the current screen, you can
            call `self.dismiss()` _without_ awaiting.

        Args:
            result: The optional result to be passed to the result callback.

        """
        _rich_traceback_omit = True
        if self._result_callbacks:
            callback = self._result_callbacks[-1]
            callback(result)
        await_pop = self.app.pop_screen()

        def pre_await() -> None:
            """Called by the AwaitComplete object."""
            _rich_traceback_omit = True
            if active_message_pump.get() is self:
                from textual.app import ScreenError

                raise ScreenError(
                    "Can't await screen.dismiss() from the screen's message handler; try removing the await keyword."
                )

        await_pop.set_pre_await_callback(pre_await)

        return await_pop

    def pop_until_active(self) -> None:
        """Pop any screens on top of this one, until this screen is active.

        Raises:
            ScreenError: If this screen is not in the current mode.

        """
        from textual.app import ScreenError

        try:
            self.app._pop_to_screen(self)
        except ScreenError:
            # More specific error message
            raise ScreenError(
                f"Can't make {self} active as it is not in the current stack."
            ) from None

    async def action_dismiss(self, result: ScreenResultType | None = None) -> None:
        """A wrapper around [`dismiss`][textual.screen.Screen.dismiss] that can be called as an action.

        Args:
            result: The optional result to be passed to the result callback.
        """
        await self._flush_next_callbacks()
        self.dismiss(result)

    def can_view_entire(self, widget: Widget) -> bool:
        """Check if a given widget is fully within the current screen.

        Note: This doesn't necessarily equate to a widget being visible.
        There are other reasons why a widget may not be visible.

        Args:
            widget: A widget.

        Returns:
            `True` if the entire widget is in view, `False` if it is partially visible or not in view.
        """
        if widget not in self._compositor.visible_widgets:
            return False
        # If the widget is one that overlays the screen...
        if widget.geometry.overlay == "screen":
            # ...simply check if it's within the screen's region.
            return widget.region in self.region
        # Failing that fall back to normal checking.
        return super().can_view_entire(widget)

    def can_view_partial(self, widget: Widget) -> bool:
        """Check if a given widget is at least partially within the current view.

        Args:
            widget: A widget.

        Returns:
            `True` if the any part of the widget is in view, `False` if it is completely outside of the screen.
        """
        if widget not in self._compositor.visible_widgets:
            return False
        # If the widget is one that overlays the screen...
        if widget.geometry.overlay == "screen":
            # ...simply check if it's within the screen's region.
            return widget.region in self.region
        # Failing that fall back to normal checking.
        return super().can_view_partial(widget)

    def validate_title(self, title: Any) -> str | None:
        """Ensure the title is a string or `None`."""
        return None if title is None else str(title)

    def validate_sub_title(self, sub_title: Any) -> str | None:
        """Ensure the sub-title is a string or `None`."""
        return None if sub_title is None else str(sub_title)


# Retain the declaration, not the current public class attribute: replacing
# Screen.focus_chain itself must retain the replacement's selection authority.
_NATIVE_FOCUS_CHAIN = Screen.focus_chain


@rich.repr.auto
class ModalScreen(Screen[ScreenResultType]):
    """A screen with bindings that take precedence over the App's key bindings.

    The default styling of a modal screen will dim the screen underneath.
    """

    DEFAULT_CSS = """
    ModalScreen {
        overflow-y: auto;
        background: $background 60%;
        &:ansi {
            background: transparent;                   
        }
    }
    """

    def __init__(
        self,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self._modal = True


class SystemModalScreen(ModalScreen[ScreenResultType], inherit_css=False):
    """A variant of `ModalScreen` for internal use.

    This version of `ModalScreen` allows us to build system-level screens;
    the type being used to indicate that the screen should be isolated from
    the main application.

    Note:
        This screen is set to *not* inherit CSS.
    """
