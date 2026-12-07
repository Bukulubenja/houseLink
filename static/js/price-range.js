// Two-handle price slider that drives the min/max rent boxes (which still work without JS).
(function () {
  "use strict";
  const box = document.querySelector(".price-range");
  const minInput = document.getElementById("id_min_rent");
  const maxInput = document.getElementById("id_max_rent");
  if (!box || !minInput || !maxInput) return;
  const lo = box.querySelector(".price-range__lo");
  const hi = box.querySelector(".price-range__hi");
  const out = box.querySelector(".price-range__value");
  const MIN = +box.dataset.min, MAX = +box.dataset.max, STEP = +box.dataset.step;
  [lo, hi].forEach((r) => { r.min = MIN; r.max = MAX; r.step = STEP; });
  lo.value = minInput.value || MIN;
  hi.value = maxInput.value || MAX;
  const fmt = (n) => "UGX " + Number(n).toLocaleString("en-UG");

  function sync(changed) {
    let a = +lo.value, b = +hi.value;
    if (a > b) { if (changed === lo) { a = b; lo.value = a; } else { b = a; hi.value = b; } }
    minInput.value = a > MIN ? a : "";
    maxInput.value = b < MAX ? b : "";
    out.textContent = fmt(a) + " – " + (b >= MAX ? fmt(MAX) + "+" : fmt(b));
    box.style.setProperty("--lo", ((a - MIN) / (MAX - MIN)) * 100 + "%");
    box.style.setProperty("--hi", ((b - MIN) / (MAX - MIN)) * 100 + "%");
  }
  lo.addEventListener("input", () => sync(lo));
  hi.addEventListener("input", () => sync(hi));
  [minInput, maxInput].forEach((el) => el.addEventListener("change", () => {
    lo.value = minInput.value || MIN; hi.value = maxInput.value || MAX; sync(null);
  }));
  box.hidden = false;
  sync(null);
})();
