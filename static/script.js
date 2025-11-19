// static/script.js
async function send() {
  const input = document.getElementById("msg");
  const text = input.value.trim();
  if (!text) return;

  appendMessage("You", text);
  const payload = { text };
  input.value = "";

  try {
    const resp = await fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (!resp.ok) {
      appendMessage("Error", data.error || "Unknown error");
      return;
    }
    appendMessage("Assistant", data.reply || "");
    await refreshMemory();
  } catch (err) {
    appendMessage("Error", err.toString());
  }
}

function appendMessage(who, text) {
  const box = document.getElementById("chat-box");
  const el = document.createElement("div");
  el.className = who === "You" ? "msg user" : who === "Assistant" ? "msg assistant" : "msg error";
  el.textContent = `${who}: ${text}`;
  box.appendChild(el);
  box.scrollTop = box.scrollHeight;
}

async function refreshMemory() {
  try {
    const resp = await fetch("/memory");
    const data = await resp.json();
    const memBox = document.getElementById("memory-box");
    if (!resp.ok) {
      memBox.textContent = "Error loading memory: " + (data.error || "");
      return;
    }
    memBox.textContent = JSON.stringify(data.memory, null, 2);
  } catch (err) {
    document.getElementById("memory-box").textContent = err.toString();
  }
}

async function clearMemory() {
  if (!confirm("Clear all memory?")) return;
  try {
    const resp = await fetch("/memory/clear", { method: "POST" });
    const data = await resp.json();
    if (!resp.ok) {
      alert("Failed to clear memory: " + (data.error || ""));
    } else {
      await refreshMemory();
    }
  } catch (err) {
    alert(err.toString());
  }
}

document.addEventListener("DOMContentLoaded", () => {
  document.querySelector("form")?.addEventListener("submit", (e) => e.preventDefault());
  document.getElementById("msg").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      send();
    }
  });
  refreshMemory();
});