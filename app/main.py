import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import streamlit as st
from pydantic import ValidationError

from app import __version__
from app.config import get_settings
from app.logging_config import configure_logging
from app.ui.canonical import render_canonical_page
from app.ui.equations import render_equations_page
from app.ui.extraction import render_extraction_page
from app.ui.graph import render_graph_page
from app.ui.knowledge import render_knowledge_page
from app.ui.library import render_library_page
from app.ui.navigation import render_navigation
from app.ui.passages import render_passages_page
from app.ui.relationships import render_relationships_page
from app.ui.search import render_search_page
from app.ui.processing import render_processing_page
from app.ui.structure import render_structure_page
from app.ui.theme import apply_theme, render_brand, render_connection, render_section
from app.ui.upload import render_upload_page
from database.connection import check_connection

st.set_page_config(page_title="BOOK2BRAIN", page_icon="🧠", layout="wide", initial_sidebar_state="expanded")
apply_theme()

SCREENS = {
    "Library": render_library_page,
    "Upload": render_upload_page,
    "Structure": render_structure_page,
    "Passages": render_passages_page,
    "Processing": render_processing_page,
    "Equations": render_equations_page,
    "Extraction": render_extraction_page,
    "Knowledge": render_knowledge_page,
    "Canonical": render_canonical_page,
    "Relationships": render_relationships_page,
    "Search": render_search_page,
    "Graph": render_graph_page,
}


def render_sidebar() -> str:
    """Brand, navigation and database state. Returns the chosen screen."""
    with st.sidebar:
        render_brand(__version__)
        render_section("Workspace")
    screen = render_navigation()
    connected, detail = check_connection()
    with st.sidebar:
        render_connection(connected, detail)
    if not connected:
        st.error(f"Database not connected: {detail}")
    return screen


try:
    configure_logging(get_settings().log_level)
except ValidationError:
    st.title("BOOK2BRAIN")
    st.error(
        "Configuration error: DATABASE_URL is not set. "
        "Copy .env.example to .env and set your values, then restart the app."
    )
    st.stop()

# Only the chosen screen runs, so a screen never works in the background while hidden.
SCREENS[render_sidebar()]()
