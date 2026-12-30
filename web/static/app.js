// Small touches only. Every page works without this file.

// --- Cards appear softly when you scroll to them ---
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
if (!calm) {
  const observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting) {
        entry.target.classList.remove("waiting");
        observer.unobserve(entry.target);
      }
    }
  });
  for (const card of document.querySelectorAll(".build")) {
    card.classList.add("waiting");
    observer.observe(card);
  }
}

// --- The drawing lights up the part you point at or edit ---
const computer = document.querySelector(".computer");
const rows = document.querySelectorAll(".part-settings [data-step]");

const drawingOf = (row) => computer.querySelector(`[data-part="${row.dataset.step}"]`);

function lightUp() {
  for (const row of rows) {
    const active = row.matches(":hover") || row.contains(document.activeElement);
    drawingOf(row).classList.toggle("lit", active);
  }
}

// A part with any setting keeps a soft colour.
function markSet(row) {
  const fields = [...row.querySelectorAll("input, select")];
  const isSet = fields.some((f) => (f.type === "checkbox" ? f.checked : f.value));
  row.classList.toggle("set", isSet);
  drawingOf(row).classList.toggle("set", isSet);
}

if (computer) {
  for (const event of ["mouseover", "focusin"]) document.addEventListener(event, lightUp);
  document.addEventListener("focusout", () => setTimeout(lightUp));
  for (const row of rows) {
    row.addEventListener("input", () => markSet(row));
    markSet(row);
  }
}

// --- In a build, pointing at a part shows its share of the price ---
for (const build of document.querySelectorAll(".build")) {
  for (const item of build.querySelectorAll("tr[data-step]")) {
    const share = build.querySelector(`.shares [data-step="${item.dataset.step}"]`);
    if (!share) continue;
    item.addEventListener("mouseenter", () => share.classList.add("lit"));
    item.addEventListener("mouseleave", () => share.classList.remove("lit"));
  }
}

// --- Searching takes a moment: show it, and keep empty fields out of the address ---
const form = document.querySelector(".build-form");
if (form) {
  const button = form.querySelector("[data-busy]");
  const label = button.textContent;
  form.addEventListener("submit", () => {
    form.classList.add("busy");
    button.textContent = button.dataset.busy;
  });
  form.addEventListener("formdata", ({ formData }) => {
    for (const [name, value] of [...formData]) if (value === "") formData.delete(name);
  });
  // The browser may show the old page again after "Back".
  addEventListener("pageshow", () => {
    rows.forEach(markSet);
    form.classList.remove("busy");
    button.textContent = label;
  });
}
