"use strict";

// The color scheme is the system's, unless light or dark was picked in this browser. Loaded in the head, before the first paint.

const TOOLBAR = {light: "#ffffff", dark: "#16211c"};  // the header's background in each scheme

function schemeChoice() {
  try {
    const kept = localStorage.getItem("scheme");
    return kept === "light" || kept === "dark" ? kept : "auto";
  } catch (e) {
    return "auto";
  }
}

function setScheme(choice) {
  const root = document.documentElement;
  if (choice === "auto") delete root.dataset.scheme;
  else root.dataset.scheme = choice;
  for (const meta of document.querySelectorAll('meta[name="theme-color"]')) meta.content = TOOLBAR[choice] || TOOLBAR[meta.dataset.scheme];
}

function keepScheme(choice) {
  try {
    if (choice === "auto") localStorage.removeItem("scheme");
    else localStorage.setItem("scheme", choice);
  } catch (e) {
    // in a browser that keeps nothing, the choice holds until the page is left
  }
  setScheme(choice);
}

setScheme(schemeChoice());
