// Asks the server for the same page and replaces only the parts marked with data-live.
const PERIOD = 15000;
const state = document.getElementById("live-state");
const shown = new Map();
let timer;

function report(text, lost) {
  if (!state) return;
  state.textContent = text;
  state.classList.toggle("lost", lost);
}

function isBeingFilled(part) {
  if (part.querySelector("dialog[open]")) return true;
  const field = document.activeElement;
  return part.contains(field) && field.matches("input, select, textarea") && field.value !== "";
}

function isSame(part, next) {
  if (part.dataset.version) return part.dataset.version === next.dataset.version;
  return shown.get(part.id) === next.innerHTML;
}

function replace(part, next) {
  if (isBeingFilled(part) || (next && isSame(part, next))) return;
  if (!next) {
    part.remove();
    return;
  }
  const focused = part.contains(document.activeElement) ? document.activeElement.id : "";
  const known = new Set([...part.querySelectorAll("[data-item]")].map((item) => item.dataset.item));
  shown.set(next.id, next.innerHTML);
  next.classList.add("still");
  for (const item of next.querySelectorAll("[data-item]")) {
    item.classList.toggle("fresh", !known.has(item.dataset.item));
  }
  part.replaceWith(next);
  if (focused) document.getElementById(focused)?.focus({ preventScroll: true });
}

async function update() {
  clearTimeout(timer);
  if (document.hidden) return;
  try {
    const response = await fetch(location.href);
    if (response.redirected) {
      location.reload();
      return;
    }
    if (!response.ok) throw new Error(`status ${response.status}`);
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    for (const part of document.querySelectorAll("[data-live]")) {
      replace(part, page.getElementById(part.id));
    }
    document.dispatchEvent(new Event("live:updated"));
    report(`Обновлено в ${new Date().toLocaleTimeString("ru", { timeZone: "Asia/Almaty" })}`, false);
  } catch (error) {
    console.error(error);
    report("Нет связи с сервером, данные могли устареть", true);
  }
  // another update may have finished while this one was waiting
  clearTimeout(timer);
  timer = setTimeout(update, PERIOD);
}

for (const part of document.querySelectorAll("[data-live]")) shown.set(part.id, part.innerHTML);
document.addEventListener("visibilitychange", update);
timer = setTimeout(update, PERIOD);
report("Обновляется само", false);
