const $ = id => document.getElementById(id);
const rupees = n => "₹" + Math.floor(n).toLocaleString("en-IN");
const x = n => n.toFixed(2) + "x";

// The same decision the weekly memo makes, for ad sets that already have enough settled orders
function decide({ limit, budget, days, double }) {
  const rows = DEMO.adSets.map(a => ({
    ...a, amount: 0, cap: double ? 2 * a.daily * days : null,
    verdict: a.best < limit ? "skip" : a.worst < limit ? "wait" : "move" }));
  let left = budget;
  const ranked = rows.filter(r => r.verdict === "move").sort((a, b) => b.worst - a.worst);
  for (const r of ranked) { r.amount = Math.floor(Math.min(left, r.cap ?? left)); left -= r.amount; }
  for (const r of rows) {
    r.why = r.verdict === "skip" ? `Even if every open one is delivered, it reaches ${x(r.best)}, under the client's ${x(limit)}.`
      : r.verdict === "wait" && r.estimate < limit ? `At ${x(r.estimate)} it's under the client's ${x(limit)}. Its ${r.open} orders in transit could still change that. Check again on ${DEMO.recheck}.`
      : r.verdict === "wait" ? `It's inside the client's ${x(limit)} at today's rate, but not if the ${r.open} orders in transit go badly (${x(r.worst)}). Check again on ${DEMO.recheck}.`
      : `It stays inside the client's ${x(limit)} even at worst case.` + (!r.amount ? " The budget ran out before its turn."
        : r.cap !== null && r.amount === Math.floor(r.cap) ? " That's the most it can take without more than doubling its daily spend." : "");
  }
  const moved = ranked.filter(r => r.amount).sort((a, b) => b.amount - a.amount).map(r => `${rupees(r.amount)} to ${r.name}`);
  const waiting = rows.some(r => r.verdict === "wait");
  return { rows, left,
    top: moved.length ? `Move ${moved.join(" and ")} now.` : "Don't move any of this budget yet.",
    second: !left ? "Nothing is left waiting." : `${rupees(left)} waits until ${waiting ? DEMO.recheck : DEMO.nextFile}. ` +
      (waiting ? "Check again then with fresh files." : "Every ad set that passes is at its cap.") };
}

function show() {
  const rules = { limit: +$("limit").value, budget: +$("budget").value, days: +$("days").value, double: $("double").checked };
  $("limitOut").textContent = x(rules.limit);
  $("budgetOut").textContent = rupees(rules.budget);
  $("daysOut").textContent = rules.days;
  const memo = decide(rules), words = { move: "Move now", wait: "Wait", skip: "Don't add" };
  $("top1").textContent = memo.top;
  $("top2").textContent = memo.second;
  $("moves").style.transform = `scaleX(${(rules.budget - memo.left) / rules.budget})`;
  chart(memo.rows, rules.limit);
  const order = { move: 0, wait: 1, skip: 2 };
  $("rows").innerHTML = memo.rows.sort((a, b) => order[a.verdict] - order[b.verdict] || b.amount - a.amount).map(r => `
    <tr class="row"><td><strong>${r.name}</strong></td><td class="n" data-l="Meta says">${x(r.meta)}</td>
    <td class="n" data-l="Delivered ROAS">${x(r.estimate)}</td><td class="n" data-l="Worst case">${x(r.worst)}</td>
    <td data-l="Verdict"><span class="v ${r.verdict}">${words[r.verdict]}</span></td><td class="n" data-l="Amount">${rupees(r.amount)}</td></tr>
    <tr class="why"><td colspan="6">${r.why}</td></tr>`).join("");
}

// Each ad set's range from worst to best, against the client's limit
const LOW = 1.4, HIGH = 3.3, across = n => (n - LOW) / (HIGH - LOW) * 100 + "%";
document.querySelectorAll(".scale span").forEach(e => { e.style.left = across(+e.style.getPropertyValue("--x")); });
function chart(rows, limit) {
  if (!$("lanes").children.length) $("lanes").innerHTML = DEMO.adSets.map(a => `<div class="lane"><p>${a.name}</p><div>
    <i class="range" style="left:${across(a.worst)};right:calc(100% - ${across(a.best)})"></i><i class="dot" style="left:${across(a.estimate)}"></i>
    <i class="claim" style="left:${across(a.meta)}"></i><span${a.meta > 2.8 ? ' class="before"' : ""} style="left:${across(a.meta)}">Meta ${x(a.meta)}</span></div></div>`).join("");
  DEMO.adSets.forEach((a, i) => { $("lanes").children[i].className = "lane " + rows.find(r => r.name === a.name).verdict; });
  $("line").style.left = across(limit);
  $("line").firstChild.textContent = `Limit ${x(limit)}`;
}
// Dragging anywhere on the chart moves the limit, like the slider does
function drag(e) {
  const box = $("lanes").getBoundingClientRect();
  $("limit").value = LOW + (e.clientX - box.left) / box.width * (HIGH - LOW);
  show();
}
$("chart").addEventListener("pointerdown", e => { $("chart").setPointerCapture(e.pointerId); drag(e); });
$("chart").addEventListener("pointermove", e => { if ($("chart").hasPointerCapture(e.pointerId)) drag(e); });

$("controls").addEventListener("input", show);
$("controls").addEventListener("reset", () => setTimeout(show));
show();

// The opening: ad set A's orders, as Meta counts them and as they turned out
const a = DEMO.adSets[0], field = $("field"), views = [...document.querySelectorAll("[data-view]")];
field.innerHTML = [...a.now].map((_, i) => `<i style="--i:${i}"></i>`).join("");
function view(name) {
  const marks = name === "meta" ? "d".repeat(a.orders) : a[name], n = k => marks.split(k).length - 1;
  [...field.children].forEach((box, i) => { box.className = marks[i]; });
  views.forEach(b => b.setAttribute("aria-pressed", b.dataset.view === name));
  $("count").innerHTML = name === "meta" ? `<span><i class="key"></i>${a.orders} sales</span><span>ROAS ${x(a.meta)}</span>`
    : `<span><i class="key"></i>${n("d")} delivered</span><span><i class="key r"></i>${n("r")} came back</span>` +
      (n("t") ? `<span><i class="key t"></i>${n("t")} in transit</span>` : "") +
      `<span>${name === "now" ? "Likely delivered ROAS " + x(a.estimate) : "Delivered ROAS " + x(a.final)}</span>`;
}
let touched = false;
views.forEach(b => b.addEventListener("click", () => { touched = true; view(b.dataset.view); }));
view("meta");
setTimeout(() => touched || view("now"), 1400);

// Test results: 100 parcels for every ₹100 moved
document.querySelectorAll(".load").forEach(e => { e.innerHTML = Array.from({ length: 100 }, (_, i) => `<i${i < +e.dataset.bad ? ' class="r"' : ""}></i>`).join(""); });

// The form goes to Netlify, which hosts the website. The app has no such form.
const form = $("join");
if (form) form.addEventListener("submit", async e => {
  e.preventDefault();
  const button = $("send"), status = $("status");
  button.disabled = true; button.textContent = "Sending";
  try {
    const reply = await fetch("/", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(new FormData(form)).toString() });
    if (!reply.ok) throw new Error(reply.status);
    form.reset(); button.textContent = "Sent";
    status.textContent = "Thanks, your request is in. You'll get a reply by email.";
  } catch {
    button.disabled = false; button.textContent = "Try again";
    status.textContent = "That didn't go through. What you typed is still here, so check your connection and try again.";
  }
});
