"""Entrada de Streamlit: `streamlit run app.py`."""
import streamlit as st

st.set_page_config(page_title="BTC Intraday Pro", page_icon="₿", layout="wide", initial_sidebar_state="expanded")

from btcdash.ui.app import main  # noqa: E402

main()
