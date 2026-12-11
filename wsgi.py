"""WSGI entry point for Lucky Jet V9 on FadeHost."""
import main as engine
engine.initialize_runtime()
engine.configure_webhook()
app = engine.flask_app
