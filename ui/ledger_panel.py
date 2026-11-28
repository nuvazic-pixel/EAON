"""Opt-in ledger forms; all writes require an explicit submit."""
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

from eaon_memory import MemoryLedger, SourceRecord, FactRecord, LedgerError, LedgerIntegrityError
from core.project_context import ProjectContextError
from ui.project_binding import attach_project, reset_conversation


def render_ledger_panel(st, context):
    with st.expander("Registru de fapte separat"):
        st.caption("Mod opțional: conversația primește doar faptele curente din registru. "
                   "Memoria veche, obiectivele, sarcinile, Synapse și istoricul chatului sunt excluse din context.")
        st.caption("Ștergerea elimină toate versiunile aceleiași chei și toate faptele legate prin surse comune. "
                   "Nu elimină alte baze, copii de siguranță sau textul introdus din nou de tine.")
        ledger = context.ledger
        if ledger is None:
            with st.form("create_fact_ledger"):
                target = st.text_input("Fișier nou pentru registru", value="data/facts.db")
                create = st.form_submit_button("Creează și conectează registrul")
            if create:
                try:
                    MemoryLedger.create(target.strip())
                    attach_project(st.session_state, context.db, context.project_id, ledger_path=target.strip())
                except (LedgerError, LedgerIntegrityError, OSError, ProjectContextError, ValueError):
                    st.error("Nu pot crea registrul. Alege un fișier nou; fișierele existente sunt păstrate.")
                else:
                    st.rerun()
            return
        try:
            snapshot = ledger.snapshot(context.owner_id, context.project_id)
        except (LedgerError, LedgerIntegrityError, OSError):
            st.error("Registrul nu este disponibil.")
            return
        # External updates/deletions clear browser chat before it is rendered.
        binding = (str(ledger.path), context.owner_id, context.project_id)
        observed = (binding, snapshot["version"], context._ledger_digest(snapshot))
        if st.session_state.get("ledger_observed") != observed:
            reset_conversation(st.session_state)
            st.session_state.ledger_observed = observed
            st.session_state.ledger_form_generation = st.session_state.get("ledger_form_generation", 0) + 1
        facts = snapshot["facts"]
        st.caption(f"Registru activ · revizia {snapshot['version']} · {len(facts)} fapte curente")
        for fact in facts:
            st.text(f"{fact['key']}: {fact['value']} · prioritate {fact['trust_rank']}")
        if snapshot["conflicts"]:
            st.warning("Conflict între fapte. Conversația este blocată până la rezolvare.")
        generation = st.session_state.get("ledger_form_generation", 0)
        with st.form(f"save_ledger_fact_{generation}", clear_on_submit=True):
            key = st.text_input("Cheia faptului", max_chars=200)
            value = st.text_area("Valoarea nouă", max_chars=4000)
            source_uri = st.text_input("Adresa dovezii", max_chars=2000)
            source_text = st.text_area("Textul dovezii", max_chars=16000)
            trust = st.number_input("Prioritatea sursei", min_value=0, max_value=100, value=0, step=1)
            until = st.text_input("Valabil până la (ISO cu fus orar, opțional)")
            previous = st.selectbox("Înlocuiește faptul", [None, *[f["fact_id"] for f in facts]],
                format_func=lambda item: "Fapt nou / sursă independentă" if item is None else item)
            save = st.form_submit_button("Salvează faptul cu dovadă")
        if save:
            try:
                context.project_card()
                source_id, fact_id = "src-" + uuid4().hex, "fact-" + uuid4().hex
                source = SourceRecord(source_id, context.owner_id, context.project_id,
                    source_uri.strip(), source_text, sha256(source_text.encode()).hexdigest())
                fact = FactRecord(fact_id, context.owner_id, context.project_id, key.strip(), value,
                    source_id, datetime.now(timezone.utc).isoformat(), valid_to=until.strip() or None,
                    trust_rank=trust, supersedes=previous)
                ledger.put_entry(source, fact)
            except (LedgerError, LedgerIntegrityError, OSError, ProjectContextError):
                st.error("Faptul nu a fost confirmat. Verifică cheia, dovada, intervalul și faptul înlocuit.")
            else:
                reset_conversation(st.session_state)
                st.rerun()
        deletable = facts + [f for conflict in snapshot["conflicts"] for f in conflict["facts"]]
        if deletable:
            with st.form(f"delete_ledger_fact_{generation}"):
                selected = st.selectbox("Fapt de șters cu sursele asociate", [f["fact_id"] for f in deletable])
                confirmed = st.checkbox("Confirm ștergerea în cascadă descrisă mai sus")
                delete = st.form_submit_button("Șterge faptul și sursele")
            if delete:
                if confirmed is not True:
                    st.error("Confirmă mai întâi ștergerea în cascadă.")
                else:
                    try:
                        context.project_card()
                        ledger.delete_fact(selected, context.owner_id, context.project_id, "user_requested")
                    except (LedgerError, LedgerIntegrityError, OSError, ProjectContextError):
                        st.error("Ștergerea nu a putut fi confirmată.")
                    else:
                        reset_conversation(st.session_state)
                        st.rerun()
