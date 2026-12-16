// A clicked number opens the list of rows behind it.
function openRows() {
  const box = location.hash.length > 1 && document.getElementById(location.hash.slice(1));
  if (box && box.tagName === "DETAILS") { box.open = true; box.scrollIntoView(); box.querySelector("summary").focus(); }
}
addEventListener("hashchange", openRows);
document.addEventListener("click", e => { if (e.target.closest("a[href^='#rows']")) setTimeout(openRows); });
document.querySelectorAll("[data-print]").forEach(b => b.addEventListener("click", () => print()));
