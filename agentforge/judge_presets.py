"""Judge dashboard options, each backed by its own deliberately broken source tree."""

from collections.abc import Iterable
from dataclasses import dataclass
from html import escape
from pathlib import Path


@dataclass(frozen=True)
class JudgePreset:
    label: str
    source: str
    prompt: str


PRESETS = (
    JudgePreset(
        "Invoice total", "examples/invoice_total",
        "Apply the invoice discount before calculating sales tax. A subtotal of 1000 with "
        "10% discount and 18% tax should total 1062. Make a source-only repair.",
    ),
    JudgePreset(
        "Duplicate order retry", "examples/duplicate_order",
        "Return the original order when a payment key is retried. Different payment keys "
        "must still create separate orders. Make a source-only repair.",
    ),
    JudgePreset(
        "CSV final row", "examples/csv_final_row",
        "Import all 100 CSV records even when the last row has no trailing newline. "
        "Preserve quoted fields. Make a source-only repair.",
    ),
    JudgePreset(
        "Optional API field", "examples/optional_api_field",
        "Parse users without phone_number as having no phone number. Preserve supplied "
        "numbers and continue requiring the user ID. Make a source-only repair.",
    ),
    JudgePreset(
        "Bounded network retry", "examples/bounded_retry",
        "Stop after the configured number of transport attempts (three by default). "
        "Return the first success or propagate the final error. Make a source-only repair.",
    ),
)


def render_options(presets: Iterable[JudgePreset]) -> str:
    """Check the catalog at startup before publishing any option to the dashboard."""
    seen: dict[Path, str] = {}
    options = []
    for preset in presets:
        path = Path(preset.source).resolve()
        if path in seen:
            raise ValueError(f"Duplicate judge fixture {preset.source}: {seen[path]} and {preset.label}")
        seen[path] = preset.label
        options.append(
            f'<option value="{escape(preset.source)}" data-prompt="{escape(preset.prompt)}">'
            f'{escape(preset.label)}</option>'
        )
    return "\n".join(options)
