// A click on a step shows its details in place of the ones shown before.
const chosen = new Map();

function show(button) {
  const attempt = button.closest(".panel");
  for (const other of attempt.querySelectorAll("[data-step]")) {
    const selected = other === button;
    other.setAttribute("aria-expanded", selected);
    document.getElementById(other.getAttribute("aria-controls")).hidden = !selected;
  }
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-step]");
  if (!button) return;
  show(button);
  const steps = button.closest(".panel").querySelectorAll("[data-step]");
  chosen.set(steps[0].id, button.id);
});

document.addEventListener("live:updated", () => {
  for (const id of chosen.values()) {
    const button = document.getElementById(id);
    if (button) show(button);
  }
});
