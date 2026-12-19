(() => {
  const form = document.getElementById("machine");
  if (!form) return;

  form.addEventListener("click", event => {
    const option = event.target.closest("button[data-device]");
    if (!option) return;
    const field = document.getElementById(`machine-${option.dataset.device}`);
    field.value = option.dataset.model;
    if (option.dataset.device === "gpu") {
      form.querySelector('input[name="vram_gb"]').value = option.dataset.vram;
    }
    document.getElementById(field.getAttribute("aria-controls")).replaceChildren();
    field.focus();
  });

  form.addEventListener("keydown", event => {
    const field = event.target.closest("input[aria-controls]");
    if (field && event.key === "ArrowDown") {
      const first = document.getElementById(field.getAttribute("aria-controls")).querySelector("button");
      if (!first) return;
      event.preventDefault();
      first.focus();
    }
    const option = event.target.closest("button[data-device]");
    if (option && ["ArrowDown", "ArrowUp", "Escape"].includes(event.key)) {
      event.preventDefault();
      const siblings = [...option.closest("ul").querySelectorAll("button")];
      const index = siblings.indexOf(option) + (event.key === "ArrowDown" ? 1 : -1);
      const input = document.getElementById(`machine-${option.dataset.device}`);
      if (event.key === "Escape") {
        document.getElementById(input.getAttribute("aria-controls")).replaceChildren();
        input.focus();
      } else {
        (siblings[index] || input).focus();
      }
    }
  });
})();
