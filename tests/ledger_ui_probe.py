"""Explicit Streamlit ledger acceptance probe; no model or user data is used."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    from streamlit.testing.v1 import AppTest
    from core.telemetry import TelemetryRecorder
    from eaon_kernel import ContinuityKernel
    from eaon_memory.bridge import BridgeBaseline

    def widget(elements, label):
        return next(item for item in elements if item.label == label)

    def save_fact(app, value, uri, *, previous=None):
        widget(app.text_input, "Cheia faptului").set_value("delivery.city")
        widget(app.text_area, "Valoarea nouă").set_value(value)
        widget(app.text_input, "Adresa dovezii").set_value(uri)
        widget(app.text_area, "Textul dovezii").set_value("delivery city: " + value)
        if previous is not None:
            widget(app.selectbox, "Înlocuiește faptul").set_value(previous)
        widget(app.button, "Salvează faptul cu dovadă").click().run()
        assert not app.exception, app.exception
        assert not app.error, [item.value for item in app.error]

    with tempfile.TemporaryDirectory(prefix="eaon-ledger-ui-") as temporary:
        folder = Path(temporary)
        project_path, ledger_path = folder / "project.db", folder / "facts.db"
        kernel = ContinuityKernel.create(project_path)
        kernel.create_project("p", "Synthetic ledger UI project", owner_id="local")
        kernel.record_memory("p", "legacy", "LEGACY_PRIVATE_VALUE")
        original = kernel.verify()
        requests = []

        def response(route, payload=None, **kwargs):
            requests.append(route)
            assert route == "/api/tags", "This form probe must never invoke inference"
            return {"models": [{"name": "llama3"}, {"name": "mistral"}]}

        with patch("dotenv.load_dotenv", return_value=False), \
             patch("core.ollama_client._request", side_effect=response), \
             patch("core.orchestrator.TelemetryRecorder", side_effect=lambda: TelemetryRecorder(folder / "turns.jsonl")), \
             patch("ui.voice_backend.model_ready", return_value=False):
            app = AppTest.from_file(str(ROOT / "ui/app.py"), default_timeout=15).run()
            assert not app.exception
            widget(app.text_input, "Fișierul proiectului").set_value(str(project_path))
            widget(app.text_input, "Identificator proiect").set_value("p")
            widget(app.button, "Conectează proiectul").click().run()
            assert not app.exception and app.session_state["project_context"].ledger is None

            widget(app.text_input, "Fișier nou pentru registru").set_value(str(ledger_path))
            widget(app.button, "Creează și conectează registrul").click().run()
            assert not app.exception and not app.error
            context = app.session_state["project_context"]
            ledger = context.ledger
            assert ledger.path == ledger_path.resolve()
            assert context.isolates_history and ledger.snapshot("local", "p")["facts"] == []

            app.session_state["messages"] = [{"role": "assistant", "content": "OLD_CHAT_VALUE"}]
            save_fact(app, "SENSITIVE_OLD_CITY", "fixture://city-old")
            snapshot = ledger.snapshot("local", "p")
            old_id = snapshot["facts"][0]["fact_id"]
            assert snapshot["facts"][0]["value"] == "SENSITIVE_OLD_CITY"
            assert app.session_state["messages"] == []
            assert "LEGACY_PRIVATE_VALUE" not in context.prepare("city").serialized

            save_fact(app, "SENSITIVE_CURRENT_CITY", "fixture://city-current", previous=old_id)
            current = ledger.snapshot("local", "p")["facts"]
            assert len(current) == 1 and current[0]["value"] == "SENSITIVE_CURRENT_CITY"
            assert "SENSITIVE_OLD_CITY" not in context.prepare("city").serialized
            baseline = BridgeBaseline(ledger)
            assert "SENSITIVE_OLD_CITY" not in json.dumps(baseline.query("delivery city", "local", "p"))

            current_id = current[0]["fact_id"]
            widget(app.selectbox, "Fapt de șters cu sursele asociate").set_value(current_id)
            widget(app.button, "Șterge faptul și sursele").click().run()
            assert not app.exception and app.error
            assert ledger.snapshot("local", "p")["facts"]
            app.session_state["messages"] = [{"role": "assistant", "content": "SENSITIVE_CURRENT_CITY"}]
            widget(app.checkbox, "Confirm ștergerea în cascadă descrisă mai sus").set_value(True)
            widget(app.button, "Șterge faptul și sursele").click().run()
            assert not app.exception and not app.error
            assert app.session_state["messages"] == []
            assert ledger.snapshot("local", "p")["facts"] == []
            serialized = json.dumps(ledger.export("local", "p")) + context.prepare("city").serialized
            serialized += json.dumps(baseline.query("delivery city", "local", "p"))
            serialized += json.dumps([item.value for item in app.text])
            serialized += json.dumps([item.value for item in app.text_input])
            serialized += json.dumps([item.value for item in app.text_area])
            assert "SENSITIVE_OLD_CITY" not in serialized
            assert "SENSITIVE_CURRENT_CITY" not in serialized

            widget(app.button, "Deconectează proiectul").click().run()
            widget(app.checkbox, "Folosește registrul separat de fapte").set_value(True)
            widget(app.text_input, "Fișier registru existent").set_value(str(ledger_path))
            widget(app.button, "Conectează proiectul").click().run()
            assert not app.exception and not app.error
            context = app.session_state["project_context"]
            assert context.ledger.path == ledger_path.resolve()
            assert context.ledger.snapshot("local", "p")["facts"] == []

            widget(app.checkbox, "Include dovezi din Synapse").set_value(True)
            widget(app.text_input, "Colecția Synapse").set_value("synthetic-collection")
            widget(app.button, "Conectează proiectul").click().run()
            assert not app.exception and app.error
            assert app.session_state["project_context"] is context
            assert kernel.verify() == original
            assert requests and set(requests) == {"/api/tags"}

        print(json.dumps({"ok": True, "ui": "real Streamlit AppTest", "model_calls": 0,
            "checks": ["existing project attachment", "opt-in separate ledger creation",
                       "explicit source-backed fact capture", "conversation cleared on write",
                       "supersession excludes obsolete value", "deletion needs explicit confirmation",
                       "cascade scrubs all key versions and linked sources", "browser chat and form values cleared",
                       "fresh retrieval excludes deleted values", "existing ledger reattachment",
                       "Synapse and ledger mixing rejected", "legacy project preserved"]}, indent=2))


if __name__ == "__main__":
    main()
