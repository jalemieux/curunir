// shell.js — the page shell's phone drawer for the conversation list, shared by every host.
//
// initDrawer({menuBtn, closeBtn, scrim, focusOnOpen}) wires the three controls and Escape,
// and returns setSideOpen(open). Opening moves focus into the drawer and closing returns it
// to the menu button, so keyboard and screen-reader users are never left behind it.
export function initDrawer({ menuBtn, closeBtn, scrim, focusOnOpen }) {
  function setSideOpen(open) {
    const was = document.body.classList.contains("side-open");
    document.body.classList.toggle("side-open", open);
    scrim.hidden = !open;
    menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) focusOnOpen.focus();
    else if (was) menuBtn.focus();
  }
  menuBtn.addEventListener("click", () => setSideOpen(true));
  closeBtn.addEventListener("click", () => setSideOpen(false));
  scrim.addEventListener("click", () => setSideOpen(false));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") setSideOpen(false); });
  return setSideOpen;
}
