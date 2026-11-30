"""The transcript viewport: anchored to its newest row, with far rows parked.

See ``transcript/window.py`` for how rows away from the viewport wait,
unmounted, in ``ParkedRows`` spacers.
"""

from __future__ import annotations

from typing import Optional

from textual import events
from textual.app import ComposeResult
from textual.await_remove import AwaitRemove
from textual.containers import VerticalScroll
from textual.geometry import Offset
from textual.timer import Timer
from textual.widget import Widget

from coding_agent.tui.transcript.welcome import Welcome
from coding_agent.tui.transcript.window import (
    DEFERRABLE_ROWS,
    FALLBACK_WIDTH,
    MARGIN_SCREENS,
    PARK_DELAY_S,
    PARK_SCREENS,
    ParkedRows,
    estimated_height,
    remount_safe,
    tail_start,
)


class TranscriptScroll(VerticalScroll):
    """The transcript viewport: anchored to its newest content.

    Textual keeps an anchored widget at the bottom through every layout,
    releases the anchor when the reader scrolls up, and restores it when they
    scroll back to the end. Only rows near the viewport are mounted; the rest
    wait in ``ParkedRows`` spacers (see ``transcript/window.py``).
    """

    def __init__(self, *, id: Optional[str] = None, welcome: Optional[Welcome] = None) -> None:
        super().__init__(id=id)
        self.welcome = welcome
        self._pending: list[Widget] = []
        self._flush_scheduled = False
        self._reconcile_scheduled = False
        self._scroll_reconcile_scheduled = False
        self._park_timer: Optional[Timer] = None

    def compose(self) -> ComposeResult:
        if self.welcome is not None:
            yield self.welcome

    def on_mount(self) -> None:
        self.anchor()

    def on_resize(self) -> None:
        self.schedule_reconcile()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if round(old_value) != round(new_value) and not self._scroll_reconcile_scheduled:
            # A scroll moves no rows, so the last layout's positions still
            # hold: place rows before the next refresh rather than after it.
            self._scroll_reconcile_scheduled = True
            self.call_later(self._reconcile_scroll)

    def _reconcile_scroll(self) -> None:
        self._scroll_reconcile_scheduled = False
        self.reconcile()

    def following_tail(self) -> bool:
        """The viewport follows the newest row (the reader has not scrolled away)."""
        return self._anchored and not self._anchor_released

    def dismiss_welcome(self) -> None:
        """Remove the start screen; the first transcript row replaces it."""
        if self.welcome is not None:
            self.welcome.remove()
            self.welcome = None

    def show_welcome(self, welcome: Welcome) -> None:
        """Show the start screen again, in an emptied transcript."""
        self.welcome = welcome
        self.mount(welcome)

    def add_row(self, row: Widget) -> None:
        """Append a row. Message rows are placed together once per message-loop pass."""
        self.dismiss_welcome()
        if isinstance(row, DEFERRABLE_ROWS):
            self._pending.append(row)
            if not self._flush_scheduled:
                self._flush_scheduled = True
                self.call_later(self.flush_rows)
            return
        self.flush_rows()
        self.mount(row)

    def flush_rows(self) -> None:
        """Mount the pending rows that reach the viewport; park the older ones."""
        self._flush_scheduled = False
        rows, self._pending = self._pending, []
        if not rows:
            return
        start = tail_start(rows, self._width(), self._band()) if self.following_tail() else len(rows)
        if start:
            self._park_new(rows[:start])
        if start < len(rows):
            self.mount(*rows[start:])
        self.schedule_reconcile()

    def prepend_rows(self, rows: list[Widget]) -> None:
        """Insert older rows above everything; only those that reach the viewport mount."""
        self.dismiss_welcome()
        self.flush_rows()
        if not rows:
            return
        width = self._width()
        children = list(self.children)
        if not children:
            start = tail_start(rows, width, self._band())
            if start:
                self.mount(ParkedRows(rows[:start], (estimated_height(row, width) for row in rows[:start])))
            self.mount(*rows[start:])
        elif isinstance(children[0], ParkedRows):
            children[0].hold(rows, (estimated_height(row, width) for row in rows), front=True)
        else:
            self.mount(ParkedRows(rows, (estimated_height(row, width) for row in rows)), before=0)
        self.schedule_reconcile()

    def clear_rows(self) -> None:
        """Drop every row, mounted, pending or parked."""
        self._pending.clear()
        self.welcome = None
        self.remove_children()

    def schedule_reconcile(self) -> None:
        """Run ``reconcile`` once after the next refresh, however often this is called before it."""
        if not self._reconcile_scheduled:
            self._reconcile_scheduled = True
            self.call_after_refresh(self.reconcile)

    def reconcile(self) -> None:
        """Mount parked rows near the viewport now; park far rows once scrolling rests."""
        self._reconcile_scheduled = False
        height = self.size.height
        if not height or not self.is_mounted:
            return
        top = self.scroll_y
        near_top, near_bottom = top - height * MARGIN_SCREENS, top + height * (1 + MARGIN_SCREENS)
        anchor, anchor_y = self._row_in_view()
        changed = False
        for child in list(self.children):
            if isinstance(child, ParkedRows):
                region = child.virtual_region_with_margin
                if region.y < near_bottom and region.bottom > near_top:
                    changed = self._show_parked(child, region.y, near_top, near_bottom) or changed
        if changed:
            self.call_after_refresh(self._keep_in_place, anchor, anchor_y)
        if self._park_timer is None:
            self._park_timer = self.set_timer(PARK_DELAY_S, self._park_far)
        else:
            self._park_timer.reset()

    def _park_far(self) -> None:
        """Unmount shown rows far from the viewport into the spacers around them.

        Runs ``PARK_DELAY_S`` after scrolling stops, so pruning never delays a
        scroll, and a quick jump away and back finds its rows still mounted.
        """
        self._park_timer = None
        height = self.size.height
        if not height or not self.is_mounted:
            return
        top = self.scroll_y
        far_top, far_bottom = top - height * PARK_SCREENS, top + height * (1 + PARK_SCREENS)
        anchor, anchor_y = self._row_in_view()
        parked: list[Widget] = []
        spacer: Optional[ParkedRows] = None
        for child in list(self.children):
            region = child.virtual_region_with_margin
            if isinstance(child, ParkedRows):
                spacer = child if child.rows else None  # an emptied spacer is on its way out
            elif (
                child is not anchor
                and remount_safe(child)
                # Textual drops unmounted widgets from a selection's text.
                and child not in self.screen.selections
                and (region.bottom <= far_top or region.y >= far_bottom)
            ):
                if spacer is None:
                    spacer = ParkedRows()
                    self.mount(spacer, before=child)
                spacer.hold([child], [region.height])
                parked.append(child)
            else:
                spacer = None
        if parked:
            self.call_after_refresh(self._keep_in_place, anchor, anchor_y)
            # One prune for every parked row: one layout pass, not one per row.
            self.call_later(self._reconcile_after, self.remove_children(parked))

    def _row_in_view(self) -> tuple[Optional[Widget], int]:
        """The first mounted row reaching into the viewport, and its position."""
        top = self.scroll_y
        for child in self.children:
            if not isinstance(child, ParkedRows) and child.virtual_region.bottom > top:
                return child, child.virtual_region.y
        return None, 0

    async def _reconcile_after(self, removal: AwaitRemove) -> None:
        """Look again once parked rows have left the DOM and may mount again."""
        await removal
        self.schedule_reconcile()

    def unpark(self, row: Widget) -> bool:
        """Mount a parked row in its place now, so a late update shows where the row belongs.

        False when no spacer holds ``row``. A restored tool card waits in a
        spacer until first shown; mounting it anywhere else while the spacer
        still held it would leave the spacer waiting for it forever.
        """
        for child in self.children:
            if isinstance(child, ParkedRows) and row in child.rows:
                index = child.rows.index(row)
                self._mount_held(child, index, index + 1)
                self.schedule_reconcile()
                return True
        return False

    def _show_parked(self, spacer: ParkedRows, top: int, near_top: float, near_bottom: float) -> bool:
        span = spacer.span(top, near_top, near_bottom)
        if span is None:
            return False
        start, stop = span
        if not spacer.ready(start, stop):
            return False  # parked moments ago and still leaving; _reconcile_after looks again
        self._mount_held(spacer, start, stop)
        return True

    def _mount_held(self, spacer: ParkedRows, start: int, stop: int) -> None:
        """Mount ``spacer``'s rows ``start:stop`` in its place; the rows above stay held in a new spacer."""
        before, shown, before_heights = spacer.release(start, stop)
        if before:
            self.mount(ParkedRows(before, before_heights), before=spacer)
        self.mount(*shown, before=spacer)
        if not spacer.rows:
            spacer.remove()

    def _keep_in_place(self, anchor: Optional[Widget], anchor_y: int) -> None:
        """Undo the shift that height estimates above the row in view caused."""
        if anchor is None or anchor.parent is not self or self.following_tail():
            return
        delta = anchor.virtual_region.y - anchor_y
        if delta:
            self.scroll_to(y=self.scroll_y + delta, animate=False, immediate=True)

    def _park_new(self, rows: list[Widget]) -> None:
        width = self._width()
        heights = [estimated_height(row, width) for row in rows]
        children = list(self.children)
        if children and isinstance(children[-1], ParkedRows):
            children[-1].hold(rows, heights)
        else:
            self.mount(ParkedRows(rows, heights))

    def _width(self) -> int:
        return self.size.width or FALLBACK_WIDTH

    def _band(self) -> int:
        """Lines from the viewport top to the bottom of its margin below."""
        return (self.size.height or self.app.size.height) * (1 + MARGIN_SCREENS)

    def _wheel_leaves_tail(self, event: events.MouseScrollUp | events.MouseScrollDown) -> bool:
        """A plain wheel tick is the reader leaving the tail, not the stream.

        Pointer scrolling does not release Textual's anchor (keyboard does).
        Worse, a follow animation sets ``scroll_target_y`` at the end before
        ``scroll_y`` arrives. A wheel tick then computes its next target from
        that end, so the page never moves and the next layout snaps back.
        Stop the animation and release before the tick is applied.
        """
        if event.ctrl or event.shift:
            return False
        self.app.animator.force_stop_animation(self, "scroll_y")
        self.app.animator.force_stop_animation(self, "scroll_x")
        if self.is_anchored:
            self.release_anchor()
        return True

    # Textual dispatches a handler from every class in the MRO, so Widget's own
    # wheel handler applies the tick after these. Calling super() scrolled twice.
    def _on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._wheel_leaves_tail(event)

    def _on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._wheel_leaves_tail(event)

    def anchor(self, anchor: bool = True) -> None:
        """Follow new content with a short scroll instead of an instant jump.

        A reader who already scrolled away owns the viewport. Re-anchoring
        them (a stream paint, a composer layout) is what makes the wheel
        look dead.
        """
        if anchor and self._anchored and self._anchor_released:
            return
        self._anchored = anchor
        if anchor:
            self.scroll_end(animate=True, duration=0.35, easing="out_cubic")

    @property
    def scroll_offset(self) -> Offset:
        """Keep short transcripts top-aligned while anchored.

        While anchored, Textual parks ``scroll_y`` at ``content - viewport``,
        which is negative until the transcript fills the screen and would push
        the first rows down to the composer.
        """
        offset = super().scroll_offset
        return Offset(offset.x, max(0, offset.y))
