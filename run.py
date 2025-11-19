from flask import Flask, request, jsonify, render_template, send_from_directory
import logging
from azure_agent import ask_assistant, get_memory, clear_memory, get_or_create_agent

app = Flask(__name__, static_folder="static", template_folder="templates")
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("app")

try:
    AGENT_ID = get_or_create_agent()
    logger.info("Using agent id: %s", AGENT_ID)
except Exception as e:
    logger.exception("Failed to create or retrieve agent at startup: %s", e)

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/chat", methods=["POST"])
def chat():
    try:
        raw = request.get_data(as_text=True)
        logger.debug("Raw /chat body: %s", raw)
        data = request.get_json(force=True, silent=True) or {}
        text = (data.get("text") if isinstance(data, dict) else "") or ""
        text = text.strip()
        if not text:
            return jsonify({"error": "Empty message"}), 400

        reply = ask_assistant(text)
        return jsonify({"reply": reply})
    except Exception as e:
        logger.exception("Error in /chat")
        return jsonify({"error": str(e)}), 500

@app.route("/memory", methods=["GET"])
def memory():
    try:
        items = get_memory()
        return jsonify({"memory": items})
    except Exception as e:
        logger.exception("Error in /memory")
        return jsonify({"error": str(e)}), 500

@app.route("/memory/clear", methods=["POST"])
def memory_clear():
    try:
        clear_memory()
        return jsonify({"ok": True})
    except Exception as e:
        logger.exception("Error clearing memory")
        return jsonify({"error": str(e)}), 500

@app.route("/static/<path:filename>")
def static_files(filename):
    return send_from_directory("static", filename)

if __name__ == "__main__":
    app.run(debug=True, port=5000)