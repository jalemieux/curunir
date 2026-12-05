// thinking.js — the Thinking setting: how much the model thinks before it answers.
//
// One store holds the server's state ({level, levels, supported, model, default}) and
// saves a choice; the chat's Thinking button and the Settings page both read and write
// it, so there is one setting and one place its wording lives. The host supplies two
// functions that talk to the server (load, save); this file reads no global except `document` (in renderThinkingOptions).
//
// Everything that comes from the server (model name, agent label) goes in with
// textContent.

// The four choices. `value` is what the server stores. null is not "off": the server
// sends no setting, so a model that thinks by default still thinks.
export const THINKING_LEVELS = [
  { value: null, name: "Model default", desc: "Whatever the model does on its own. Some models think by default, so this can still be slower and cost more." },
  { value: "low", name: "Low", desc: "A little thinking. Answers take slightly longer and cost slightly more." },
  { value: "medium", name: "Medium", desc: "Balanced. Answers take longer and cost more than Low." },
  { value: "high", name: "High", desc: "The most thorough. The slowest answers and the highest cost." },
];

export function levelName(value) {
  const l = THINKING_LEVELS.find((x) => x.value === (value ?? null));
  return l ? l.name : String(value);
}

// The words on the Thinking button.
export function chipText(state) {
  if (!state) return "Thinking";
  return state.supported === false ? "Thinking: Not available" : "Thinking: " + levelName(state.level);
}

// Why the setting does nothing, and what happens to the choice. It is worded as Curunir's
// limit, not the model's: for some models (Claude, Gemini) the server skips thinking only
// because Curunir cannot use their thinking yet, so "does not support" would be false.
export function unsupportedText(state) {
  const who = state && state.model ? state.model : "the current model";
  const kept = state && state.level
    ? ` Your choice, ${levelName(state.level)}, is kept and comes back when you switch to a model it works with.`
    : "";
  return `Thinking is not available for ${who} in Curunir yet.${kept}`;
}

// A store around two host functions: load() -> state, save(level) -> state.
export function createThinkingStore({ load, save }) {
  let state = null;
  let error = "";
  let saved = false;
  const listeners = new Set();
  const emit = () => listeners.forEach((fn) => fn());
  return {
    get state() { return state; },
    get error() { return error; },
    get saved() { return saved; },
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    async refresh() {
      try { state = await load(); error = ""; } catch (e) { error = "Could not read the setting: " + e.message; }
      emit();
    },
    // Optimistic: show the choice at once, put the old one back if the save fails.
    async set(level) {
      if (!state || state.supported === false) return;
      const before = state;
      state = { ...state, level };
      error = ""; saved = false; emit();
      try { state = await save(level); saved = true; }
      catch (e) { state = before; error = "Could not save: " + e.message; }
      emit();
    },
  };
}

// The four choices as a radio group in `host`. Native radios, so arrow keys work.
// opts: {name, onChoose(value)}. The group is disabled when the model ignores thinking.
export function renderThinkingOptions(host, state, { name, onChoose }) {
  host.innerHTML = "";
  host.setAttribute("role", "radiogroup");
  host.setAttribute("aria-label", "Thinking");
  const off = !state || state.supported === false;
  for (const l of THINKING_LEVELS) {
    const label = document.createElement("label");
    label.className = "think-opt" + (state && (state.level ?? null) === l.value ? " sel" : "") + (off ? " dis" : "");
    const input = document.createElement("input");
    input.type = "radio"; input.name = name; input.disabled = off;
    input.checked = !!state && (state.level ?? null) === l.value;
    input.addEventListener("change", () => onChoose(l.value));
    const text = document.createElement("div");
    const b = document.createElement("b");
    const isDefault = state && (state.default ?? null) === l.value;
    b.textContent = l.name + (isDefault ? " (starting value)" : "");
    const d = document.createElement("span");
    // The server does not say whether a model thinks by itself, so the first choice says
    // what it does not know instead of promising either way.
    d.textContent = l.value === null
      ? `What ${state && state.model ? state.model : "the model"} does on its own. This page cannot tell whether that includes thinking, so it can still be slower and cost more.`
      : l.desc;
    text.append(b, d);
    label.append(input, text);
    host.appendChild(label);
  }
}
