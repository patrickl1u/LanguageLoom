"use strict";

const addCardsForm = document.getElementById("addcards-form");
if (addCardsForm) {
  addCardsForm.addEventListener("submit", (event) => {
    if (addCardsForm.dataset.pending === "true") {
      event.preventDefault();
      return;
    }
    addCardsForm.dataset.pending = "true";
    addCardsForm.setAttribute("aria-busy", "true");
    addCardsForm.querySelector("button[type=submit]").disabled = true;
    document.getElementById("addcards-pending").hidden = false;
  });
}
