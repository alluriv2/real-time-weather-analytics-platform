/*
  Pop-up trend panel on the Now page: keyboard support.
  Dash loads every file in assets/ automatically.

  - Enter or Space on a focused card opens its panel (a click).
  - Esc closes the open panel.
  - Focus moves to the close button when the panel opens, and back
    to the card that opened it when it closes.
*/
(function () {
  var opener = null;
  var wasOpen = false;

  function modal() {
    return document.getElementById("trend-modal");
  }

  function isOpen() {
    var element = modal();
    return Boolean(element && element.classList.contains("open"));
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && isOpen()) {
      var close = document.getElementById("modal-close");
      if (close) {
        close.click();
      }
      return;
    }
    var target = event.target;
    if ((event.key === "Enter" || event.key === " ") && target.classList && target.classList.contains("trend-card")) {
      event.preventDefault();
      target.click();
    }
  });

  document.addEventListener("click", function (event) {
    var card = event.target.closest ? event.target.closest(".trend-card, .link-button") : null;
    if (card) {
      opener = card;
    }
  }, true);

  new MutationObserver(function () {
    var open = isOpen();
    if (open === wasOpen) {
      return;
    }
    wasOpen = open;
    if (open) {
      var close = document.getElementById("modal-close");
      if (close) {
        close.focus({ preventScroll: true });
      }
    } else if (opener && document.body.contains(opener)) {
      opener.focus({ preventScroll: true });
    }
  }).observe(document.body, { attributes: true, attributeFilter: ["class"], subtree: true });
})();
