"""The look of the application: the stylesheet, the sidebar brand and a few shared visual pieces.

Colours and radii are Streamlit theme options (.streamlit/config.toml). Everything the theme options cannot
express lives in app/ui/assets/theme.css, which is injected once per run. Only constant markup is written
here; any value that comes from outside (a database version string, a count) is escaped.
"""

from html import escape
from pathlib import Path

import streamlit as st

_STYLESHEET = Path(__file__).parent / "assets" / "theme.css"


def _css() -> str:
    return _STYLESHEET.read_text(encoding="utf-8")


def apply_theme() -> None:
    """Inject the stylesheet. Call once, before anything else is drawn."""
    st.html(f"<style>{_css()}</style>")


def render_brand(version: str) -> None:
    """The product mark at the top of the sidebar."""
    st.html(
        '<div class="b2b-brand">'
        '<div class="b2b-mark">🧠</div>'
        '<div><div class="b2b-name">BOOK<span>2</span>BRAIN</div>'
        f'<div class="b2b-tagline">Books into knowledge · v{escape(version)}</div></div>'
        "</div>"
    )


def render_section(label: str) -> None:
    st.html(f'<div class="b2b-section">{escape(label)}</div>')


def render_connection(connected: bool, detail: str) -> None:
    """Database state as a quiet status chip (an error is also shown in full on the page)."""
    title = "Database connected" if connected else "Database not connected"
    st.html(
        '<div class="b2b-status">'
        f'<span class="b2b-pulse{"" if connected else " down"}"></span>'
        f"<div><b>{title}</b>{escape(detail)}</div>"
        "</div>"
    )


def stat_tiles(items: list[tuple[str, int | str]]) -> None:
    """A row of headline numbers."""
    tiles = "".join(
        f'<div class="b2b-tile"><b>{escape(f"{value:,}" if isinstance(value, int) else str(value))}</b>'
        f"<span>{escape(label)}</span></div>"
        for label, value in items
    )
    st.html(f'<div class="b2b-tiles">{tiles}</div>')
