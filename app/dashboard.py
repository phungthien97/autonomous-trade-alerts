"""Remote portfolio dashboard (Tailscale / OVH).

Shows only the active IBKR paper/live book and picker.
Lab / Streamlit-Cloud config UI was removed from this entrypoint.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import streamlit as st

_CODE_ROOT = Path(__file__).resolve().parents[1]
if str(_CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(_CODE_ROOT))

from app.paths import ROOT  # noqa: E402
from app.accounts import AccountRegistry, display_account_name  # noqa: E402

from app.remote.ui import (  # noqa: E402
    render_all_accounts_tab,
    render_live_tab,
    render_picker_tab,
    render_decision_history_tab,
)


def operator_backup_key_display_path(environ: dict[str, str] | None = None) -> str | None:
    """Return the operator's backup-key path hint, normalized for Windows display."""
    env = os.environ if environ is None else environ
    raw = str(env.get("OPERATOR_BACKUP_SSH_KEY_PATH") or "").strip()
    if not raw:
        return None
    if re.match(r"^[A-Za-z]:/", raw):
        return raw.replace("/", "\\")
    return raw


def _render_operator_access_notes() -> None:
    """Show a non-secret recovery hint without storing the private key on the VPS."""
    backup_path = operator_backup_key_display_path()
    if not backup_path:
        return
    with st.expander("Operator access recovery", expanded=False):
        st.caption("Non-secret path hint only. The private key itself is not stored on this server.")
        st.write("Backup SSH private key on the operator laptop:")
        st.code(backup_path, language=None)
        st.caption(
            "Treat the private key like a password: do not paste it into the dashboard, email, or chat. "
            "If using a copied backup, store it in a password manager or other secure location."
        )


def _inject_styles() -> None:
    st.markdown(
        """
        <style>
        .block-container { padding-top: 1.2rem; padding-bottom: 2rem; max-width: 960px; }
        h1 { font-size: 1.6rem !important; margin-bottom: 0.25rem !important; }
        /* Shared section rhythm across Live / Picker */
        h3 { font-size: 1.05rem !important; margin-top: 0.85rem !important; margin-bottom: 0.35rem !important; }
        div[data-testid="stMetricValue"] { font-size: 1.15rem; }
        div[data-testid="stHorizontalBlock"] > div:first-child div[data-testid="stMetricValue"] {
            font-size: 1.45rem;
        }
        div[data-testid="stElementToolbar"] { display: none !important; }
        /* Softer secondary Refresh so it matches every tab */
        div[data-testid="stTabs"] button[kind="secondary"] { border-radius: 0.4rem; }
        </style>
        """,
        unsafe_allow_html=True,
    )


def main() -> None:
    st.set_page_config(
        page_title="Trade bot",
        layout="centered",
        initial_sidebar_state="collapsed",
    )
    _inject_styles()
    st.title("Trade bot")
    from app.deployment import configured_deployment
    deployment = configured_deployment(ROOT)
    label = f"{deployment.title()} deployment" if deployment else "Deployment environment not marked"
    st.caption(f"{label} · OVH · Tailscale only · no IBKR login needed")
    _render_operator_access_notes()

    accounts = AccountRegistry(ROOT / "bot_accounts.json").load()
    account_ids = sorted(accounts)
    tab_labels = ["All Accounts"] + [
        display_account_name(accounts[account_id].alias, account_id)
        for account_id in account_ids
    ] + ["Picker", "Decision History"]
    tab_views = st.tabs(tab_labels)

    with tab_views[0]:
        render_all_accounts_tab(st, project_root=ROOT)
    for account_id, tab_view in zip(account_ids, tab_views[1:1 + len(account_ids)]):
        with tab_view:
            render_live_tab(st, project_root=ROOT, account_id=account_id)
    with tab_views[-2]:
        render_picker_tab(st, project_root=ROOT)
    with tab_views[-1]:
        render_decision_history_tab(st, project_root=ROOT)


if __name__ == "__main__":
    main()
