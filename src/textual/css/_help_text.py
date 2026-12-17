from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from typing_extensions import Literal

from textual.color import ColorParseError
from textual.css._error_tools import friendly_list
from textual.css._help_renderables import Bullet, Example, HelpText
from textual.css.constants import (
    VALID_ALIGN_HORIZONTAL,
    VALID_ALIGN_VERTICAL,
    VALID_BORDER,
    VALID_EXPAND,
    VALID_KEYLINE,
    VALID_LAYOUT,
    VALID_POSITION,
    VALID_STYLE_FLAGS,
    VALID_TEXT_ALIGN,
)
from textual.css.scalar import SYMBOL_UNIT

StylingContext = Literal["inline", "css"]


@dataclass
class ContextSpecificBullets:
    inline: Sequence[Bullet]
    css: Sequence[Bullet]

    def get_by_context(self, context: StylingContext) -> list[Bullet]:
        return list(self.inline if context == "inline" else self.css)


def _python_name(property_name: str) -> str:
    return property_name.replace("-", "_")


def _css_name(property_name: str) -> str:
    return property_name.replace("_", "-")


def _contextualize_property_name(property_name: str, context: StylingContext) -> str:
    return _css_name(property_name) if context == "css" else _python_name(property_name)


def _contextual_help(
    property_name: str,
    context: StylingContext,
    *,
    summary_template: str = "Invalid value for [i]{name}[/] property",
    before: Sequence[Bullet] = (),
    inline: Sequence[Bullet] = (),
    css: Sequence[Bullet] = (),
    after: Sequence[Bullet] = (),
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return HelpText(
        summary=summary_template.format(name=name),
        bullets=[
            *before,
            *ContextSpecificBullets(inline=inline, css=css).get_by_context(context),
            *after,
        ],
    )


def _spacing_examples(property_name: str) -> ContextSpecificBullets:
    return ContextSpecificBullets(
        inline=[
            Bullet(
                f"Set [i]{property_name}[/] to a tuple to assign spacing to each edge",
                examples=[
                    Example(
                        f"widget.styles.{property_name} = (1, 2) [dim]# Vertical, horizontal"
                    ),
                    Example(
                        f"widget.styles.{property_name} = (1, 2, 3, 4) [dim]# Top, right, bottom, left"
                    ),
                ],
            ),
            Bullet(
                "Or to an integer to assign a single value to all edges",
                examples=[Example(f"widget.styles.{property_name} = 2")],
            ),
        ],
        css=[
            Bullet(
                "Supply 1, 2 or 4 integers separated by a space",
                examples=[
                    Example(f"{property_name}: 1;"),
                    Example(f"{property_name}: 1 2;     [dim]# Vertical, horizontal"),
                    Example(
                        f"{property_name}: 1 2 3 4; [dim]# Top, right, bottom, left"
                    ),
                ],
            ),
        ],
    )


def property_invalid_value_help_text(
    property_name: str,
    context: StylingContext,
    *,
    suggested_property_name: str | None = None,
) -> HelpText:
    property_name = _contextualize_property_name(property_name, context)
    summary = f"Invalid CSS property {property_name!r}"
    if suggested_property_name:
        suggested_property_name = _contextualize_property_name(
            suggested_property_name, context
        )
        summary += f". Did you mean '{suggested_property_name}'?"
    return HelpText(summary)


def spacing_wrong_number_of_values_help_text(
    property_name: str,
    num_values_supplied: int,
    context: StylingContext,
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return HelpText(
        summary=f"Invalid number of values for the [i]{name}[/] property",
        bullets=[
            Bullet(
                f"You supplied {num_values_supplied} values for the [i]{name}[/] property"
            ),
            Bullet(
                "Spacing properties like [i]margin[/] and [i]padding[/] require either 1, 2 or 4 integer values"
            ),
            *_spacing_examples(name).get_by_context(context),
        ],
    )


def spacing_invalid_value_help_text(
    property_name: str,
    context: StylingContext,
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return HelpText(
        summary=f"Invalid value for the [i]{name}[/] property",
        bullets=_spacing_examples(name).get_by_context(context),
    )


def scalar_help_text(property_name: str, context: StylingContext) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return _contextual_help(
        property_name,
        context,
        summary_template="Invalid value for the [i]{name}[/] property",
        before=[
            Bullet(
                f"Scalar properties like [i]{name}[/] require numerical values and an optional unit"
            ),
            Bullet(f"Valid units are {friendly_list(SYMBOL_UNIT)}"),
        ],
        inline=[
            Bullet(
                "Assign a string, int or Scalar object itself",
                examples=[
                    Example(f'widget.styles.{name} = "50%"'),
                    Example(f"widget.styles.{name} = 10"),
                    Example(f"widget.styles.{name} = Scalar(...)"),
                ],
            ),
        ],
        css=[
            Bullet(
                "Write the number followed by the unit",
                examples=[
                    Example(f"{name}: 50%;"),
                    Example(f"{name}: 5;"),
                ],
            ),
        ],
    )


def string_enum_help_text(
    property_name: str,
    valid_values: Iterable[str],
    context: StylingContext,
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    sorted_values = sorted(valid_values)
    return _contextual_help(
        property_name,
        context,
        summary_template="Invalid value for the [i]{name}[/] property",
        before=[
            Bullet(
                f"The [i]{name}[/] property can only be set to {friendly_list(valid_values)}"
            ),
        ],
        inline=[
            Bullet(
                "Assign any of the valid strings to the property",
                examples=[
                    Example(f'widget.styles.{name} = "{valid_value}"')
                    for valid_value in sorted_values
                ],
            )
        ],
        css=[
            Bullet(
                "Assign any of the valid strings to the property",
                examples=[
                    Example(f"{name}: {valid_value};") for valid_value in sorted_values
                ],
            )
        ],
    )


def color_property_help_text(
    property_name: str,
    context: StylingContext,
    *,
    error: Exception | None = None,
    value: str | None = None,
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    if value is None:
        summary = f"Invalid value for the [i]{name}[/] property"
    else:
        summary = f"Invalid value ({value!r}) for the [i]{name}[/] property"
    suggested_color = (
        error.suggested_color if error and isinstance(error, ColorParseError) else None
    )
    if suggested_color:
        summary += f". Did you mean '{suggested_color}'?"
    return _contextual_help(
        property_name,
        context,
        summary_template=summary.replace("{", "{{").replace("}", "}}"),
        before=[
            Bullet(f"The [i]{name}[/] property can only be set to a valid color"),
            Bullet("Colors can be specified using hex, RGB, or ANSI color names"),
        ],
        inline=[
            Bullet(
                "Assign colors using strings or Color objects",
                examples=[
                    Example(f'widget.styles.{name} = "#ff00aa"'),
                    Example(f'widget.styles.{name} = "rgb(12,231,45)"'),
                    Example(f'widget.styles.{name} = "red"'),
                    Example(f"widget.styles.{name} = Color(1, 5, 29, a=0.5)"),
                ],
            )
        ],
        css=[
            Bullet(
                "Colors can be set as follows",
                examples=[
                    Example(f"{name}: [#ff00aa]#ff00aa[/];"),
                    Example(f"{name}: rgb(12,231,45);"),
                    Example(f"{name}: [rgb(255,0,0)]red[/];"),
                ],
            )
        ],
    )


def border_property_help_text(property_name: str, context: StylingContext) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return _contextual_help(
        property_name,
        context,
        inline=[
            Bullet(
                f"Set [i]{name}[/] using a tuple of the form (<bordertype>, <color>)",
                examples=[
                    Example(f'widget.styles.{name} = ("solid", "red")'),
                    Example(f'widget.styles.{name} = ("round", "#f0f0f0")'),
                    Example(
                        f'widget.styles.{name} = [("dashed", "#f0f0f0"), ("solid", "blue")]  [dim]# Vertical, horizontal'
                    ),
                ],
            ),
        ],
        css=[
            Bullet(
                f"Set [i]{name}[/] using a value of the form [i]<bordertype> <color>[/]",
                examples=[
                    Example(f"{name}: solid red;"),
                    Example(f"{name}: dashed #00ee22;"),
                ],
            ),
        ],
        after=[
            Bullet(f"Valid values for <bordertype> are:\n{friendly_list(VALID_BORDER)}"),
            Bullet("Colors can be specified using hex, RGB, or ANSI color names"),
        ],
    )


def layout_property_help_text(property_name: str, context: StylingContext) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return HelpText(
        summary=f"Invalid value for [i]{name}[/] property",
        bullets=[
            Bullet(
                f"The [i]{name}[/] property expects a value of {friendly_list(VALID_LAYOUT)}"
            ),
        ],
    )


def _edge_rule_help(
    property_name: str,
    context: StylingContext,
    *,
    allowed: str,
    description: str,
    rule: str,
) -> HelpText:
    return _contextual_help(
        property_name,
        context,
        before=[Bullet(allowed)],
        inline=[Bullet(description, examples=[Example(f'header.styles.{rule} = "top"')])],
        css=[Bullet(description, examples=[Example(f"{rule}: top")])],
    )


def dock_property_help_text(property_name: str, context: StylingContext) -> HelpText:
    return _edge_rule_help(
        property_name,
        context,
        allowed="The value must be one of 'top', 'right', 'bottom', 'left' or 'none'",
        description="The 'dock' rule attaches a widget to the edge of a container.",
        rule="dock",
    )


def split_property_help_text(property_name: str, context: StylingContext) -> HelpText:
    return _edge_rule_help(
        property_name,
        context,
        allowed="The value must be one of 'top', 'right', 'bottom' or 'left'",
        description="The 'split' splits the container and aligns the widget to the given edge.",
        rule="split",
    )


def fractional_property_help_text(
    property_name: str, context: StylingContext
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return _contextual_help(
        property_name,
        context,
        inline=[
            Bullet(
                f"Set [i]{name}[/] to a string or float value",
                examples=[
                    Example(f'widget.styles.{name} = "50%"'),
                    Example(f"widget.styles.{name} = 0.25"),
                ],
            )
        ],
        css=[
            Bullet(
                f"Set [i]{name}[/] to a string or float",
                examples=[
                    Example(f"{name}: 50%;"),
                    Example(f"{name}: 0.25;"),
                ],
            )
        ],
    )


def offset_property_help_text(context: StylingContext) -> HelpText:
    return _contextual_help(
        "offset",
        context,
        summary_template="Invalid value for [i]offset[/] property",
        inline=[
            Bullet(
                markup="The [i]offset[/] property expects a tuple of 2 values [i](<horizontal>, <vertical>)[/]",
                examples=[Example("widget.styles.offset = (2, '50%')")],
            ),
        ],
        css=[
            Bullet(
                markup="The [i]offset[/] property expects a value of the form [i]<horizontal> <vertical>[/]",
                examples=[
                    Example(
                        "offset: 2 3;  [dim]# Horizontal offset of 2, vertical offset of 3"
                    ),
                    Example(
                        "offset: 2 50%;  [dim]# Horizontal offset of 2, vertical offset of 50%"
                    ),
                ],
            ),
        ],
        after=[Bullet("<horizontal> and <vertical> can be a number or scalar value")],
    )


def scrollbar_size_property_help_text(context: StylingContext) -> HelpText:
    return _contextual_help(
        "scrollbar-size",
        context,
        summary_template="Invalid value for [i]scrollbar-size[/] property",
        inline=[
            Bullet(
                markup="The [i]scrollbar_size[/] property expects a tuple of 2 values [i](<horizontal>, <vertical>)[/]",
                examples=[Example("widget.styles.scrollbar_size = (2, 1)")],
            ),
        ],
        css=[
            Bullet(
                markup="The [i]scrollbar-size[/] property expects a value of the form [i]<horizontal> <vertical>[/]",
                examples=[
                    Example(
                        "scrollbar-size: 2 3;  [dim]# Horizontal size of 2, vertical size of 3"
                    ),
                ],
            ),
        ],
        after=[Bullet("<horizontal> and <vertical> must be non-negative integers.")],
    )


def _single_css_property_help(
    property_name: str,
    markup: str,
    examples: Sequence[str] = (),
    extra_bullets: Sequence[Bullet] = (),
) -> HelpText:
    return HelpText(
        summary=f"Invalid value for [i]{property_name}[/]",
        bullets=[
            Bullet(
                markup=markup,
                examples=[Example(example) for example in examples] or None,
            ),
            *extra_bullets,
        ],
    )


def scrollbar_size_single_axis_help_text(property_name: str) -> HelpText:
    return _single_css_property_help(
        property_name,
        f"The [i]{property_name}[/] property can only be set to a positive integer, greater than zero",
        [f"{property_name}: 2;"],
    )


def integer_help_text(property_name: str) -> HelpText:
    return _single_css_property_help(
        property_name,
        "An integer value is expected here",
        [f"{property_name}: 2;"],
    )


def align_help_text() -> HelpText:
    return HelpText(
        summary="Invalid value for [i]align[/] property",
        bullets=[
            Bullet(
                markup="The [i]align[/] property expects exactly 2 values",
                examples=[
                    Example("align: <horizontal> <vertical>"),
                    Example(
                        "align: center middle;  [dim]# Center vertically & horizontally within parent"
                    ),
                    Example(
                        "align: left middle;    [dim]# Align on the middle left of the parent"
                    ),
                ],
            ),
            Bullet(
                f"Valid values for <horizontal> are {friendly_list(VALID_ALIGN_HORIZONTAL)}"
            ),
            Bullet(
                f"Valid values for <vertical> are {friendly_list(VALID_ALIGN_VERTICAL)}",
            ),
        ],
    )


def keyline_help_text() -> HelpText:
    return HelpText(
        summary="Invalid value for [i]keyline[/] property",
        bullets=[
            Bullet(
                markup="The [i]keyline[/] property expects exactly 2 values",
                examples=[Example("keyline: <type> <color>")],
            ),
            Bullet(f"Valid values for <type> are {friendly_list(VALID_KEYLINE)}"),
        ],
    )


def text_align_help_text() -> HelpText:
    return HelpText(
        summary="Invalid value for the [i]text-align[/] property.",
        bullets=[
            Bullet(
                f"The [i]text-align[/] property must be one of {friendly_list(VALID_TEXT_ALIGN)}",
                examples=[
                    Example("text-align: center;"),
                    Example("text-align: right;"),
                ],
            )
        ],
    )


def offset_single_axis_help_text(property_name: str) -> HelpText:
    return _single_css_property_help(
        property_name,
        f"The [i]{property_name}[/] property can be set to a number or scalar value",
        [f"{property_name}: 10;", f"{property_name}: 50%;"],
        [Bullet(f"Valid scalar units are {friendly_list(SYMBOL_UNIT)}")],
    )


def position_help_text(property_name: str) -> HelpText:
    return _single_css_property_help(
        property_name, f"Valid values are {friendly_list(VALID_POSITION)}"
    )


def expand_help_text(property_name: str) -> HelpText:
    return _single_css_property_help(
        property_name, f"Valid values are {friendly_list(VALID_EXPAND)}"
    )


def style_flags_property_help_text(
    property_name: str, value: str, context: StylingContext
) -> HelpText:
    name = _contextualize_property_name(property_name, context)
    return _contextual_help(
        property_name,
        context,
        summary_template=f"Invalid value '{value}' in [i]{{name}}[/] property",
        before=[
            Bullet(
                f"Style flag values such as [i]{name}[/] expect space-separated values"
            ),
            Bullet(f"Permitted values are {friendly_list(VALID_STYLE_FLAGS)}"),
            Bullet("The value 'none' cannot be mixed with others"),
        ],
        inline=[
            Bullet(
                markup="Supply a string or Style object",
                examples=[
                    Example(f'widget.styles.{name} = "bold italic underline"')
                ],
            ),
        ],
        css=[
            Bullet(
                markup="Supply style flags separated by spaces",
                examples=[Example(f"{name}: bold italic underline;")],
            )
        ],
    )


def table_rows_or_columns_help_text(
    property_name: str, value: str, context: StylingContext
):
    property_name = _contextualize_property_name(property_name, context)
    return HelpText(
        summary=f"Invalid value '{value}' in [i]{property_name}[/] property"
    )
