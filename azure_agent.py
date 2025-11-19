import os
import json
import time
import logging
from typing import Any, Dict, List, Optional
from dotenv import load_dotenv
from azure.identity import InteractiveBrowserCredential
from azure.ai.agents import AgentsClient

load_dotenv()
logger = logging.getLogger("azure_agent")
logging.basicConfig(level=logging.INFO)

PROJECT_ENDPOINT = os.getenv("AZURE_AI_PROJECT_ENDPOINT")
AZURE_MODEL = os.getenv("AZURE_AI_MODEL_DEPLOYMENT")

if not PROJECT_ENDPOINT or not AZURE_MODEL:
    raise RuntimeError("Set AZURE_AI_PROJECT_ENDPOINT and AZURE_AI_MODEL_DEPLOYMENT in .env")

credential = InteractiveBrowserCredential()
agent_client = AgentsClient(endpoint=PROJECT_ENDPOINT, credential=credential)

AGENT_NAME = "whiteboard-assistant"
MEMORY_FILE = "memory_store.json"

SYSTEM_PROMPT = (
    "You are the Whiteboard Memory Assistant. Remember facts users tell you and use them to enrich replies. "
    "When a user gives a fact that should be stored, reply exactly as: FACT SAVED: <the fact to store> (no extra text). "
    "If nothing new should be saved, just answer the user normally. Keep responses concise."
)


# -------------------------
# Local memory helpers
# -------------------------
def load_memory() -> List[Dict[str, Any]]:
    if not os.path.exists(MEMORY_FILE):
        return []
    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_memory(mem: List[Dict[str, Any]]) -> None:
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, indent=2, ensure_ascii=False)


def append_memory_item(item: Dict[str, Any]) -> None:
    mem = load_memory()
    mem.append(item)
    save_memory(mem)


# -------------------------
# Agent provisioning
# -------------------------
def get_or_create_agent() -> str:
    try:
        if hasattr(agent_client, "list_agents"):
            for a in agent_client.list_agents():
                aid = a.get("id") if isinstance(a, dict) else getattr(a, "id", None)
                name = a.get("name") if isinstance(a, dict) else getattr(a, "name", None)
                if name == AGENT_NAME:
                    # try to update instructions if update exists
                    if hasattr(agent_client, "update_agent"):
                        try:
                            agent_client.update_agent(agent_id=aid, name=AGENT_NAME, model=AZURE_MODEL, instructions=SYSTEM_PROMPT)
                        except Exception:
                            pass
                    return aid
    except Exception:
        logger.exception("list_agents failed, will attempt create_agent")

    try:
        if hasattr(agent_client, "create_agent"):
            created = agent_client.create_agent(name=AGENT_NAME, model=AZURE_MODEL, instructions=SYSTEM_PROMPT)
        elif hasattr(agent_client, "create_or_update"):
            created = agent_client.create_or_update(agent_id=AGENT_NAME, model=AZURE_MODEL, name=AGENT_NAME, instructions=SYSTEM_PROMPT)
        else:
            raise RuntimeError("No suitable create agent method found on client")
        return created.get("id") if isinstance(created, dict) else getattr(created, "id")
    except Exception:
        logger.exception("Failed to create or update agent")
        raise


assistant_id = get_or_create_agent()


# -------------------------
# Extraction helpers
# -------------------------
def _find_first_string(obj: Any) -> Optional[str]:
    if obj is None:
        return None
    if isinstance(obj, str):
        s = obj.strip()
        return s if s else None
    if isinstance(obj, dict):
        for key in ("text", "message", "body", "content", "output_text", "display", "utterance", "value"):
            if key in obj:
                found = _find_first_string(obj[key])
                if found:
                    return found
        for v in obj.values():
            found = _find_first_string(v)
            if found:
                return found
    if isinstance(obj, (list, tuple)):
        for item in obj:
            found = _find_first_string(item)
            if found:
                return found
    if hasattr(obj, "__dict__"):
        return _find_first_string(vars(obj))
    return None


def _extract_text_from_message_item(item: Any) -> Optional[str]:
    if isinstance(item, dict):
        normalized = item
    else:
        try:
            normalized = {}
            for k in ("role", "content", "body", "message"):
                if hasattr(item, k):
                    normalized[k] = getattr(item, k)
        except Exception:
            normalized = getattr(item, "__dict__", item)
    for top_key in ("content", "body", "message"):
        if isinstance(normalized, dict) and top_key in normalized:
            found = _find_first_string(normalized[top_key])
            if found:
                return found
    return _find_first_string(normalized)


def _list_thread_messages(thread_id: str) -> List[Any]:
    try:
        msgs = getattr(agent_client, "messages", None)
        if msgs:
            for meth in ("list", "list_messages", "get"):
                if hasattr(msgs, meth):
                    fn = getattr(msgs, meth)
                    try:
                        return list(fn(thread_id=thread_id))
                    except TypeError:
                        return list(fn(thread_id))
    except Exception:
        logger.exception("messages container attempt failed")

    if hasattr(agent_client, "list_messages"):
        try:
            return list(agent_client.list_messages(thread_id=thread_id))
        except Exception:
            logger.exception("agent_client.list_messages failed")

    return []


def _get_run_status(thread_id: Optional[str], run_id: str) -> Optional[Dict[str, Any]]:
    try:
        if hasattr(agent_client, "get_run") and thread_id:
            return agent_client.get_run(thread_id=thread_id, run_id=run_id)
    except Exception:
        logger.debug("agent_client.get_run failed", exc_info=True)

    runs = getattr(agent_client, "runs", None)
    try:
        if runs and hasattr(runs, "get") and thread_id:
            try:
                return runs.get(thread_id=thread_id, run_id=run_id)
            except TypeError:
                pass
    except Exception:
        logger.debug("runs.get(thread_id, run_id) failed", exc_info=True)

    try:
        if runs and hasattr(runs, "get"):
            try:
                return runs.get(agent_id=assistant_id, run_id=run_id)
            except TypeError:
                pass
            try:
                return runs.get(run_id=run_id, agent_id=assistant_id)
            except TypeError:
                pass
    except Exception:
        logger.debug("Alternative runs.get attempts failed", exc_info=True)

    try:
        if runs and hasattr(runs, "get"):
            try:
                return runs.get(run_id, thread_id)
            except TypeError:
                pass
            try:
                return runs.get(thread_id, run_id)
            except TypeError:
                pass
    except Exception:
        logger.debug("Positional runs.get attempts failed", exc_info=True)

    return None


# -------------------------
# Chat flow: use system prompt + detect FACT SAVED markers
# -------------------------
def ask_assistant(message: str, timeout: int = 60, poll_interval: float = 1.0) -> str:
    if not message or not message.strip():
        raise ValueError("message cannot be empty")
    message = message.strip()

    thread_id: Optional[str] = None
    run_id: Optional[str] = None

    # 1) create thread
    try:
        th = None
        threads_container = getattr(agent_client, "threads", None)
        if threads_container and hasattr(threads_container, "create"):
            th = threads_container.create()
        elif hasattr(agent_client, "create_thread"):
            th = agent_client.create_thread()
        if not th:
            raise RuntimeError("No thread creation method available on agent_client")
        thread_id = th.get("id") if isinstance(th, dict) else getattr(th, "id", None)
    except Exception:
        logger.exception("Failed to create thread")
        raise

    # 2) send system prompt first (ensures behavior)
    try:
        msgs = getattr(agent_client, "messages", None)
        if msgs and hasattr(msgs, "create"):
            msgs.create(thread_id=thread_id, role="system", content=SYSTEM_PROMPT)
        elif hasattr(agent_client, "create_message"):
            agent_client.create_message(thread_id=thread_id, role="system", content=SYSTEM_PROMPT)
    except Exception:
        logger.exception("Failed to create system message (non-fatal)")

    # 3) create user message
    try:
        if msgs and hasattr(msgs, "create"):
            msgs.create(thread_id=thread_id, role="user", content=message)
        elif hasattr(agent_client, "create_message"):
            agent_client.create_message(thread_id=thread_id, role="user", content=message)
        else:
            raise RuntimeError("No message creation method available on agent_client")
    except Exception:
        logger.exception("Failed to create user message")
        raise

    # 4) start run
    try:
        runs_container = getattr(agent_client, "runs", None)
        r = None
        if hasattr(agent_client, "create_run"):
            r = agent_client.create_run(agent_id=assistant_id, thread_id=thread_id)
        elif runs_container and hasattr(runs_container, "create"):
            r = runs_container.create(agent_id=assistant_id, thread_id=thread_id)
        else:
            raise RuntimeError("No run creation method available on agent_client")
        run_id = r.get("id") if isinstance(r, dict) else getattr(r, "id", None)
    except Exception:
        logger.exception("Failed to start run")
        raise

    # 5) poll for completion
    state = None
    if run_id:
        start = time.time()
        while True:
            status = _get_run_status(thread_id, run_id)
            if status:
                state = status.get("status") if isinstance(status, dict) else getattr(status, "status", None)
                if state in ("completed", "failed", "cancelled"):
                    break
            if time.time() - start > timeout:
                raise TimeoutError("Agent run did not complete within timeout")
            time.sleep(poll_interval)
        if state != "completed":
            raise RuntimeError(f"Agent run ended with status: {state}")

    # 6) read assistant reply
    messages = _list_thread_messages(thread_id) if thread_id else []
    reply_text = ""
    for m in messages:
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", None)
        if role == "assistant":
            t = _extract_text_from_message_item(m)
            if t:
                reply_text = t
                break

    # 7) if assistant indicated FACT SAVED: <fact> then persist the fact
    try:
        if reply_text and reply_text.upper().startswith("FACT SAVED:"):
            fact = reply_text[len("FACT SAVED:"):].strip()
            if fact:
                append_memory_item({"role": "fact", "message": fact, "thread_id": thread_id})
                return f"Saved: {fact}"
    except Exception:
        logger.exception("Failed to persist assistant-suggested fact (non-fatal)")

    # 8) always save user message to local whiteboard memory as well
    try:
        append_memory_item({"role": "user", "message": message, "thread_id": thread_id})
    except Exception:
        logger.exception("Failed to write local memory (non-fatal)")

    return reply_text or ""


# -------------------------
# Public memory API wrappers
# -------------------------
def get_memory() -> List[Dict[str, Any]]:
    """Public wrapper that returns the current whiteboard memory."""
    return load_memory()


def clear_memory() -> None:
    """Public wrapper that clears the whiteboard memory."""
    save_memory([])