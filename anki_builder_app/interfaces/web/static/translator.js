(function () {
  var transcriptKey = "anki_builder.translator.thread.v3";

  function storage() {
    try {
      return window.sessionStorage;
    } catch (_error) {
      return null;
    }
  }

  function initTranslator() {
    var thread = document.getElementById("translator-thread");
    var form = document.getElementById("translator-form");
    var input = document.getElementById("translator-message");
    var clear = document.getElementById("translator-clear");
    var status = document.getElementById("translator-status");
    var store = storage();
    var generation = 0;
    var draftRevision = 0;
    var pendingWrites = 0;

    if (!thread || !form) {
      return;
    }

    function saveThread() {
      if (store) {
        var snapshot = thread.cloneNode(true);
        snapshot.querySelectorAll('input[name="_csrf_token"]').forEach(function (field) {
          field.value = "";
          field.setAttribute("value", "");
        });
        snapshot.querySelectorAll('[aria-busy]').forEach(function (element) {
          element.removeAttribute('aria-busy');
        });
        snapshot.querySelectorAll('button').forEach(function (button) {
          button.disabled = false;
          if (button.dataset.idleLabel !== undefined) {
            button.textContent = button.dataset.idleLabel;
            delete button.dataset.idleLabel;
          }
        });
        try {
          store.setItem(transcriptKey, JSON.stringify({
            context: thread.dataset.context, html: snapshot.innerHTML
          }));
        } catch (_error) {
          // Storage limits must not turn a successful card write into a retry.
        }
      }
    }

    function scrollThread() {
      thread.scrollTop = thread.scrollHeight;
    }

    function insertHtml(targetElement, html, mode) {
      if (mode === "replace") {
        targetElement.innerHTML = html;
      } else {
        targetElement.insertAdjacentHTML("beforeend", html);
      }
      saveThread();
      scrollThread();
    }

    var pendingForms = new WeakSet();

    form.addEventListener("input", function () { draftRevision += 1; });
    form.addEventListener("change", function () { draftRevision += 1; });

    function updateWriteFeedback() {
      if (clear) clear.disabled = pendingWrites > 0;
      if (status) status.textContent = pendingWrites > 0
        ? "Saving to Anki… Clear will be available when saving finishes." : "";
    }

    function submitForm(submittedForm, targetElement, mode, afterSuccess) {
      if (pendingForms.has(submittedForm)) return;
      pendingForms.add(submittedForm);
      var requestGeneration = generation;
      var writing = new URL(submittedForm.action, window.location.href).pathname === "/translate/add";
      if (writing) {
        pendingWrites += 1;
        updateWriteFeedback();
      }
      var button = submittedForm.querySelector("button[type='submit'], button:not([type])");
      var buttonLabel = button ? button.textContent : "";
      if (button) {
        button.disabled = true;
        if (writing) {
          button.dataset.idleLabel = buttonLabel;
          button.textContent = "Saving…";
        }
      }
      submittedForm.setAttribute("aria-busy", "true");
      fetch(submittedForm.action, {
        method: submittedForm.method || "POST",
        body: new FormData(submittedForm),
        credentials: "same-origin",
        headers: {
          "X-Requested-With": "fetch"
        }
      })
        .then(function (response) {
          return response.text().then(function (html) {
            return { ok: response.ok, html: html };
          });
        })
        .then(function (result) {
          if (requestGeneration !== generation || !targetElement.isConnected) return;
          insertHtml(targetElement, result.html, mode);
          if (result.ok && afterSuccess) {
            afterSuccess();
          }
        })
        .catch(function (error) {
          if (requestGeneration !== generation) return;
          var article = document.createElement("article");
          article.className = "translator-turn translator-action-turn";
          var message = document.createElement("pre");
          message.className = "chat-text chat-message-error";
          message.setAttribute("role", "alert");
          message.textContent = writing
            ? "The save result could not be received. Check your deck before trying again."
            : "Translation could not finish: " + String(error);
          article.appendChild(message);
          thread.appendChild(article);
          saveThread();
          scrollThread();
        })
        .finally(function () {
          pendingForms.delete(submittedForm);
          submittedForm.removeAttribute("aria-busy");
          if (writing) {
            pendingWrites -= 1;
            updateWriteFeedback();
          }
          if (button) {
            button.disabled = false;
            button.textContent = buttonLabel;
            delete button.dataset.idleLabel;
          }
        });
    }

    if (store) {
      try {
        store.removeItem("anki_builder.translator.thread.v2");
        store.removeItem("anki_builder.translator.language.v2");
        var savedThread = JSON.parse(store.getItem(transcriptKey) || "null");
        var token = form.querySelector('input[name="_csrf_token"]');
        if (savedThread && savedThread.context === thread.dataset.context && token && !thread.innerHTML.trim()) {
          thread.innerHTML = savedThread.html;
          thread.querySelectorAll('input[name="_csrf_token"]').forEach(function (field) {
            field.value = token.value;
          });
        } else {
          store.removeItem(transcriptKey);
        }
      } catch (_error) {
        // A stale or unavailable browser cache never overrides server context.
      }
    }

    if (clear) {
      clear.addEventListener("click", function () {
        if (pendingWrites > 0) return;
        generation += 1;
        thread.innerHTML = "";
        if (store) {
          try { store.removeItem(transcriptKey); } catch (_error) {
            // Storage availability cannot prevent clearing the current display.
          }
        }
        if (input) {
          input.focus();
        }
      });
    }

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var submittedRevision = draftRevision;
      var submittedText = input ? input.value : "";
      submitForm(form, thread, "append", function () {
        if (input && draftRevision === submittedRevision && input.value === submittedText) {
          input.value = "";
          input.focus();
        }
      });
    });

    thread.addEventListener("submit", function (event) {
      var submittedForm = event.target;
      if (!submittedForm || !submittedForm.matches("form[data-translator-action]")) {
        return;
      }
      event.preventDefault();
      var action = submittedForm.getAttribute("data-translator-action") || "append";
      var targetSelector = submittedForm.getAttribute("data-translator-target");
      var targetElement = action === "replace" && targetSelector ? document.querySelector(targetSelector) : thread;
      submitForm(submittedForm, targetElement || thread, action);
    });

    scrollThread();
  }

  document.addEventListener("DOMContentLoaded", initTranslator);
}());
