// The opening scene needs WebGL. If its script can't load, the page falls back to flat boxes.
const page = document.documentElement.classList;
page.add("has3d");
addEventListener("error", e => { if (e.target.src && e.target.src.endsWith("/scene.js")) page.remove("has3d"); }, true);
