// theme.js: light and dark, one switch. The choice is kept in localStorage ("curunir-theme") and set on
// <html data-theme>; the highlight.js styles follow it. A host page gives the button; the chat module
// uses it for its own button when the page does not provide one.
export function initTheme(button) {
  const hljsLight = document.getElementById("cu-hljs-light");
  const hljsDark = document.getElementById("cu-hljs-dark");
  function apply(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    if (hljsLight) hljsLight.disabled = theme !== "light";
    if (hljsDark) hljsDark.disabled = theme !== "dark";
    if (button) {
      button.textContent = theme === "light" ? "\u263e" : "\u2600";
      button.title = theme === "light" ? "Switch to dark mode" : "Switch to light mode";
      button.setAttribute("aria-label", button.title);
    }
  }
  function toggle() {
    const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    const next = current === "light" ? "dark" : "light";
    localStorage.setItem("curunir-theme", next);
    apply(next);
  }
  apply(localStorage.getItem("curunir-theme") || document.documentElement.getAttribute("data-theme") || "light");
  if (button) button.addEventListener("click", toggle);
}
