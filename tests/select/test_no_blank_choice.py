from rich.text import Text

from textual.app import App
from textual.widgets import Select
from textual.widgets._select import SelectOverlay
from textual.widgets.select import NoBlankChoiceSelect

SELECT_OPTIONS = [(str(n), n) for n in range(3)]


class NoBlankChoiceApp(App[None]):
    def __init__(self, initial_value: int | object = Select.NULL) -> None:
        self.initial_value = initial_value
        super().__init__()

    def compose(self):
        yield NoBlankChoiceSelect[int](
            SELECT_OPTIONS, prompt="Unlisted", value=self.initial_value
        )


def overlay_prompts(select: Select) -> list[object]:
    return [option.prompt for option in select.query_one(SelectOverlay)._options]


async def test_listed_value_overlay_offers_only_real_options():
    """While a real value is selected, row 0 is the first real option."""
    app = NoBlankChoiceApp(2)
    async with app.run_test() as pilot:
        select = app.query_one(NoBlankChoiceSelect)
        select.focus()
        await pilot.press("enter")
        assert select.expanded
        assert overlay_prompts(select) == ["0", "1", "2"]
        assert select.query_one(SelectOverlay).highlighted == 2
        await pilot.press("home", "enter")
        assert select.value == 0


async def test_blank_value_overlay_lists_blank_row_showing_prompt():
    """While the value is blank, the overlay's first row is the prompt."""
    app = NoBlankChoiceApp()
    async with app.run_test() as pilot:
        select = app.query_one(NoBlankChoiceSelect)
        assert select.is_blank()
        assert overlay_prompts(select) == [Text("Unlisted"), "0", "1", "2"]
        select.prompt = "Still unlisted"
        assert overlay_prompts(select)[0] == Text("Still unlisted")
        select.focus()
        await pilot.press("enter", "down", "enter")
        assert select.value == 0


async def test_switching_between_blank_and_listed_value_rebuilds_overlay():
    app = NoBlankChoiceApp(1)
    async with app.run_test() as pilot:
        select = app.query_one(NoBlankChoiceSelect)
        assert overlay_prompts(select) == ["0", "1", "2"]
        select.clear()
        assert overlay_prompts(select) == [Text("Unlisted"), "0", "1", "2"]
        select.value = 2
        assert overlay_prompts(select) == ["0", "1", "2"]
        select.focus()
        await pilot.press("enter")
        assert select.query_one(SelectOverlay).highlighted == 2
        await pilot.press("up", "enter")
        assert select.value == 1
