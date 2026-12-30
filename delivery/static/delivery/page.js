// Small helpers of every page. Without them the pages still work.
function errorText(field) {
  const { validity } = field;
  if (validity.badInput) return "Введите значение полностью";
  if (validity.valueMissing) return field.matches("select") ? "Выберите значение из списка" : "Заполните это поле";
  if (validity.rangeUnderflow) return `Значение должно быть не меньше ${field.min}`;
  if (validity.stepMismatch) return "Слишком много знаков после запятой";
  return "Проверьте значение";
}

function clearError(field) {
  field.closest(".field")?.querySelector(".error")?.remove();
  field.closest(".field")?.classList.remove("invalid");
  field.removeAttribute("aria-describedby");
}

document.addEventListener("invalid", (event) => {
  const field = event.target;
  const block = field.closest(".field");
  if (!block) return;
  event.preventDefault();
  clearError(field);
  const error = document.createElement("p");
  error.className = "error";
  error.id = `${field.id}_error`;
  error.textContent = errorText(field);
  field.setAttribute("aria-describedby", error.id);
  block.classList.add("invalid");
  block.append(error);
  if (field === field.form.querySelector(":invalid")) field.focus();
}, true);

document.addEventListener("input", (event) => clearError(event.target));

// Filters and the search text stay in this tab only until logout.
if (!document.querySelector(".top")) sessionStorage.clear();

// The link back opens the same list at the same place, like the browser's own button.
if (document.getElementById("orders")) {
  sessionStorage.setItem("list", location.search);
  if (sessionStorage.getItem("returning")) scrollTo(0, Number(sessionStorage.getItem("scroll")));
  addEventListener("pagehide", () => sessionStorage.setItem("scroll", scrollY));
}
sessionStorage.removeItem("returning");
for (const link of document.querySelectorAll("[data-back-to-list]")) {
  link.search = sessionStorage.getItem("list") ?? "";
}

// A card opened in a new tab knows the list it came from but has nowhere to go back.
function cameFrom(url) {
  const canGoBack = window.navigation ? navigation.canGoBack : history.length > 1;
  return canGoBack && url === document.referrer;
}

// Opens a page without leaving a duplicate in the browser history.
function go(url) {
  if (url === location.href) location.reload();
  else if (cameFrom(url)) history.back();
  else location.replace(url);
}

document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-back], [data-back-to-list]");
  if (!link || event.metaKey || event.ctrlKey) return;
  if (link.matches("[data-back-to-list]")) sessionStorage.setItem("returning", "yes");
  if (!cameFrom(link.href)) return;
  event.preventDefault();
  history.back();
});

// The page kept by the browser may be out of date, for example after an edit.
addEventListener("pageshow", (event) => {
  if (event.persisted) location.reload();
});

async function send(form) {
  const buttons = form.querySelectorAll("button");
  for (const button of buttons) button.disabled = true;
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Form": "script" },
    });
    if (response.status === 204) {
      go(new URL(response.headers.get("X-Location"), location.href).href);
      return;
    }
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    document.querySelector("main").replaceWith(page.querySelector("main"));
    scrollTo(0, 0);
  } catch (error) {
    console.error(error);
    for (const button of buttons) button.disabled = false;
    form.querySelector(".send-error")?.remove();
    const text = document.createElement("p");
    text.className = "error send-error";
    text.setAttribute("role", "alert");
    text.textContent = "Нет ответа от сервера. Обновите страницу и проверьте, сохранилось ли действие.";
    form.append(text);
  }
}

document.addEventListener("submit", (event) => {
  if (!event.target.matches("[data-send]")) return;
  event.preventDefault();
  send(event.target);
});

document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-dialog]");
  if (button) document.getElementById(button.dataset.dialog).showModal();
  event.target.closest("[data-close]")?.closest("dialog").close();
});

document.addEventListener("click", (event) => {
  const link = event.target.closest("tr")?.querySelector(".number");
  if (!link || event.target.closest("a") || getSelection().toString()) return;
  if (event.metaKey || event.ctrlKey) open(link.href);
  else link.click();
});

function fieldsOf(chip) {
  return [...new URLSearchParams(chip.dataset.fill)].map(([name, value]) => [chip.form.elements[name], value]);
}

function isSame(field, value) {
  return field.type === "number" ? Number(field.value) === Number(value) : field.value === value;
}

function markChips() {
  for (const chip of document.querySelectorAll("[data-fill]")) {
    chip.setAttribute("aria-pressed", fieldsOf(chip).every(([field, value]) => isSame(field, value)));
  }
}

document.addEventListener("click", (event) => {
  const chip = event.target.closest("[data-fill]");
  if (!chip) return;
  for (const [field, value] of fieldsOf(chip)) {
    field.value = value;
    field.dispatchEvent(new Event("input", { bubbles: true }));
  }
});
document.addEventListener("input", markChips);
markChips();

// The browser may forbid the clipboard API, the older command still works on a click.
async function copy(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const field = document.createElement("textarea");
    field.value = text;
    document.body.append(field);
    field.select();
    const copied = document.execCommand("copy");
    field.remove();
    return copied;
  }
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  const copied = await copy(button.dataset.copy);
  const answer = button.nextElementSibling;
  button.classList.toggle("done", copied);
  answer.textContent = copied ? "Скопировано" : "Не удалось, выделите код вручную";
  setTimeout(() => {
    button.classList.remove("done");
    answer.textContent = "";
  }, 2500);
});
